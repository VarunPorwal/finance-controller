"use client";

import { useEffect, useState, useSyncExternalStore } from "react";
import { isSnapshotMode, snapshotReason, snapshotRecordedAt, subscribeSnapshotMode } from "@/lib/demo-snapshot";

export function SnapshotBanner() {
  const on = useSyncExternalStore(subscribeSnapshotMode, isSnapshotMode, () => false);
  const [recorded, setRecorded] = useState<string | null>(null);

  useEffect(() => {
    if (on) void snapshotRecordedAt().then(setRecorded);
  }, [on]);

  if (!on) return null;
  return (
    <div
      role="status"
      className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-amber-500/40 bg-amber-500/15 px-4 py-2 text-sm"
    >
      <span>
        <strong>Offline demo.</strong> {snapshotReason() || "The live API is unavailable"}, so you are seeing a saved
        snapshot of a real demo run{recorded ? ` (recorded ${recorded.slice(0, 10)})` : ""}. Actions are read-only.
      </span>
      <button type="button" className="underline underline-offset-2" onClick={() => window.location.reload()}>
        Try live again
      </button>
    </div>
  );
}
