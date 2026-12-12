"""A srmup dump directory for suites that need a seeded mirror.

The real October dumps live on one machine; a CI runner has no such path. These
suites therefore used to fail (or skip) on every runner, which is the opposite
of coverage. Writing the three files the loader expects and running the REAL
`refresh.seed()` keeps them honest: the alias table, the normalisers and the
merge path all execute, instead of being replaced by a stub.

`srmup_dumps()` returns the real directory when it exists, so a local run still
exercises the 255-record harvest and the numbers that come with it.
"""
import json
import os
import tempfile

REAL = "/opt/data/faculty"

# Enough of a directory to exercise every list assertion: a big department, a
# small one, a name a student would mistype, and two people who share a name in
# different departments.
_FIRST = ["Abhilash", "Abhilasha", "Amit", "Anand", "Ankit", "Arindam", "Atulya",
          "Chandra", "Dinesh", "Gyander", "Harish", "Lalit", "Manika", "Megha",
          "Mukul", "Nazneen", "Pramit", "Pushpendra", "Satya", "Vishal"]
_LAST = ["Singh", "Kumar", "Kukker", "Dwivedi", "Sharma", "Gupta", "Chaudhuri",
         "Tyagi", "Sonkar", "Bagri", "Debnath", "Kishore", "Rao", "Nair"]
_DEPTS = [("cse", "Department of Computer Science & Engineering", 62),
          ("me", "Department of Mechanical Engineering", 14),
          ("ece", "Department of Electronics & Communication Engineering", 10),
          ("mathematics", "Department of Mathematics", 8),
          ("management", "Department of Management Studies", 6)]


def _people():
    out, n = [], 602200
    for code, dept, count in _DEPTS:
        for i in range(count):
            n += 1
            first = _FIRST[i % len(_FIRST)]
            last = _LAST[i % len(_LAST)]
            name = f"Dr. {first} {last}"
            slug = f"{first.lower()}-{last.lower()}-{n}"
            out.append({
                "slug": slug,
                "employee_id": str(n),
                "name": name,
                "designation": "Associate Professor" if i % 7 == 0 else "Assistant Professor",
                "profile_photo": f"http://srmsetu.in/uploads/profiles/user_{n}.jpeg",
                "contact": f"9{n % 100000000:09d}",     # 10 digits, starts with 9
                "official_email": f"{first.lower()}{n}@srmist.edu.in",
                "department": dept,
                "department_code": code,
            })
    out.append({"slug": "pushpendra-dwivedi", "employee_id": "602295",
                "name": "Dr. Pushpendra Kumar Dwivedi", "designation": "Associate Professor",
                "profile_photo": "", "contact": "9355062843",
                "official_email": "pushpend@srmist.edu.in",
                "department": "Department of Computer Science & Engineering",
                "department_code": "cse"})
    out.append({"slug": "vishal-dwivedi", "employee_id": "602296",
                "name": "Dr. Vishal Dwivedi", "designation": "Assistant Professor",
                "profile_photo": "", "contact": "9355062844",
                "official_email": "vishald@srmist.edu.in",
                "department": "Department of Computer Science & Engineering",
                "department_code": "cse"})
    # one person with no slug at all: the identity-fallback path the merge rules
    # have to survive, and the one that broke the first seed with UNIQUE(slug)
    out.append({"slug": None, "employee_id": "602297", "name": "Dr. No Slug",
                "designation": "Professor", "profile_photo": "", "contact": "9355062845",
                "official_email": "noslug@srmist.edu.in",
                "department": "Department of Mathematics", "department_code": "mathematics"})
    return out


def make(dirpath):
    """Write the three files `fetch.seed_records()` reads."""
    people = _people()
    os.makedirs(dirpath, exist_ok=True)
    with open(os.path.join(dirpath, "faculty_list.json"), "w", encoding="utf-8") as fh:
        json.dump(people, fh)
    with open(os.path.join(dirpath, "faculty_profiles.jsonl"), "w", encoding="utf-8") as fh:
        for i, p in enumerate(people):
            prof = {k: p[k] for k in ("employee_id", "name", "designation",
                                      "department", "department_code",
                                      "profile_photo", "contact", "official_email")}
            prof.update({"slug": p["slug"] if i % 2 else None,
                         "__url": f"https://www.srmup.in/faculty/{p['slug'] or 'x' + p['employee_id']}",
                         "about": {"summary": "$28" if i % 3 == 0 else
                                   "Teaches distributed systems and writes about them at length.",
                                   "teaching_experience": "12 years"},
                         "education": {"highest_qualification": "Ph.D.",
                                       "degrees": [{"level": "Doctorate", "degree": "Ph.D.",
                                                    "specialization": "Computer Science",
                                                    "university": "SRMIST", "year": "2020",
                                                    "is_pursuing": False}]},
                         "research": {"area": "Distributed systems", "areas": ["Systems"]},
                         "publications": [{"type": "Journal", "title": "A paper",
                                           "journal": "J. Test", "year": "2024", "url": None}],
                         "achievements": [],
                         "links": {"google_scholar": "", "orcid": "", "linkedin": "",
                                   "personal_website": None, "scopus": "",
                                   "researchgate": None, "all_links": []}})
            fh.write(json.dumps(prof) + "\n")
    with open(os.path.join(dirpath, "srmup-faculty-dataset.json"), "w", encoding="utf-8") as fh:
        json.dump([{"employee_id": p["employee_id"], "name": p["name"], "phone": p["contact"],
                    "email": p["official_email"], "slug": p["slug"],
                    "detail_page": f"https://www.srmup.in/faculty/{p['slug'] or 'x' + p['employee_id']}"}
                   for p in people], fh)
    return dirpath


def srmup_dumps():
    """The real harvest when it is on this machine, else a synthetic one."""
    if os.path.isdir(REAL) and os.path.exists(os.path.join(REAL, "faculty_list.json")):
        return REAL
    path = tempfile.mkdtemp(prefix="osrm-faculty-dumps-")
    return make(path)
