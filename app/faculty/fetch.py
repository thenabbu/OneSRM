"""Read the srmup.in faculty directory.

Upstream is a Next.js site that bakes its data into the RSC flight payload as
`self.__next_f.push([1,"..."])` chunks. Two shapes matter:

  GET /faculty            -> initialFaculty[]  (no `contact` since Oct 2026)
  GET /faculty/<slug>     -> profile{}         (the only live source of phone)

Nothing here normalises or stores: callers hand the raw dicts to
app.faculty.contract and app.faculty.merge. GET only, desktop UA, ~1 req/s.
"""
import json
import os
import re
import time
import urllib.request

from .contract import slug_from_url

LIST_URL = "https://www.srmup.in/faculty"
SITEMAP_URL = "https://www.srmup.in/sitemap.xml"
_UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                     "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"}
_PUSH = re.compile(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)', re.S)
# Detail pages appear as /faculty/<slug> and /academics/departments/<d>/faculty/<slug>;
# the short form 404s for some slugs, so keep the URL the sitemap published.
_DETAIL = re.compile(r"<loc>(https://www\.srmup\.in/[^<]*/faculty/([a-z0-9][a-z0-9.-]*[a-z0-9]))</loc>")
# The columns a dump row and a profile object spell the same way.
_CARRY = ("employee_id", "slug", "name", "designation", "department",
          "department_code", "official_email", "contact", "profile_photo")


class FetchError(Exception):
    """The upstream answered with something this module cannot read."""


def _get(url, timeout=45, tries=3):
    """GET `url` with the desktop UA, retrying transient host failures."""
    for n in range(tries):
        try:
            req = urllib.request.Request(url, headers=_UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except Exception:
            if n == tries - 1:
                raise
            time.sleep(2 * (n + 1))


def rsc_blob(html):
    """Join the flight-payload chunks and undo one round of JS escaping."""
    return "".join(_PUSH.findall(html)).encode().decode("unicode_escape", errors="replace")


def slice_json(blob, key):
    """Bracket-match the first JSON value after `"key":` (strings may hold brackets)."""
    m = re.search(r'"' + re.escape(key.strip('"')) + r'"\s*:\s*', blob)
    if not m:
        raise FetchError(f"{key} not found in RSC payload")
    start, depth, in_str, esc = m.end(), 0, False, False
    for k in range(start, len(blob)):
        c = blob[k]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
            if depth == 0:
                return json.loads(blob[start:k + 1])
    raise FetchError(f"unbalanced JSON after {key}")


def fetch_list(timeout=45):
    """Raw `initialFaculty` entries from the list page."""
    return slice_json(rsc_blob(_get(LIST_URL, timeout)), "initialFaculty")


def fetch_profile(url_or_slug, timeout=45):
    """Raw `profile` object; accepts a full detail URL or a bare slug."""
    url = url_or_slug if url_or_slug.startswith("http") else f"{LIST_URL}/{url_or_slug}"
    # shortcut: fixed 1s spacing, upgrade to adaptive backoff if the host rate limits.
    time.sleep(1)
    prof = slice_json(rsc_blob(_get(url, timeout)), "profile")
    if prof.get("contact") == "$undefined":   # Next.js sentinel for "no value"
        prof["contact"] = None
    return prof


def sitemap_detail_urls(timeout=45):
    """Absolute detail URLs from the sitemap, one per slug, sorted."""
    html = _get(SITEMAP_URL, timeout)
    return sorted({slug: url for url, slug in _DETAIL.findall(html)}.values())


def seed_records(dirpath):
    """The October 2026 dumps -> raw records for contract.normalize_record.

    The list dump has no detail_url and its phone column predates `/faculty`
    dropping `contact`; the profile dump has the rich document but 100 rows
    whose employee_id/slug are null (their `__url` is the only identity); the
    merged dataset carries phone + detail page for those. Merge list ->
    profiles -> dataset so each later stage only fills what is still missing.
    """
    def read(name):
        with open(os.path.join(dirpath, name), encoding="utf-8") as fh:
            return fh.read()

    listed = json.loads(read("faculty_list.json"))
    profiles = [json.loads(line) for line in read("faculty_profiles.jsonl").splitlines() if line.strip()]
    dataset = json.loads(read("srmup-faculty-dataset.json"))

    people, where = [], {}   # where: employee_id / slug / email -> index in people

    def slot(raw):
        keys = [v for v in (raw.get("employee_id"), raw.get("slug"), slug_from_url(raw.get("__url")),
                            (raw.get("official_email") or raw.get("email") or "").lower()) if v]
        i = next((where[k] for k in keys if k in where), None)
        if i is None:
            i = len(people)
            people.append({})
        for k in keys:                       # a profile can teach the list row its slug and vice versa
            where[k] = i
        return people[i]

    for raw in listed:
        slot(raw).update({k: raw[k] for k in _CARRY if raw.get(k)})
    for prof in profiles:
        rec = slot(prof)
        rec.update({k: prof[k] for k in _CARRY if prof.get(k)})
        rec["profile"] = prof
        if prof.get("__url"):
            rec.setdefault("detail_url", prof["__url"])
    for row in dataset:
        rec = slot(row)
        if not rec.get("contact") and row.get("phone"):
            rec["contact"] = row["phone"]
        for key, column in (("slug", "slug"), ("detail_url", "detail_page")):
            if not rec.get(key) and row.get(column):
                rec[key] = row[column]

    out, seen = [], set()
    for rec in people:
        key = rec.get("employee_id") or rec.get("slug")
        if key in seen:
            continue
        seen.add(key)
        out.append(rec)
    return out
