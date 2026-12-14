# CS-114 — Reviewed publication (F74)

Description: Bind publication to the store, week, draft revision and live baseline presented for review.

- **F74.ac12** Preflight identifies the draft revision, store, week and live schedule baseline.
- **F74.ac13** Publish rejects a request without a valid explicit reviewed identity before storage I/O.
- **F74.ac14** A draft revision changed before lock acquisition returns a conflict without publication writes.
- **F74.ac15** A live baseline changed since preflight returns a conflict inside the publication lock.
- **F74.ac16** A conflict disables publication until the refreshed draft has been reviewed again.
- **F74.ac17** Retrying an already published revision returns its existing publication without duplicate snapshots or notices.
- **F74.ac18** Concurrent publications for distinct stores retain independent baseline identities.
- **F74.ac19** The UI submits the revision of the displayed roster rather than a later preflight revision.

Edge / adversarial cases: Two managers edit and publish concurrently; no live baseline becomes a live schedule; the response is lost after commit; a published revision is superseded before retry; roster and preflight reads observe different revisions; invalid, missing or coerced revision fields fail closed.

Cross-references: schedules.row_version (0031), schedule_versions and schedule_notifications (0030), existing tenant-week/store-week publication locks, CS-114. No migration is required because published schedules preserve row_version.

Expected outcome: Employees receive exactly the assignments the manager reviewed.
