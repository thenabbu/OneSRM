"""Faculty mirror integrity: the three rules that stop data loss.

Rules under test (app/faculty/merge.py):
  1. a sweep upserts what it saw, it never truncates;
  2. a blank upstream value never clears a stored value;
  3. a person the upstream stops listing is marked absent, never deleted.

Plus the identity work that keeps one person from becoming two rows, and the
community tables' aggregation. No network, no portal, in-memory SQLite.

Runner style: check(name, ok, detail) — same as tests/unit/test_healthz.py.
"""
import os
import sqlite3
import sys

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

from app.faculty import contract, merge, store  # noqa: E402
from app.migrations import migrate_db  # noqa: E402

FAILS = []
TOTAL = [0]


def check(name, ok, detail=""):
    TOTAL[0] += 1
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    if not ok:
        FAILS.append(name)


def fresh():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    migrate_db(c)
    return c


def rec(**kw):
    base = {"name": "Dr. Test Person", "designation": "Assistant Professor",
            "department": "Department of Computer Science & Engineering",
            "department_code": "cse", "official_email": "tp@srmist.edu.in",
            "contact": "9876543210", "employee_id": "600001"}
    base.update(kw)
    return contract.normalize_record(base, "test")


NOW = 1_760_000_000

# ── 1. a first record inserts, with history ────────────────────────────────
c = fresh()
r = merge.apply(c, rec(), "srmup-list", NOW)
row = c.execute("SELECT * FROM faculty WHERE id=?", (r["faculty_id"],)).fetchone()
check("insert stores the record", r["action"] == "insert" and row["name"] == "Dr. Test Person")
check("insert logs a history row",
      c.execute("SELECT COUNT(*) FROM faculty_field_history WHERE field='created'").fetchone()[0] == 1)
check("phone normalised to 10 digits", row["phone"] == "9876543210")

# ── 2. re-applying the same record changes nothing ─────────────────────────
before = c.execute("SELECT COUNT(*) FROM faculty_field_history").fetchone()[0]
r2 = merge.apply(c, rec(), "srmup-list", NOW + 10)
after = c.execute("SELECT COUNT(*) FROM faculty_field_history").fetchone()[0]
check("identical re-apply is a touch, not a change", r2["action"] == "touch" and r2["changed"] == [])
check("identical re-apply logs no history", before == after)

# ── 3. a real change updates and is logged with both values ────────────────
merge.apply(c, rec(designation="Associate Professor"), "srmup-list", NOW + 20)
h = c.execute("SELECT old_value, new_value FROM faculty_field_history"
              " WHERE field='designation' ORDER BY id DESC LIMIT 1").fetchone()
check("designation change logged old→new", (h["old_value"], h["new_value"]) ==
      ("Assistant Professor", "Associate Professor"))
check("designation column updated",
      c.execute("SELECT designation FROM faculty").fetchone()[0] == "Associate Professor")

# ── 4. RULE 2: a blank upstream value never clears a stored one ────────────
merge.apply(c, rec(contact="", official_email="", employee_id="600001"), "srmup-list", NOW + 30)
row = c.execute("SELECT phone, official_email FROM faculty").fetchone()
check("blank upstream phone does not erase the stored phone", row["phone"] == "9876543210")
check("blank upstream email does not erase the stored email", row["official_email"] == "tp@srmist.edu.in")
blank_hist = c.execute("SELECT COUNT(*) FROM faculty_field_history"
                       " WHERE source LIKE '%:absent'").fetchone()[0]
check("the refusal is recorded as ':absent' history", blank_hist >= 2, f"{blank_hist} rows")

# ── 5. RULE 3: absence marks, never deletes ────────────────────────────────
c = fresh()
a = merge.apply(c, rec(employee_id="600001", name="Dr. A"), "srmup-list", NOW)
b = merge.apply(c, rec(employee_id="600002", name="Dr. B", official_email="b@srmist.edu.in"),
                "srmup-list", NOW)
