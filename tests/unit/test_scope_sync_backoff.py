"""One runnable check for the SCOPE sync failure backoff.

Without the backoff, a dead upstream is re-kicked on every dashboard visit:
`scope_needs_sync` stays true because nothing landed, so each page load starts
another 22-op batch. Measured on prod with SCOPE answering 404: 19 attempts in
3.5 minutes for two accounts.

Offline: no network, no DB row needed (the backoff is checked before the
credential is read).
"""
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

_td = tempfile.TemporaryDirectory()          # test_audit_findings forbids in-tree DBs
os.environ["DATA_DIR"] = _td.name
os.environ["SCOPE_FEATURES"] = "off"         # no SCOPE network either

from app import scope_sync as SS  # noqa: E402
import app.scope.sync as SYNC  # noqa: E402


def _kick(reached, calls):
    """Dashboard kick with scope_needs_sync forced true.

    `reached` records that execution got past the backoff gate and tried to
    read the credential. Returning None there ends the kick quietly, so no
    thread and no network are involved.
    """
    SYNC.scope_needs_sync = lambda netid, force=False: True
    SS._scope_sync_trigger = lambda netid, pw: calls.append(netid)

    def _user_password(netid):
        reached.append(netid)
        return None

    SS.user_password = _user_password
    SS._scope_sync_kick_if_stale("zz0000")


def test_no_attempt_inside_the_failure_window():
    reached, calls = [], []
    SS._scope_sync_failed_at["zz0000"] = time.monotonic()
    _kick(reached, calls)
    assert reached == [], "the backoff window was ignored: the credential was read again"
    assert calls == [], f"re-kicked inside the backoff window: {calls}"


def test_attempt_resumes_once_the_window_expires():
    reached, calls = [], []
    SS._scope_sync_failed_at["zz0000"] = (
        time.monotonic() - SS.SCOPE_SYNC_FAIL_BACKOFF_S - 1
    )
    _kick(reached, calls)
    assert reached == ["zz0000"], "an expired window must let the next attempt through"


if __name__ == "__main__":
    test_no_attempt_inside_the_failure_window()
    test_attempt_resumes_once_the_window_expires()
    print("scope sync backoff: OK")
