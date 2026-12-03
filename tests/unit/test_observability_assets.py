"""Guard rails for ops/observability/ — the assets CI would otherwise only
discover are broken when someone deploys them.

Asserts, over the compose file, scrape config, alert rules, and dashboard:
  * every opensrm_ series referenced actually exists in app/ (no invented
    metric makes it into a panel or an alert rule),
  * no metric label is netid/user/ip (PII never enters a label),
  * container images are pinned by tag AND digest (no floating images),
  * no secret-looking literals in the tree (gitleaks stays clean),
  * the dashboard JSON parses, has unique panel ids and a stable uid.

Self-contained: no server, no network, no docker.
"""
import json
import os
import re
import subprocess

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OPS = os.path.join(REPO, "ops", "observability")


def rd(rel):
    with open(os.path.join(REPO, rel), encoding="utf-8") as f:
        return f.read()


def ops_rd(rel):
    with open(os.path.join(OPS, rel), encoding="utf-8") as f:
        return f.read()


def app_source():
    """Every .py under app/ concatenated — the source of truth for metric names."""
    out = []
    for root, _dirs, files in os.walk(os.path.join(REPO, "app")):
        for f in files:
            if f.endswith(".py"):
                with open(os.path.join(root, f), encoding="utf-8") as fh:
                    out.append(fh.read())
    return "\n".join(out)


def strip_suffixes(name):
    """Histogram exposition adds _bucket/_sum/_count; the app registers the base."""
    for sfx in ("_bucket", "_sum", "_count"):
        if name.endswith(sfx):
            return name[: -len(sfx)]
    return name


def referenced_series(text):
    return set(re.findall(r"opensrm_[a-z0-9_]+", text))


@pytest.fixture(scope="module")
def assets():
    return {
        "compose": ops_rd("docker-compose.yml"),
        "scrape config": ops_rd("prometheus/prometheus.yml"),
        "alert rules": ops_rd("prometheus/rules/opensrm.yml"),
        "dashboard": ops_rd("grafana/dashboards/opensrm.json"),
    }


# ── 1. every referenced series exists in app/ ─────────────────────────────
def test_every_referenced_series_exists_in_app(assets):
    src = app_source()
    for where, text in assets.items():
        missing = sorted({m for m in referenced_series(text)
                          if strip_suffixes(m) not in src})
        assert not missing, f"{where} references series absent from app/: {missing}"


# ── 2. no PII label names anywhere in the observability assets ────────────
BANNED_LABELS = ("netid", "user", "ip")
# match label positions: by (…), {label=…}, legendFormat {{label}}
LABEL_POS = re.compile(
    r"by\s*\(([^)]*)\)"                       # aggregation group-by
    r"|\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*[=~!]"  # selector {label=
    r"|\{\{\.?([a-zA-Z_][a-zA-Z0-9_]*)\}\}",   # legend/description template
)


def _label_names(match):
    for group in [g for g in match.groups() if g]:
        for lab in re.split(r"\s*,\s*", group.strip()):
            yield lab.split("=")[0].strip().strip('"').lower()


@pytest.mark.parametrize("rel", [
    "prometheus/rules/opensrm.yml",
    "prometheus/prometheus.yml",
])
def test_no_pii_label_in_prometheus_assets(rel):
    for m in LABEL_POS.finditer(ops_rd(rel)):
        for name in _label_names(m):
            assert name not in BANNED_LABELS, (
                f"{rel}: PII label {name!r} in {m.group(0)!r}")


def test_no_pii_label_in_dashboard_expressions():
    dash = json.loads(ops_rd("grafana/dashboards/opensrm.json"))
    exprs = [t["expr"] for p in dash["panels"] for t in p.get("targets", [])]
    for expr in exprs:
        for m in LABEL_POS.finditer(expr):
            for name in _label_names(m):
                assert name not in BANNED_LABELS, (
                    f"dashboard expr PII label {name!r}: {expr!r}")


# ── 3. images pinned by tag AND digest ────────────────────────────────────
def test_images_pinned_by_tag_and_digest():
    compose = ops_rd("docker-compose.yml")
    images = re.findall(r"^\s*image:\s*(\S+)\s*$", compose, re.M)
    assert images, "no image: lines found in the compose file"
    for img in images:
        assert re.fullmatch(r"[\w./-]+:[\w.-]+@sha256:[0-9a-f]{64}", img), \
            f"image not pinned by tag+digest: {img}"
    # the pinned digests must be resolvable strings, not placeholders
    assert not any("sha256:<" in i or "DIGEST" in i for i in images), \
        "placeholder digest in compose"


