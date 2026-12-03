import pytest

"""Navbar DUT (34 checks): desktop bar sheds the netid echo, the selected tab
has a perceivable tint (daisyUI .btn-active is a no-op on this dark surface),
the sync caption is a relative age to the right of the refresh button and
disappears when fresh, the mobile bar shows no version badge, the wordmark is
the chamfered SVG with no CSS radius, and the page gutter holds 8px mobile / 15px desktop
with the column flush to the navbar content edge. Server under test: AGENTS.md."""
import json
import math
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


from tests._seed import mint_token, seed

_RESULTS = []


def _run_navbar(shared):
    import os
    os.environ['DATA_DIR'] = shared.data_dir
    os.environ['SCOPE_FEATURES'] = 'all'
    from playwright.sync_api import sync_playwright

    seed(with_payload=False)
    TOK = mint_token()
    BASE = shared.base
    REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    NETID = 'zz9999'
    VERSION = open(os.path.join(REPO, 'VERSION')).read().strip()
    results = []

    def check(name, ok, detail=""):
        _RESULTS.append((sys._getframe(1).f_lineno, name, bool(ok), detail))
        results.append((name, ok, detail))
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))

    def contrast(c1, c2):
        """WCAG contrast from two 'r, g, b' channels (0-255)."""
        def lin(c):
            c /= 255.0
            return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
        def lum(c):
            r, g, b = [lin(x) for x in c]
            return 0.2126 * r + 0.7152 * g + 0.0722 * b
        a, b = sorted((lum(c1), lum(c2)), reverse=True)
        return (a + 0.05) / (b + 0.05)

    def _oklab_to_rgb(L, a, b):
        """OKLab -> sRGB 0-255 (computed styles come back as oklab()/oklch())."""
        l_, m_, s_ = (L + 0.3963377774 * a + 0.2158037573 * b,
                      L - 0.1055613458 * a - 0.0638541728 * b,
                      L - 0.0894841775 * a - 1.2914855480 * b)
        l, m, s = l_ ** 3, m_ ** 3, s_ ** 3
        r = 4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s
        g = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s
        bb = -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s
        def f(c):
            c = max(0.0, min(1.0, c))
            c = 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1 / 2.4)) - 0.055
            return round(c * 255)
        return [f(r), f(g), f(bb)]

    def rgb(css, over=(0, 0, 0)):
        """Parsed computed color -> (r, g, b). Handles rgb(a)/oklab/oklch/transparent;
        translucent fills composite over `over` (the surface they sit on)."""
        s, alpha = css.strip(), 1.0
        if '/' in s:                       # oklab(1 0 0 / 0.1)
            head, tail = s.split('/', 1)
            alpha = float(re.findall(r'[\d.]+', tail)[0])
            s = head + ')'
        nums = [float(x) for x in re.findall(r'-?[\d.]+', s)]
        if s.startswith('oklch'):
            L, C, H = (nums[0] / 100 if nums[0] > 1 else nums[0]), nums[1], math.radians(nums[2])
            col = _oklab_to_rgb(L, C * math.cos(H), C * math.sin(H))
        elif s.startswith('oklab'):
            L = nums[0] / 100 if nums[0] > 1 else nums[0]
            col = _oklab_to_rgb(L, nums[1], nums[2])
        elif 'rgb' in s:
            col = [int(round(x)) for x in nums[:3]]
            if len(nums) > 3:
                alpha = nums[3]
        elif not nums:                     # transparent
            return tuple(over)
        else:
            raise ValueError('unparsed color: ' + css)
        if alpha <= 0:
            return tuple(over)
        if alpha >= 1:
            return tuple(col)
        return tuple(int(round(over[i] * (1 - alpha) + col[i] * alpha)) for i in range(3))

    with sync_playwright() as p:
        b = p.chromium.launch()

        # ── desktop 1280x900 ────────────────────────────────────────────
        ctx = b.new_context(viewport={'width': 1280, 'height': 900})
        ctx.add_cookies([{'name': 'srm_session', 'value': TOK, 'url': BASE}])
        page = ctx.new_page()
        page.goto(f'{BASE}/', wait_until='networkidle')
        page.wait_for_timeout(600)

        d = page.evaluate("""() => {
          const nav = document.querySelector('.navbar.hidden');
          // P3.1 route model: real <a href> nav links, active carries aria-current="page"
          // :not([hidden]) — a gated page ships as a hidden data-gated placeholder
          // that /api/nav arms after a first sign-in (PR #286); it is not a tab yet.
          const tabs = [...nav.querySelectorAll('nav a[data-tab]:not([hidden])')];
          const on = tabs.find(t => t.getAttribute('aria-current') === 'page');
          const off = tabs.find(t => t.getAttribute('aria-current') !== 'page');
          const end = [...nav.querySelector('.navbar-end').children];
          const sync = nav.querySelector('.sync-line');
          const refresh = nav.querySelector('[data-refresh]');
          const logo = nav.querySelector('img');
          return {
            start: nav.querySelector('.navbar-start').innerText,
            onBg: getComputedStyle(on).backgroundColor,
            offBg: getComputedStyle(off).backgroundColor,
            onTab: on.dataset.tab,
            logoSrc: logo.getAttribute('src'),
            logoRadius: getComputedStyle(logo).borderRadius,
            syncText: sync.textContent, syncDisplay: getComputedStyle(sync).display,
            syncTitle: sync.title,
            endOrder: end.map(c => c.tagName + (c.dataset && c.dataset.refresh ? ':refresh' : '')),
            overflow: document.documentElement.scrollWidth - window.innerWidth,
            gutter: parseFloat(getComputedStyle(document.querySelector('main')).paddingLeft),
            navTabs: tabs.map(t => t.dataset.tab),
            // The phone dock must not exist here. This is the check that was
            // missing: an ungated unlayered `display:flex` on the anchor outranked
            // the `lg:hidden` utility and parked the mobile dock over the desktop
            // page while every other desktop assertion still passed.
            dockAnchor: getComputedStyle(document.querySelector('.dock-sheet-anchor')).display,
            dockBox: (() => { const r = document.querySelector('.dock').getBoundingClientRect();
                              return {w: Math.round(r.width), h: Math.round(r.height)}; })()
          };
        }""")
        nav_bg = rgb(page.evaluate("() => getComputedStyle(document.querySelector('.navbar.hidden')).backgroundColor"))
        # NOTE: translucent fills must composite over the surface they sit on (nav_bg),
        check('desktop: navbar has no (netid) echo', f'({NETID})' not in d['start'], d['start'].replace('\n', ' '))
        check('desktop: chamfered wordmark SVG, no CSS rounding',
              d['logoSrc'].startswith('/static/onesrm-wordmark-chamfer.svg') and d['logoRadius'] == '0px',
              f"{d['logoSrc']} radius={d['logoRadius']}")
        r_on, r_off = contrast(rgb(d['onBg'], nav_bg), nav_bg), contrast(rgb(d['offBg'], nav_bg), nav_bg)
        check('desktop: selected tab tint vs navbar >= 1.15:1', r_on >= 1.15, f"{d['onTab']} = {d['onBg']} -> {r_on:.3f}:1")
        check('desktop: unselected tab stays flush with navbar', d['offBg'] in ('rgba(0, 0, 0, 0)', 'transparent'), f"{d['offBg']} -> {r_off:.3f}:1")
        # endOrder is [pill?, refresh, sync-caption]. The offline pill leads the
        # cluster and is hidden online, so drop exactly one leading SPAN before the
        # order assertion; a logout anchor or a second caption still fails.
        order = list(d['endOrder'])
        if order[:1] == ['SPAN'] and order.count('SPAN') == 2:
            order = order[1:]
        check('desktop: caption follows the refresh button in the DOM (no logout anchor — it lives in Settings now)',
              order == ['BUTTON', 'SPAN'], f"{d['endOrder']} -> {order}")
        check('desktop: fresh sync shows no caption', d['syncText'] == '' and d['syncDisplay'] == 'none',
              f"text={d['syncText']!r} display={d['syncDisplay']}")

        # caption formatting across every age bucket. W5.4: renderSyncLines() died with
        # dash.js; a quiet revalidate is what re-writes the caption now (refresh.ts).
        ages = [(900, '(15m ago)'), (7200, '(2h ago)'), (200000, '(2d ago)'), (0, 'Never synced'), (120, '')]
        got = []
        for age, want in ages:
            ts = 0 if age == 0 else int(__import__('time').time()) - age
            got.append(page.evaluate("""async (ts) => {
              const el = document.querySelector('.navbar.hidden .sync-line');
              el.dataset.ts = String(ts);
              window.__osrmSyncCaption();
              return {text: el.textContent, display: getComputedStyle(el).display, title: el.title !== ''};
            }""", ts) | {'want': want})
        check('desktop: caption format per age bucket',
              all(g['text'] == g['want'] for g in got) and got[-1]['display'] == 'none' and all(g['title'] for g in got),
              json.dumps([(g['want'], g['text']) for g in got]))

        geo = page.evaluate("""async () => {
          const nav = document.querySelector('.navbar.hidden');
          const sync = nav.querySelector('.sync-line'), refresh = nav.querySelector('[data-refresh]');
          sync.dataset.ts = String(Math.floor(Date.now() / 1000) - 900);
          window.__osrmSyncCaption();
          const sr = sync.getBoundingClientRect(), rr = refresh.getBoundingClientRect();
          return {visible: getComputedStyle(sync).display !== 'none',
                  gap: sr.x - rr.right, within: sr.right <= nav.getBoundingClientRect().right};
        }""")
        check('desktop: visible caption sits just right of the refresh button, in-bar',
              geo['visible'] and 0 <= geo['gap'] <= 16 and geo['within'], json.dumps(geo))
        page.reload(wait_until='networkidle')   # restore server-rendered state

        page.click('#tab-attendance-tab')
        # A soft swap (web/src/nav/softNav.ts) fires no load event, and the tint is a
        # background-color TRANSITION: 300 ms after the click it can still be mid-flight
        # (measured as prevBg oklab(1 0 0 / 0.0066) instead of transparent — the flake
        # this replaced). Wait for the route AND for the transition to land.
        page.wait_for_function(
            "() => location.pathname === '/attendance' && !!document.getElementById('tab-attendance')",
            timeout=10000)
        page.wait_for_function("""() => {
          const nav = document.querySelector('.navbar.hidden');
          const d = [...nav.querySelectorAll('nav a[data-tab]')].find(t => t.dataset.tab === 'dashboard');
          const bg = getComputedStyle(d).backgroundColor;
          return bg === 'rgba(0, 0, 0, 0)' || bg === 'transparent';
        }""", timeout=5000)
        moved = page.evaluate("""() => {
          const nav = document.querySelector('.navbar.hidden');
          // :not([hidden]) — a gated page ships as a hidden data-gated placeholder
          // that /api/nav arms after a first sign-in (PR #286); it is not a tab yet.
          const tabs = [...nav.querySelectorAll('nav a[data-tab]:not([hidden])')];
          const bg = t => getComputedStyle(t).backgroundColor;
          const on = tabs.find(t => t.getAttribute('aria-current') === 'page');
          return {path: location.pathname, on: on.dataset.tab, onBg: bg(on),
                  prevBg: bg(tabs.find(t => t.dataset.tab === 'dashboard'))};
        }""")
        check('desktop: tint follows the route you navigate to', moved['path'] == '/attendance'
              and moved['on'] == 'attendance'
              and moved['prevBg'] in ('rgba(0, 0, 0, 0)', 'transparent'), json.dumps(moved))
        # state must not be carried by color alone (WCAG 1.4.1): the selected route
        # also draws the same currentColor bar the mobile dock uses
        ind = page.evaluate("""() => {
          const nav = document.querySelector('.navbar.hidden');
          // :not([hidden]) — a gated page ships as a hidden data-gated placeholder
          // that /api/nav arms after a first sign-in (PR #286); it is not a tab yet.
          const tabs = [...nav.querySelectorAll('nav a[data-tab]:not([hidden])')];
          const style = t => { const cs = getComputedStyle(t, '::after');
            return {h: cs.height, bg: cs.backgroundColor, pos: cs.position,
                    w: cs.width, left: cs.left, right: cs.right}; };
          const on = tabs.find(t => t.getAttribute('aria-current') === 'page');
          const off = tabs.find(t => t.getAttribute('aria-current') !== 'page');
          return {on: style(on), off: style(off),
                  pillW: Math.round(on.getBoundingClientRect().width),
                  padW: on.clientWidth};   /* ::after offsets resolve against the PADDING box */
        }""")
        check('desktop: selected tab carries a non-color state bar (WCAG 1.4.1)',
              ind['on']['h'] == '2px' and ind['on']['bg'] not in ('rgba(0, 0, 0, 0)', 'transparent')
              and ind['off']['h'] in ('0px', 'auto', '') and ind['off']['bg'] in ('rgba(0, 0, 0, 0)', 'transparent'),
              json.dumps(ind))
        # the bar must span the pill minus its 8px insets: an undeclared width lets
        # daisyUI .dock-active:after{width:2.5rem} leak in (40px, lopsided 8/41)
        bar_w = float(ind['on']['w'].replace('px', ''))
        check('desktop: bar spans pill minus 8px insets (no dock-active width leak)',
              abs(bar_w - (ind['padW'] - 16)) <= 1
              and ind['on']['left'] == '8px' and ind['on']['right'] == '8px',
              f"bar={bar_w}px paddingBox={ind['padW']}px pill={ind['pillW']}px "
              f"left={ind['on']['left']} right={ind['on']['right']}")
        # marks is the only panel taller than the viewport; its scrollbar appearing
        # used to narrow the layout viewport and slide the whole navbar (DESIGN
        # §10.14). v1.32.0 replaced the reserved gutter (a dead 15px strip on every
        # page, phones included) with a self-hiding OVERLAY bar drawn over the
        # content, and pinned the navbars to the viewport edges — so the bar can
        # neither take layout width nor sit above the navbar, and one navW value
        # must hold across a marks round-trip.
        # P3.1: real routes — navbar width must hold across a marks round-trip.
        # marks is taller than the viewport; its overlay scrollbar appearing must
        # not resize/narrow the bar (DESIGN §10.14). Measure per real navigation.
        navw = []
        for rt in ['/', '/marks', '/']:
            page.goto(f'{BASE}{rt}', wait_until='networkidle')
            page.wait_for_timeout(400)
            navw.append(page.evaluate("""() => +[...document.querySelectorAll('.navbar')]
                .filter(n => getComputedStyle(n).display !== 'none')[0]
                .getBoundingClientRect().width.toFixed(1)"""))
        gutter_mode = page.evaluate("() => getComputedStyle(document.documentElement).scrollbarGutter")
        check('desktop: no reserved gutter + navbar width identical across a marks round-trip',
              gutter_mode == 'auto' and len(set(navw)) == 1,
              json.dumps({'gutter': gutter_mode, 'widths': navw}))
        page.goto(f'{BASE}/', wait_until='networkidle')
        page.wait_for_timeout(300)
        check('desktop: no horizontal overflow', d['overflow'] <= 0, str(d['overflow']))
        check('desktop: every page is in the navbar, and no phone dock leaks onto the page',
              d['navTabs'] == ['dashboard', 'timetable', 'marks', 'attendance', 'settings']
              and d['dockAnchor'] == 'none' and d['dockBox'] == {'w': 0, 'h': 0},
              f"{d['navTabs']} anchor={d['dockAnchor']} dock={d['dockBox']}")
        # DESIGN.md §5: uniform 15px edge — main and navbar share .edge-x, whose
        # left inset = max(15px, reserved scrollbar strip) (headless overlay
        # scrollbars reserve 0 -> 15px; see home.html style block)
        check('desktop: page gutter = 15px (lg column, matches navbar edge-x)',
              d['gutter'] == 15, f"gutter={d['gutter']}px")
        ctx.close()

        # ── mobile 393x851 ──────────────────────────────────────────────
        ctx = b.new_context(viewport={'width': 393, 'height': 851}, device_scale_factor=2)
        ctx.add_cookies([{'name': 'srm_session', 'value': TOK, 'url': BASE}])
        page = ctx.new_page()
        page.goto(f'{BASE}/', wait_until='networkidle')
        page.wait_for_timeout(600)
        m = page.evaluate("""() => {
          const nav = document.querySelector('.navbar.lg\\\\:hidden');
          const sync = nav.querySelector('.sync-line');
          const refresh = nav.querySelector('[data-refresh]');
          return {
            versionBadges: document.querySelectorAll('.version-badge').length,
            navText: nav.innerText,
            logoSrc: nav.querySelector('img').getAttribute('src'),
            logoRadius: getComputedStyle(nav.querySelector('img')).borderRadius,
            syncDisplay: getComputedStyle(sync).display,
            endOrder: [...nav.querySelector('.navbar-end').children].map(c => c.tagName),
            // Mobile shell (Tools dock): refresh is the FAR-LEFT control, the
            // wordmark is centred, settings is the FAR-RIGHT control — and
            // settings is the phone's ONLY route to that tab (no dock entry).
            // Both are icon-only: their name lives in aria-label, not in text.
            startOrder: [...nav.querySelector('.navbar-start').children].map(c => c.tagName),
            refreshLeftX: Math.round(nav.querySelector('[data-refresh]').getBoundingClientRect().x),
            logoBox: (() => { const r = nav.querySelector('img').getBoundingClientRect();
              return {x: Math.round(r.x), right: Math.round(r.right), w: Math.round(r.width)}; })(),
            gearBox: (() => { const r = nav.querySelector('.navbar-end [data-tab=settings]').getBoundingClientRect();
              return {x: Math.round(r.x), right: Math.round(r.right), w: Math.round(r.width)}; })(),
            gearText: nav.querySelector('.navbar-end [data-tab=settings]').textContent.trim(),
            gearLabel: nav.querySelector('.navbar-end [data-tab=settings]').getAttribute('aria-label'),
            refreshText: nav.querySelector('[data-refresh]').textContent.trim(),
            refreshLabel: nav.querySelector('[data-refresh]').getAttribute('aria-label'),
            navInnerRight: nav.getBoundingClientRect().right - parseFloat(getComputedStyle(nav).paddingRight),
            logoCentre: (() => { const r = nav.querySelector('img').getBoundingClientRect(); return Math.round((r.x + r.right) / 2 * 10) / 10; })(),
            navCentre: (() => { const r = nav.getBoundingClientRect(); return Math.round((r.x + r.right) / 2 * 10) / 10; })(),
            dockTabs: [...document.querySelectorAll('.dock [data-tab]')].map(x => x.dataset.tab),
            dockMoreSlot: !!document.getElementById('dock-more-btn'),
            dockButtons: document.querySelectorAll('.dock > *').length,
            overflow: document.documentElement.scrollWidth - window.innerWidth,
            // On failure the FAIL line must NAME the overflowing element (env
            // font-metric changes moved this by 8px on the Ubuntu 26 runner):
            // outermost elements whose right edge crosses the layout viewport.
            offenders: (() => {
              const iw = window.innerWidth, out = [];
              for (const el of document.querySelectorAll('body *')) {
                const r = el.getBoundingClientRect();
                if (r.width > 0 && r.right > iw + 0.5) {
                  const pr = el.parentElement ? el.parentElement.getBoundingClientRect() : null;
                  if (!pr || pr.right <= iw + 0.5) {
                    out.push(el.tagName + '.' + String(el.className).slice(0, 70) +
                             ' right=' + Math.round(r.right) + '/' + Math.round(iw) +
                             ' :: ' + (el.textContent || '').trim().replace(/\\s+/g, ' ').slice(0, 50));
                  }
                }
              }
              return out.slice(0, 12);
            })(),
            gutter: parseFloat(getComputedStyle(document.querySelector('main')).paddingLeft),
            cardX: (() => { const p = document.getElementById('tab-dashboard');
              const f = [...p.children].find(e => e.getBoundingClientRect().width > 0);
              return f ? f.getBoundingClientRect().x : null; })(),
            navContentX: nav.getBoundingClientRect().x + parseFloat(getComputedStyle(nav).paddingLeft)
          };
        }""")
        check('mobile: no version badge in the navbar',
              m['versionBadges'] == 0 and f'v{VERSION}' not in m['navText'] and VERSION not in m['navText'],
              f"badges={m['versionBadges']} text={m['navText']!r}")
        check('mobile: chamfered wordmark SVG, no CSS rounding',
              m['logoSrc'].startswith('/static/onesrm-wordmark-chamfer.svg') and m['logoRadius'] == '0px',
              f"{m['logoSrc']} radius={m['logoRadius']}")
        check('mobile: caption sits after refresh in navbar-start (sync reads left), hidden when fresh, no logout anchor',
              m['startOrder'] == ['BUTTON', 'SPAN'] and m['syncDisplay'] == 'none' and 'Logout' not in m['navText'],
              f"{m['startOrder']} display={m['syncDisplay']}")
        # The mobile bar has room for exactly one label — the wordmark. Both icon
        # controls must therefore be name-carrying but text-free (aria-label only,
        # WCAG 4.1.2; a bare gear would announce nothing).
        check('mobile: refresh far LEFT of the wordmark, icon-only with aria-label',
              m['refreshLeftX'] <= 10 and m['refreshLeftX'] < m['logoBox']['x']
              and m['refreshText'] == '' and m['refreshLabel'] == 'Refresh',
              f"refreshX={m['refreshLeftX']} logoX={m['logoBox']['x']} text={m['refreshText']!r} label={m['refreshLabel']!r}")
        check('mobile: settings far RIGHT of the wordmark, icon-only with aria-label',
              m['gearBox']['right'] >= m['navInnerRight'] - 1 and m['gearBox']['x'] > m['logoBox']['right']
              and m['gearText'] == '' and m['gearLabel'] == 'Settings',
              f"gearRight={m['gearBox']['right']} innerRight={m['navInnerRight']} gearX={m['gearBox']['x']} logoRight={m['logoBox']['right']} text={m['gearText']!r} label={m['gearLabel']!r}")
        check('mobile: wordmark centred in the bar (both icon controls sit outside it)',
              abs(m['logoCentre'] - m['navCentre']) <= 1,
              f"logoCentre={m['logoCentre']} navCentre={m['navCentre']}")
        # Five slots, and the middle one is More. The four daily pages keep their
        # one-tap slot; everything else opens in the More sheet, so Settings is no
        # longer a dock entry (it is a sheet row + the navbar gear).
        check('mobile: dock is exactly Dashboard/Timetable/More/Marks/Attendance',
              m['dockTabs'] == ['dashboard', 'timetable', 'marks', 'attendance']
              and m['dockMoreSlot'] and m['dockButtons'] == 5,
              f"{m['dockTabs']} more={m['dockMoreSlot']} buttons={m['dockButtons']}")

        # ── The More sheet: closed by default, grows up, rows reachable ────────
        page.click('#dock-more-btn')
        page.wait_for_timeout(450)          # --t-sheet is 320ms
        sh = page.evaluate("""() => {
          const sheet = document.getElementById('dock-more-sheet');
          const btn = document.getElementById('dock-more-btn');
          const dock = document.querySelector('.dock');
          const r = sheet.getBoundingClientRect(), dr = dock.getBoundingClientRect();
          return {
            open: sheet.hasAttribute('data-open'),
            expanded: btn.getAttribute('aria-expanded'),
            height: Math.round(r.height),
            // grows UP: the sheet's bottom edge meets the bar's top edge, so the
            // sheet paints above the bar and never below the viewport.
            sheetBottom: Math.round(r.bottom),
            dockTop: Math.round(dr.top),
            sheetTop: Math.round(r.top),
            viewportH: window.innerHeight,
            // Only the rows a user can SEE. A gated page ships as a data-gated +
            // hidden placeholder so /api/nav can arm it after a first sign-in
            // without a reload (PR #286); it is not a tappable row until then.
            rows: [...sheet.querySelectorAll('a:not([hidden])')].length,
            rowLabels: [...sheet.querySelectorAll('a:not([hidden]) .dock-tile-label')].map(x => x.textContent.trim()),
            tiles: sheet.querySelectorAll('.dock-tile:not([hidden])').length,
            cols: getComputedStyle(sheet.firstElementChild).gridTemplateColumns.split(' ').length,
            // The expansion must ANIMATE. A jump still passes a height check, so
            // assert the transition itself is wired to grid-template-rows.
            dur: getComputedStyle(sheet).transitionDuration,
            animProp: getComputedStyle(sheet).transitionProperty,
            inert: sheet.firstElementChild.hasAttribute('inert'),
            visible: getComputedStyle(sheet).visibility
          };
        }""")
        check('mobile: More grows the dock up out of the bar (bottom edge meets the bar top)',
              sh['open'] and sh['height'] >= 58
              and abs(sh['sheetBottom'] - sh['dockTop']) <= 1
              and sh['sheetTop'] < sh['dockTop'] and sh['sheetTop'] >= 0
              and sh['visible'] == 'visible',
              f"h={sh['height']} rows={sh['rows']} sheetTop={sh['sheetTop']} sheetBottom={sh['sheetBottom']} dockTop={sh['dockTop']} vis={sh['visible']}")
        check('mobile: the expansion is a transition on grid-template-rows, not a jump',
              'grid-template-rows' in sh['animProp'] and sh['dur'].startswith('0.32'),
              f"property={sh['animProp']} duration={sh['dur']}")
        check('mobile: More sets aria-expanded=true and un-inerts the expansion',
              sh['expanded'] == 'true' and not sh['inert'],
              f"expanded={sh['expanded']} inert={sh['inert']}")
        check('mobile: the expansion is dock tiles (3 per row), one per remaining page + Settings',
              sh['tiles'] == sh['rows'] and sh['cols'] == 3 and sh['rows'] >= 1
              and 'Settings' in sh['rowLabels'] and 'More' not in sh['rowLabels'],
              f"tiles={sh['tiles']} cols={sh['cols']} {sh['rowLabels']}")

        # A row tap must navigate AND leave the sheet closed behind the new route.
        first_row = sh['rowLabels'][0]
        page.click('#dock-more-sheet a:not([hidden])')
        page.wait_for_load_state('networkidle')
        page.wait_for_timeout(300)
        after = page.evaluate("""() => ({
          path: location.pathname,
          open: document.getElementById('dock-more-sheet').hasAttribute('data-open'),
          expanded: document.getElementById('dock-more-btn').getAttribute('aria-expanded')
        })""")
        check('mobile: a More row navigates and the sheet closes on the way out',
              after['path'] != '/' and not after['open'] and after['expanded'] == 'false',
              f"{first_row} -> {json.dumps(after)}")

        # Escape closes (keyboard exit) — reopen first.
        page.click('#dock-more-btn')
        page.wait_for_timeout(400)
        page.keyboard.press('Escape')
        page.wait_for_timeout(400)
        esc = page.evaluate("""() => ({
          open: document.getElementById('dock-more-sheet').hasAttribute('data-open'),
          expanded: document.getElementById('dock-more-btn').getAttribute('aria-expanded'),
          h: Math.round(document.getElementById('dock-more-sheet').getBoundingClientRect().height),
          // what is actually PAINTED: the inner grid item's height. The sheet
          // itself keeps a 1px border + the inner's padding even at 0fr — that
          // strip is invisible (visibility:hidden), so height alone is the wrong
          // signal. Zero inner height is what "collapsed" really means.
          inner: Math.round(document.getElementById('dock-more-sheet').firstElementChild.getBoundingClientRect().height),
          vis: getComputedStyle(document.getElementById('dock-more-sheet')).visibility
        })""")
        check('mobile: Escape closes the More sheet to nothing visible',
              not esc['open'] and esc['expanded'] == 'false'
              and esc['inner'] == 0 and esc['vis'] == 'hidden',
              json.dumps(esc))
        page.click('.navbar-end [data-tab=settings]')
        page.wait_for_load_state('networkidle')
        page.wait_for_timeout(300)
        st = page.evaluate("""() => ({
            path: location.pathname,
            settingsPresent: !!document.getElementById('tab-settings'),
            dashboardPresent: !!document.getElementById('tab-dashboard'),
            gearCurrent: document.querySelector('.navbar-end [data-tab=settings]').getAttribute('aria-current'),
            gearActive: document.querySelector('.navbar-end [data-tab=settings]').classList.contains('dock-active')
          })""")
        check('mobile: settings gear is the only route to Settings and it navigates',
              st['path'] == '/settings' and st['settingsPresent'] and not st['dashboardPresent']
              and st['gearCurrent'] == 'page',
              json.dumps(st))
        # Settings is reachable twice on a phone: the navbar gear and a More row.
        # It is NOT a dock slot any more — the middle slot is More.
        gear = page.evaluate("() => ({inSheet: !!document.querySelector('#dock-more-sheet a[data-tab=settings]'), inDock: !!document.querySelector('.dock a[data-tab=settings]')})")
        check('mobile: Settings has two routes (navbar gear + More row), not a dock slot',
              gear['inSheet'] and not gear['inDock'],
              json.dumps(gear))
        back = page.evaluate("""() => ({
            path: location.pathname,
            gearCurrent: document.querySelector('.navbar-end [data-tab=settings]').getAttribute('aria-current'),
            overflow: document.documentElement.scrollWidth - window.innerWidth
          })""")
        check('mobile: /settings route keeps the gear marked current (aria-current=page)',
              back['path'] == '/settings' and back['gearCurrent'] == 'page' and back['overflow'] <= 0,
              json.dumps(back))
        # A visible caption grows the left cell; it must not push the wordmark off
        # centre or the settings gear off the right edge (the widest caption is
        # '(3d ago)' — pin the stale state, not just the fresh one).
        stale = page.evaluate("""async () => {
            const nav = document.querySelector('.navbar.lg\\\\:hidden');
            const el = nav.querySelector('.sync-line');
            el.dataset.ts = String(Math.floor(Date.now() / 1000) - 86400 * 3);
            window.__osrmSyncCaption();
            const lg = nav.querySelector('img').getBoundingClientRect();
            const n = nav.getBoundingClientRect();
            const gear = nav.querySelector('.navbar-end [data-tab=settings]').getBoundingClientRect();
            return {caption: el.textContent, display: getComputedStyle(el).display,
                    logoCentre: Math.round((lg.x + lg.right) / 2 * 10) / 10,
                    navCentre: Math.round((n.x + n.right) / 2 * 10) / 10,
                    gearRight: Math.round(gear.right), innerRight: Math.round(n.right - parseFloat(getComputedStyle(nav).paddingRight)),
                    overflow: document.documentElement.scrollWidth - window.innerWidth};
        }""")
        check('mobile: a visible sync caption does not un-centre the wordmark or move the gear',
              stale['display'] == 'block' and stale['caption'] == '(3d ago)'
              and abs(stale['logoCentre'] - stale['navCentre']) <= 1
              and stale['gearRight'] >= stale['innerRight'] - 1 and stale['overflow'] <= 0,
              json.dumps(stale))
        page.reload(wait_until='networkidle')
        page.wait_for_timeout(400)
        check('mobile: no horizontal overflow', m['overflow'] <= 0,
              str(m['overflow']) + ' offenders=' + str(m['offenders']))
        # DESIGN.md §5: 8px below lg (matches the mobile navbar's own 8px content
        # padding, so the column aligns) — never px-0, never the old 16px
        check('mobile: page gutter = 8px and column aligns with navbar content edge',
              m['gutter'] == 8 and m['cardX'] == m['navContentX'] == 8,
              f"gutter={m['gutter']} cardX={m['cardX']} navContentX={m['navContentX']}")
        b.close()

    fails = [r for r in results if not r[1]]
    print(f"\n{len(results)-len(fails)}/{len(results)} PASS")


@pytest.fixture(scope="module")
def flow(shared):
    _RESULTS.clear()
    _run_navbar(shared)
    return list(_RESULTS)


@pytest.mark.parametrize("check_site", [143, 144, 148, 149, 156, 158, 173, 186, 214, 233, 240, 263, 268, 269, 276, 343, 346, 349, 355, 359, 363, 369, 407, 413, 416, 419, 434, 454, 468, 475, 483, 503, 510, 514], ids=lambda n: f"line-{n}")
def test_recorded_check(flow, check_site):
    rows = [r for r in flow if r[0] == check_site]
    assert rows, f"no runtime check recorded for source line {check_site}"
    failed = [r for r in rows if not r[2]]
    assert not failed, f"{len(rows)-len(failed)}/{len(rows)} checks passed at line {check_site}: " + \
        "; ".join(f"{r[1]}: {r[3]}" for r in failed)
