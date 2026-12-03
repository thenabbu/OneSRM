"""CSS comment balance across the stylesheet sources and inline template blocks.

A scripted edit that deletes a block comment's opener (or its closer) does not
fail a build -- the browser silently swallows everything after the orphan until
the next `*/`, so a rule set quietly disappears. The rule this pins is the
existing prose one: after any scripted CSS/JS edit, `grep -c "/*"` must equal
`grep -c "*/"`.

Scoped to `.css` sources and `/* */` inside templates. String literals are
stripped first so a `/*` inside a quoted URL cannot create a false failure.
"""
import pathlib
import re

import pytest

R = pathlib.Path(__file__).resolve().parents[2]
FILES = sorted(
    list((R / "app/static").glob("*.css"))
    + list((R / "app/templates").rglob("*.html"))
)


def strip_strings(s):
    s = re.sub(r'"(?:[^"\\]|\\.)*"', '""', s)
    s = re.sub(r"'(?:[^'\\]|\\.)*'", "''", s)
    return s


def _checkable(path):
    """The comment-bearing body, or None when the file has nothing to check.

    HTML is scoped to its <style> blocks: a `<!-- -->` or a stray URL must not
    count, and a template with no style block was never part of the old total.
    """
    if not path.exists():
        return None
    body = strip_strings(path.read_text(errors="replace"))
    if path.suffix == ".html":
        blocks = re.findall(r"<style[^>]*>(.*?)</style>", body, re.S | re.I)
        body = "\n".join(blocks)
        if not body.strip():
            return None
    return body


TARGETS = [p for p in FILES if _checkable(p) is not None]


@pytest.mark.parametrize("path", TARGETS, ids=lambda p: str(p.relative_to(R)))
def test_comment_balance(path):
    body = _checkable(path)
    opens = body.count("/*")
    closes = body.count("*/")
    assert opens == closes, (
        f"{path.relative_to(R)}: {opens} '/*' vs {closes} '*/'")