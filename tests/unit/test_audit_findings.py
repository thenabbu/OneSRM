"""test_audit_findings — verify every audit finding's fix is present at HEAD.

Static signature checks only; behavioral checks (fresh-DB boot, SW DUT, XSS DUT,
prod smoke) are run separately.

One pytest case per finding ID. The old runner's `chk(fid, desc, ok, ev)` list
is now the CHECKS registry: `fn()` is the original condition, evaluated inside
the test so a broken file is a failed case, not a collection error.
"""
import functools
import pathlib
import re
import subprocess

import pytest

R = pathlib.Path(__file__).resolve().parents[2]


def rd(p):
    return (R / p).read_text()


def has(p, pat, f=0):
    try:
        return re.search(pat, rd(p), f) is not None
    except Exception:
        return None


def miss(p, pat, f=0):
    r = has(p, pat, f)
    return r is False


def grep_repo(pat, path='.'):
    out = subprocess.run(['grep', '-rIn', pat, str(R / path), '--exclude-dir=.git',
                          '--exclude-dir=.venv'], capture_output=True, text=True)
    return out.stdout.strip()


def region(p, start, end):
    t = rd(p)
    i = t.find(start)
    if i < 0:
        return ''
    j = t.find(end, i + len(start))
    return t[i:j if j > 0 else i + 8000]


def hsts_gated():
    """HSTS is emitted, and emitted only behind the verified CF edge.

    Scans every module in the app/ package rather than one pinned filename: the
    header moved app/app.py -> app/edge.py (f17be19) and a file-pinned check
    then failed on code that was still correct. What must not change is the
    GATE — audit #18: the header hangs off _behind_cf() (edge-secret verified),
    never a bare cf-ray test, because cf-ray is client-assertable.
    """
    pat = re.compile(r'if _behind_cf\(\):[^\n]*\n\s*\w+\.headers\.setdefault\(\s*["\']Strict-Transport-Security["\']')
    return any(pat.search(p.read_text()) for p in sorted((R / 'app').rglob('*.py')))


def _meters_ok(tpl):
    """Every progress bar in a template carries a real accessible name.

    The bars are inert <i> stacks, so a screen reader gets nothing from their
    geometry: the name has to ride on the bar itself (an aria-label on the
    meter, or a nested labelled <progress>). A count of aria-labels anywhere
    in the file proves nothing — the nav/dock icons alone used to satisfy it.
    """
    t = rd('app/templates/' + tpl)
    bars = re.findall(r'class="meter"(?:\s[^\n>]*)?>', t)
    if len(bars) < 1:
        return False, f'no .meter in {tpl}'
    unlabelled = [b for b in bars if 'aria-label=' not in b]
    return not unlabelled, f'{len(bars)} meter tag(s), {len(unlabelled)} unlabelled'


@functools.lru_cache(maxsize=None)
def _login_region():
    return region('app/routes_sync.py', 'def api_login(', '\ndef api_refresh')


@functools.lru_cache(maxsize=None)
def _marks_region():
    return region('app/portal/parsers/marks.py', 'def parse_marks', '\ndef ')


@functools.lru_cache(maxsize=None)
def _compose():
    return rd('docker-compose.yml')


@functools.lru_cache(maxsize=None)
def _readme():
    return rd('README.md')


@functools.lru_cache(maxsize=None)
def _design():
    return rd('DESIGN.md')


def _sw_cache_name():
    """The worker's cache-name VALUE (content-derived, changes every build).

    Match both the hand-written form (CACHE_NAME = 'name') and the minified
    form terser emits (CACHE_NAME='name'), plus a bare literal: the logout fix
    removed the only remaining use of the identifier, so the identifier alone
    no longer exists in the file.
    """
    src = rd('app/static/sw.js')
    m = (re.search(r"'(opensrm-v\d+-[0-9a-f]+)'", src)
         or re.search(r"CACHE_NAME\s*=\s*['\"]([^'\"]+)['\"]", src))
    if m is None:
        pytest.fail("L37/D58 cannot run: no cache name found in app/static/sw.js")
    return m.group(1)