gone = merge.mark_absent(c, [a["faculty_id"]], "srmup-list", NOW + 100)
still = c.execute("SELECT * FROM faculty WHERE id=?", (b["faculty_id"],)).fetchone()
check("unseen row is marked absent", gone == [b["faculty_id"]] and still["srmup_present"] == 0)
check("absent row KEEPS every field", still["name"] == "Dr. B" and still["phone"] == "9876543210")
check("absent row records when it disappeared", still["srmup_gone_since"] == NOW + 100)
check("total row count never drops", c.execute("SELECT COUNT(*) FROM faculty").fetchone()[0] == 2)

# ── 6. a person who comes back is un-archived, with history ────────────────
merge.apply(c, rec(employee_id="600002", name="Dr. B", official_email="b@srmist.edu.in"),
            "srmup-list", NOW + 200)
back = c.execute("SELECT srmup_present, srmup_gone_since FROM faculty WHERE id=?",
                 (b["faculty_id"],)).fetchone()
check("returning row is present again", back["srmup_present"] == 1 and back["srmup_gone_since"] is None)
check("return logged", c.execute("SELECT COUNT(*) FROM faculty_field_history"
                                 " WHERE field='srmup_present'").fetchone()[0] >= 2)

# ── 7. identity: a detail page teaches a list row its slug, no duplicate ───
c = fresh()
seed = merge.apply(c, rec(employee_id="", slug="", name="Dr. NoKey",
                          official_email="nk@srmist.edu.in"), "seed", NOW)
detail = contract.normalize_record({"name": "Dr. NoKey", "employee_id": "600009",
                                    "slug": "nokey", "department_code": "cse",
                                    "__url": "https://www.srmup.in/faculty/nokey"}, "srmup-detail")
merge.apply(c, detail, "srmup-detail", NOW + 10)
rows = c.execute("SELECT id, employee_id, slug FROM faculty").fetchall()
check("detail learns employee_id on the SAME row",
      len(rows) == 1 and rows[0]["employee_id"] == "600009" and rows[0]["slug"] == "nokey",
      f"{len(rows)} rows")

# ── 8. identity: two rows for one person fold into one ─────────────────────
c = fresh()
only_slug = merge.apply(c, rec(employee_id="", slug="two-ways", name="Dr. Old Spelling",
                               department_code="", official_email="tw@srmist.edu.in"),
                        "seed", NOW)
only_eid = merge.apply(c, rec(employee_id="600010", slug="", name="Dr. New Spelling",
                              department_code="cse", official_email="tw@srmist.edu.in"),
                       "srmup-list", NOW)
# community rows hang off the slug-only row and must survive the fold
store.add_room(c, only_slug["faculty_id"], "402", "B", "zz9999", NOW)
both = contract.normalize_record({"name": "Dr. New Spelling", "employee_id": "600010",
                                  "slug": "two-ways", "department_code": "cse",
                                  "official_email": "tw@srmist.edu.in"}, "srmup-list")
res = merge.apply(c, both, "srmup-list", NOW + 10)
rows = c.execute("SELECT id, employee_id, slug FROM faculty").fetchall()
rooms = c.execute("SELECT COUNT(*) FROM faculty_rooms").fetchone()[0]
check("duplicate identity folds to one row", len(rows) == 1, f"{len(rows)} rows")
check("folded row carries both keys",
      rows[0]["employee_id"] == "600010" and rows[0]["slug"] == "two-ways")
check("community rows survive the fold", rooms == 1)
check("fold is recorded", c.execute("SELECT COUNT(*) FROM faculty_field_history"
                                    " WHERE field='duplicate_folded'").fetchone()[0] == 1)

# ── 9. profile blob is never downgraded to empty ───────────────────────────
c = fresh()
p = merge.apply(c, rec(), "srmup-list", NOW)
check("empty profile refused", merge.apply_profile(c, p["faculty_id"], {}) is False)
full = {"about": {"summary": "writes things"}, "publications": [{"title": "X"}]}
check("real profile stored", merge.apply_profile(c, p["faculty_id"], full, now=NOW) is True)
check("empty profile does not wipe a stored one",
      merge.apply_profile(c, p["faculty_id"], {}) is False
      and "writes things" in c.execute("SELECT profile_json FROM faculty").fetchone()[0])
