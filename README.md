<p align="center">
  <img src="app/static/onesrm-wordmark.svg" alt="OneSRM" width="360">
</p>

<p align="center">
  <b>One dashboard for SRM's student portal and SCOPE data.</b><br>
  Attendance, marks, timetable, exams, results, credits, fees and campus feeds.<br>
  I run the live instance for my own account. The source is public under MIT.
</p>

<p align="center">
  <a href="https://srm.200871.xyz"><img src="https://img.shields.io/badge/live-srm.200871.xyz-4f46e5?style=flat-square" alt="Live instance"></a>
  <a href="https://github.com/thenabbu/OneSRM/actions/workflows/tests.yml"><img src="https://github.com/thenabbu/OneSRM/actions/workflows/tests.yml/badge.svg" alt="Tests"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-22c55e?style=flat-square" alt="MIT"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.11%2B-3776ab?style=flat-square" alt="Python 3.11+"></a>
</p>

<p align="center">
  <a href="https://srm.200871.xyz">Live instance</a> ·
  <a href="docs/ARCHITECTURE.md">How it works</a> ·
  <a href="docs/privacy.md">What is stored</a>
</p>

<p align="center">
  <sub>46 SCOPE operations · 2 independent sources · 95+ test suites · 0 third-party scripts · 1 SQLite file</sub>
</p>

<p align="center">
  <img src="docs/screenshots/readme/dashboard-1440.png" alt="OneSRM dashboard with attendance, timetable, marks and academic cards" width="100%">
</p>
<p align="center"><i>Captured from the seeded harness. Cards with no data stay hidden.</i></p>

## What it does

- **Attendance.** Subject meters use the 75% threshold. The page shows attended, needed and total classes without rounding them into a percentage.
- **Hour-wise records.** SCOPE records attendance by date and period. The app joins each period to that weekday's timetable instead of guessing the class name.
- **Marks and academics.** Internals show component marks and derive IE-1 or IE-2 roles from component maxima. Results are grouped by semester. CGPA includes failed credits.
- **Fees.** The tab shows outstanding dues only when a balance exists. It groups payments by academic year and cleans up bank narration in the receipts accordion.
- **Timetable and exams.** The app keeps the portal's official grid and shows exam time, hall and seat when the portal publishes them.
- **Class reminders.** Web Push sends reminders a few minutes before class. Each device has its own lead time, and reminders work while the app is closed.
- **Campus feeds.** Placement, library, hostel, transport and notices appear only when their source has data.
- **Faculty directory.** Search every SRMIST professor by name, with a typo-tolerant match, their department, email and phone. The list is mirrored locally, so a person srmup drops is kept rather than lost, and students fill in the room and the subject they know them from.

## The part that was hard

SCOPE is the mobile backend behind SRM's Android app. SRM does not document it, and every request is encrypted.

- **Protocol recovered from the app.** One endpoint, one POST, and the operation is an integer field instead of a URL. The body is a Dart map string encrypted with AES-CBC, hex-encoded, encrypted under a second key, then hex-encoded again, and it carries the app's device fingerprint. A capture of the real app supplied the keys, the layer order, the field order and the body the server answers when it refuses a request.
- **Read operations with no added dependency.** The wire lives in the vendored `scope_sdk/` package (stdlib `urllib` and its own AES), and `app/scope/client.py` is a thin adapter over it. Enabling SCOPE adds no dependency to the image.
- **Typed fault handling.** A credential fault makes the client log in once and retry that operation once. Network errors and undecodable replies stop the run. An operation with no known method number backs off instead of being retried forever. Data already stored remains available.
- **Portal login without a browser.** Login uses HTTP. A self-contained OCR model solves the captcha and preflights it while the student types the password. The portal's alert text identifies a wrong password on the first attempt, before captcha retries or the three-attempts-per-NetID lockout.

## Two sources, deliberately

| | SRM Student Portal | SCOPE backend |
|---|---|---|
| **What it is** | the website used for student login | the mobile API behind SRM's Android app |
| **Only it can give** | attendance, internal marks, the official timetable grid, the official exam schedule with hall and seat, the mid-sem feedback form | results and CGPA, credit status, programme subjects, fees and receipts, hour-wise attendance, library, placement, hostel and transport, notices |
| **How it is read** | HTML scraping over HTTP with captcha preflight | one POST endpoint with a double-AES encrypted body |

The sources agree on shared fields and cover different gaps. If the portal is down, grades, credits and fees remain available. If SCOPE is down, attendance, timetable and exams remain available. Attendance, marks, the official timetable and exams refresh on every sync. Personal details and courses have a 24-hour cache. SCOPE uses 30-minute hot and 24-hour cold windows. The timetable served from SQLite paints immediately, including when a fetch fails.

