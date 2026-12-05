# CS-021f Blue Coffee Shop meal periods

The 2026-12-04 employer counsel memo defines operational scheduling rules for
Blue Coffee Shop non-factory locations. New York Labor Law §162 and NY DOL
LS443 remain the statutory references. The counsel's one-hour window and
continuous-work cap are company policy. Keep the statewide
`NY-MEAL-EARLY-LATE-START` workbook entry at VERIFY.

- **F19.ac22** — A provisioned overnight meal starts within one elapsed hour of the shift midpoint, inclusive.
- **F19.ac23** — An applicable overnight shift has no continuous work interval longer than six elapsed hours.
- **F19.ac24** — The local overnight start window includes 13:00 and excludes 06:00.
- **F19.ac25** — The 06:00 noon meal fits entirely inside the overlap of the shift and 11:00–14:00.
- **F19.ac26** — Only a trusted active store policy can select the new behavior.
- **F19.ac27** — Only trusted provisioning can change a store's meal policy.

For a known overnight shift longer than six elapsed hours, evaluate complete
45-minute meal intervals wholly inside the assignment. At least one must start
in the midpoint window. Additional complete meals may interrupt work for the
six-hour check. Use elapsed UTC instants for duration and local wall time for
start and noon boundaries. Exactly six elapsed hours is outside the trigger.
Use the company overnight meal for shifts beginning in the 13:00–14:00 portion
of the noon window. Preserve separately applicable evening meals. Apply the
0600 noon rule only for a shift over six hours that overlaps the noon window.
Keep the default durations. Shorter meals need separate approved evidence.

The scheduler's preflight can evaluate explicit proposed meal intervals.
Schedule publication already refuses to treat coverage flags as proof of
recorded meals. Creating or editing persisted meal intervals is outside this
rule change. The migration seeds no employer records. Provision the opt-in
after confirming the canonical tenant, store, approval reference and effective
date. A database provisioning operator records those values in
`store_meal_period_policies`. The approval reference should be an internal record
identifier. The database policy has no fields for the memo or employee details.
General applications may only read the scoped policy.

[New York Labor Law §162](https://www.nysenate.gov/legislation/laws/LAB/162)
and [NY DOL meal period guidance](https://forms.labor.ny.gov/WP/LS443.pdf).