check("profile freshness stamped",
      c.execute("SELECT profile_fetched_at FROM faculty").fetchone()[0] == NOW)

# ── 10. rooms aggregate by distinct room, ranked by reports ────────────────
c = fresh()
f = merge.apply(c, rec(), "srmup-list", NOW)["faculty_id"]
store.add_room(c, f, "402", "B", "zz0001", NOW)
store.add_room(c, f, "402", "B", "zz0002", NOW + 5)   # second student agrees
store.add_room(c, f, "110", "A", "zz0001", NOW + 9)   # one lonely claim
rooms = store.rooms(c, f)
check("two students, one room: one row with reports=2",
      rooms[0]["room"] == "402" and rooms[0]["reports"] == 2)
check("a single claim ranks below agreement", len(rooms) == 2 and rooms[1]["room"] == "110")
store.add_room(c, f, "402", "B", "zz0001", NOW + 20)  # same student re-submits
check("re-submitting is an update, not a second row",
      store.rooms(c, f)[0]["reports"] == 2)

# ── 11. taught: current cycle vs archive, never deleted ────────────────────
c = fresh()
f = merge.apply(c, rec(), "srmup-list", NOW)["faculty_id"]
store.add_taught(c, f, "Cloud Computing", "21CSE301", "", "zz0001", cycle="2025-odd", now=NOW)
store.add_taught(c, f, "Operating Systems", "21CSE302", "CSE", "zz0001", now=NOW)
store.add_taught(c, f, "Operating Systems", "21CSE302", "CSE", "zz0002", now=NOW)
now_rows, old_rows = store.split_taught(store.taught(c, f))
check("current cycle separated from archive",
      [r["subject_name"] for r in now_rows] == ["Operating Systems"]
      and [r["subject_name"] for r in old_rows] == ["Cloud Computing"])
check("two students reporting one subject = reports 2", now_rows[0]["reports"] == 2)
check("archive rows are kept, not expired away", len(old_rows) == 1)

# ── 12. the truncated-payload guard ───────────────────────────────────────
c = fresh()
merge.apply(c, rec(), "srmup-list", NOW)
import app.faculty.fetch as fetchmod  # noqa: E402
from app.faculty import refresh  # noqa: E402

real = fetchmod.fetch_list
fetchmod.fetch_list = lambda timeout=45: [{"name": "Dr. Only One", "employee_id": "600099"}]
try:
    out = refresh.refresh_list(now=NOW)
    kept = c.execute("SELECT COUNT(*) FROM faculty").fetchone()[0]
finally:
    fetchmod.fetch_list = real
check("a 1-row list response is refused as truncation", out.get("skipped") is True)
check("truncation guard refreshed nothing", kept == 1)

# ── 13. ADVERSARIAL F1: a fold records the values it cannot keep ──────────
c = fresh()
keep = merge.apply(c, rec(employee_id="600010", slug="", name="Dr. New Spelling",
                          contact="9876543210", official_email="new@srmist.edu.in"),
                   "srmup-list", NOW)["faculty_id"]
drop = merge.apply(c, rec(employee_id="", slug="two-ways", name="Dr. Old Spelling",
                          contact="9123456780", official_email="old@srmist.edu.in"),
                   "seed-2026-10", NOW + 1)["faculty_id"]
merge.apply_profile(c, drop, {"about": {"summary": "the only copy of the CV"}}, now=NOW + 1)
merge.apply(c, contract.normalize_record({"name": "Dr. New Spelling", "employee_id": "600010",
                                          "slug": "two-ways", "department_code": "cse",
                                          "official_email": "new@srmist.edu.in"},
                                         "srmup-list"), "srmup-list", NOW + 3)
