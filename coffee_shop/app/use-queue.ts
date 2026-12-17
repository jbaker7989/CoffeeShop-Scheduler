"use client";

import { useEffect, useRef, useState, type RefObject } from "react";
import type { QueueLoader, QueueState } from "./queue-state";

// Each lookup owns an AbortController; starting a newer one aborts the older, and
// only the controller still registered may apply its result (CS-116 AC14).
function begin<T>(
  latest: RefObject<AbortController | null>, load: QueueLoader<T>, apply: (next: QueueState<T>) => void,
) {
  latest.current?.abort();
  const controller = new AbortController();
  latest.current = controller;
  void load(controller.signal).then((next) => {
    if (!next || controller.signal.aborted || latest.current !== controller) return;
    latest.current = null;
    apply(next);
  });
}

export function useQueue<T>(load: QueueLoader<T>) {
  const [state, setState] = useState<QueueState<T>>({ status: "loading" });
  const [refreshFailed, setRefreshFailed] = useState(false);
  const latest = useRef<AbortController | null>(null);

  useEffect(() => {
    begin(latest, load, setState);
    const lookups = latest;
    return () => lookups.current?.abort();
  }, [load]);

  return {
    state,
    refreshFailed,
    // A failed initial lookup returns to loading; it never shows stale or empty rows.
    retry() {
      setState({ status: "loading" });
      setRefreshFailed(false);
      begin(latest, load, setState);
    },
    // After a committed write: keep the current rows on a transient/malformed failure
    // and report it separately so the write's notice stays mounted. An access denial
    // (BUG-115) instead clears the rows and their actions. Writes are never replayed.
    reload() {
      begin(latest, load, (next) => {
        if (next.status === "ready" || next.status === "denied") {
          setRefreshFailed(false);
          setState(next);
        } else {
          setRefreshFailed(true);
        }
      });
    },
    update(change: (rows: T[]) => T[]) {
      setState((current) => current.status === "ready" ? { status: "ready", rows: change(current.rows) } : current);
    },
  };
}
