"""A provider outage must never be reported as a UI regression (W8.6a).

Drives the REAL `scripts/vision_verify.py` against a stub provider through
`VISION_API_BASE` - the seam CI leaves unset, so nothing about the classification
is mocked here. Three states, three outcomes:

  every pair 503     -> UNREACHABLE rows, exit 3, no mismatch anywhere
  one pair 503       -> that pair UNREACHABLE, exit 0, the rest judged MATCH
  every page broken  -> DIFF rows, exit 1, "REAL UI REGRESSION" in the summary

Before the split all three shapes exited 1 with one shared count, so every red
e2e run on the branch had to be re-diagnosed by hand to find out which one it
was. Reasoning and the decision: notes/DECISION-w8.6a-vision-unreachable.md
"""
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPT = os.path.join(REPO, "scripts", "vision_verify.py")
ROUTES = ["dashboard", "attendance"]
VIEWPORTS = ["390x844", "1440x900"]
TOTAL = len(ROUTES) * len(VIEWPORTS)


class Stub(BaseHTTPRequestHandler):
    """mode: ok | broken | onebroken | all503 | one503 | corroborate503.

    One pair = the 3-model ladder. "onebroken" is the state that decides whether
    this is a gate: ONE route's FIRST model answers "broken". Nothing else
    changes across the 18 pairs.
    """

    mode = "ok"
    seen = 0

    def _send(self, code, payload, indent=None):
        body = json.dumps(payload, indent=indent).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        Stub.seen += 1
        if Stub.mode == "all503" or (Stub.mode == "one503" and Stub.seen <= 3):
            # Google's error body is pretty-printed, so the caller has to
            # flatten it: the headline must stay one physical line.
            self._send(503, {"error": {"code": 503, "message": "high demand"}},
                       indent=2)
            return
        if Stub.mode == "corroborate503" and 1 < Stub.seen <= 3:
            # The first model answered "broken", then the provider went down for
            # BOTH corroborators. Nothing here says the page broke.
            self._send(503, {"error": {"code": 503, "message": "high demand"}},
                       indent=2)
            return
        # onebroken: every model agrees the FIRST pair is broken (3 ladder
        # requests), and every other pair is fine. That is "corrupt one expected
        # label for a single route". A lone dissenting model is a hypothesis, not
        # a finding - the corroboration below is meant to absorb it.
        broken = (Stub.mode == "broken"
                  or (Stub.mode == "onebroken" and Stub.seen <= 3)
                  or (Stub.mode == "corroborate503" and Stub.seen == 1))
        verdict = {"broken": broken,
                   "broken_class": "b" if broken else None,
                   "defects": ["content clipped at the card edge"] if broken else [],
                   "confidence": "high"}
        self._send(200, {"candidates": [
            {"content": {"parts": [{"text": json.dumps(verdict)}]}}]})

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def stub_server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()


@pytest.fixture(scope="module")
def run(stub_server, tmp_path_factory):
    """Run the real script against the stub provider; return (proc, index, summary)."""
    from PIL import Image

    def _run(mode):
        Stub.mode, Stub.seen = mode, 0
        tmp = tmp_path_factory.mktemp("vision-%s" % mode)
        cap = tmp / "cap"
        (cap / "screens").mkdir(parents=True)
        gold = tmp / "golden"
        gold.mkdir()
        (gold / "routes.json").write_text(
            json.dumps({"tab_ids": ROUTES}), encoding="utf-8")
        for route in ROUTES:
            for vp in VIEWPORTS:
                Image.new("RGB", (8, 8), "white").save(
                    cap / "screens" / ("%s-%s.png" % (route, vp)))

        env = dict(
            os.environ,
            GEMINI_API_KEY="stub",
            VISION_API_BASE="http://127.0.0.1:%d/v1beta/models/"
                            % stub_server.server_address[1],
            GITHUB_STEP_SUMMARY=str(tmp / "summary.md"),
        )
        env.pop("GOOGLE_API_KEY", None)  # the key in /opt/data/.env must not leak in
        out = tmp / "vision"
        proc = subprocess.run(
            [sys.executable, SCRIPT, "--capture-dir", str(cap),
             "--golden", str(gold), "--out", str(out)],
            capture_output=True, text=True, env=env, timeout=180)
        index = json.loads((out / "index.json").read_text(encoding="utf-8"))
        # The job-summary line is the reporting half of the fix; an old tree
        # without it leaves no summary file and the checks below say so.
        summary = ""
        if os.path.exists(env["GITHUB_STEP_SUMMARY"]):
            summary = open(env["GITHUB_STEP_SUMMARY"], encoding="utf-8").read()
        return proc, index, summary

    return _run


@pytest.fixture(scope="module")
def all503(run):
    return run("all503")


@pytest.fixture(scope="module")
def one503(run):
    return run("one503")


@pytest.fixture(scope="module")
def broken(run):
    return run("broken")