def _m10_ok():
    """login: creds validated before IP budget burn."""
    r = _login_region()
    return ('password' in r
            and 0 < r.find('password') < r.find('Too many login attempts'))


CHECKS = []


def chk(fid, desc, fn, ev=""):
    """Register one finding. `fn` is the original condition, made lazy."""
    CHECKS.append((fid, desc, fn, ev))


# ---------- CRITICAL ----------
chk('C1a', "migrations: @migration(version=1) on m001_base",
    lambda: has('app/migrations.py', r'@migration\(version=1'))
chk('C1b', "migrations: excepts narrow to 'duplicate column'",
    lambda: has('app/migrations.py', r'duplicate column'))
# Parallel agents pick the same version=N independently; the apply loop runs DDL
# BEFORE recording, so an unguarded collision half-applies then aborts boot.
chk('C1c', "migrations: duplicate version rejected at registration (no DDL)",
    lambda: has('app/migrations.py', r'duplicate migration version'))

# ---------- HIGH ----------
_tok_probe = '2178' + '1f95'  # split so this file doesn't trip its own scan
chk('H2a', "secret scrub: no live token literal in tree",
    lambda: not grep_repo(_tok_probe))
chk('H2b', "dump_headers.py reads token from env",
    lambda: has('egress/poc/dump_headers.py', r'os\.environ\['))
chk('H2c', "referer_probe.py reads token from env",
    lambda: has('egress/poc/referer_probe.py', r'os\.environ\['))
chk('H2d', ".dockerignore excludes egress/",
    lambda: has('.dockerignore', r'^egress/?$', re.M))
chk('H3a', "XSS: timetable values escaped at render (_hesc on code/name/location)",
    lambda: has('app/views/timetable.py', r'_hesc\(str\(r\[2\]'))
chk('H4a', "SW: no inline register in login.html",
    lambda: miss('app/templates/login.html', r'navigator\.serviceWorker'))
chk('H4b', "SW: register lives in login.js",
    lambda: has('app/static/login.js', r'serviceWorker\.register'))
chk('H4c', "SW: Service-Worker-Allowed header set",
    lambda: has('app/app.py', r'Service-Worker-Allowed'))
chk('H5', "cooldown: per-sync fail-counted context reset per request (init + reset)",
    lambda: len(re.findall(r'fail_counted = False',
                           rd('app/app.py') + rd('app/scraper.py')
                           + rd('app/portal_control.py'))) >= 2)

# ---------- MEDIUM: backend ----------
chk('M6', "wrong password -> 401 classification (invalid credentials)",
    lambda: has('app/errors.py', r'"bad_credentials": 401')
    and has('app/scraper.py', r'invalid credentials'))
chk('M7', "parse_marks: always 2-tuple (no bare 'return out' inside parse_marks)",
    lambda: (re.search(r'^\s*return out\s*$', _marks_region(), re.M) is None)
    and ('return out, {}' in _marks_region()))
chk('M8', "playwright timeout: coroutine cancelled + browser closed (zombie fix)",
    lambda: has('app/scraper.py', r'zombie double-drive')
    and has('app/scraper.py', r'future\.cancel\(\)')
    and has('app/scraper.py', r'old_browser, _browser = _browser, None'))
chk('M9', "rate checkers atomic under threads (lock-guarded)",
    lambda: len(re.findall(r'with (self\.lock|_rate_lock)',
                           rd('app/state.py') + rd('app/app.py'))) >= 2)
chk('M10', "login: creds validated before IP budget burn", _m10_ok)
chk('M11', "session expiry enforced at read (created check)",
    lambda: bool(re.search(
        r'created', region('app/auth.py', 'def get_current_user',
                           'def make_session_token'))))
chk('M12', "date cells recognized before score pairs (_DATE_CELL_RE)",
    lambda: has('app/portal/parsers/marks.py', r'_DATE_CELL_RE')
    and len(re.findall(r'_DATE_CELL_RE',
                       rd('app/portal/parsers/marks.py'))) >= 3)
chk('M13', "attendance: numeric-column guard vs shifted portal columns",
    lambda: has('app/portal/parsers/attendance.py',
                r'numeric columns must look numeric')
    and has('app/portal/parsers/attendance.py', r'fullmatch\(r"-\?'))
