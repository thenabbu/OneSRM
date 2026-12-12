"""Faculty tab DUT: the navbar has the tab, and the page's three flows work.

Desktop only — the phone reaches the tab through the More sheet, not the dock.
Server under test: this worktree's gunicorn (require_own_server), seeded with
the October 2026 dump so the search has a real name to find.

Run:  DATA_DIR=$(mktemp -d) PORT=18177 bash scripts/ci_e2e_http.sh test_faculty_nav
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault('DATA_DIR', '/tmp/osrm-faculty-nav')
import faculty_fixtures  # noqa: E402
from _seed import mint_token, require_own_server, seed

FACULTY_DUMPS = faculty_fixtures.srmup_dumps()
from playwright.sync_api import sync_playwright

from app import app as A

seed(with_payload=False)
# The directory is shared data, not portal data: seed it before the browser
# starts so /faculty renders rows on its first paint.
with A.app.app_context():
    import app.db as DB
    from app.faculty import refresh, store
    refresh.seed(FACULTY_DUMPS)
    with DB.transaction():
        store.meta_set(DB.db(), 'list_refreshed_at', int(time.time()))
TOK = mint_token()
BASE = os.environ.get('DUT_BASE', 'http://127.0.0.1:18177')
require_own_server(BASE)
results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))


with sync_playwright() as p:
    b = p.chromium.launch()
    ctx = b.new_context(viewport={'width': 1280, 'height': 900})
    ctx.add_cookies([{'name': 'srm_session', 'value': TOK, 'url': BASE}])
    page = ctx.new_page()
    page.goto(f'{BASE}/', wait_until='networkidle')

    # 1. the tab exists in the desktop navbar and points at /faculty
    tab = page.evaluate("""() => {
      const nav = document.querySelector('.navbar.hidden');
      const a = nav && nav.querySelector('nav a[data-tab="faculty"]:not([hidden])');
      if (!a) return null;
      const r = a.getBoundingClientRect();
      return {href: a.getAttribute('href'), text: a.textContent.trim(),
              visible: r.width > 0 && r.height > 0};
    }""")
    check('desktop navbar has a visible data-tab="faculty" link to /faculty',
          bool(tab) and tab['href'] == '/faculty' and tab['visible'],
          json.dumps(tab))

    # 2. clicking it lands on /faculty with a search field and the visible panel
    page.click('.navbar.hidden nav a[data-tab="faculty"]')
    page.wait_for_function(
        "() => location.pathname === '/faculty' && !!document.getElementById('tab-faculty')",
        timeout=10000)
    land = page.evaluate("""() => {
      const panel = document.getElementById('tab-faculty');
      const q = document.querySelector('#tab-faculty input[name=q]');
      const r = panel.getBoundingClientRect();
      return {path: location.pathname, q: !!q,
              visible: r.width > 0 && r.height > 0 && getComputedStyle(panel).display !== 'none'};
    }""")
    check('click lands on /faculty with input[name=q] and a visible #tab-faculty',
          land['path'] == '/faculty' and land['q'] and land['visible'],
          json.dumps(land))

    # 3. a real search -> a real result -> its profile, with a mailto: link
    page.fill('#tab-faculty input[name=q]', 'diwedi')
    page.press('#tab-faculty input[name=q]', 'Enter')
    page.wait_for_function("() => location.search.includes('q=diwedi') && !!document.querySelector('.fac-row a.fac-hit')",
                           timeout=10000)
    found = 'Dwivedi' in page.content()
    check('searching diwedi lists a Dwivedi result', found,
          page.evaluate("() => document.querySelector('.fac-row a.fac-hit').textContent.trim()"))
    page.click('.fac-row a.fac-hit')
    page.wait_for_function(
        "() => location.search.includes('p=') && !!document.querySelector('a[href^=\"mailto:\"]')",
        timeout=10000)
    prof = page.evaluate("""() => ({
      url: location.pathname + location.search,
      mailto: document.querySelector('a[href^="mailto:"]').getAttribute('href'),
      name: document.querySelector('#tab-faculty h1') && document.querySelector('#tab-faculty h1').textContent.trim()
    })""")
    check('first result opens ?p= and shows a mailto: link',
          '?p=' in prof['url'] and prof['mailto'].startswith('mailto:') and 'Dwivedi' in prof['name'],
          json.dumps(prof))
    b.close()

fails = [r for r in results if not r[1]]
print(f"\n{len(results)-len(fails)}/{len(results)} PASS")
sys.exit(1 if fails else 0)
