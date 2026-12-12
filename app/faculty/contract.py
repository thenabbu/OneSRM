"""The faculty record contract — the ONE place a record's shape is decided.

Upstream (www.srmup.in) is a Next.js site that bakes its data into the RSC
flight payload. Its two endpoints disagree: `/faculty` dropped `contact` in
Oct 2026, `/faculty/<slug>` still carries it. So a record is assembled from
both, and every field passes through a normaliser here before it may reach the
table. Nothing else in the app may invent, coerce or trust a raw upstream value.

Why a contract module instead of validating at the edges: the same record
arrives from three sources (Oct dump seed, list sweep, detail page) and each
one spells things differently. Normalising once here is what makes "did this
field change?" a meaningful question in merge.py.
"""
import re
import secrets

# Fields the upstream record may supply, in the order the UI reads them.
TEXT_FIELDS = ("name", "designation", "department", "department_code")
CONTACT_FIELDS = ("official_email", "phone")
MEDIA_FIELDS = ("profile_photo", "detail_url")
IDENTITY_FIELDS = ("employee_id", "slug")
# Everything merge.py may overwrite in place. `profile_json` is handled apart:
# it is a whole document, not a field.
FIELDS = IDENTITY_FIELDS + TEXT_FIELDS + CONTACT_FIELDS + MEDIA_FIELDS

_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_WS = re.compile(r"\s+")
_NAME_NORM = re.compile(r"[^a-z0-9 ]+")
_SLUG = re.compile(r"^[a-z0-9][a-z0-9.-]*[a-z0-9]$")
_EID = re.compile(r"^\d{3,8}$")
_EMAIL = re.compile(r"^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$")
_SRMUP = "https://www.srmup.in/"


def clean_text(value, limit=200):
    """Collapse whitespace and drop control characters. Never raises."""
    if value is None:
        return ""
    s = _CTRL.sub(" ", str(value))
    return _WS.sub(" ", s).strip()[:limit]


def normalize_name(value):
    """Display form: upstream casing kept ('Dr. ABHILASH' stays as stored).

    Title-casing is a view decision — a merge that rewrote the stored spelling
    would log a false change on every sweep.
    """
    return clean_text(value, 120)


def name_norm(value):
    """Search form: lowercase, letters/digits/space only. 'Dr. A. Kumar' -> 'dr a kumar'."""
    s = _NAME_NORM.sub(" ", (value or "").lower())
    return _WS.sub(" ", s).strip()


def normalize_email(value):
    """Lowercase and shape-check. Invalid -> '' (an empty mailto beats a broken one)."""
    s = clean_text(value, 120).lower()
    return s if _EMAIL.match(s) else ""


def normalize_phone(value):
    """Indian 10-digit mobile, or ''. Accepts +91/0 prefixes, strips separators.

    A wrong number is worse than no number: anything that is not a 10-digit
    Indian mobile after prefix stripping is rejected, not stored.
    """
    d = re.sub(r"\D", "", str(value or ""))
    if len(d) == 12 and d.startswith("91"):
        d = d[2:]
    elif len(d) == 11 and d.startswith("0"):
        d = d[1:]
    return d if len(d) == 10 and d[0] in "6789" else ""


def normalize_dept_code(value):
    s = re.sub(r"[^a-z0-9-]+", "-", clean_text(value, 40).lower()).strip("-")
    return s


def normalize_slug(value):
    s = clean_text(value, 80).lower()
    return s if _SLUG.match(s) else ""


def normalize_employee_id(value):
    s = clean_text(value, 20)
    return s if _EID.match(s) else ""


def normalize_url(value, allow=("http://", "https://")):
    s = clean_text(value, 400)
    return s if s.startswith(allow) else ""


def slug_from_url(url):
    """Recover the slug from a harvested detail URL (`.../faculty/<slug>`).

    Oct 2026 profiles carry a null slug but a correct `__url`; without this the
    person could only be matched by name, and a rename would fork the row.
    """
    s = clean_text(url, 400).rstrip("/")
    if "/faculty/" not in s:
        return ""
    return normalize_slug(s.rsplit("/", 1)[-1])