@pytest.fixture(scope="module")
def corroborate503(run):
    return run("corroborate503")


@pytest.fixture(scope="module")
def onebroken(run):
    return run("onebroken")


def test_outage_exit_3_nothing_was_verified(all503):
    proc, _index, _summary = all503
    assert proc.returncode == 3, proc.returncode


def test_outage_every_pair_unreachable_none_failed(all503):
    _proc, index, _summary = all503
    assert (index.get("unreachable"), index.get("failed")) == (TOTAL, 0), (
        index.get("unreachable"), index.get("failed"))


def test_outage_no_diff_or_fail_row(all503):
    _proc, index, _summary = all503
    assert not [p for p in index.get("pairs_detail", [])
                if p["verdict"] in ("DIFF", "FAIL")]


def test_outage_summary_line_says_unreachable(all503):
    _proc, _index, summary = all503
    assert "UNREACHABLE" in summary, summary[:160]


def test_outage_names_the_provider_error(all503):
    _proc, _index, summary = all503
    assert "HTTP 503" in summary, summary[:160]


def test_outage_headline_is_one_physical_line(all503):
    """Heading + one backticked line, and nothing else: a pretty-printed provider
    body inside the headline would spill it over several lines here."""
    _proc, _index, summary = all503
    assert len([line for line in summary.splitlines() if line.strip()]) == 2, (
        summary[:300])


def test_outage_never_claimed_as_a_regression(all503):
    proc, _index, _summary = all503
    assert "REAL UI REGRESSION" not in proc.stdout, proc.stdout[-200:]


def test_one_pair_down_exit_0_the_rest_were_judged(one503):
    proc, _index, _summary = one503
    assert proc.returncode == 0, proc.returncode


def test_one_pair_down_one_unreachable_rest_match(one503):
    _proc, index, _summary = one503
    assert (index.get("unreachable"), index.get("matched")) == (1, TOTAL - 1), (
        index.get("unreachable"), index.get("matched"))


def test_one_pair_down_summary_states_both_counts(one503):
    _proc, _index, summary = one503
    assert "UNREACHABLE" in summary and "MATCH" in summary, summary[:200]


def test_broken_page_exit_1_a_real_gate(broken):
    proc, _index, _summary = broken
    assert proc.returncode == 1, proc.returncode


def test_broken_page_every_pair_failed_none_unreachable(broken):
    _proc, index, _summary = broken
    assert (index.get("failed"), index.get("unreachable")) == (TOTAL, 0), (
        index.get("failed"), index.get("unreachable"))


def test_broken_page_summary_says_real_ui_regression(broken):
    _proc, _index, summary = broken
    assert "REAL UI REGRESSION" in summary, summary[:160]


def test_broken_page_not_reported_as_an_outage(broken):
    _proc, _index, summary = broken
    assert "UNREACHABLE" not in summary, summary[:160]


# ONE route's first model says broken; 17 pairs are pure MATCH. This is the
# shape the card names ("a real mismatch still fails the job ... for a single
# route") and it guards the exit rule itself: `return 1 if bad` must fire on
# bad == 1, not only when every pair failed.
def test_corroboration_outage_exit_0_an_outage_is_not_a_finding(corroborate503):
    proc, _index, _summary = corroborate503
    assert proc.returncode == 0, str(proc.returncode)


def test_corroboration_outage_nothing_counted_as_failed(corroborate503):
    _proc, index, _summary = corroborate503
    assert index.get("failed") == 0, str(index.get("failed"))


def test_corroboration_outage_pair_is_unreachable_not_disputed(corroborate503):
    _proc, index, _summary = corroborate503
    assert [p["verdict"] for p in index["pairs_detail"]].count(
        "UNREACHABLE") == 1, str([p["verdict"] for p in index["pairs_detail"]])


def test_corroboration_outage_headline_says_outage_never_regression(corroborate503):
    _proc, _index, summary = corroborate503
    assert "REAL UI REGRESSION" not in summary and "UNREACHABLE" in summary, (
        summary[:200])


def test_one_route_broken_exit_1_a_real_gate(onebroken):
    proc, _index, _summary = onebroken
    assert proc.returncode == 1, str(proc.returncode)


def test_one_route_broken_exactly_one_failed_zero_unreachable(onebroken):
    _proc, index, _summary = onebroken
    assert (index.get("failed"), index.get("unreachable")) == (1, 0), (
        str((index.get("failed"), index.get("unreachable"))))


def test_one_route_broken_other_pairs_still_match(onebroken):
    _proc, index, _summary = onebroken
    assert index.get("matched") == TOTAL - 1, str(index.get("matched"))


def test_one_route_broken_summary_says_real_ui_regression(onebroken):
    _proc, _index, summary = onebroken
    assert "REAL UI REGRESSION" in summary, summary[:160]


def test_one_route_broken_not_reported_as_an_outage(onebroken):
    _proc, _index, summary = onebroken
    assert "UNREACHABLE" not in summary, summary[:160]