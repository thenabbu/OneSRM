"""Axe accessibility audit of every route — pytest wrapper for the old driver.

The browser flow runs ONCE in the module-scoped ``flow`` fixture against the
shared seeded server; each recorded check is then asserted by its own
``test_checks[idx]`` case. The flow lives in ``_a11y_flow.run`` (no argv, no
``sys.exit``, no server of its own).
"""
import pytest

from tests import _scope_fixture
from tests._seed import mint_token, seed_rich
from tests.e2e._a11y_flow import ROUTES, run

# Runtime checks on a clean run: axe result + tab-stops + visible-ring for each
# route, plus the dashboard focus-detector control.
EXPECTED_CHECKS = len(ROUTES) * 3 + 1


@pytest.fixture(scope="module")
def flow(shared):
    # Same backdrop the old scripts/a11y_stress.sh booted: rich seed + the
    # fabricated SCOPE blob so the data-gated panels actually render.
    seed_rich()
    _scope_fixture.inject(shared.data_dir)
    return run(shared.base, mint_token())


def test_every_check_recorded(flow):
    assert len(flow) == EXPECTED_CHECKS, (
        f"recorded {len(flow)} runtime checks, expected {EXPECTED_CHECKS} — "
        f"rows: {[r[1] for r in flow]}")


@pytest.mark.parametrize("idx", range(EXPECTED_CHECKS))
def test_checks(flow, idx):
    assert idx < len(flow), (
        f"no runtime check recorded at index {idx} (flow recorded {len(flow)})")
    line, name, ok, detail = flow[idx]
    assert ok, f"line {line}: {name}" + (f" — {detail}" if detail else "")
