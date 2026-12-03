"""Tiny assertion helpers shared by the converted e2e suites.

The old scripts collected ``check(name, ok, detail)`` rows and exited non-zero
at the end.  As pytest tests the same checks are ordinary assertions; the
name/detail become the failure message so a red run still says which contract
broke.
"""
from __future__ import annotations

import pytest


def check(name, ok, detail=""):
    assert ok, f"{name}" + (f" — {detail}" if detail else "")


class CheckRecorder:
    """Collect the old scripts' ``check(name, ok, detail)`` rows.

    A module-scoped flow fixture records every check here once; the
    ``test_checks[idx]`` cases then assert one recorded row each, so the
    collected count still matches the old script's meaningful checks.
    """

    def __init__(self):
        self.results = []

    def check(self, name, ok, detail=""):
        self.results.append((name, bool(ok), detail))
        print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""))


def check_params(count):
    """``[0, 1, ...]`` as pytest params with ids ``test_checks[0]`` ..."""
    return [pytest.param(i, id=str(i)) for i in range(count)]


def assert_check(results, idx):
    """Assert the recorded check at ``idx`` (one per old script check)."""
    assert idx < len(results), (
        f"no result recorded for check #{idx} "
        f"(only {len(results)} checks ran)")
    name, ok, detail = results[idx]
    assert ok, f"{name}" + (f" — {detail}" if detail else "")