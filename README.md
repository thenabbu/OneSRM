<p align="center">
  <img src="docs/logo-rect.png" alt="OpenSRM" width="360">
</p>

<p align="center">
  <b>Both of SRM's data sources, on one page, in under a second.</b><br>
  Attendance, marks, timetable, exams, results, CGPA, credits and fees.<br>
  Self-hosted, installable, and readable from a cached copy when the portal is down.
</p>

<p align="center">
  <a href="https://srm.200871.xyz"><img src="https://img.shields.io/badge/live-srm.200871.xyz-4f46e5?style=flat-square" alt="Live instance"></a>
  <a href="https://github.com/thenabbu/OpenSRM/actions/workflows/tests.yml"><img src="https://github.com/thenabbu/OpenSRM/actions/workflows/tests.yml/badge.svg" alt="Tests"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-22c55e?style=flat-square" alt="MIT"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.11%2B-3776ab?style=flat-square" alt="Python 3.11+"></a>
</p>

<p align="center">
  <a href="https://srm.200871.xyz">Live instance</a> ·
  <a href="#quick-start">Self-host</a> ·
  <a href="docs/ARCHITECTURE.md">How it works</a> ·
  <a href="docs/privacy.md">What is stored</a>
</p>

<p align="center">
  <sub>46 backend operations reverse-engineered · 2 independent sources · 95+ test suites · 0 third-party scripts · 1 SQLite file</sub>
</p>

<p align="center">
  <img src="docs/screenshots/readme/dashboard-1280.png" alt="OpenSRM dashboard: profile, class ticker, weekly absences, internal marks, exam countdown, attendance and teachers, in a 12-column card grid" width="100%">
</p>
<p align="center"><i>One student’s real semester, nothing mocked. A card with no data does not render at all.</i></p>

## What it does

- **One question, one screen.** *Am I safe to skip the next class?* — answered with the exact attended / needed / total numbers, never a rounded percentage.
- **Attendance that does the arithmetic.** Per-subject meters against the 75% line, can-skip and must-attend counts, semester skip budgets in working days, absences grouped by month.
- **Hour-wise attendance.** SCOPE carries the day-by-day, period-by-period record; each cell is joined to that weekday's timetable period, so it names the class instead of inventing one.
- **Marks, results, CGPA, credits.** Component-wise internals with IE-1/IE-2 roles derived from component maxima; released results by semester; a credit-weighted CGPA that counts failed credits instead of quietly dropping them; credit progress against the 163 the programme requires.
- **Fees.** Outstanding dues as the tab's one loud number — absent entirely when nothing is owed — payments by academic year, and a receipts accordion with the bank narration cleaned up.
- **Timetable and exams.** Synced from the portal's official grid and corrected for a campus clock that runs an hour wrong; exam clock, hall and seat the moment the portal publishes them.
- **Class reminders.** Web Push a few minutes before each class, with a per-device lead time, delivered with the app closed.
- **Campus.** Placement, library, hostel and transport, notices — each surface renders only when its feed has something in it.

## The part that was hard

SCOPE is the SOAP backend behind SRM's own Android app. Nothing about it is documented, and every request is encrypted. Anything else you find that talks to it is a fork of SRM's APK.

- **Recovered from the shipped binary.** The payload is XML, AES-CBC encrypted, hex-encoded, then encrypted again under a second key and hex-encoded again, with the app's device fingerprint inside. Keys, IVs, envelope shape and hex casing were pulled out of the native code and reproduced byte for byte.
- **46 operations, standard library only.** A hand-written SOAP 1.1 client on `urllib` plus an embedded AES, in `app/scope/client.py`. Turning SCOPE on adds no dependency to the image.
- **Faults are typed, not guessed.** An empty 200 or a `NumberFormatException` means a dead session: one relogin, one retry of that operation. A non-200, a garbage body or a network error aborts the run and keeps everything that already landed, so an outage never blanks a tab that was working.
- **The portal, without a browser.** Login is pure HTTP. The captcha is solved by a self-contained OCR model and preflighted while you are still typing the password, and a wrong password is classified from the portal's own alert text — on the first attempt, before it can burn captcha retries or trip the three-attempts-per-NetID lockout.

## Two sources, deliberately

| | SRM Student Portal | SCOPE backend |
|---|---|---|
| **What it is** | the website you log into | the SOAP API behind SRM's Android app |
| **Only it can give** | attendance, internal marks, the official timetable grid, the official exam schedule with hall and seat, the mid-sem feedback form | results and CGPA, credit status, programme subjects, fees and the receipt ledger, hour-wise attendance, library, placement, hostel and transport, notices |
| **How it is read** | HTML scraping, pure HTTP with a captcha preflight | SOAP 1.1 with a double-AES encrypted envelope |

They agree wherever both carry a field, and they fill different gaps. So the dashboard is built to run with either one degraded: portal down keeps grades, credits and fees; SCOPE down keeps attendance, timetable and exams. Data is hot or cold per source — attendance, marks, the official timetable and exams refresh on every sync, personal details and courses are reused for 24 hours, and SCOPE keeps its own 30-minute hot and 24-hour cold windows. The timetable served from SQLite, so it paints instantly even when a fetch fails.

