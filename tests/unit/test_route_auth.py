"""Every non-public route must refuse an unauthenticated request.

A route decorator is one line and one refactor away from being lost: this repo
already shipped v2.9.0 where every POST 403'd, and its sibling failure mode —
`@require_login` following the cut line instead of the function, leaving a route
serving anonymous users — is invisible to every behavioural suite because they
all log in first.

Method: mint an app, walk its real url_map, call every rule anonymously, and
assert each answers like a refusal (302 to /login, 401, 403, 405, or 400 for a
malformed body). Routes that are public by design are allowlisted WITH the
reason, so a new public route is a deliberate edit here rather than a silent
opening.

The app import lives in fixtures: the autouse isolated_data_dir fixture has
already rebound DATA_DIR before any of it boots.
"""
import pytest

# Public by design. Key = the rule string as Flask stores it.
PUBLIC = {
    "/": "redirects to /login when anonymous; the login shell itself",
    "/login": "the login page",
    "/logout": "idempotent; clearing a cookie needs no session",
    "/healthz": "container healthcheck, must answer without a session",
    "/static/<path:filename>": "static assets are public by definition",
    "/api/login": "the login endpoint",
    "/api/login/preflight": "admission check, runs before any session",
    "/api/login/progress": "polled by the login page while unauthenticated",
    "/internal/metrics": "token-authenticated (X-Metrics-Token), not session",
    "/internal/push/tick": "secret-authenticated (X-Push-Tick), not session",
    # Deliberately anonymous, and it WRITES NOTHING without a session: the body
    # guards on `if netid:` and returns 204 always, so an anonymous beacon is a
    # no-op (pinned separately in test_product_analytics). Not a regression.
    "/api/track/tab": "204-always beacon; writes only when a session exists",
}

# Methods that cannot be exercised anonymously without a real body.
SKIP_METHODS = {"OPTIONS", "HEAD"}

# One test per method keeps the per-route checks grouped without importing
# the app at collection time to build a parametrize list.
METHODS = ("DELETE", "GET", "PATCH", "POST", "PUT")

REFUSALS = (302, 303, 307, 400, 401, 403, 405, 415, 422)
REDIRECTS = (302, 303, 307)


def _reachable_path(rule):
    """Fill converters with a plausible value so the route can be reached."""
    path = str(rule)
    if "<" in path:
        path = path.replace("<path:filename>", "x.css").replace("<name>", "x")
        path = path.replace("<int:", "<").replace("<", "").replace(">", "")
        if not path.startswith("/"):
            path = "/" + path
    return path


@pytest.mark.parametrize("method", METHODS)
def test_non_public_routes_refuse_anonymous(app, method):
    """Every rule/method pair must answer an anonymous call like a refusal."""
    client = app.app.test_client()
    failures = []
    checked = 0
    rules = sorted(app.app.url_map.iter_rules(), key=lambda r: str(r))
    for rule in rules:
        if str(rule) in PUBLIC or method not in rule.methods - SKIP_METHODS:
            continue
        path = _reachable_path(rule)
        resp = client.open(path, method=method, json={})
        code = resp.status_code
        location = resp.headers.get("Location")
        # A refusal is any of: redirect to login, unauthorised, forbidden,
        # method-not-allowed, or a validation rejection of the empty body.
        anonymous_refused = code in REFUSALS
        redirected_to_login = code in REDIRECTS and "/login" in (location or "")
        checked += 1
        if not anonymous_refused:
            failures.append(
                f"{method} {rule} refuses anonymous: got {code} "
                f"(Location={location!r})")
        if code in REDIRECTS and not redirected_to_login:
            failures.append(
                f"{method} {rule} redirects to /login: Location={location!r}")
    # Some methods (DELETE, PATCH, PUT) have no routes in this app. That is the
    # documented state being asserted, not a skip: the parametrize still runs so
    # a future route cannot slip in unguarded. Any other method collecting zero
    # routes is a broken URL map and must fail.
    if checked == 0:
        assert method in {"DELETE", "PATCH", "PUT"}, \
            f"{method} matched no routes at all — URL map is broken"
        return
    assert not failures, "\n".join(failures)


@pytest.mark.parametrize("path", sorted(PUBLIC))
def test_public_allowlist_entry_is_a_real_route(app, path):
    """The allowlist must not rot: every entry must still be a real rule."""
    living = {str(r) for r in app.app.url_map.iter_rules()}
    assert path in living, "not in url_map -- delete the entry or fix the typo"


@pytest.mark.parametrize("path", sorted(PUBLIC))
def test_public_allowlist_entry_states_a_reason(path):
    assert PUBLIC[path].strip()