chk('M14', "aggregate portal budget wired into preflight+login",
    lambda: len(re.findall(r'_check_portal_budget',
                           rd('app/app.py') + rd('app/routes_sync.py'))) >= 3)

# ---------- MEDIUM: frontend/SW ----------
chk('M15', "SW: logout clears caches (caches.delete)",
    lambda: has('app/static/sw.js', r'caches\.delete'))
chk('M16', "SW: only 2xx responses are cached",
    # The worker is a generated Workbox build now. `resp.ok` was the hand-written
    # worker's guard; Workbox's NetworkFirst/CacheFirst cache only 2xx by
    # default (documented in web/src/sw-template.js). Assert the property either
    # way: an explicit guard, or reliance on Workbox's documented default with
    # the HTML route refusing to cache at all.
    lambda: has('app/static/sw.js', r'resp\.ok')
    or (has('web/src/sw-template.js', r'Workbox only caches 2xx')
        and has('web/src/sw-template.js',
                r'cacheWillUpdate:\s*async\s*\(\)\s*=>\s*null')))

# ---------- MEDIUM: deployment/supply-chain ----------
chk('M17', "compose: restricted bind (loopback + cloudflared gw)",
    lambda: '127.0.0.1:8083' in _compose()
    and '172.31.0.1:8083' in _compose())
chk('M18', "SECURITY.md: root/--no-sandbox risk documented",
    lambda: bool(re.search(r'no-sandbox|runs as root', rd('SECURITY.md'), re.I)))
chk('M19', "CI: actions SHA-pinned",
    lambda: bool(re.search(r'uses: \S+@[0-9a-f]{40}',
                           rd('.github/workflows/build.yml')))
    and bool(re.search(r'uses: \S+@[0-9a-f]{40}',
                       rd('.github/workflows/lint.yml'))))
chk('M20', "CI: default permissions read-only",
    lambda: has('.github/workflows/build.yml',
                r'permissions:\s*\n\s*contents: read')
    and has('.github/workflows/lint.yml',
            r'permissions:\s*\n\s*contents: read'))
chk('M21', "Docker: image digests pinned (2 FROM + uv COPY)",
    lambda: rd('Dockerfile').count('@sha256:') >= 3)
# M22 used to pin a git dependency on the blobatar FORK, which only existed to
# carry a Python SDK. The avatar is rendered client-side by @blobatar/preact now,
# so the property to pin is inverted: no Python blobatar at all, and the JS
# package pinned to an exact registry version (not a floating range, not a git
# ref) in both the manifest and the lockfile.
chk('M22', "blobatar: no Python dep, JS pinned to an exact version",
    lambda: 'blobatar' not in rd('pyproject.toml')
    and 'blobatar' not in rd('uv.lock')
    and has('web/package.json', r'"@blobatar/preact": "\d+\.\d+\.\d+"')
    and has('web/package.json', r'"blobatar": "\d+\.\d+\.\d+"')
    and has('web/pnpm-lock.yaml', r'@blobatar/preact@\d+\.\d+\.\d+'))


def _pyv():
    return re.search(r'^version = "([^"]+)"', rd('pyproject.toml'), re.M).group(1)


chk('M23', "versions consistent (pyproject=lock=VERSION)",
    lambda: has('uv.lock', rf'name = "opensrm"[\s\S]{{0,200}}?version = "{re.escape(_pyv())}"')
    and rd('VERSION').strip() == _pyv())
chk('M24', "CI: uv lock --check in lint (the one lint home)",
    lambda: 'uv lock --check' in rd('.github/workflows/lint.yml'))
chk('M25', "DEPLOY.md: no token path/line disclosure",
    lambda: not has('egress/DEPLOY.md',
                    r'/docker/\.env.*line 20|line 20.*CF_FULL', re.I | re.S)
    and not has('egress/DEPLOY.md', r'CF_FULL_TOKEN, line'))
