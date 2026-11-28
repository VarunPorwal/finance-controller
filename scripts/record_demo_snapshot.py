#!/usr/bin/env python
"""Record every read endpoint of a running API into web/public/demo-snapshot.json.

The hosted demo falls back to this file when the live API or its database is
unreachable (web/lib/demo-snapshot.ts), so a visitor always sees a real run
instead of a wall of errors. Record it against a local API holding the demo
run, never against production data you would not publish: the file ships in
the public bundle.

    uv run python scripts/record_demo_snapshot.py --api http://localhost:8000 --token <DEMO_TOKEN>

Keys must match ``snapshotKey`` in web/lib/demo-snapshot.ts: ``METHOD path?query``
with query keys sorted. List endpoints are stored under their bare path with
every page merged, so any filter or cursor the frontend sends falls back to the
whole list instead of looping on a page the snapshot cannot advance.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "web" / "public" / "demo-snapshot.json"

PAGE_LIMIT = 200
MAX_PAGES = 100


class Recorder:
    def __init__(self, api: str, token: str) -> None:
        self.api = api.rstrip("/")
        self.token = token
        self.responses: dict[str, dict[str, Any]] = {}

    def _get(self, path: str, query: dict[str, Any] | None = None) -> tuple[int, Any]:
        qs = urllib.parse.urlencode({k: v for k, v in (query or {}).items() if v is not None})
        req = urllib.request.Request(f"{self.api}{path}{'?' + qs if qs else ''}")
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(req, timeout=60) as res:
                raw = res.read()
            try:
                return res.status, json.loads(raw or b"null")
            except json.JSONDecodeError:
                # A streaming endpoint (run progress is SSE): not replayable.
                return 599, None
        except urllib.error.HTTPError as err:
            body = err.read()
            try:
                return err.code, json.loads(body or b"null")
            except json.JSONDecodeError:
                return err.code, {"detail": body.decode("utf-8", "replace")}

    @staticmethod
    def key(path: str, query: dict[str, Any] | None = None) -> str:
        items = sorted((k, str(v)) for k, v in (query or {}).items() if v not in (None, ""))
        qs = urllib.parse.urlencode(items)
        return f"GET {path}{'?' + qs if qs else ''}"

    def one(self, path: str, query: dict[str, Any] | None = None) -> Any:
        status, body = self._get(path, query)
        if status >= 500:
            print(f"  ! {status} {path}", file=sys.stderr)
            return None
        self.responses[self.key(path, query)] = {"status": status, "body": body}
        return body if status < 300 else None

    def paged(self, path: str, query: dict[str, Any] | None = None) -> list[Any]:
        items: list[Any] = []
        cursor: str | None = None
        for _ in range(MAX_PAGES):
            status, body = self._get(path, {**(query or {}), "limit": PAGE_LIMIT, "cursor": cursor})
            if status >= 300 or not isinstance(body, dict):
                print(f"  ! {status} {path}", file=sys.stderr)
                return items
            items.extend(body.get("items", []))
            cursor = body.get("next_cursor")
            if not cursor:
                break
        self.responses[self.key(path)] = {
            "status": 200,
            "body": {"items": items, "next_cursor": None},
        }
        return items


def record(api: str, token: str) -> dict[str, Any]:
    r = Recorder(api, token)

    for path in ("/health", "/health/ready", "/api/v1/auth/me", "/api/v1/settings"):
        r.one(path)

    run = r.one("/api/v1/runs/default")
    if not run:
        sys.exit("no default run: create the demo run first (POST /api/v1/runs)")
    run_id = run["run_id"]
    q = {"run_id": run_id}
    print(f"recording run {run_id}")

    runs = r.paged("/api/v1/runs")
    for kind in ("all", "original", "replay"):
        status, body = r._get("/api/v1/runs", {"kind": kind, "limit": 20})
        if status < 300:
            r.responses[r.key("/api/v1/runs", {"kind": kind, "limit": 20})] = {
                "status": status,
                "body": body,
            }

    for rid in sorted({x["run_id"] for x in runs} | {run_id}):
        r.one(f"/api/v1/runs/{rid}")
        r.one(f"/api/v1/runs/{rid}/summary")
        r.one(f"/api/v1/eval/{rid}")
        r.one(f"/api/v1/eval/{rid}/coverage-curve")
        r.one(f"/api/v1/eval/{rid}/confusion")
        r.one(f"/api/v1/agent/narrative/{rid}")
        if rid != run_id:
            r.one(f"/api/v1/runs/{rid}/diff/{run_id}")
            r.one(f"/api/v1/runs/{run_id}/diff/{rid}")

    for path in (
        "/api/v1/cash/bridge",
        "/api/v1/cash/at-risk",
        "/api/v1/cash/reserve",
        "/api/v1/cash/gst-input",
    ):
        r.one(path, q)
    r.one("/api/v1/events/count", q)
    r.one("/api/v1/agent/health", q)
    r.one("/api/v1/agent/health")
    r.one("/api/v1/audit/verify-chain")
    r.one("/api/v1/ingest/files")
    r.one("/api/v1/rules/sets")
    r.one("/api/v1/rules/suggestions")

    exceptions = r.paged("/api/v1/exceptions", q)
    for exc in exceptions:
        eid = exc["exception_id"]
        r.one(f"/api/v1/exceptions/{eid}")
        r.one(f"/api/v1/exceptions/{eid}/evidence")
        r.one(f"/api/v1/exceptions/{eid}/entries")

    for cluster in r.paged("/api/v1/clusters", q):
        r.one(f"/api/v1/clusters/{cluster['cluster_id']}/members")

    rules = r.one("/api/v1/rules") or []
    for rule_id in sorted({x["rule_id"] for x in rules}):
        r.one(f"/api/v1/rules/{rule_id}/versions")

    for match in r.paged("/api/v1/matches", q):
        r.one(f"/api/v1/matches/{match['match_id']}/evidence")
    r.paged("/api/v1/events", q)
    r.paged("/api/v1/audit")
    r.paged("/api/v1/llm/calls", q)

    return {
        "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "run_id": run_id,
        "responses": r.responses,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--api", default="http://localhost:8000")
    ap.add_argument("--token", default="")
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args()

    snap = record(args.api, args.token)
    text = json.dumps(snap, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    args.out.write_text(text, encoding="utf-8")
    print(f"wrote {len(snap['responses'])} responses, {len(text) / 1e6:.1f} MB -> {args.out}")


if __name__ == "__main__":
    main()
