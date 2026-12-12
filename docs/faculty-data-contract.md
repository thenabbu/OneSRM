# Faculty directory data contract

The Faculty tab reads a **shared mirror** of `www.srmup.in/faculty`. The mirror
is global, not per student: one fetch serves every account, so the tab works for
a student who has never synced the portal.

Four modules own the data, and nothing else may write to the tables.

| Module | Owns |
|---|---|
| `app/faculty/contract.py` | what a record IS — field list, normalisers, identity |
| `app/faculty/merge.py` | how an incoming record changes the table, and what is logged |
| `app/faculty/store.py` | reads, and the two community tables' writes |
| `app/faculty/refresh.py` | when a fetch happens, and how much of it |
| `app/faculty/fetch.py` | the srmup transport and the October dump loader |
| `app/faculty/search.py` | the in-process name index |

## Identity

One person is one row. `merge.resolve()` looks for an existing row by
`employee_id`, then `slug`, then an unambiguous `name + department_code`.

`employee_id` wins because the portal never reuses it. `slug` is second because
a detail page publishes it even when the list row carries no `employee_id`. The
name fallback is last and only accepted when it matches exactly one row.

The identity columns are `UNIQUE` and store `NULL` when absent, never `''`.
SQLite counts `''` as a value, so three seed records with no slug collided on
the second insert before this rule existed.

When two rows turn out to be one person, `_fold()` copies every non-empty
column across, re-points the history and community rows, records the fold, and
only then removes the empty shell. That is the one `DELETE` in the module.

## Three rules that stop data loss

**R1 — a sweep upserts only what it saw.** `refresh_list()` refuses a payload
below `MIN_LIST_ROWS` (50) and leaves the table untouched. A truncated response
therefore cannot mark 247 people absent.

**R2 — a blank upstream value never clears a stored value.** srmup dropped
`contact` from `/faculty` in October 2026. A naive upsert would have erased
every phone number. The refusal is recorded in the history with the source
suffix `:absent`, so the removal is visible without being acted on.

**R3 — absence marks, never deletes.** `mark_absent()` sets `srmup_present=0`
and `srmup_gone_since`. Every field survives, the detail page says the teacher
is no longer listed, and a later sweep that finds them again clears the flag.

The December 2026 sweep is the live proof: 255 records seeded, 259 fetched,
9 added, 130 fields changed, 5 marked absent, and 264 rows in the table.

## Field history

`faculty_field_history` is append-only. Every stored change writes
`(faculty_id, field, old_value, new_value, source, observed_at)`.

`source` is one of `seed-2026-10`, `srmup-list`, `srmup-detail`, plus the
`:absent` and `:fold` suffixes. An identical re-apply writes nothing, so a
weekly sweep of an unchanged directory adds no rows.

The rich profile blob (`about`, `education`, `research`, `publications`,
`achievements`, `links`) is stored whole and is **not** diffed field by field.
The portal's own envelopes change shape more often than the facts inside them.
`profile_fetched_at` is what the page reports as freshness.

## What the contract refuses

`normalize_phone()` accepts only a 10-digit Indian mobile after stripping `+91`
or a leading `0`. A wrong number is worse than no number.

`normalize_email()` shape-checks and lowercases. An invalid address becomes `''`.

`usable_summary()` rejects the portal's own placeholder: 48 of 253 profiles
carry `$27`, `$28` or `$29` in `about.summary` — an unresolved template
variable, not a sentence.

`profile_photo` is harvested but never rendered. It is an `http://srmsetu.in`
URL, and a page served over HTTPS refuses to load it; the tab paints initials
instead.

## Community data

`faculty_rooms` and `faculty_taught` are the student-contributed half.

Each row is attributed to the `netid` that filed it and is idempotent per
`(person, value, netid)`, so a re-submit updates rather than duplicates.

Rooms rank by number of agreeing students, then recency. `faculty_taught` rows
carry the cycle they were reported in (`2026-odd` from July, `2026-even` from
January). The current cycle renders expanded; older rows collapse into the
archive and are never expired away.

Writes are form POSTs from the profile page. They require a signed-in student,
cap every value at its column budget, refuse characters that could carry markup,
and enforce a per-netid budget of 30 writes an hour with a 2-second floor.
