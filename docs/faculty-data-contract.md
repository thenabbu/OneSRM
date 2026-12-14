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
`employee_id`, then `slug`, then `name + department_code`.

`employee_id` wins because the portal never reuses it. `slug` is second because
a detail page publishes it even when the list row carries no `employee_id`.

The name fallback returns the OLDEST hit rather than nothing. Returning nothing
on an ambiguous name meant one new copy of the same professor per weekly sweep,
for ever. It is refused when the row it found already carries a different
`employee_id`: that is two real people who share a name, and matching them would
move one person's phone and email onto the other's row.

**Identity is write-once.** `employee_id` and `slug` may go from empty to a
value exactly once, and never change afterwards. Letting the update loop rewrite
them turned one person's row into a different person's the moment upstream
published a duplicate id, leaving the first unreachable and never marked absent.
A record whose `employee_id` clashes with the row that owns its slug is refused
outright (`:identity-clash` in the history).

The identity columns are `UNIQUE` and store `NULL` when absent, never `''`.
SQLite counts `''` as a value, so three seed records with no slug collided on
the second insert before this rule existed.

When two rows turn out to be one person, `_fold()` merges them. A value the two
rows disagree on is written to the history as `:fold-conflict` before the loser
goes — a fold only happens BECAUSE they differ, so silently keeping the
survivor's phone, email or CV was the bug. The profile blob is carried across
when the survivor has none, `views` are summed, `first_seen` keeps the earliest,
and the community rows are re-pointed with `UPDATE OR IGNORE` because both rows
can carry the same student's claim on the same room. That last one used to abort
the entire sweep — permanently, since every retry hit the same row.

That is the one `DELETE` in the module, and the empty shell is all it removes.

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
`:absent`, `:fold`, `:fold-conflict`, `:rejected` and `:identity-clash`
suffixes. An identical re-apply writes nothing, so a weekly sweep of an
unchanged directory adds no rows.

A field the caller did not supply is not a change. `normalize_record` always
emits every contract field, so `refresh._supplied()` filters each record through
`contract.wants()` first. Without that, the list endpoint — which has carried no
`contact` since October — logged an `:absent` row for the phone on every sweep:
about a thousand rows a week, which buried the real changes. `wants()` owns the
alias table, because upstream spells one fact several ways (`contact`/`phone`,
`official_email`/`email`, `__url`/`slug`/`detail_page`).

Two guards keep a bad payload from emptying the tab. `refresh_list()` refuses a
response below 50 rows, and it refuses a run where fewer than 50 records
survived normalisation — otherwise an upstream key rename would mark all 259
people absent and write 259 fake removals into the history.

The rich profile blob (`about`, `education`, `research`, `publications`,
`achievements`, `links`) is stored whole and is **not** diffed field by field.
The portal's own envelopes change shape more often than the facts inside them.

## Refresh clocks

`refresh.py` keeps one clock per fact, and the page reads only the last good one.

- `faculty_meta.list_refreshed_at` — the last list sweep that COMMITTED.
- `faculty_meta.list_attempt_at` — the last list attempt of any outcome. It buys
  the failure backoff, so a dead upstream is not re-fired on every page view.
- `faculty_meta.list_rejected_at` — the last truncated or unnormalisable payload
  the sweep REFUSED. `refresh_list()` itself writes nothing on a refusal; the
  scheduler stamps this from the skip, so no success stamp moves and nobody is
  marked absent.
- `faculty.profile_fetched_at` — the last SUCCESSFUL materialization of that
  person's profile. A failed detail fetch does not move it, so the age the
  profile page renders is the age of the data on screen.
- `faculty.profile_attempt_at` — that row's detail retry throttle. A failed
  fetch stamps this and nothing else, giving the same one-request-per-TTL bound.
- `faculty_meta.detail_attempt_at` — the last detail slice, of any outcome. It
  shares the six-hour gate with `detail_refreshed_at`, so a slice where the
  whole directory failed still waits its window instead of re-firing.

A row is due for a detail fetch when both `profile_fetched_at` and
`profile_attempt_at` are older than `DETAIL_TTL_S`. Migration 24 resets a
`profile_fetched_at` that no stored profile backs to `0` (unknown): it can only
have come from the old failure path, and unknown is the honest answer.

One in-process lock covers the list sweep AND the detail slice, released in a
`finally` after the last stage. The CLI in `main()` runs in its own process and
cannot take that lock, so a manual slice may duplicate bounded work; nothing it
or the background thread writes can be lost, and both share the clocks above.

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
