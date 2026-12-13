"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

type Issue = { group: string; rule_id: string | null; reason: string; employee_id: number; shift_id: string };
type Review = {
  revision: number; location_id: number; week_start: string;
  baseline_schedule_id: string | null; baseline_version: number | null;
};
export type PublishCheck = { can_publish: boolean; issues: Issue[]; review: Review };
type Feedback = { message: string; issues?: Issue[]; error?: boolean; requiresReview?: boolean };

export function reviewedRoster(roster: { row_version: number | null; location_id: number | undefined; week_start: string }, check: PublishCheck | null) {
  return check?.review && roster.row_version === check.review.revision && roster.location_id === check.review.location_id
    && roster.week_start === check.review.week_start ? check : null;
}
type Assignment = {
  shift_id: string; employee_id: number; start_at: string; end_at: string;
  role: string | null; station_id: string | null; is_meal_break_covered: boolean | null;
};
export type ScheduleVersion = {
  schedule_id: string; version: number; published_at: string;
  diff: { added: Assignment[]; removed: Assignment[]; changed: { before: Assignment; after: Assignment }[] } | null;
};

export function PublishControls({ check, feedback, pending, publish, reviewAgain }: {
  check: PublishCheck | null; feedback?: Feedback; pending?: boolean; publish?: () => void; reviewAgain?: () => void;
}) {
  const issues = feedback?.issues ?? check?.issues ?? [];
  return (
    <>
      <h2 className="font-semibold">Publish draft</h2>
      {check?.review && <p className="mt-1 text-sm">Store #{check.review.location_id} · Week {check.review.week_start} · Draft revision {check.review.revision}</p>}
      <p className="mt-1 text-sm" role={feedback?.error ? "alert" : "status"}>
        {feedback?.message ?? (check?.can_publish
          ? "Pre-publish checks passed."
          : check ? "Publication blocked by schedule checks." : "Schedule checks are unavailable. Reload to retry.")}
      </p>
      {issues.length > 0 && <ul className="mt-2 list-disc space-y-1 pl-5 text-sm">
        {issues.map((issue, index) => <li key={`${issue.shift_id}:${issue.employee_id}:${index}`}>
          <strong>{issue.rule_id ?? issue.group}</strong> · Employee {issue.employee_id} · {issue.reason}
        </li>)}
      </ul>}
      <button
        type="button"
        className="mt-3 rounded-md bg-[#284b2e] px-4 py-2 text-sm font-semibold text-white disabled:opacity-50"
        disabled={!check?.can_publish || !check?.review || pending || feedback?.requiresReview || Boolean(feedback?.issues?.length) || Boolean(feedback && !feedback.error)}
        onClick={publish}
      >
        {pending ? "Publishing…" : "Publish"}
      </button>
      {feedback?.requiresReview && <button type="button" className="ml-3 text-sm underline"
        disabled={!reviewAgain || pending} onClick={reviewAgain}>Review refreshed draft</button>}
    </>
  );
}

export async function publishReviewedDraft(scheduleId: string, review: Review, {
  feedback, refresh, refreshSession,
}: { feedback: (value: Feedback) => void; refresh: () => void; refreshSession: () => void }) {
  try {
    const response = await fetch(`/api/schedule/${encodeURIComponent(scheduleId)}/publish`, {
      method: "POST", credentials: "same-origin", cache: "no-store",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(review),
    });
    if (response.status === 401) {
      refreshSession();
      return;
    }
    const result = await response.json();
    if (!response.ok) {
      const detail = result.detail;
      const requiresReview = response.status === 409 && detail?.code === "stale_review";
      feedback({ message: detail?.message ?? "Could not publish the schedule.", issues: detail?.issues, error: true, requiresReview });
      if (requiresReview) refresh();
      return;
    }
    feedback({ message: result.changed ? `Published version ${result.version}.` : `Version ${result.version} was already published.` });
    refresh();
  } catch {
    feedback({ message: "Could not publish the schedule. Try again.", error: true });
  }
}

export function DraftPublication({ scheduleId, check: preflight, roster }: {
  scheduleId: string; check: PublishCheck | null;
  roster: { row_version: number | null; location_id: number | undefined; week_start: string };
}) {
  const check = reviewedRoster(roster, preflight);
  const router = useRouter();
  const [feedback, setFeedback] = useState<Feedback>();
  const [pending, setPending] = useState(false);
  const [conflictedReview, setConflictedReview] = useState<string>();
  const reviewKey = JSON.stringify(check?.review);

  async function publish() {
    if (!check?.review || feedback?.requiresReview) return;
    setPending(true);
    try {
      await publishReviewedDraft(scheduleId, check.review, {
        feedback: (value) => {
          setFeedback(value);
          if (value.requiresReview) setConflictedReview(reviewKey);
        },
        refresh: () => router.refresh(), refreshSession: () => router.push("/session-refresh"),
      });
    } finally {
      setPending(false);
    }
  }

  return <PublishControls check={check} feedback={feedback} pending={pending} publish={publish}
    reviewAgain={check && reviewKey !== conflictedReview ? () => setFeedback(undefined) : undefined} />;
}

export function VersionHistory({ versions, timezone }: { versions: ScheduleVersion[]; timezone: string }) {
  const format = new Intl.DateTimeFormat("en-US", { timeZone: timezone, dateStyle: "medium", timeStyle: "short" });
  function assignment(row: Assignment) {
    const meal = row.is_meal_break_covered === null ? "unrecorded" : row.is_meal_break_covered ? "covered" : "uncovered";
    return `Employee ${row.employee_id} · ${row.role ?? "Role unrecorded"} · ${row.station_id ?? "Unassigned station"} · ${format.format(new Date(row.start_at))}–${format.format(new Date(row.end_at))} · Meal break ${meal}`;
  }
  return (
    <>
      <h2 className="font-semibold">Version history</h2>
      {versions.length === 0 && <p className="mt-2 text-sm text-[#657064]">No recorded publications yet.</p>}
      {versions.map(({ schedule_id, version, published_at, diff }) => (
        <details className="mt-3 text-sm" key={`${schedule_id}:${version}`}>
          <summary className="cursor-pointer">Version {version} · <time dateTime={published_at}>{format.format(new Date(published_at))}</time></summary>
          {diff ? (
            <ul className="mt-2 list-disc space-y-2 pl-5">
              {diff.added.map((row) => <li key={`add:${row.shift_id}:${row.employee_id}`}>Added · {assignment(row)}</li>)}
              {diff.removed.map((row) => <li key={`remove:${row.shift_id}:${row.employee_id}`}>Removed · {assignment(row)}</li>)}
              {diff.changed.map(({ before, after }) => <li key={`change:${after.shift_id}:${after.employee_id}`}>
                Changed from {assignment(before)}<br />to {assignment(after)}
              </li>)}
            </ul>
          ) : <p className="mt-2">First publication.</p>}
        </details>
      ))}
    </>
  );
}
