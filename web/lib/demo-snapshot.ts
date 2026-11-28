// Offline fallback for the hosted demo.
//
// The live stack is three free tiers (Vercel, Render, Neon). When Render is
// asleep or crash-looping, or Neon is suspended because its monthly compute
// allowance ran out, every screen used to render as an error. This module
// lets the app fall back to a recorded snapshot of a real demo run instead,
// so there is always something to look at.
//
// How it works: `resilientFetch` wraps the fetch that openapi-fetch uses. A
// request that fails on the network, times out, or comes back 5xx flips the
// app into snapshot mode for the rest of the page load, and that request and
// every later one is answered from /demo-snapshot.json. Reads come from the
// recording; writes get a clear 503 because a snapshot cannot change.
//
// Re-record the snapshot with `npm run snapshot` (web/scripts/record-demo-snapshot.mjs)
// against a local API holding the demo run.

type SnapshotFile = {
  recorded_at: string;
  responses: Record<string, { status: number; body: unknown }>;
};

/** How long a live request may take before the snapshot is used instead.
 *  Render's free tier takes 30-60 s to wake; past this the visitor has
 *  waited long enough, and the banner offers to try live again. */
const LIVE_TIMEOUT_MS = 20_000;

let snapshotMode = false;
let reason = "";
const listeners = new Set<() => void>();
let snapshotPromise: Promise<SnapshotFile | null> | null = null;

export function isSnapshotMode(): boolean {
  return snapshotMode;
}

export function snapshotReason(): string {
  return reason;
}

export function subscribeSnapshotMode(fn: () => void): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

function enterSnapshotMode(why: string) {
  if (snapshotMode) return;
  snapshotMode = true;
  reason = why;
  listeners.forEach((fn) => fn());
}

function loadSnapshot(): Promise<SnapshotFile | null> {
  snapshotPromise ??= fetch("/demo-snapshot.json")
    .then((r) => (r.ok ? (r.json() as Promise<SnapshotFile>) : null))
    .catch(() => null);
  return snapshotPromise;
}

export async function snapshotRecordedAt(): Promise<string | null> {
  return (await loadSnapshot())?.recorded_at ?? null;
}

/** `GET /api/v1/exceptions?limit=2000&run_id=...`, query keys sorted, empty
 *  values dropped. The recorder builds keys with the same rules. */
export function snapshotKey(method: string, url: URL): string {
  const params = [...url.searchParams.entries()]
    .filter(([, v]) => v !== "" && v !== "null" && v !== "undefined")
    .sort(([a], [b]) => a.localeCompare(b));
  const qs = new URLSearchParams(params).toString();
  return `${method.toUpperCase()} ${url.pathname}${qs ? `?${qs}` : ""}`;
}

function problem(status: number, title: string, detail: string): Response {
  return new Response(JSON.stringify({ type: "about:blank", title, status, detail }), {
    status,
    headers: { "content-type": "application/problem+json" },
  });
}

async function answerFromSnapshot(req: Request): Promise<Response> {
  if (req.method !== "GET") {
    return problem(
      503,
      "demo snapshot",
      "The live API is offline, so this is a read-only snapshot of a demo run. Actions are disabled until it is back.",
    );
  }
  const snap = await loadSnapshot();
  if (!snap) return problem(503, "offline", "The live API is offline and no demo snapshot is available.");

  const url = new URL(req.url);
  const exact = snap.responses[snapshotKey("GET", url)];
  if (exact) return Response.json(exact.body, { status: exact.status });

  // Same path, different query (a filter or page size the recorder did not
  // visit): the unfiltered recording is a better answer than an error.
  const prefix = `GET ${url.pathname}`;
  const near = Object.keys(snap.responses)
    .filter((k) => k === prefix || k.startsWith(`${prefix}?`))
    .sort((a, b) => a.length - b.length)[0];
  if (near) {
    const hit = snap.responses[near];
    return Response.json(hit.body, { status: hit.status });
  }
  return problem(404, "not in snapshot", "This view was not part of the recorded demo run.");
}

export async function resilientFetch(req: Request): Promise<Response> {
  if (snapshotMode) return answerFromSnapshot(req);

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), LIVE_TIMEOUT_MS);
  // Keep a copy: a request body can only be read once, and the snapshot
  // path needs the method and URL even after the live attempt consumed it.
  const fallback = req.clone();
  try {
    const res = await fetch(req, { signal: controller.signal });
    if (res.status >= 500) {
      enterSnapshotMode(`the live API answered ${res.status}`);
      return answerFromSnapshot(fallback);
    }
    return res;
  } catch {
    // Network failure, CORS failure from a 502 page without headers, or our
    // own timeout: all mean "the live stack is not answering".
    enterSnapshotMode(controller.signal.aborted ? "the live API did not answer in time" : "the live API is unreachable");
    return answerFromSnapshot(fallback);
  } finally {
    clearTimeout(timer);
  }
}
