# CS-082 · Credential validity and expiry

Managers can add and list food-protection credentials and minor work permits. Employees can read their own credentials. The scheduler evaluates credential validity on the tenant-local shift date.

- **F77.ac4** An employee contributes to `coverage_fpc` only on dates covered by a food-protection credential. Missing, future, and expired credentials confer no coverage even when the legacy flag is true.
- **F77.ac5** Validity includes `valid_from` and excludes `valid_to`. A null end leaves the credential open-ended.
- **F77.ac6** Migration 0036 backfills open-ended food-protection credentials starting at 0001-01-01 for employees marked certified. The backfilled case preserves the CS-092 objective of 38300.
- **F77.ac7** An employee under 18 on the shift date needs a valid minor work permit to be assigned. On the employee's 18th birthday the permit requirement ends. The roster has no verified permit field, so enforcement depends on managers entering permit records.
- **F77.ac8** The manager feed surfaces upcoming expiries at the shared 30-day and 7-day warning tiers. Same-type validity periods for one employee may touch but may never overlap. Staff can only read their own rows, and migration downgrade removes the table while retaining the legacy flag.

The expiring feed includes active credentials with 1 through `within` days left. The credential lists show expiry dates and warnings, including records that have already expired. The validity end date is the first invalid day.

See [the attendance and credential plan](plans/CS-075-076-082-BUG080-attendance.md), CS-013b waiver expiry, and [CS-092](sdd-cs092.md).