chk('M26', "app.py: no zz9999 references", lambda: not grep_repo('zz9999', 'app'))
# M27: release notes live on GitHub Releases, NOT in the app. This gate is the
# inverse of what it used to enforce — it fails if a in-app notices feed comes
# back (data table, widget partial or a VIEW passing it), and it fails if the
# release pipeline that replaces it goes missing.
chk('M27', "no in-app release-notes feed (NOTICES table + widget are gone)",
    lambda: not grep_repo(r'\bNOTICES\b', 'app')
    and not (R / 'app/templates/partials/widgets/notices.html').exists()
    and 'notices=' not in rd('app/views/dashboard.py'),
    ev=lambda: f"static_data={'NOTICES' in rd('app/static_data.py')} "
               f"partial={(R / 'app/templates/partials/widgets/notices.html').exists()}")
chk('M27b', "release pipeline present (tag+Release generated on VERSION change)",
    lambda: (R / 'scripts/release_notes.py').exists()
    and (R / '.github/workflows/release.yml').exists()
    and 'contents: write' in rd('.github/workflows/release.yml'))
# M28: main is protected by required status checks, so the release machinery must
# never push to main directly (GH006 every single release), and a push that
# carries user-facing code without a version change must bump the trio itself.
# Both halves were broken at once: the CHANGELOG step ran
# `git push origin HEAD:main` (red on every release, silently leaving CHANGELOG
# stale) and no step ever bumped a version, so main sat 21 commits past its tag.
_REL_WF = '.github/workflows/release.yml'


def _push_main():
    # A real push to main is the failure, not the word appearing in a comment:
    # this workflow documents the GH006 error by name, so comment lines are
    # excluded.
    return [line for line in rd(_REL_WF).splitlines()
            if 'HEAD:main' in line and not line.lstrip().startswith('#')]


chk('M28', "release workflow: auto-bump job, PR+auto-merge, no direct push to main",
    lambda: has(_REL_WF, r'^  bump:$', re.M)
    and has(_REL_WF, r'gh pr merge .*--auto')
    and not _push_main(),
    ev=lambda: f"bump_job={has(_REL_WF, r'^  bump:$', re.M)} "
               f"auto_merge={has(_REL_WF, r'gh pr merge .*--auto')} "
               f"direct_push={_push_main()[:2]}")

# ---------- MEDIUM: docs ----------
chk('D27', "README/SECURITY carry no CDN origin (runtime CDN removed)",
    lambda: not has('README.md', r'cdn\.jsdelivr\.net')
    and not has('SECURITY.md', r'cdn\.jsdelivr\.net'))
chk('D28', "README gunicorn quick-start has -t 120",
    lambda: has('README.md', r'-t 120'))
chk('D29', "DESIGN: theme is a shared partial (not duplicated)",
    lambda: not has('DESIGN.md',
                    r'duplicated in both templates|duplicated in both templates'))
chk('D30', "SECURITY: healthcheck/log-rotation claim now true (compose has them)",
    lambda: 'healthcheck' in _compose() and 'logging:' in _compose()
    and has('SECURITY.md', r'[Hh]ealthcheck'))
chk('D31', "SECURITY: reporting channel has an address (advisories URL)",
    lambda: has('SECURITY.md', r'github\.com/.+/security/advisories'))

# ---------- LOW/INFO ----------
chk('L32', "bare 'except:' gone from app/",
    lambda: not grep_repo(r'except:\s*$', 'app'))
chk('L33', "captcha retry refills password after 5s re-render sleep",
    lambda: bool(re.search(
        r"sleep\(5\)[\s\S]{0,300}?page\.fill\('input\[name=\"password\"\]'",
        rd('app/scraper.py'))))
chk('L34', "raw exception text not returned to API clients",
    lambda: (not re.search(r'tr\(e\)', _login_region()))
    or bool(re.search(r'internal error|generic', _login_region(), re.I)))
chk('L35', "progress endpoint: POST, netid not in query",
    lambda: has('app/blueprints/auth.py',
                r'"/api/login/progress", methods=\["POST"\]')
    and has('app/static/login.js', r'method:\s*"POST"'))
chk('L36', "static route no longer hardcodes /app/app/static (code, not comments)",
    lambda: not any('/app/app/static' in line
                    and not line.strip().startswith('#')
                    for line in rd('app/app.py').splitlines()))
