# CI security scans

PRs and delivery candidates run Gitleaks, pip-audit on the full locked runtime
export, and pnpm audit on the frontend lockfile. The PR image is scanned in
the Docker job. Release CI scans the digest from each native platform build.
A weekly run repeats the source/dependency scans and scans the two platforms
of the latest production release record.

Scanner and report errors fail the gate. An uncovered Python dependency also
fails the gate. Python findings and frontend high or critical advisories block.
Trivy reports high and critical findings with and without a fix. A finding
with a fix blocks unless explicitly accepted. An exception in
`.github/scan-exceptions.json` applies to one scanner, package, and advisory
ID, and requires a reason, owner, and ISO expiry date. Expired exceptions fail.

PR checks require no portal credentials. Tests run against fixtures and
fabricated sessions. GitHub CodeQL default setup runs independently.
