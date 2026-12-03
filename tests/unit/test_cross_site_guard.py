"""The cross-site guard must refuse cross-site POSTs and allow same-origin ones.

Production incident (v2.9.0): the guard compared urlparse(Origin).netloc with
request.host. Origin omits the default port while the tunnel forwards Host as
`srm.200871.xyz:443`, so every browser POST was refused. These cases pin both
directions, the public-hostname allowlist for the tunnel, and the
X-Forwarded-Host trust boundary.
"""
import importlib

import pytest


def _load(monkeypatch, tmp_path):
    """Import app after the isolated env is active; return the module."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OCR_PREWARM", "0")
    from app import app as A
    return A


def _reload(monkeypatch, tmp_path, **env):
    for key in ("PUBLIC_HOSTNAMES", "ORIGIN_HOSTNAMES", "CF_EDGE_SECRET"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    A = _load(monkeypatch, tmp_path)
    import app.auth as auth
    importlib.reload(auth)
    return importlib.reload(A)


@pytest.mark.parametrize("origin,host,expected", [
    ("https://srm.200871.xyz", "srm.200871.xyz:443", True),
    ("https://srm.200871.xyz", "srm.200871.xyz", True),
    ("http://srm.200871.xyz", "srm.200871.xyz:80", True),
    ("https://srm.200871.xyz:8443", "srm.200871.xyz:8443", True),
    ("https://SRM.200871.xyz", "srm.200871.xyz:443", True),
    ("https://evil.com", "srm.200871.xyz:443", False),
    ("https://srm.200871.xyz:8443", "srm.200871.xyz:443", False),
    ("https://srm.200871.xyz.evil.com", "srm.200871.xyz:443", False),
    ("https://evil.srm.200871.xyz", "srm.200871.xyz:443", False),
    ("http://localhost:8083", "srm.200871.xyz:443", False),
    ("null", "srm.200871.xyz:443", False),
    ("not a url", "srm.200871.xyz:443", False),
], ids=[
    "same origin host carries :443", "same origin bare host",
    "same origin explicit default http port", "same non-default port",
    "case-insensitive host", "different site", "same name different port",
    "suffix trick", "prefix trick", "localhost vs public", "null origin",
    "malformed origin",
])
def test_origin_matches_host(monkeypatch, tmp_path, origin, host, expected):
    A = _load(monkeypatch, tmp_path)
    assert A._origin_matches_host(origin, host) is expected


@pytest.mark.parametrize("headers,allowed", [
    ({"Origin": "https://srm.200871.xyz", "Host": "srm.200871.xyz:443"}, True),
    ({"Origin": "https://evil.com", "Host": "srm.200871.xyz:443"}, False),
    ({"Sec-Fetch-Site": "cross-site", "Host": "srm.200871.xyz:443"}, False),
], ids=["prod request shape", "foreign origin", "Sec-Fetch-Site cross-site"])
def test_guard_end_to_end(monkeypatch, tmp_path, headers, allowed):
    A = _load(monkeypatch, tmp_path)
    with A.app.test_request_context("/api/refresh", method="POST", headers=headers):
        assert (A._cross_site_guard() is None) is allowed


def test_safe_methods_are_never_guarded(monkeypatch, tmp_path):
    A = _load(monkeypatch, tmp_path)
    with A.app.test_request_context("/healthz", method="GET",
                                    headers={"Origin": "https://evil.com"}):
        assert A._cross_site_guard() is None


def test_public_allowlist_unset_stays_strict(monkeypatch, tmp_path):
    A = _reload(monkeypatch, tmp_path)
    assert A._origin_matches_public("https://srm.200871.xyz") is False


@pytest.mark.parametrize("origin,expected", [
    ("https://srm.200871.xyz", True),
    ("https://alt.example.com", True),
    ("https://evil.com", False),
    ("https://srm.200871.xyz.evil.com", False),
], ids=["our public host", "second listed host", "foreign host", "suffix trick"])
def test_public_allowlist_matches(monkeypatch, tmp_path, origin, expected):
    A = _reload(monkeypatch, tmp_path,
                PUBLIC_HOSTNAMES="srm.200871.xyz, alt.example.com")
    assert A._origin_matches_public(origin) is expected


@pytest.mark.parametrize("origin,allowed", [
    ("https://srm.200871.xyz", True),
    ("https://evil.com", False),
], ids=["real tunnel shape", "foreign origin via tunnel"])
def test_guard_with_tunnel_host_and_allowlist(monkeypatch, tmp_path, origin, allowed):
    A = _reload(monkeypatch, tmp_path, PUBLIC_HOSTNAMES="srm.200871.xyz")
    with A.app.test_request_context("/api/refresh", method="POST",
                                    headers={"Origin": origin, "Host": "172.31.0.1:8083"}):
        assert (A._cross_site_guard() is None) is allowed


def _guard(A, origin, host, xfh=None, secret=None):
    headers = {"Origin": origin, "Host": host}
    if xfh:
        headers["X-Forwarded-Host"] = xfh
    if secret:
        headers["X-Edge-Secret"] = secret
    with A.app.test_request_context("/api/refresh", method="POST", headers=headers):
        return A._cross_site_guard()


_SECRET = "unit-test-edge-secret"


@pytest.mark.parametrize("origin,xfh,secret,allowed", [
    ("https://srm.200871.xyz", "srm.200871.xyz", _SECRET, True),
    ("https://evil.com", "srm.200871.xyz", None, False),
    ("https://evil.com", "srm.200871.xyz", "wrong", False),
    ("https://evil.com", "srm.200871.xyz", _SECRET, False),
], ids=["XFH honoured from our edge", "spoofed XFH no secret",
        "spoofed XFH wrong secret", "our edge foreign Origin"])
def test_x_forwarded_host_trust_boundary(monkeypatch, tmp_path, origin, xfh, secret, allowed):
    A = _reload(monkeypatch, tmp_path, CF_EDGE_SECRET=_SECRET)
    assert (_guard(A, origin, "172.31.0.1:8083", xfh, secret) is None) is allowed


def _origin_guard(A, host, xfh=None, secret=None):
    headers = {"Host": host}
    if xfh:
        headers["X-Forwarded-Host"] = xfh
    if secret:
        headers["X-Edge-Secret"] = secret
    with A.app.test_request_context("/login", headers=headers):
        return A._origin_host_guard()


@pytest.mark.parametrize("host,xfh,secret,allowed", [
    ("srm-origin.200871.xyz", "srm.200871.xyz", _SECRET, True),
    ("srm-origin.200871.xyz", None, None, False),
    ("srm-origin.200871.xyz", None, _SECRET, False),
    ("srm.200871.xyz", None, None, True),
], ids=["public visitor via Worker", "direct origin hit", "direct hit spoofed secret",
        "public hostname never blocked"])
def test_origin_hostname_guard(monkeypatch, tmp_path, host, xfh, secret, allowed):
    A = _reload(monkeypatch, tmp_path, CF_EDGE_SECRET=_SECRET,
                ORIGIN_HOSTNAMES="srm-origin.200871.xyz")
    assert (_origin_guard(A, host, xfh, secret) is None) is allowed