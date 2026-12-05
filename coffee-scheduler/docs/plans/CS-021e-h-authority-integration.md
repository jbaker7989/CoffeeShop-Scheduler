# CS-021e and CS-021h authority integration

Integrate the workday and protected-leave candidates on top of merged revision
0050. Carry forward revisions 0051 and 0052 for the new authority tables and
0053 for call-out identity. Keep the merged migration history intact.

Use the established workday selection, legal floor and payroll identity
contracts for the staged spread calculation. Production employer records and
payroll reconciliation remain approval gates.

Use one tenant-scoped protected-leave classification reader for the gateway.
For a future action that requires an employee to arrange cover, require a
verified canonical rule covering the shift and validated leave facts in the
same tenant session. Deny when rule evidence or facts are missing, ambiguous
or inconsistent. The employee call-out endpoint always gives coverage to
management and never reads the protected facts. Audit the actor and shift
without storing cause or classification. An approved authority for production
protected-leave facts remains an activation gate.

Verify F19, payroll quote/approval and publication regressions on disposable
PostgreSQL. Prove fresh and populated migration behavior and protect retained
source evidence on downgrade. The canonical workbook remains at VERIFY for
both rules pending production evidence.
