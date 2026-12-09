"""Shared vocabulary for the Helper source adapters.

Every adapter returns a `result(...)` dict; the web layer never sees an
adapter-specific shape. `kind` is an icon hint only (``pdf``/``docx``/...).
"""


def item(title, url, meta="", kind=""):
    return {"title": title, "url": url, "meta": meta, "kind": kind}


def group(key, label, items):
    return {"key": key, "label": label, "items": list(items)}


def result(status, groups=None, error="", fetched_at=0):
    """status: "ok" | "empty" | "error" — every adapter's one return shape."""
    return {"status": status, "error": error, "fetched_at": fetched_at,
            "groups": groups or []}