<p align="center">
  <img src="docs/architecture.png" alt="Architecture: a browser and installed PWA on the left, Cloudflare edge into Flask routes with session guards, rate limits and the portal pipeline, parsers for HTML and SCOPE JSON feeding one repository in SQLite, and on the right SRM's student portal and the SCOPE SOAP backend, with an optional egress proxy" width="100%">
</p>
<p align="center"><i>Two independent paths into one store. Source and design rules: <a href="docs/diagrams.md">docs/diagrams.md</a>.</i></p>

## Screenshots

| Attendance | Timetable |
|---|---|
| <img src="docs/screenshots/readme/attendance-1280.png" alt="Attendance tab: subject meters against the 75% line" width="480"> | <img src="docs/screenshots/readme/timetable-1280.png" alt="Timetable: one card per class, subject name leading with code, room and attendance tag beneath" width="480"> |

| Marks | Academics |
|---|---|
| <img src="docs/screenshots/readme/marks-1280.png" alt="Marks tab: component-wise internal marks" width="480"> | <img src="docs/screenshots/readme/academics-1280.png" alt="Academics tab: CGPA hero, semester results, credit progress and the subject grid" width="480"> |

Captured with `SCOPE_FEATURES=all`, so every gated panel is rendering.

## Quick start

```bash
# Production (Docker)
git clone https://github.com/thenabbu/OpenSRM.git
cd OpenSRM && docker compose up -d
# http://localhost:8083 — bound to loopback and the cloudflared gateway, not 0.0.0.0

# Development
uv venv .venv && source .venv/bin/activate
uv sync --frozen --extra browser && playwright install chromium
DATA_DIR=./data gunicorn -w 1 --threads 8 -t 120 --worker-class gthread -b 0.0.0.0:8084 app.app:app
```

Python 3.11+. No Node and no npm at runtime: the CSS is pre-compiled and committed. One worker is deliberate, not an oversight — the scraper keeps process-local singletons and the sync routes assume it.

Every setting, its default and what it does: [configuration reference](docs/runbook.md#configuration-reference). Deploy, rollback, restore drill and key rotation: [docs/runbook.md](docs/runbook.md).

## Built on

| Layer | It is |
|---|---|
| App | Flask 3.1 on gunicorn, one worker and eight threads. A multi-page app with Preact islands: the server renders every row, number and form, the island adds behaviour, so pages work with JavaScript off |
| Store | SQLite at `srm.db`, 19 migrations → schema v20, one row per student |
| Client | A TypeScript Preact bundle — nine panels, one entry module, content-hashed chunks under `app/static/dist/` |
| Styling | Tailwind CSS 4.3.3 and daisyUI 5.7.46, pre-compiled by Vite. No runtime CDN, no third-party font |
| Offline | Service worker: shell pages network-first with navigation preload, versioned assets cache-first, rendered account pages never cached, logout clears every store |
| Tests | 95+ suites, unit and end-to-end, plus docs gates that check the prose against the repo instead of trusting it |
| Ship | GitHub Actions → `ghcr.io/thenabbu/opensrm`, version tags with provenance and an SBOM → the oclab VPS behind Cloudflare and Caddy |

## Trust

- **Reads only.** The single write, mid-sem feedback autofill, is opt-in, shows the exact payload for every teacher before it submits, and re-verifies each subject live.
- **Credentials never leave in the clear.** Passwords are encrypted at rest; session tokens are stored as sha256 digests, so a leaked database yields no live session.
- **No third-party anything.** No scripts, fonts, trackers or cookies from anyone else. Strict CSP with no external origins.
- **The portal never sees a burst.** Rate limits per account, per IP and against an aggregate portal budget, plus a bounded sync queue and an escalating cooldown.
- **Hardened container.** Non-root, read-only rootfs, `cap_drop: ALL`, `no-new-privileges`. **Delete my data** erases an account in one transaction.
- **Honest boundaries.** It only ever reads SRM's systems, and it says so in the app.

Threat model and the key-rotation runbook: [SECURITY.md](SECURITY.md). What is stored and what deletion touches: [docs/privacy.md](docs/privacy.md).

## Docs

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — the server, the client, the store, the offline shell and the privacy rules
- [CONTRIBUTING.md](CONTRIBUTING.md) — setup, PR flow, portal rate limits
- [SECURITY.md](SECURITY.md) — threat model, protections, key rotation
- [docs/runbook.md](docs/runbook.md) — configuration, build, deploy, rollback, restore, observability
- [docs/push.md](docs/push.md) — class reminders: architecture, keys, rollout
- [DESIGN.md](DESIGN.md) — the `openSRM` daisyUI theme: tokens, components, house rules
- [docs/diagrams.md](docs/diagrams.md) — how the repo diagrams are built and verified
- [AGENTS.md](AGENTS.md) — the map for coding agents: dev loop, test matrix, gotchas
- [docs/audit/](docs/audit/) — incident and audit records

## Contributing

Issues and PRs welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) first.

## License

MIT — see [LICENSE](LICENSE). Not affiliated with SRM Institute. Use it on your own account.