chk('L37', "README names no specific sw cache version",
    lambda: not re.search(r'opensrm-v\d+', _readme()))
chk('L38', "docs say Flask 3.1",
    lambda: not has('README.md', r'Flask 3\.0')
    and not has('DESIGN.md', r'Flask 3\.0'))
chk('L39', "HSTS header present (edge-secret gated, not bare cf-ray — audit #18)",
    hsts_gated)
chk('L40', "rate dict: prune stale keys, no full clear()",
    lambda: not bool(re.search(r'\.clear\(\)',
                               region('app/state.py', 'def check', 'def charge')))
    or has('app/state.py', r'prune'))
chk('L41', "dead code: no duplicate threading alias",
    lambda: miss('app/app.py', r'import threading as _tw'))
chk('L42', "dead code: photo_b64 gone from users SQL (comments excepted)",
    lambda: not any('photo_b64' in line and not line.strip().startswith('#')
                    for line in rd('app/app.py').splitlines()))
chk('L43', "dead code: dataset.copyFlash gone",
    lambda: not grep_repo('copyFlash', 'app'))
# L44: the copy cluster is the page's keyboard path (role/tabindex, Enter/Space).
# W5.2b moved it out of dash.js into web/src/data/copy.ts, which now owns the
# attribute contract too (the islands only EMIT data-copy). Both halves are
# asserted: the module must carry the a11y attributes and the keyboard handler,
# AND main.ts must bind it — an unbound module is dead code that reads green —
# AND dash.js must no longer implement it, or the page has two copy paths.
# Positive control for that absence: the module checks above it.
_COPY = 'web/src/data/copy.ts'
chk('L44', "a11y: copy targets keyboard-accessible (role/tabindex/keydown), bound by the bundle",
    lambda: has(_COPY, r"role:\s*'button'") and has(_COPY, r'tabindex:\s*0')
    and has(_COPY, r"setAttribute\('role'")
    and has(_COPY, r"setAttribute\('tabindex'")
    and has(_COPY, r"addEventListener\('keydown'")
    and has('web/src/main.ts', r'bindCopyTargets\(')
    # W5.4: "dash.js must no longer implement it" is now "dash.js is gone".
    # miss() on a deleted file returns False (rd raises -> has() returns None),
    # so the absence has to be asserted as a file fact, not a regex miss.
    and not (R / 'app/static/dash.js').exists())
chk('L45', "a11y: attendance progress meters carry an accessible name",
    lambda: _meters_ok('attendance.html')[0],
    ev=lambda: _meters_ok('attendance.html')[1])
# L46: the dashboard must render the manifest link. It lived in home.html until
# base.html took over the <head>; both now take the icon/manifest block from
# partials/pwa_head.html, so the link is asserted where it is WRITTEN and that
# base.html pulls that partial in and the dashboard inherits base - dropping
# either half would let the link vanish from every page.
chk('L46', "manifest linked on dashboard",
    lambda: has('app/templates/partials/pwa_head.html', r'rel="manifest"')
    and has('app/templates/base.html', r'include "partials/pwa_head\.html"')
    and has('app/templates/home.html', r'extends "base\.html"'))
# The linked sheet is the Vite bundle (asset_dist('app.css')) since the preact
# migration: one compiled sheet per page, not the bundle plus the legacy
# app.css. The toolchain + committed-output halves below are unchanged, and they
# are what this finding is about.
# Same properties as before — one compiled sheet linked, no CDN, pinned deps,
# committed output — but Vite is the only CSS build now. The legacy standalone
# CLI + app/static/app.css pair was deleted; a second committed sheet was exactly
# the 330 KB double-parse this check was written to catch.


def _l47_dist():
    return sorted((R / 'app/static/dist/assets').glob('app-*.css'))