def normalize_record(raw, source=""):
    """Raw upstream dict -> a contract record, or None when it is not a person.

    `extra` is not a field dump: only the keys the caller passed survive, so a
    list payload can never blank a detail-only column.
    """
    if not isinstance(raw, dict):
        return None
    name = normalize_name(raw.get("name") or raw.get("full_name"))
    if not name:
        return None
    rec = {
        "name": name,
        "name_norm": name_norm(name),
        "designation": clean_text(raw.get("designation"), 80),
        "department": clean_text(raw.get("department"), 120),
        "department_code": normalize_dept_code(raw.get("department_code")),
        "official_email": normalize_email(raw.get("official_email")),
        "phone": normalize_phone(raw.get("contact") or raw.get("phone")),
        "profile_photo": normalize_url(raw.get("profile_photo")),
        "detail_url": normalize_url(raw.get("detail_url") or raw.get("__url"), (_SRMUP,)),
        "employee_id": normalize_employee_id(raw.get("employee_id")),
        "slug": normalize_slug(raw.get("slug")) or slug_from_url(raw.get("__url")),
    }
    rec["_source"] = source
    return rec


# Upstream spells the same fact several ways depending on the endpoint: the
# list carries `contact`, the detail page carries `contact`, the merged dataset
# carries `phone`, and a harvested profile carries `__url` instead of a slug.
# `wants()` is what stops an endpoint that simply lacks a field from being read
# as "upstream cleared it".
_ALIASES = {
    "phone": ("contact", "phone"),
    "official_email": ("official_email", "email"),
    "detail_url": ("detail_url", "__url", "detail_page"),
    "slug": ("slug", "__url"),
    "name": ("name", "full_name"),
}


def wants(raw, field):
    """Did the caller actually supply `field`? Absent is not the same as blank.

    Without the alias table this answered False for the seed's `contact` key,
    so a filtered seed wrote 255 people with no phone number at all — the exact
    data the October dumps exist to preserve.
    """
    return any(key in raw for key in _ALIASES.get(field, (field,)))


def department_label(code, records=()):
    """'cse' -> 'Computer Science & Engineering', from the data, never a table.

    Upstream already publishes the long name on every row, so a hardcoded map
    would rot. Falls back to the code upper-cased when no row carries it.
    """
    for r in records:
        if r.get("department_code") == code and r.get("department"):
            return r["department"].replace("Department of ", "").strip()
    return (code or "").upper()


def usable_summary(text):
    """Upstream `about.summary` or '' when it is the portal's own placeholder.

    48 of 253 profiles carry `$27`/`$28`/`$29` — an unresolved template
    variable, not a sentence. Rendering that as an About block is worse than
    showing nothing, so the contract decides what counts as prose.
    """
    s = clean_text(text, 4000)
    if len(s) < 25 or len(re.findall(r"[A-Za-z]", s)) < 15:
        return ""
    return s


_NOISE_STAFF = {"unknown", "na", "n/a", "-", ""}


def staff_names(faculty_map):
    """Teacher names out of a mid-sem feedback map: `{subject: {staff: [[id, 'Name-Mode']]}}`.

    The portal suffixes the teaching mode onto the name (`X-Theory`) and pads
    names with double spaces (`Dr.Priyanka  Gupta`), so the name is normalised
    here and nowhere else. A subject whose staff rows are ALL id "0" is the
    harvester's "portal listed nobody" placeholder, not a person.

    `staff_id` is the portal's own id and cannot be joined to srmup's
    employee_id, so the name is the only bridge between a feedback form and the
    directory.
    """
    out = []
    for entry in (faculty_map or {}).values():
        pairs = [(sid, nm) for sid, nm in (entry.get("staff") or [])]
        if not pairs or all(str(sid) == "0" for sid, _ in pairs):
            continue
        for _sid, raw in pairs:
            name = " ".join((raw or "").split("-")[0].split())
            if name and name.lower() not in _NOISE_STAFF:
                out.append(name)
    return out


def cycle_label(now=None):
    """The semester cycle community data expires into: 'YYYY-odd'/'YYYY-even'.

    SRM runs a Jul-Dec and a Jan-May term; the odd/even parity separates them
    without hardcoding calendar dates that drift every year.
    """
    import time
    t = now or time.gmtime()
    return f"{t.tm_year}-{'odd' if t.tm_mon >= 7 else 'even'}"


def new_token():
    return secrets.token_hex(8)
