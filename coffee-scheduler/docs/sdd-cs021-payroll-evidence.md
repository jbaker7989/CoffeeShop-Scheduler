# CS-021 staged premium calculations

The offline calculator takes normalized facts from a future payroll adapter.
It returns one calculated obligation per event, or an explicit no-obligation
result. An unresolved input raises an evidence error. The module makes no
payments and does not update the workbook. Production activation requires
approved source bindings, identity and version reconciliation, a pay ledger
with a unique obligation key, and independently verified export and correction
behavior. Every adapter must derive identities and authority from canonical
tenant-scoped sources.

- **F19.ac16** — The call-in premium values only the unpaid guaranteed balance at the supplied basic minimum rate.
- **F19.ac17** — Missing or contradictory call-in evidence refuses calculation.
- **F19.ac18** — A documented eligible schedule change uses the notice tier and net scheduled-hours direction.
- **F19.ac19** — Consent to a change does not remove its schedule-change premium.
- **F19.ac20** — Clopening pricing uses the actual worked pair and elapsed time.
- **F19.ac21** — A repeated calculation preserves the same tenant-scoped obligation identity.

## Authority and operational inputs

- **CS-021a.** Use normalized report authorization and report identity, shift
  durations, confirmed fixed repeating versus irregular pattern, and complete
  actual attendance segments with applicable regular or overtime rates. The
  minimum wage input must be the approved basic rate for the event. Treat
  combinations outside the explicitly stated shift-count/duration cases as
  requiring review. Keep actual wages separate from the balance so payroll will
  add only the balance. [NY DOL Part 146, §146-1.5](https://dol.ny.gov/system/files/documents/2024/12/cr146.pdf#page=8)
- **CS-021b.** The adapter supplies the confirmed first-day notice anchor, the
  timestamp notice was given, immutable before/after shift windows and the
  event identity that links their revisions. Use elapsed 336h/168h/24h
  thresholds in this staged technical fixture. Before activation, reconcile
  the approved treatment of the local calendar boundary and DST with the
  authoritative legal text and NYC guidance. A recorded exception must be
  linked to the specific change. An express confirmation of no exception is
  required. Keep consent separate from the exception evidence.
  [NYC DCWP technical guidance](https://www.nyc.gov/assets/dca/downloads/pdf/businesses/recommended-software-specifications.pdf)
  · [NYC DCWP Fast Food FAQ](https://www.nyc.gov/assets/dca/downloads/pdf/workers/FAQs-FairWorkweek-FastFood.pdf#page=16)
- **CS-021g.** The adapter supplies both stable shifts and complete actual
  attendance evidence in the applicable local time zone. Require the first
  shift to start on an earlier local day, then check the exact elapsed rest
  interval. Confirm both were worked for a payroll obligation. Keep consent
  records with the schedule decision. [NYC DCWP Fast Food FAQ](https://www.nyc.gov/assets/dca/downloads/pdf/workers/FAQs-FairWorkweek-FastFood.pdf#page=22)
