"""faculty fetch suite — the RSC parser and the October dump seed.

Offline by construction: `urllib.request.urlopen` is booby-trapped before any
check runs, so a test that went to the network would fail instead of pass
silently. The seed check skips when the dumps are absent (CI has none).

Contract (app/faculty/fetch.py):
  * the payload arrives chunked and JS-escaped once; a naive bracket find
    breaks on "]" inside a name, so slice_json counts depth outside strings
  * a missing key is FetchError, never a silent empty list
  * the seed merge is list -> profiles -> dataset, one row per person
Runner style: check(name, fn) + dynamic TOTAL (test_healthz).
"""
import os
import sys
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))

import faculty_fixtures  # noqa: E402

FACULTY_DUMPS = faculty_fixtures.srmup_dumps()

from app.faculty import fetch  # noqa: E402
from app.faculty.contract import normalize_record  # noqa: E402

FAILS = []
TOTAL = [0]

SEED = FACULTY_DUMPS
PAYLOAD = '{"initialFaculty":[{"name":"Dr. A ] B"}]}'


def check(name, fn):
    TOTAL[0] += 1
    try:
        fn()
        print(f"  ok  {name}")
    except AssertionError as e:
        FAILS.append(name)
        print(f"FAIL  {name}: {e}")
    except Exception as e:
        FAILS.append(name)
        print(f"FAIL  {name}: raised {type(e).__name__}: {e}")


def _no_network(*a, **k):
    raise AssertionError("the faculty suite attempted a network call")


# Installed before any check: every test below must pass with the machine offline.
urllib.request.urlopen = _no_network


def _chunk(text):
    """One flight-payload script tag, with the JS escaping the site applies."""
    return '<script>self.__next_f.push([1,"%s"])</script>' % text.replace("\\", "\\\\").replace('"', '\\"')


def t_rsc_and_bracket_string():
    html = "<div>" + _chunk(PAYLOAD[:24]) + _chunk(PAYLOAD[24:]) + "</div>"
    blob = fetch.rsc_blob(html)
    assert blob == PAYLOAD, f"joined chunks must decode back to the payload: {blob!r}"
    rows = fetch.slice_json(blob, "initialFaculty")
    assert rows == [{"name": "Dr. A ] B"}], rows


def t_missing_key():
    try:
        fetch.slice_json('{"profile":{"name":"x"}}', "initialFaculty")
    except fetch.FetchError:
        return
    raise AssertionError("a missing key must raise FetchError")


def t_normalize_record():
    rec = normalize_record({"slug": "abhilash", "employee_id": "602212", "name": "Dr. ABHILASH",
                            "contact": "+91 79068 49434", "official_email": "AbhilasV@SRMIST.EDU.IN"}, "seed")
    assert rec["phone"] == "7906849434", rec["phone"]
    assert rec["official_email"] == "abhilasv@srmist.edu.in", rec["official_email"]
    assert rec["slug"] == "abhilash", rec["slug"]
    recovered = normalize_record({"name": "Dr. Arindam Chaudhuri",
                                  "__url": "https://www.srmup.in/faculty/arindamc1"}, "seed")
    assert recovered["slug"] == "arindamc1", recovered["slug"]


def t_seed_records():
    recs = fetch.seed_records(SEED)
    # The invariants, not the harvest size: this suite runs against the real
    # October dumps locally and a synthetic directory on CI, and a count pin
    # made it pass on one machine and fail on the runner.
    assert len(recs) >= 100, f"expected a real directory, got {len(recs)}"
    unnamed = [r for r in recs if not r.get("name")]
    assert not unnamed, f"{len(unnamed)} seed rows have no name"
    phones = [normalize_record(r)["phone"] for r in recs]
    dialable = sum(1 for p in phones if len(p) == 10)
    assert dialable >= len(recs) * 0.95, \
        f"only {dialable}/{len(recs)} seed rows normalise to a 10-digit phone"
    keyless = [r["name"] for r in recs if not (r.get("employee_id") or r.get("slug"))]
    assert not keyless, f"no identity to merge on: {keyless}"


def t_offline_by_construction():
    assert fetch.urllib.request.urlopen is _no_network, \
        "fetch.py must resolve urlopen through its module so the trap covers it"


CHECKS = [
    ("rsc_blob joins chunks; slice_json survives ']' inside a string", t_rsc_and_bracket_string),
    ("slice_json raises FetchError when the key is absent", t_missing_key),
    ("normalize_record: 10-digit phone, lowercase email, recovered slug", t_normalize_record),
    ("seed_records: a real directory, each named, >95% phoned, all with a key", t_seed_records),
    ("suite runs offline by construction (urlopen trapped)", t_offline_by_construction),
]
if not os.path.isdir(SEED):
    print(f"  SKIP seed_records: no dumps at {SEED}")
    CHECKS = [c for c in CHECKS if c[1] is not t_seed_records]

for name, fn in CHECKS:
    check(name, fn)

print(f"\n{TOTAL[0] - len(FAILS)}/{TOTAL[0]} passed")
if FAILS:
    print("FAILED:", ", ".join(FAILS))
    sys.exit(1)
print("ok  faculty parse suite")
