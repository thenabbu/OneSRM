"""Slow / flaky / reload / offline-flap / low-memory stress — pytest wrapper.

The browser flow runs ONCE in the module-scoped ``flow`` fixture against the
shared seeded server; each recorded check is then asserted by its own
``test_checks[idx]`` case. The flow lives in ``_stress_flow.run`` (no argv, no
``sys.exit``, no server of its own).
"""
import pytest

from tests import _scope_fixture
from tests._seed import mint_token, seed_rich
from tests.e2e._stress_flow import run

# Runtime checks on a clean run: slow 3 + flaky 2 + reload 2 + offline flap 5
# + low memory 2.
EXPECTED_CHECKS = 14


@pytest.fixture(scope="module")
def flow(shared):
    # Same backdrop the old scripts/a11y_stress.sh booted: rich seed (the
    # attendance rows) + the fabricated SCOPE blob.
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
