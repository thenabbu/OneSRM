"""Shared vocabulary for the Helper source adapters.

Every adapter returns a `result(...)` dict; the web layer never sees an
adapter-specific shape. `kind` is an icon hint only (``pdf``/``docx``/...).
"""

_SMALL = {"a", "an", "and", "as", "at", "but", "by", "for", "in", "of", "on",
          "or", "the", "to", "with"}


def title_case(s):
    """Portal names arrive ALL CAPS; the rest of the app shows title case.

    Only a fully-uppercase string is rewritten, so codes and already-cased
    names survive. Never feed the result back into a cache key.
    """
    s = (s or "").strip()
    if not s or not s.isupper():
        return s
    out = []
    for n, w in enumerate(s.split()):
        low = w.lower()
        if n and low in _SMALL:
            out.append(low)
        elif any(ch.isdigit() for ch in w):
            out.append(w)                      # 21CSC201J and friends are codes
        elif len(w) <= 3 and w.isupper():
            out.append(w)                      # AI, SQL, IoT stay as they are
        else:
            out.append(w.capitalize())
    return " ".join(out)


def item(title, url, meta="", kind="", direct=""):
    """`direct` is the real file URL behind the viewer page, filled at fetch."""
    return {"title": title, "url": url, "meta": meta, "kind": kind, "direct": direct}


def group(key, label, items):
    return {"key": key, "label": label, "items": list(items)}


def result(status, groups=None, error="", fetched_at=0):
    """status: "ok" | "empty" | "error" — every adapter's one return shape."""
    return {"status": status, "error": error, "fetched_at": fetched_at,
            "groups": groups or []}