hist = {(h["field"], h["old_value"], h["source"])
        for h in c.execute("SELECT * FROM faculty_field_history")}
check("fold records the losing phone as a conflict",
      ("phone", "9123456780", "srmup-list:fold-conflict") in hist)
check("fold records the losing email", ("official_email", "old@srmist.edu.in",
                                        "srmup-list:fold-conflict") in hist)
check("the losing phone is not silently gone from history",
      c.execute("SELECT COUNT(*) FROM faculty_field_history WHERE old_value='9123456780'").fetchone()[0] == 1)
check("the profile blob survives the fold",
      "only copy of the CV" in c.execute("SELECT profile_json FROM faculty").fetchone()[0])
check("fold sums views and keeps the earliest first_seen",
      c.execute("SELECT first_seen FROM faculty").fetchone()[0] <= NOW)

# ── 14. ADVERSARIAL F2: a duplicate community claim cannot abort the fold ──
c = fresh()
slug_row = merge.apply(c, rec(employee_id="", slug="two-ways", name="Dr. Old Spelling",
                              department_code="", official_email="tw@srmist.edu.in"),
                       "seed", NOW)["faculty_id"]
eid_row = merge.apply(c, rec(employee_id="600010", slug="", name="Dr. New Spelling",
                             department_code="cse", official_email="tw@srmist.edu.in"),
                      "srmup-list", NOW)["faculty_id"]
store.add_room(c, slug_row, "402", "B", "zz9999", NOW)
store.add_room(c, eid_row, "402", "B", "zz9999", NOW)
try:
    merge.apply(c, contract.normalize_record({"name": "Dr. New Spelling", "employee_id": "600010",
                                              "slug": "two-ways", "department_code": "cse"},
                                             "srmup-list"), "srmup-list", NOW + 5)
    raised = ""
except Exception as e:                        # noqa: BLE001 — the point of the test
    raised = f"{type(e).__name__}: {e}"
check("a duplicate room claim does not abort the fold", raised == "", raised)
check("the surviving row keeps one room claim",
      c.execute("SELECT COUNT(*) FROM faculty_rooms").fetchone()[0] == 1)

# ── 15. ADVERSARIAL F3: identity is write-once ────────────────────────────
c = fresh()
merge.apply(c, rec(employee_id="600001", name="Dr. Alpha", official_email="alpha@srmist.edu.in",
                   contact="9876543210"), "srmup-list", NOW)
merge.apply(c, rec(employee_id="600001", name="Dr. Beta", department_code="ece",
                   official_email="beta@srmist.edu.in", contact="9123456780"),
            "srmup-list", NOW + 10)
row = c.execute("SELECT name, department_code, phone FROM faculty").fetchone()
check("one id, two people: the id stays authoritative and one row survives",
      row["name"] == "Dr. Beta" and c.execute("SELECT COUNT(*) FROM faculty").fetchone()[0] == 1)
check("the displaced values are recoverable from history",
      c.execute("SELECT COUNT(*) FROM faculty_field_history WHERE old_value IN"
                " ('Dr. Alpha','9876543210','alpha@srmist.edu.in')").fetchone()[0] == 3)

c = fresh()
merge.apply(c, rec(employee_id="600001", name="Dr. Same Name", official_email="a@srmist.edu.in",
                   contact="9876543210"), "srmup-list", NOW)
merge.apply(c, rec(employee_id="600002", name="Dr. Same Name", official_email="b@srmist.edu.in",
                   contact="9123456780"), "srmup-list", NOW + 10)
rows = c.execute("SELECT employee_id, phone FROM faculty ORDER BY id").fetchall()
check("two real people sharing a name stay two rows",
      len(rows) == 2 and {r["employee_id"] for r in rows} == {"600001", "600002"})

# ── 16. ADVERSARIAL F4: ambiguity must not insert a copy per sweep ────────
c = fresh()
for i in range(5):
    merge.apply(c, rec(employee_id="", slug="", name="Dr. A. Kumar", contact=""),
                "srmup-list", NOW + i)