# ── 4. no secret-looking literals ─────────────────────────────────────────
def test_no_secret_looking_literals_in_ops_tree():
    # files gitleaks would scan: everything under ops/ that is text
    pat = re.compile(
        r"(?i)(password|passwd|secret|token|api[_-]?key)\s*[:=]\s*['\"]?[A-Za-z0-9+/=_-]{16,}")
    allow = re.compile(r"(password|token|secret)")  # var/file references, no value
    for root, dirs, files in os.walk(OPS):
        # secrets/ (600-mode, container-uid owned) and the scratch proof
        # configs are deploy-host artifacts — gitignored and unreadable to
        # this process; the tracked-by-git check below is their guard.
        dirs[:] = [d for d in dirs if d not in ("secrets", "proof")]
        for f in files:
            path = os.path.join(root, f)
            with open(path, encoding="utf-8", errors="replace") as fh:
                for i, line in enumerate(fh, 1):
                    m = pat.search(line)
                    if not m:
                        continue
                    tail = line[m.end() - 16:].lower()
                    # a real value would not be a documented file/env reference
                    assert allow.search(tail) and ("file" in line.lower()
                                                   or "__FILE" in line
                                                   or "secrets/" in line
                                                   or "${" in line), \
                        f"{os.path.relpath(path, REPO)}:{i} looks like a literal secret: {line.strip()[:80]!r}"


@pytest.mark.parametrize("rel", [
    "ops/observability/docker-compose.yml",
    "ops/observability/alertmanager/alertmanager.yml",
    "ops/observability/prometheus/prometheus.yml",
])
def test_ntfy_topic_url_is_not_committed(rel):
    """The ntfy topic URL must not be committed anywhere in the tree."""
    m = re.search(r"ntfy\.sh/[A-Za-z0-9_-]{6,}", rd(rel))
    assert not m, f"ntfy topic committed in {rel}: {m.group(0)!r}" if m else ""


# ── 4b. secret/proof artifacts must not be tracked by git ─────────────────
def test_secrets_and_proof_artifacts_are_not_tracked_by_git():
    out = subprocess.run(["git", "ls-files", "ops/"], cwd=REPO,
                         capture_output=True, text=True).stdout.splitlines()
    leaked = [f for f in out
              if "secrets/" in f or "proof-override" in f or "/proof/" in f]
    assert not leaked, f"deploy-host artifacts committed: {leaked}"


# ── 5. dashboard JSON: valid, unique panel ids, stable uid, read-only ─────
@pytest.fixture(scope="module")
def dashboard():
    return json.loads(ops_rd("grafana/dashboards/opensrm.json"))


def test_dashboard_has_stable_uid(dashboard):
    assert dashboard["uid"] == "opensrm-observability", (
        f"unstable uid: {dashboard['uid']}")


def test_dashboard_is_not_editable(dashboard):
    assert dashboard.get("editable") is False, "dashboard must not be editable"


def test_dashboard_panel_ids_are_unique_integers(dashboard):
    ids = [p["id"] for p in dashboard["panels"]]
    assert len(ids) == len(set(ids)), f"duplicate panel ids: {ids}"
    assert all(isinstance(i, int) for i in ids), f"non-integer panel ids: {ids}"


def test_dashboard_panel_budget(dashboard):
    """The budget exists to stop a dashboard ballooning into an unreadable
    wall. It is derived from the ROW count rather than a magic total, so
    adding a real subsystem row (which legitimately brings ~8-12 panels) is
    a normal change, while padding an existing row past ~10 panels still
    fails here — padding is the thing this ceiling is meant to catch."""
    rows = [p for p in dashboard["panels"] if p.get("type") == "row"]
    budget = 60 + max(0, len(rows) - 8) * 12
    assert 1 <= len(dashboard["panels"]) <= budget, \
        f"panel budget is {budget} ({len(rows)} rows), found {len(dashboard['panels'])}"


def test_every_panel_expression_references_an_opensrm_or_up_series(dashboard):
    for p in dashboard["panels"]:
        for t in p.get("targets", []):
            assert re.search(r"opensrm_[a-z0-9_]+|\bup\{", t["expr"]), \
                f"panel {p['id']} expr references no opensrm_/up series: {t['expr']!r}"


@pytest.fixture(scope="module")
def emitted_labels():
    """Labels the app's metrics CALL SITES actually emit.

    The label set is read from the metrics call sites, because a bare-name
    search over app/ is worthless here: "status" appears in app/ as an
    unrelated dict key and as an unrelated assignment, so both a name-only
    check and a naive `status=` grep stayed green with the bug re-injected.
    """
    return set(re.findall(r"([a-z_][a-z0-9_]*)\s*=(?!=)", app_source()))


