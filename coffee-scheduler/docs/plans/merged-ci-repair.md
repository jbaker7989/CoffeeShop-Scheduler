# Repair CI after PRs #48 and #49

- Reproduce the F41 source inventory failure and the F72 traceability failure on the merged revision. Verify the historical BUG-033 gateway import failure against the pinned PostgreSQL pool dependency.
- Route runtime SQL added by CS-022 and the employee app through the existing redacted statement adapter where it supports the operation. Keep cursor factories, transactions, role setup and bound parameters intact. Update the inventory for the exact remaining checkout, batch and deployment-only calls. Leave the scanner and its stale-entry detection in force.
- Align the existing CS-073 tests with the canonical F72 criteria. Document the implemented self-service, migration lifecycle, persona fallback and bounded replacement behavior. Keep PTO approval as a separate acceptance criterion.
- Run the F41 contract, spec gates and employee, coverage, and gateway tests on disposable PostgreSQL. Run the full suite and migration round-trip in separate databases, then verify GitHub CI.