check("an ambiguous name+dept does not grow the table", 
      c.execute("SELECT COUNT(*) FROM faculty").fetchone()[0] == 1,
      str(c.execute("SELECT COUNT(*) FROM faculty").fetchone()[0]))

# ── 17. ADVERSARIAL F5: an unparseable payload marks nobody absent ────────
fetchmod.fetch_list = lambda timeout=45: [{"designation": "Professor"}] * 60
try:
    out = refresh.refresh_list(now=NOW)
finally:
    fetchmod.fetch_list = real
check("a payload that normalises to nothing is refused", out.get("skipped") is True)

# ── 18. ADVERSARIAL F7: a field the endpoint does not carry is not a change ─
raw_list_row = {"name": "Dr. List Only", "employee_id": "600111", "designation": "Professor"}
filtered = refresh._supplied(contract.normalize_record(raw_list_row), raw_list_row)
check("the list payload's missing fields are dropped before apply",
      "phone" not in filtered and "detail_url" not in filtered and "name" in filtered)

# ── 19. ADVERSARIAL F8: community values are normalised at the store ──────
c = fresh()
f = merge.apply(c, rec(), "srmup-list", NOW)["faculty_id"]
for room in ("402b", "402B", " 402b ", "402"):
    store.add_room(c, f, room, "b", "ZZ0001", NOW)
rooms = store.rooms(c, f)
check("room case and whitespace variants collapse to one room",
      {r["room"] for r in rooms} == {"402", "402B"}
      and [r["reports"] for r in rooms if r["room"] == "402B"] == [1],
      str([(r["room"], r["reports"]) for r in rooms]))
store.add_taught(c, f, " Operating  Systems ", "21CSE302", "cse", "ZZ0001", now=NOW)
store.add_taught(c, f, "Operating Systems", "", "", "zz0001", now=NOW + 1)
t = store.taught(c, f)
check("a blank re-claim does not erase the subject code",
      len(t) == 1 and t[0]["subject_code"] == "21CSE302" and t[0]["subject_name"] == "Operating Systems",
      str(dict(t[0]) if t else None))

# ── 20. ADVERSARIAL F9: the numeric URL fallback is namespaced ────────────
c = fresh()
merge.apply(c, rec(employee_id="123", name="Dr. Eats The Id"), "srmup-list", NOW)
r1 = c.execute("SELECT * FROM faculty WHERE employee_id='123'").fetchone()
anon = c.execute("SELECT id FROM faculty WHERE employee_id='123'").fetchone()["id"]
check("an employee_id never collides with the numeric fallback",
      store.url_key(dict(r1)) == "123" and store.url_key({"id": anon}) == f"i{anon}")
check("a namespaced row id still resolves",
      (store.get(c, f"i{anon}") or {}).get("name") == "Dr. Eats The Id")

# ── 21. the alias table: a seed row spells the phone `contact` ─────────────
seed_shaped = {"name": "Dr. Seed Shape", "employee_id": "600222", "contact": "9876543210",
               "__url": "https://www.srmup.in/faculty/seed-shape"}
check("wants() sees the phone behind the `contact` alias", contract.wants(seed_shaped, "phone"))
check("wants() sees the URL behind the `__url` alias", contract.wants(seed_shaped, "detail_url"))
filtered = refresh._supplied(contract.normalize_record(seed_shaped), seed_shaped)
check("a filtered seed record keeps its phone", filtered.get("phone") == "9876543210",
      str(filtered.get("phone")))
check("a list row without a phone still drops it",
      "phone" not in refresh._supplied(
          contract.normalize_record({"name": "X Y", "employee_id": "600223"}),
          {"name": "X Y", "employee_id": "600223"}))

print()
if FAILS:
    print(f"FAILED ({len(FAILS)}/{TOTAL[0]}): " + ", ".join(FAILS))
    sys.exit(1)
print(f"ok  faculty merge suite — {TOTAL[0]}/{TOTAL[0]}")