<p align="center">
  <img src="docs/architecture.png" alt="Architecture: browser and installed PWA, Cloudflare edge, Flask routes and source parsers, SQLite repository, SRM portal and SCOPE backend, with an optional egress proxy" width="100%">
</p>
<p align="center"><i>Two independent paths feed one store. Diagram rules: <a href="docs/diagrams.md">docs/diagrams.md</a>.</i></p>

## Screenshots

| Attendance | Timetable |
|---|---|
| <img src="docs/screenshots/readme/attendance-1440.png" alt="Attendance tab with subject meters against the 75% threshold" width="480"> | <img src="docs/screenshots/readme/timetable-1440.png" alt="Timetable cards with subject, room and attendance tag" width="480"> |

| Marks | Academics |
|---|---|
| <img src="docs/screenshots/readme/marks-1440.png" alt="Marks tab with component-wise internal marks" width="480"> | <img src="docs/screenshots/readme/academics-1440.png" alt="Academics tab with CGPA, semester results, credit progress and subjects" width="480"> |

These images use the seeded capture harness with `SCOPE_FEATURES=all`. They are not live student data.

## Working on the code

This is the contributor loop. The live instance runs the same code in one container.

```bash
uv venv .venv && source .venv/bin/activate
uv sync --frozen --extra browser && playwright install chromium
DATA_DIR=./data gunicorn -w 1 --threads 8 -t 120 --worker-class gthread -b 0.0.0.0:8084 app.app:app
```

Python 3.11+. Node and npm are not required at runtime. CSS is pre-compiled and committed. One worker is deliberate because the scraper keeps process-local singletons and sync routes assume one worker.

Configuration and defaults: [configuration reference](docs/runbook.md#configuration-reference). Deploy, rollback, restore drill and key rotation: [docs/runbook.md](docs/runbook.md).

## Built on

| Layer | It is |
|---|---|
| App | Flask 3.1 on gunicorn with one worker and eight threads. Server-rendered pages contain every row, number and form. Preact islands add behaviour, so pages work with JavaScript off. |
| Store | SQLite at `srm.db`, 21 migrations and schema version 22, with one row per student. |
| Client | TypeScript and Preact. Nine panels share one entry module, with content-hashed chunks under `app/static/dist/`. |
| Styling | Tailwind CSS 4.3.3 and daisyUI 5.7.46, pre-compiled by Vite. No runtime CDN or third-party font. |
| Offline | The service worker uses network-first for shell pages with navigation preload. Versioned assets use cache-first. Rendered account pages are not cached, and logout clears every store. |
| Tests | 95+ unit and end-to-end suites, plus documentation gates that compare claims with the repository. |
| Ship | GitHub Actions publishes `ghcr.io/thenabbu/onesrm` with version tags, provenance and an SBOM. The author's VPS runs it behind Cloudflare and Caddy. |

## Trust

- **Reads only.** The only write is the opt-in mid-sem feedback autofill. It shows the payload for each teacher and rechecks each subject against the live portal.
- **Credentials stay encrypted.** Passwords are encrypted at rest. Session tokens are stored as SHA-256 digests, so a database leak does not expose live sessions.
- **No external assets.** The app loads no third-party scripts, fonts or trackers. It sets no third-party cookies. The content security policy allows no external origins.
- **Portal traffic is bounded.** Rate limits apply per account, per IP and against an aggregate portal budget. A bounded sync queue and escalating cooldown limit request bursts.
- **Container restrictions.** The container runs as non-root with a read-only root filesystem, `cap_drop: ALL` and `no-new-privileges`. **Delete my data** erases an account in one transaction.
- **Scope.** The app reads SRM systems and states that boundary in the interface.

Threat model and key-rotation runbook: [SECURITY.md](SECURITY.md). Stored data and deletion scope: [docs/privacy.md](docs/privacy.md).

## Docs

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — server, client, store, offline shell and privacy rules
- [CONTRIBUTING.md](CONTRIBUTING.md) — local setup, PR flow and portal rate limits
- [SECURITY.md](SECURITY.md) — threat model, protections and key rotation
- [docs/runbook.md](docs/runbook.md) — configuration, build, deploy, rollback, restore and observability
- [docs/push.md](docs/push.md) — class reminder design, keys and rollout
- [DESIGN.md](DESIGN.md) — `oneSRM` daisyUI theme, tokens, components and house rules
- [docs/diagrams.md](docs/diagrams.md) — diagram build and verification
- [AGENTS.md](AGENTS.md) — coding-agent map, development loop, test matrix and gotchas
- [docs/audit/](docs/audit/) — incident and audit records

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening an issue or pull request.

## License

MIT. See [LICENSE](LICENSE). OneSRM is not affiliated with SRM Institute.