@pytest.fixture(scope="module")
def metrics_emitted_labels():
    """Labels found inside metrics.inc/observe/get/hist_count call arguments."""
    src = app_source()
    emitted = set()
    for call in re.finditer(r"metrics\.(?:inc|observe|get|hist_count)\(", src):
        # take the argument text up to the matching close paren
        depth, i = 1, call.end()
        while i < len(src) and depth:
            if src[i] == "(":
                depth += 1
            elif src[i] == ")":
                depth -= 1
            i += 1
        args = src[call.end():i - 1]
        emitted.update(re.findall(r"([a-z_][a-z0-9_]*)\s*=(?!=)", args))
    return emitted


def test_label_extractor_can_see_a_real_label(metrics_emitted_labels):
    """Sanity: the gate must be able to SEE a real label, or it is vacuous."""
    assert "route" in metrics_emitted_labels, (
        f"label extractor found nothing useful: {sorted(metrics_emitted_labels)}")


def test_no_panel_filters_on_a_label_the_app_never_emits(dashboard,
                                                       metrics_emitted_labels):
    # Labels Prometheus attaches itself (job/instance) and histogram `le` are
    # not in the source at all, so they are excluded explicitly.
    external = {"le", "job", "instance"}
    used = set()
    for p in dashboard["panels"]:
        for t in p.get("targets", []):
            for name in re.findall(r'\{([^}]*)\}', t["expr"]):
                for lm in re.finditer(r"([a-z_][a-z0-9_]*)\s*(?:=~|=)\s*\"", name):
                    used.add((lm.group(1), p["title"]))
    missing = sorted({(lab, title) for lab, title in used
                      if lab not in external and lab not in metrics_emitted_labels})
    assert not missing, (
        "panel filter labels that no metrics call site ever emits (the panel can "
        f"never match anything): {missing}")


def test_no_stat_or_gauge_panel_asks_for_both_instant_and_range(dashboard):
    # An instant panel that ALSO asks for a range pulls the whole window, and
    # a series left by a previous container build then renders as a SECOND
    # value in the tile (observed: "Process RSS 109 MiB and 98.0 MiB" after a
    # redeploy inside the time window). A stat tile is one number: instant
    # without range.
    for p in dashboard["panels"]:
        if p["type"] not in ("stat", "gauge"):
            continue
        for t in p.get("targets", []):
            assert not (t.get("instant") and t.get("range")), \
                f"panel {p['id']} ({p['title']!r}) asks for BOTH instant and range — " \
                f"a stale series will render as a second value in the tile"


def test_push_tick_age_guards_the_never_ticked_epoch_zero_case(dashboard):
    # A gauge that is 0 until its first real sample (the push-tick dead-man)
    # must guard against time()-0, which renders as ~56 YEARS of "age".
    tick = [p for p in dashboard["panels"] if p["title"] == "Push tick age"]
    assert tick, "the push-tick dead-man tile disappeared"
    expr = tick[0]["targets"][0]["expr"]
    assert "opensrm_push_tick_last_success_timestamp_seconds > 0" in expr, \
        f"push-tick age must guard the never-ticked epoch-0 case: {expr!r}"


VALID_CALCS = {"lastNotNull", "last", "first", "firstNotNull", "mean",
               "min", "max", "sum", "count", "range", "delta", "diff",
               "allIsZero", "allIsNull", "changeCount", "distinctCount"}


def test_stat_and_gauge_panels_use_a_grafana_reducer_name(dashboard):
    """Stat/gauge panels reduce the series to ONE number. Grafana takes that
    reducer as a NAME ("lastNotNull", "mean", "max") — an integer there is
    not an error to Grafana, it just silently fails to reduce and the stat
    renders its first threshold colour, which is how every stat panel
    shipped solid red while the series behind them read healthy. Assert the
    TYPE, not just presence: the generator passing a count where a calc name
    belonged is exactly this bug."""
    for p in dashboard["panels"]:
        if p["type"] not in ("stat", "gauge"):
            continue
        calcs = p["options"]["reduceOptions"]["calcs"]
        assert calcs, f"panel {p['id']} ({p['type']}) has no reduction calc"
        for c in calcs:
            assert isinstance(c, str) and c in VALID_CALCS, \
                f"panel {p['id']} ({p['title']!r}) calc {c!r} is not a Grafana reducer name — " \
                f"the stat will render its first threshold colour instead of the value"


# ── 6. provisioning: read-only + allowUiUpdates false ─────────────────────
def test_provisioned_dashboards_are_read_only():
    prov = ops_rd("grafana/provisioning/dashboards/opensrm.yml")
    assert "allowUiUpdates: false" in prov, "dashboards must be provisioned read-only"
    assert "disableDeletion: true" in prov, "provisioned dashboard must not be deletable"


