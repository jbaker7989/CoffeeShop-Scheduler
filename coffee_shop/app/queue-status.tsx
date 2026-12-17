import type { QueueState } from "./queue-state";

// A plain render helper (no hooks) for a queue's non-success states. Every message
// is one text node so assistive technology and tests read it as a single sentence.
export function renderQueueStatus<T>(state: QueueState<T>, label: string, onRetry: () => void, refreshFailed = false) {
  const retry = (
    <button type="button" onClick={onRetry}
      className="rounded-lg border border-[#284b2e] px-3 py-1.5 text-sm font-semibold text-[#284b2e] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#284b2e]">
      Retry<span className="sr-only">{` ${label}`}</span>
    </button>
  );
  if (state.status === "loading") return <p role="status" className="text-sm text-[#55605a]">{`Loading ${label}…`}</p>;
  if (state.status === "denied") {
    return <p role="alert" className="text-sm text-red-800">
      {state.code === 401 ? `Your session ended. Sign in again to view ${label}.` : `You do not have access to ${label}.`}
    </p>;
  }
  const message = state.status === "error" ? `Unable to load ${label}.`
    : refreshFailed ? `Saved, but ${label} could not be refreshed.` : null;
  if (!message) return null;
  return (
    <div className="flex flex-wrap items-center gap-3">
      <p role="alert" className="text-sm text-red-800">{message}</p>
      {retry}
    </div>
  );
}