chk('L47', "compiled CSS: one compiled sheet linked, no CDN, deps pinned, output committed",
    lambda: has('app/templates/partials/theme.html', r"asset_dist\('app\.css'\)")
    and not has('app/templates/partials/theme.html', r"asset\('app\.css'\)")
    and not has('app/templates/partials/theme.html', r'jsdelivr')
    and not (R / 'app/static/app.css').exists()
    and not (R / 'scripts/build-css.sh').exists()
    and len(_l47_dist()) == 1
    and has('web/package.json', r'"tailwindcss": "4\.3\.3"')
    and has('web/package.json', r'"daisyui": "5\.7\.46"')
    and has(_l47_dist()[0].relative_to(R).as_posix(), r'lg\\:col-span-8'),
    ev=lambda: f"dist={[p.name for p in _l47_dist()]}")
chk('L48', "entrypoint fails fast (set -eu)",
    lambda: has('entrypoint.sh', r'^set -eu', re.M))
chk('L49', "VERDICT.md references solve_captcha_b64",
    lambda: has('egress/poc/VERDICT.md', r'solve_captcha_b64'))
chk('L50', "CONTRIBUTING: shared playwright context note",
    lambda: has('CONTRIBUTING.md', r'context|shared', re.I))
chk('L51', "SW scope/registration fixed (scope root)",
    lambda: has('app/static/login.js', r"scope:\s*['\"]/"))
chk('L52', "login rate: empty-body POSTs don't burn IP budget (M10 companion)",
    _m10_ok)

# ---------- docs-audit (13 findings, docs_audit.json) ----------
chk('D53', "docs1 README/SECURITY describe the pre-compiled CSS (no runtime CDN)",
    # content check, not URL validation: a bare 'in' on a hostname literal is
    # what py/incomplete-url-substring-sanitization flags, so match as text
    lambda: ("pre-compiled" in _readme())
    and (not bool(re.search(r'cdn\.jsdelivr\.net', rd('SECURITY.md'))))
    and ("third-party" in rd('SECURITY.md')))
chk('D54', "docs2 SECURITY healthcheck claim true (compose has healthcheck+logging)",
    lambda: ('healthcheck' in rd('SECURITY.md').lower())
    and ('healthcheck' in _compose()) and ('logging:' in _compose()))
chk('D55', "docs3 README gunicorn -t 120", lambda: '-t 120' in _readme())
chk('D56', "docs4 DESIGN shared partial theme",
    lambda: ('partials/theme.html' in _design())
    or ('shared partial' in _design().lower()))
chk('D57', "docs5 README PWA network-first",
    lambda: 'network-first' in _readme())
chk('D58', "docs6 README names no specific sw cache version",
    lambda: not re.search(r'opensrm-v\d+', _readme()))
chk('D59', "docs7 DESIGN network-first documented",
    lambda: 'network-first' in _design())
chk('D60', "docs8 no false remote-image-host claim (img-src matches code)",
    lambda: ('dicebear' not in _design().lower())
    and ("allows no remote image hosts" in _design()))
chk('D61', "docs9 DESIGN drift rows marked fixed (strikethrough + var(--color-* verify))",
    lambda: ('hard-coded hex~~ -> **fixed**' in _design().replace('\u2192', '->'))
    or ('hard-coded hex~~ \u2192 **fixed**' in _design())
    or ('file uses `var(--color-*)` tokens' in _design()))
chk('D62', "docs10 README Flask 3.1 (no 3.0)",
    lambda: ('Flask 3.0' not in _readme()) and ('Flask 3.1' in _readme()))
chk('D63', "docs11 README: timetable served from SQLite (not lumped with 24h)",
    lambda: 'timetable served from SQLite' in _readme())
chk('D64', "docs12 CONTRIBUTING shared context",
    lambda: 'shared context' in rd('CONTRIBUTING.md').lower())
chk('D65', "docs13 VERDICT no stale app.py:152 pointer",
    lambda: 'app.py:152' not in rd('egress/poc/VERDICT.md'))


@pytest.mark.parametrize(
    "fid,desc,fn,ev",
    CHECKS,
    ids=[f"{fid}: {desc}" for fid, desc, _fn, _ev in CHECKS],
)
def test_audit_finding(fid, desc, fn, ev):
    ok = fn()
    detail = ev() if callable(ev) else ev
    assert ok, f"{fid}: {desc}" + (f" — {detail}" if detail else "")