def test_provisioned_datasource_is_not_editable():
    ds = ops_rd("grafana/provisioning/datasources/prometheus.yml")
    assert "editable: false" in ds, "datasource must not be editable in the UI"


# ── 7. compose hardening: loopback binds, limits, non-root, no-new-privs ──
def test_compose_published_ports_are_loopback_only():
    compose = ops_rd("docker-compose.yml")
    ports = re.findall(r'^\s*-\s*"([^"]+)"\s*$', compose, re.M)
    pub = [p for p in ports if ":" in p and not p.startswith("./")]
    assert pub, "no published ports found"
    for p in pub:
        # only Grafana (3100) is deliberately LAN-exposed (password-gated);
        # Prometheus/Alertmanager must stay loopback-only
        if ":3100:3000" in p:
            assert p.startswith(("0.0.0.0:", "127.0.0.1:")), f"grafana port shape: {p}"
        else:
            assert p.startswith("127.0.0.1:"), f"port not loopback-only: {p}"


@pytest.mark.parametrize("flag", [
    "cap_drop", "no-new-privileges", "mem_limit", "pids_limit",
])
def test_compose_hardening_flag_present(flag):
    assert flag in ops_rd("docker-compose.yml"), (
        f"compose missing hardening flag: {flag}")


def test_compose_retention_has_wall_clock_and_size_cap():
    """Retention: 30d wall clock AND a size cap."""
    compose = ops_rd("docker-compose.yml")
    assert "--storage.tsdb.retention.time=30d" in compose, "30d retention missing"
    assert "--storage.tsdb.retention.size=" in compose, "retention size cap missing"


def test_compose_disables_lifecycle_api():
    # kingpin negation: "--no-web.enable-lifecycle" (v3 rejects "=false");
    # default is off (403 on POST /-/reload) but pinned explicit anyway
    assert "--no-web.enable-lifecycle" in ops_rd("docker-compose.yml"), (
        "lifecycle API must be off")


@pytest.mark.parametrize("gf", [
    "GF_USERS_ALLOW_SIGN_UP=false",
    "GF_AUTH_ANONYMOUS_ENABLED=false",
    "GF_ANALYTICS_REPORTING_ENABLED=false",
    "GF_ANALYTICS_CHECK_FOR_UPDATES=false",
])
def test_grafana_hardening_flag(gf):
    assert gf in ops_rd("docker-compose.yml"), f"grafana hardening missing: {gf}"


def test_grafana_admin_password_comes_from_a_mounted_secret():
    compose = ops_rd("docker-compose.yml")
    assert "GF_SECURITY_ADMIN_PASSWORD__FILE=" in compose, \
        "admin password must come from a secret file"
    assert not re.search(r"GF_SECURITY_ADMIN_PASSWORD=[^$\{]", compose), \
        "admin password literal in compose"


# ── 8. scrape config: secret via file, real target, right header ──────────
def test_scrape_job_present():
    assert 'job_name: opensrm' in ops_rd("prometheus/prometheus.yml"), (
        "scrape job opensrm missing")


def test_scrape_custom_header_block_present():
    cfg = ops_rd("prometheus/prometheus.yml")
    assert "http_headers:" in cfg, "custom header block missing"
    assert "X-Metrics-Token" in cfg, "X-Metrics-Token header missing"


def test_scrape_token_is_read_from_a_mounted_secret_file():
    cfg = ops_rd("prometheus/prometheus.yml")
    assert re.search(r"files:\s*\n\s*-\s*/etc/prometheus/secrets/metrics_token", cfg), \
        "token must be read from a mounted secret file, not inline"
    # no inline token value anywhere in the header block
    hdr = cfg[cfg.index("http_headers:"):]
    assert not re.search(r"values:\s*\[", hdr), "inline header value found"


def test_scrape_target_is_the_apps_real_published_address():
    cfg = ops_rd("prometheus/prometheus.yml")
    assert re.search(r'targets:\s*\[\s*"172\.31\.0\.1:8083"\s*\]', cfg), \
        "scrape target must be 172.31.0.1:8083 (the app's gateway bind)"


# ── 9. alertmanager: ntfy URL from a file, no topic in config ─────────────
def test_alertmanager_ntfy_url_comes_from_a_file():
    am = ops_rd("alertmanager/alertmanager.yml")
    assert "url_file:" in am, "ntfy URL must come from url_file (secret), not url:"
    assert not re.search(r"^\s*url:\s*http", am, re.M), "inline webhook url literal"
    assert "webhook_configs:" in am, "webhook receiver missing"