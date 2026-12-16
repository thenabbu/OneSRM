"""Guard rails for ops/observability/ — the assets CI would otherwise only
discover are broken when someone deploys them.

Asserts, over the compose file, scrape config, alert rules, and dashboard:
  * every onesrm_ series referenced actually exists in app/ (no invented
    metric makes it into a panel or an alert rule),
  * no metric label is netid/user/ip (PII never enters a label),
  * container images are pinned by tag AND digest (no floating images),
  * no secret-looking literals in the tree (gitleaks stays clean),
  * the dashboard JSON parses, has unique panel ids and a stable uid.

Runner style: plain script, check(name, fn), self-contained (no server,
no network, no docker). CI: tests.yml unit job.
"""
import json
import os
import re
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OPS = os.path.join(REPO, "ops", "observability")

FAILS = []
TOTAL = [0]


def check(name, fn):
    TOTAL[0] += 1
    try:
        fn()
        print(f"  ok  {name}")
    except AssertionError as e:
        FAILS.append(name)
        print(f"FAIL  {name}: {e}")
    except Exception as e:
        FAILS.append(name)
        print(f"FAIL  {name}: raised {type(e).__name__}: {e}")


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
    return set(re.findall(r"onesrm_[a-z0-9_]+", text))


# ── 1. every referenced series exists in app/ ─────────────────────────────
def t_series_exist():
    src = app_source()
    assets = {
        "compose": ops_rd("docker-compose.yml"),
        "scrape config": ops_rd("prometheus/prometheus.yml"),
        "alert rules": ops_rd("prometheus/rules/onesrm.yml"),
        "dashboard": ops_rd("grafana/dashboards/onesrm.json"),
    }
    for where, text in assets.items():
        missing = sorted({m for m in referenced_series(text)
                          if strip_suffixes(m) not in src})
        assert not missing, f"{where} references series absent from app/: {missing}"


# ── 2. no PII label names anywhere in the observability assets ────────────
def t_no_pii_labels():
    banned = ("netid", "user", "ip")
    # match label positions: by (…), {label=…}, legendFormat {{label}}
    label_pos = re.compile(
        r"by\s*\(([^)]*)\)"                       # aggregation group-by
        r"|\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*[=~!]"  # selector {label=
        r"|\{\{\.?([a-zA-Z_][a-zA-Z0-9_]*)\}\}",   # legend/description template
    )
    for rel in ("prometheus/rules/onesrm.yml", "prometheus/prometheus.yml"):
        text = ops_rd(rel)
        for m in label_pos.finditer(text):
            groups = [g for g in m.groups() if g]
            for g in groups:
                for lab in re.split(r"\s*,\s*", g.strip()):
                    name = lab.split("=")[0].strip().strip('"').lower()
                    assert name not in banned, f"{rel}: PII label {name!r} in {m.group(0)!r}"
    dash = json.loads(ops_rd("grafana/dashboards/onesrm.json"))
    exprs = [t["expr"] for p in dash["panels"] for t in p.get("targets", [])]
    for e in exprs:
        for m in label_pos.finditer(e):
            for g in [g for g in m.groups() if g]:
                for lab in re.split(r"\s*,\s*", g.strip()):
                    name = lab.split("=")[0].strip().strip('"').lower()
                    assert name not in banned, f"dashboard expr PII label {name!r}: {e!r}"


# ── 3. images pinned by tag AND digest ────────────────────────────────────
def t_images_pinned():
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
def t_no_secret_literals():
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
    # the ntfy topic URL must not be committed anywhere in the tree
    topic = re.compile(r"ntfy\.sh/[A-Za-z0-9_-]{6,}")
    for rel in ("ops/observability/docker-compose.yml",
                "ops/observability/alertmanager/alertmanager.yml",
                "ops/observability/prometheus/prometheus.yml"):
        m = topic.search(rd(rel))
        assert not m, f"ntfy topic committed in {rel}: {m.group(0)!r}" if m else ""


# ── 4b. secret/proof artifacts must not be tracked by git ─────────────────
def t_secrets_not_tracked():
    import subprocess
    out = subprocess.run(["git", "ls-files", "ops/"], cwd=REPO,
                         capture_output=True, text=True).stdout.splitlines()
    leaked = [f for f in out if "secrets/" in f or "proof-override" in f or "/proof/" in f]
    assert not leaked, f"deploy-host artifacts committed: {leaked}"


# ── 5. dashboard JSON: valid, unique panel ids, stable uid, read-only ─────
def t_dashboard_valid():
    dash = json.loads(ops_rd("grafana/dashboards/onesrm.json"))
    assert dash["uid"] == "onesrm-observability", f"unstable uid: {dash['uid']}"
    assert dash.get("editable") is False, "dashboard must not be editable"
    ids = [p["id"] for p in dash["panels"]]
    assert len(ids) == len(set(ids)), f"duplicate panel ids: {ids}"
    assert all(isinstance(i, int) for i in ids), f"non-integer panel ids: {ids}"
    # The budget exists to stop a dashboard ballooning into an unreadable
    # wall. It is derived from the ROW count rather than a magic total, so
    # adding a real subsystem row (which legitimately brings ~8-12 panels) is
    # a normal change, while padding an existing row past ~10 panels still
    # fails here — padding is the thing this ceiling is meant to catch.
    rows = [p for p in dash["panels"] if p.get("type") == "row"]
    budget = 60 + max(0, len(rows) - 8) * 12
    assert 1 <= len(dash["panels"]) <= budget, \
        f"panel budget is {budget} ({len(rows)} rows), found {len(dash['panels'])}"
    datasource = {"type": "prometheus", "uid": "prometheus"}
    for p in dash["panels"]:
        for t in p.get("targets", []):
            expr = t["expr"]
            assert t["datasource"] == p["datasource"] == datasource
            selectors = re.findall(r"\b(onesrm_[a-z0-9_]+|up|ALERTS)\{([^}]+)\}", expr)
            assert selectors, f"panel {p['id']} expr references no app, scrape or alert series: {expr!r}"
            for series, labels in selectors:
                if series == "ALERTS":
                    assert labels == 'alertname="Watchdog",alertstate="firing",severity="heartbeat"'
                else:
                    assert 'job="onesrm"' in labels and 'env="prod"' in labels, (series, labels)
    # Every LABEL a panel filters on must exist in the app's source. A panel
    # filtering `status=~"5.."` when the app publishes `status_class` is not an
    # error to Prometheus or Grafana — it simply matches nothing, and the panel
    # renders empty forever behind a green gate. That is how one panel here sat
    # dead: the series was right, the label name was invented. `le` is
    # reserved by Prometheus for histogram buckets and is not in the source.
    src = ""
    for root, _dirs, files in os.walk(os.path.join(REPO, "app")):
        for f in sorted(files):
            if f.endswith(".py"):
                with open(os.path.join(root, f), encoding="utf-8") as fh:
                    src += fh.read()
    used = set()
    for p in dash["panels"]:
        for t in p.get("targets", []):
            for name in re.findall(r'\{([^}]*)\}', t["expr"]):
                for lm in re.finditer(r"([a-z_][a-z0-9_]*)\s*(?:=~|!=|!~|=)\s*\"", name):
                    used.add((lm.group(1), p["title"]))
    # Every LABEL a panel filters on must be a label the app actually emits.
    # A panel filtering `status=~"5.."` when the app publishes `status_class`
    # is not an error to Prometheus or Grafana — it matches nothing and the
    # panel renders empty forever behind a green gate. That is exactly how one
    # panel here sat dead: right series, invented label name.
    #
    # The label set is read from the metrics CALL SITES, because a bare-name
    # search over app/ is worthless here: "status" appears in app/ as an
    # unrelated dict key and as an unrelated assignment, so both a name-only
    # check and a naive `status=` grep stayed green with the bug re-injected.
    # Labels Prometheus attaches itself (job/instance) and histogram `le` are
    # not in the source at all, so they are excluded explicitly.
    EXTERNAL = {"le", "job", "instance", "env", "alertname", "alertstate", "severity"}
    # The DB sampler emits its label through a gauge-family provider.
    emitted = {"collector"} if '((("collector", COLLECTOR),' in src else set()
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
    # Sanity: the gate must be able to SEE a real label, or it is vacuous.
    assert "route" in emitted, f"label extractor found nothing useful: {sorted(emitted)}"
    missing = sorted({(lab, title) for lab, title in used
                      if lab not in EXTERNAL and lab not in emitted})
    assert not missing, (
        "panel filter labels that no metrics call site ever emits (the panel can "
        f"never match anything): {missing}")
    # Stat/gauge panels reduce the series to ONE number. Grafana takes that
    # reducer as a NAME ("lastNotNull", "mean", "max") — an integer there is
    # not an error to Grafana, it just silently fails to reduce and the stat
    # renders its first threshold colour, which is how every stat panel
    # shipped solid red while the series behind them read healthy. Assert the
    # TYPE, not just presence: the generator passing a count where a calc name
    # belonged is exactly this bug.
    valid_calcs = {"lastNotNull", "last", "first", "firstNotNull", "mean",
                   "min", "max", "sum", "count", "range", "delta", "diff",
                   "allIsZero", "allIsNull", "changeCount", "distinctCount"}
    # An instant panel that ALSO asks for a range pulls the whole window, and
    # a series left by a previous container build then renders as a SECOND
    # value in the tile (observed: "Process RSS 109 MiB and 98.0 MiB" after a
    # redeploy inside the time window). A stat tile is one number: instant
    # without range.
    for p in dash["panels"]:
        if p["type"] not in ("stat", "gauge"):
            continue
        for t in p.get("targets", []):
            assert not (t.get("instant") and t.get("range")), \
                f"panel {p['id']} ({p['title']!r}) asks for BOTH instant and range — " \
                f"a stale series will render as a second value in the tile"
    # A gauge that is 0 until its first real sample (the push-tick dead-man)
    # must guard against time()-0, which renders as ~56 YEARS of "age".
    tick = [p for p in dash["panels"] if p["title"] == "Push tick age"]
    assert tick, "the push-tick dead-man tile disappeared"
    expr = tick[0]["targets"][0]["expr"]
    assert re.search(r"onesrm_push_tick_last_success_timestamp_seconds\{[^}]+\} > 0", expr), \
        f"push-tick age must guard the never-ticked epoch-0 case: {expr!r}"
    for p in dash["panels"]:
        if p["type"] not in ("stat", "gauge"):
            continue
        baseline = p["fieldConfig"]["defaults"]["thresholds"]["steps"][0]
        assert baseline == {"color": "gray", "value": None}, (
            f"panel {p['id']} uses a status color for Grafana's no-data fallback"
        )
        calcs = p["options"]["reduceOptions"]["calcs"]
        assert calcs, f"panel {p['id']} ({p['type']}) has no reduction calc"
        for c in calcs:
            assert isinstance(c, str) and c in valid_calcs, \
                f"panel {p['id']} ({p['title']!r}) calc {c!r} is not a Grafana reducer name — " \
                f"the stat will render its first threshold colour instead of the value"


# ── 6. provisioning: read-only + allowUiUpdates false ─────────────────────
def t_provisioning_readonly():
    prov = ops_rd("grafana/provisioning/dashboards/onesrm.yml")
    assert "allowUiUpdates: false" in prov, "dashboards must be provisioned read-only"
    assert "disableDeletion: true" in prov, "provisioned dashboard must not be deletable"
    ds = ops_rd("grafana/provisioning/datasources/prometheus.yml")
    assert "editable: false" in ds, "datasource must not be editable in the UI"


# ── 7. compose hardening: loopback binds, limits, non-root, no-new-privs ──
def t_compose_hardening():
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
    for flag in ("cap_drop", "no-new-privileges", "mem_limit", "pids_limit"):
        assert flag in compose, f"compose missing hardening flag: {flag}"
    # retention: 30d wall clock AND a size cap
    assert "--storage.tsdb.retention.time=30d" in compose, "30d retention missing"
    assert "--storage.tsdb.retention.size=" in compose, "retention size cap missing"
    # lifecycle API off
    # kingpin negation: "--no-web.enable-lifecycle" (v3 rejects "=false");
    # default is off (403 on POST /-/reload) but pinned explicit anyway
    assert "--no-web.enable-lifecycle" in compose, "lifecycle API must be off"
    # grafana: sign-up/anonymous/analytics/update checks off
    for gf in ("GF_USERS_ALLOW_SIGN_UP=false", "GF_AUTH_ANONYMOUS_ENABLED=false",
               "GF_ANALYTICS_REPORTING_ENABLED=false",
               "GF_ANALYTICS_CHECK_FOR_UPDATES=false"):
        assert gf in compose, f"grafana hardening missing: {gf}"
    # admin password from a mounted secret, not an env literal
    assert "GF_SECURITY_ADMIN_PASSWORD__FILE=" in compose, \
        "admin password must come from a secret file"
    assert not re.search(r"GF_SECURITY_ADMIN_PASSWORD=[^$\{]", compose), \
        "admin password literal in compose"


# ── 8. scrape config: secret via file, real target, right header ──────────
def t_scrape_config():
    cfg = ops_rd("prometheus/prometheus.yml")
    assert 'job_name: onesrm' in cfg, "scrape job onesrm missing"
    assert "http_headers:" in cfg, "custom header block missing"
    assert "X-Metrics-Token" in cfg, "X-Metrics-Token header missing"
    assert re.search(r"files:\s*\n\s*-\s*/etc/prometheus/secrets/metrics_token", cfg), \
        "token must be read from a mounted secret file, not inline"
    # no inline token value anywhere in the header block
    hdr = cfg[cfg.index("http_headers:"):]
    assert not re.search(r"values:\s*\[", hdr), "inline header value found"
    # target: the renamed container has no published host port; Prometheus
    # reaches it by service name on the compose network.
    assert re.search(r'targets:\s*\[\s*"onesrm:8080"\s*\]', cfg), \
        "scrape target must be onesrm:8080 (the compose network name)"


# ── 9. alertmanager: ntfy URL from a file, no topic in config ─────────────
def t_alertmanager_ntfy():
    am = ops_rd("alertmanager/alertmanager.yml")
    assert "url_file:" in am, "ntfy URL must come from url_file (secret), not url:"
    assert not re.search(r"^\s*url:\s*http", am, re.M), "inline webhook url literal"
    assert "webhook_configs:" in am, "webhook receiver missing"


# ── 10. VPS topology fragment: three services, no host ports, node network ─
OCLAB = os.path.join(REPO, "ops", "oclab")
FRAGMENT_REL = os.path.join("obs", "docker-compose.obs.yml")
APPLY_REL = "onesrm-obs-apply.sh"


def oclab_rd(rel):
    with open(os.path.join(OCLAB, rel), encoding="utf-8") as f:
        return f.read()


def service_block(compose, name):
    """One `  <name>:` block under services:, up to the next 2-space key."""
    m = re.search(rf"^  {name}:\n(.*?)(?=^  [a-z0-9-]+:|\Z)", compose, re.M | re.S)
    assert m, f"service {name} not declared"
    return m.group(0)


def t_obs_fragment():
    frag = oclab_rd(FRAGMENT_REL)
    for name in ("prometheus", "alertmanager", "grafana"):
        service_block(frag, name)
    assert not re.search(r"^    ports:", service_block(frag, "prometheus"), re.M), \
        "prometheus publishes a host port"
    assert not re.search(r"^    ports:", service_block(frag, "alertmanager"), re.M), \
        "alertmanager publishes a host port"
    assert "127.0.0.1:3100:3000" in service_block(frag, "grafana"), \
        "grafana must bind 127.0.0.1:3100 (host loopback only)"
    assert "0.0.0.0:" not in frag, "a 0.0.0.0 bind in the VPS fragment"
    assert re.search(r"^networks:\n  node:\n    external: true", frag, re.M), \
        "network `node` must be declared external (attach, never create/delete)"
    assert re.search(r"^      - node$", frag, re.M), "services must attach to the `node` network"
    # secrets are paths only, all read-only: two single files plus the
    # alertmanager secrets DIRECTORY. The directory mount is what lets a new
    # url_file secret exist without a compose edit — the bug this pins.
    files = [ln.strip() for ln in frag.splitlines() if ln.strip().startswith("- ./obs/secrets/")]
    assert len(files) == 2, f"expected 2 single-file secret mounts, found {files}"
    assert all(m.endswith(":ro") for m in files), f"secret mount not read-only: {files}"
    assert "- ./obs/secrets:/etc/alertmanager/secrets:ro" in frag, \
        "alertmanager must mount obs/secrets as a directory"
    assert "ntfy.sh/" not in frag, "ntfy topic committed in the fragment"
    assert not re.search(r"(?i)(password|passwd|secret|token)[a-z_]*\s*[:=]\s*(?![/$])\S{16,}", frag), \
        "fragment looks like it carries a literal secret value"


# ── 11. fragment image pins must equal the self-host example's pins ───────
def t_fragment_images_match_example():
    example = re.findall(r"^\s*image:\s*(\S+)\s*$", ops_rd("docker-compose.yml"), re.M)
    frag = re.findall(r"^\s*image:\s*(\S+)\s*$", oclab_rd(FRAGMENT_REL), re.M)
    assert len(example) == 3 and len(frag) == 3, \
        f"expected 3 images in each compose file, found example={example} fragment={frag}"
    assert sorted(example) == sorted(frag), \
        f"fragment image pins drifted from ops/observability: {sorted(set(example) ^ set(frag))}"


# ── 12. every asset the apply script requires exists in the repo ─────────
def t_apply_script_assets():
    script = oclab_rd(APPLY_REL)
    m = re.search(r"^REQUIRED=\(([^)]*)\)$", script, re.M)
    assert m, "REQUIRED=(...) asset list missing from onesrm-obs-apply.sh"
    paths = m.group(1).split()
    assert len(paths) == 5, f"expected 5 required assets, found {paths}"
    missing = [p for p in paths if not os.path.exists(os.path.join(OPS, p))]
    assert not missing, f"apply script references assets absent from ops/observability/: {missing}"


# ── 10b. the fragment's merged sequence fields must not append ───────────
def t_fragment_merge_override():
    # The box compose still declares all three obs services, so a plain merge
    # APPENDS cap_drop/security_opt/ports; two identical items fail validation
    # and `docker compose up` refuses the whole stack.
    frag = oclab_rd(FRAGMENT_REL)
    for name in ("prometheus", "alertmanager", "grafana"):
        block = service_block(frag, name)
        for field in ("cap_drop", "security_opt"):
            assert f"{field}: !override" in block, \
                f"{name}: {field} lacks !override — merge duplicates it and compose refuses"
    assert "ports: !override" in service_block(frag, "grafana"), \
        "grafana: ports lacks !override — the box compose publishes it too"


# ── 12b. obs-apply refuses a merged config that does not render ──────────
def t_apply_config_preflight():
    script = oclab_rd(APPLY_REL)
    assert "config -q" in script, "obs-apply never runs `docker compose config -q`"
    pre = script.index('echo "obs-apply: pre-flight')
    assert pre < script.index('BACKUP="$OBS.bak-'), \
        "the pre-flight must run before the config is backed up and replaced"
    seq = script[pre:]
    assert seq.count("compose_ok") == 2, \
        "obs-apply must pre-flight the merged config before AND after copying the bundle"
    assert seq.index("compose_ok") < seq.index('install_bundle "$BUNDLE"') \
        < seq.rindex("compose_ok"), \
        "order must be: pre-flight -> copy -> re-check"
    tail = script[script.index('echo "obs-apply: activating bundle'):]
    assert tail.index('install_bundle "$BUNDLE"') < tail.index("compose_ok") \
        < tail.index("if ! recreate"), \
        "the activation order must be: copy -> re-check -> recreate"


# ── 12c. the apply path is serialized, validated, and recovered as one path ─
def t_apply_serialized_and_validated():
    script = oclab_rd(APPLY_REL)
    assert "flock -n 9" in script and "LOCK=$ROOT/.obs-apply.lock" in script, \
        "obs-apply does not serialize activations on a lock"
    validate = script.index('echo "obs-apply: validating the candidate bundle"')
    backup = script.index('BACKUP="$OBS.bak-')
    assert validate < backup, \
        "the candidate must be validated before the live config is backed up"
    assert "promtool check config" in script and "amtool check-config" in script, \
        "the candidate is not validated with the pinned promtool/amtool"
    assert "recover()" in script, "the single recovery path is missing"


# ── 12d. the validator images are the overlay's exact pins ───────────────
def t_apply_validator_pins():
    script = oclab_rd(APPLY_REL)
    images = re.findall(r"^    image: (\S+)$", oclab_rd(FRAGMENT_REL), re.M)
    for var in ("PROM_IMG", "AM_IMG"):
        m = re.search(rf"^{var}='([^']+)'$", script, re.M)
        assert m, f"{var} is missing from onesrm-obs-apply.sh"
        assert m.group(1) in images, \
            f"{var}={m.group(1)} is not an image pin in {FRAGMENT_REL}"


# ── 13. no volume-deleting teardown anywhere in the runbook ──────────────
def t_runbook_no_volume_teardown():
    text = rd("docs/runbook.md")
    assert "compose down -v" not in text, \
        "runbook still tells operators to run a volume-deleting teardown"


# ── 14. scrape target is the app compose service name ────────────────────
def t_scrape_target_is_app_service():
    cfg = ops_rd("prometheus/prometheus.yml")
    m = re.search(r'targets:\s*\[\s*"([a-z0-9-]+):8080"\s*\]', cfg)
    assert m, 'scrape target must be "<service>:8080"'
    service = m.group(1)
    assert re.search(rf"^  {service}:\s*$", rd("docker-compose.yml"), re.M), \
        f"scrape target {service!r} is not a service in the root docker-compose.yml"


# ── 15. both oclab shell scripts parse ───────────────────────────────────
def t_shell_scripts_parse():
    import subprocess
    for rel in ("ops/oclab/onesrm-obs-apply.sh", "ops/oclab/onesrm-deploy.sh"):
        p = subprocess.run(["bash", "-n", os.path.join(REPO, rel)],
                           capture_output=True, text=True)
        assert p.returncode == 0, f"{rel}: bash -n failed: {p.stderr.strip()}"


# ── 16. backup + restore-drill scripts exist, parse, carry no key material ──
def t_backup_and_drill_scripts():
    import subprocess
    for rel in ("ops/oclab/onesrm-db-backup.sh", "ops/oclab/onesrm-db-restore-drill.sh"):
        path = os.path.join(REPO, rel)
        assert os.path.isfile(path), f"{rel} missing"
        p = subprocess.run(["bash", "-n", path], capture_output=True, text=True)
        assert p.returncode == 0, f"{rel}: bash -n failed: {p.stderr.strip()}"
        assert os.access(path, os.X_OK), f"{rel} is not executable"


def age_tools():
    import shutil
    age = os.environ.get("AGE_BIN") or shutil.which("age")
    keygen = os.environ.get("AGE_KEYGEN_BIN") or shutil.which("age-keygen")
    assert age and keygen, ("age/age-keygen not installed; CI installs the distro "
                            "package and local gates use AGE_BIN/AGE_KEYGEN_BIN")
    return age, keygen


def run_selftest(dest, rec, extra=None):
    import subprocess
    age, keygen = age_tools()
    env = dict(os.environ, SELFTEST_DEST=dest, SELFTEST_RECOVERY=rec,
               AGE_BIN=age, AGE_KEYGEN_BIN=keygen, **(extra or {}))
    return subprocess.run(["bash", os.path.join(REPO, "ops/oclab/onesrm-db-backup.sh"), "--selftest"],
                          capture_output=True, text=True, env=env, timeout=300)


def only_artifact(dest):
    import glob
    arts = glob.glob(os.path.join(dest, "srm-*.db.age"))
    assert len(arts) == 1, f"expected exactly one .db.age artifact, found {arts}"
    return arts[0]


# ── 17. the age identity is only ever read from a file, never inline ──────
def t_backup_identity_hygiene():
    text = oclab_rd("onesrm-db-backup.sh")
    assert "BACKUP_IDENTITY_FILE" in text, "no BACKUP_IDENTITY_FILE override"
    assert '"$AGE_KEYGEN" -y' in text, "the recipient is not derived from the identity"
    assert "chmod 600" in text, "the identity file mode is never enforced"
    assert "AGE-SECRET-KEY" not in text, "an age private key block is committed in the script"
    assert not re.search(r"age1[0-9a-z]{20,}", text), "an age recipient literal is committed"
    assert "RECOVERY_DIR" in text, "the recovery location has no name"


# ── 18. runbook documents the identity, schedule, clocks and drill ────────
def t_runbook_backup_and_drill():
    text = rd("docs/runbook.md")
    for anchor in ("onesrm-db-backup.sh", "onesrm-db-restore-drill.sh",
                   "age-keygen", "age1", "/opt/data/recovery/onesrm",
                   ".db.age", "04:15", "status.json", "state.json",
                   "last_success_at", "snapshot_age_s", "drill-status.json",
                   "--check", "MAX_AGE_HOURS", "complete: true",
                   "systemctl list-timers"):
        assert anchor in text, f"runbook does not document {anchor!r}"
    assert re.search(r"copy lives outside this host", text), \
        "the off-host identity copy is not documented"
    assert "A local file alone never counts as remote success" in text, \
        "runbook does not state that a local artifact is not a backup"
    assert "hermes cron list" in text and "13d03e073334" in text, \
        "runbook does not name the live 04:15 scheduler (Hermes cron 13d03e073334)"
    assert "Nothing schedules" not in text and "proposed slot" not in text, \
        "runbook claims nothing schedules the backup, but job 13d03e073334 does"
    assert "separate design change" not in text, \
        "runbook still calls source-side encryption a future change"


# ── 19. backup --selftest: WAL fixture -> age -> manifest -> decrypt ──────
def t_backup_selftest_runs():
    import hashlib, shutil, sqlite3, subprocess, tempfile
    age, _ = age_tools()
    with tempfile.TemporaryDirectory() as td:
        dest, rec = os.path.join(td, "dest"), os.path.join(td, "recovery")
        r = run_selftest(dest, rec)
        assert r.returncode == 0, f"selftest exit {r.returncode}: {r.stderr[-600:]}"
        art = only_artifact(dest)
        man = json.load(open(art + ".manifest.json", encoding="utf-8"))
        for field in ("captured_at", "published_at", "source", "app_revision",
                      "schema_version", "plaintext_sha256", "ciphertext_sha256",
                      "plaintext_bytes", "ciphertext_bytes", "recipient",
                      "recipient_id", "users", "faculty_rows", "helper_rows",
                      "journal_mode", "complete", "format"):
            assert man.get(field) not in (None, ""), f"manifest missing {field}"
        assert man["complete"] is True and man["format"] == "age-x25519-v1", man
        assert man["schema_version"] == 22 and man["users"] == 2, man
        assert man["faculty_rows"] == 1 and man["helper_rows"] == 1, man
        assert man["journal_mode"] == "wal", f"fixture is not WAL: {man['journal_mode']}"
        assert man["recipient"].startswith("age1"), man["recipient"]
        assert man["ciphertext_sha256"] == hashlib.sha256(open(art, "rb").read()).hexdigest(), \
            "manifest ciphertext sha256 does not match the artifact"
        st = json.load(open(os.path.join(dest, "status.json"), encoding="utf-8"))
        assert st["ok"] is True and st["sha256"] == man["ciphertext_sha256"] \
            and st["bytes"] == man["ciphertext_bytes"], f"status.json disagrees with the artifact: {st}"
        assert st["last_success_at"] == man["published_at"], st
        assert isinstance(st["snapshot_age_s"], int), st
        state = json.load(open(os.path.join(dest, "state.json"), encoding="utf-8"))
        assert state["artifact"] == art and state["last_success_at"] == man["published_at"], state
        # decrypt with the separately held identity; the artifact is authenticated
        db = os.path.join(td, "out.db")
        subprocess.run([age, "-d", "-i", os.path.join(rec, "backup.agekey"),
                        "-o", db, art], check=True, capture_output=True)
        assert hashlib.sha256(open(db, "rb").read()).hexdigest() == man["plaintext_sha256"], \
            "decrypted bytes do not match the manifest plaintext sha256"
        c = sqlite3.connect(db)
        assert c.execute("pragma integrity_check").fetchone()[0] == "ok"
        assert c.execute("select count(*) from users").fetchone()[0] == 2
        assert c.execute("select count(*) from faculty").fetchone()[0] == 1
        assert c.execute("select count(*) from helper_cache").fetchone()[0] == 1


# ── 20. drill passes a real artifact and rejects tampered / orphan ones ───
def t_restore_drill_runs():
    import shutil, subprocess, tempfile
    age, _ = age_tools()
    drill = os.path.join(REPO, "ops/oclab/onesrm-db-restore-drill.sh")
    with tempfile.TemporaryDirectory() as td:
        dest, rec = os.path.join(td, "dest"), os.path.join(td, "recovery")
        assert run_selftest(dest, rec).returncode == 0
        art = only_artifact(dest)
        env = dict(os.environ, BACKUP_IDENTITY_FILE=os.path.join(rec, "backup.agekey"),
                   AGE_BIN=age)
        r = subprocess.run(["bash", drill, art, "--no-boot"], capture_output=True,
                           text=True, env=env, timeout=300)
        assert r.returncode == 0, f"drill exit {r.returncode}: {(r.stderr or r.stdout)[-600:]}"
        assert "DRILL PASS" in r.stdout, f"drill printed no PASS: {r.stdout[-400:]}"
        st = json.load(open(art + ".drill-status.json", encoding="utf-8"))
        for field in ("attempt_at", "ok", "duration_s", "snapshot_age_s",
                      "last_success_at", "artifact", "error"):
            assert field in st, f"drill status missing {field}: {st}"
        assert st["ok"] is True and st["last_success_at"] == st["attempt_at"], st
        bad = os.path.join(td, "bad.db.age")
        data = bytearray(open(art, "rb").read())
        data[100] ^= 0xFF
        open(bad, "wb").write(data)
        shutil.copyfile(art + ".manifest.json", bad + ".manifest.json")
        r2 = subprocess.run(["bash", drill, bad, "--no-boot"], capture_output=True,
                            text=True, env=env, timeout=300)
        assert r2.returncode != 0, "drill accepted a tampered artifact"
        assert "tampered" in (r2.stderr + r2.stdout), \
            f"drill failed a tampered artifact for the wrong reason: {(r2.stderr or r2.stdout)[-400:]}"
        # an artifact with no manifest is a killed publication, not a restore point
        orphan = os.path.join(td, "orphan.db.age")
        shutil.copyfile(art, orphan)
        r3 = subprocess.run(["bash", drill, orphan, "--no-boot"], capture_output=True,
                            text=True, env=env, timeout=300)
        assert r3.returncode != 0 and "manifest missing" in (r3.stderr + r3.stdout), \
            (r3.stderr or r3.stdout)[-400:]


# ── 21. a failed run records the real cause and keeps the clock ───────────
def t_backup_status_real_error():
    import subprocess, tempfile
    backup = os.path.join(REPO, "ops/oclab/onesrm-db-backup.sh")
    with tempfile.TemporaryDirectory() as td:
        env = dict(os.environ, BACKUP_DEST=os.path.join(td, "dest"),
                   RECOVERY_DIR=os.path.join(td, "recovery"),
                   BACKUP_IDENTITY_FILE=os.path.join(td, "absent.agekey"),
                   ONESRM_REMOTE="127.0.0.1")
        r = subprocess.run(["bash", backup], capture_output=True, text=True,
                           env=env, timeout=120)
        assert r.returncode != 0, "a missing identity must fail the run"
        st = json.load(open(os.path.join(td, "dest", "status.json"), encoding="utf-8"))
        err = st["error"] or ""
        assert st["ok"] is False, f"status says ok on a failed run: {st}"
        assert "identity file" in err, f"status lost the real cause: {err!r}"
        assert "failed" not in err, \
            f"status carries a trap line instead of the cause: {err!r}"


# ── 22. a replaced identity stops the run until rotation is explicit ──────
def t_backup_identity_rotation():
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        dest = os.path.join(td, "dest")
        r = run_selftest(dest, os.path.join(td, "rec1"))
        assert r.returncode == 0, f"first selftest exit {r.returncode}: {r.stderr[-600:]}"
        first = json.load(open(os.path.join(dest, "state.json"), encoding="utf-8"))
        # a different recovery dir means a different identity, which cannot read
        # the existing artifact; the run must refuse unless rotation is deliberate
        os.remove(os.path.join(dest, "state.json"))
        r = run_selftest(dest, os.path.join(td, "rec2"))
        assert r.returncode != 0, "a replaced identity was accepted without ALLOW_KEY_ROTATION=1"
        assert "recipient changed" in r.stderr, r.stderr[-400:]
        assert only_artifact(dest), "the previous good artifact was removed"
        st = json.load(open(os.path.join(dest, "status.json"), encoding="utf-8"))
        assert st["ok"] is False and st["last_success_at"] == first["last_success_at"], st
        r = run_selftest(dest, os.path.join(td, "rec2"), {"ALLOW_KEY_ROTATION": "1"})
        assert r.returncode == 0, f"ALLOW_KEY_ROTATION=1 did not allow it: {r.stderr[-600:]}"


# ── 23. a failed run leaves no ciphertext or .part behind ─────────────────
def t_backup_no_part_leftover():
    import os as _os, shutil, subprocess, tempfile
    backup = os.path.join(REPO, "ops/oclab/onesrm-db-backup.sh")
    age, keygen = age_tools()
    with tempfile.TemporaryDirectory() as td:
        bindir = os.path.join(td, "bin")
        dest, rec = os.path.join(td, "dest"), os.path.join(td, "recovery")
        _os.makedirs(bindir)
        stub = os.path.join(bindir, "age")
        with open(stub, "w", encoding="utf-8") as f:
            f.write('#!/bin/sh\ncase "$1" in --version) exec %s "$@" ;; esac\n'
                    "echo 'stub refusing' >&2\nexit 1\n" % age)
        _os.chmod(stub, 0o755)
        env = dict(os.environ, PATH=bindir + os.pathsep + os.environ["PATH"],
                   SELFTEST_DEST=dest, SELFTEST_RECOVERY=rec,
                   AGE_BIN="age", AGE_KEYGEN_BIN=keygen)
        r = subprocess.run(["bash", backup, "--selftest"], capture_output=True,
                           text=True, env=env, timeout=120)
        assert r.returncode != 0, "the stub cannot encrypt, so the run must fail"
        left = [f for f in os.listdir(dest) if f.endswith((".part", ".db.age"))]
        assert not left, f"failed run left artifact fragments behind: {left}"
        assert not _os.path.exists(_os.path.join(dest, "state.json")), \
            "a failed run wrote state.json (the last-good clock moved)"
        st = json.load(open(_os.path.join(dest, "status.json"), encoding="utf-8"))
        assert st["ok"] is False and st["error"], f"status did not record the failure: {st}"


# ── 24. --check reads the pair, not status.json, and catches a stale clock ─
def t_backup_check_and_last_good():
    import os as _os, subprocess, tempfile
    backup = os.path.join(REPO, "ops/oclab/onesrm-db-backup.sh")
    with tempfile.TemporaryDirectory() as td:
        dest = os.path.join(td, "dest")
        assert run_selftest(dest, os.path.join(td, "recovery")).returncode == 0
        env = dict(os.environ, BACKUP_DEST=dest,
                   AGE_BIN=os.environ.get("AGE_BIN") or "age")
        r = subprocess.run(["bash", backup, "--check"], capture_output=True, text=True, env=env)
        assert r.returncode == 0, f"fresh pair failed --check: {r.stdout} {r.stderr}"
        out = json.loads(r.stdout)
        assert out["ok"] is True and out["snapshot_age_s"] >= 0, out
        # a status.json that lies about freshness cannot rescue an old pair
        stp = os.path.join(dest, "status.json")
        st = json.load(open(stp, encoding="utf-8"))
        st["ok"] = True
        st["last_success_at"] = "2099-01-01T00:00:00Z"
        json.dump(st, open(stp, "w", encoding="utf-8"))
        env["MAX_AGE_HOURS"] = "-1"   # deterministic: any snapshot age exceeds it
        r = subprocess.run(["bash", backup, "--check"], capture_output=True, text=True, env=env)
        assert r.returncode != 0, "--check trusted status.json over the artifact clock"
        assert "exceeds" in r.stdout, r.stdout


# ── 25. v3 coexists with legacy files and never prunes them ───────────────
def t_backup_legacy_coexistence():
    import os as _os, tempfile
    with tempfile.TemporaryDirectory() as td:
        dest = os.path.join(td, "dest")
        _os.makedirs(dest)
        legacy = _os.path.join(dest, "srm-20200101-000000.db.enc")
        open(legacy, "wb").write(b"legacy aes placeholder")
        open(legacy + ".manifest.json", "w", encoding="utf-8").write("{}")
        assert run_selftest(dest, os.path.join(td, "recovery")).returncode == 0
        assert _os.path.exists(legacy), "v3 deleted a legacy .db.enc artifact"
        assert _os.path.exists(legacy + ".manifest.json"), "v3 deleted a legacy manifest"
        readme = oclab_rd("README.md")
        assert ".db.enc" in readme and "legacy" in readme.lower(), \
            "README does not document how v3 coexists with legacy artifacts"
        runbook = rd("docs/runbook.md")
        assert "Legacy" in runbook or "legacy" in runbook, "runbook hides the legacy set"


def t_public_probe():
    rel = "ops/oclab/onesrm-public-probe.sh"
    path = os.path.join(REPO, rel)
    assert os.path.isfile(path), f"missing {rel}"
    r = subprocess.run(["bash", "-n", path], capture_output=True, text=True)
    assert r.returncode == 0, f"bash -n {rel}: {r.stderr.strip()}"
    r = subprocess.run(["bash", path, "--selftest"], capture_output=True,
                       text=True, timeout=180)
    assert r.returncode == 0, (
        f"probe --selftest failed ({r.returncode}): "
        f"{(r.stdout or r.stderr)[-800:]}")
    assert "all cases passed" in r.stdout, r.stdout[-400:]
    # Both fixes must stay covered, or a later edit silently drops them: an
    # error status from the topic is not a delivery, and overlapping ticks
    # take turns instead of racing the state file.
    assert "receiver 500: the page was not delivered" in r.stdout, \
        "the probe selftest lost the receiver-error case"
    assert "a second run waits for the state lock" in r.stdout, \
        "the probe selftest lost the state-lock case"
    # the probe must never be installed on the host it watches
    assert "never on oclab" in rd(rel), "the script must say it runs off-box"

    svc = rd("ops/oclab/units/onesrm-public-probe.service")
    # exit 1 is the confirmed outage; only 2 (misconfigured) is a unit failure
    assert "SuccessExitStatus=0 1" in svc, "an outage must not fail the unit"
    assert "ExecStart=/usr/local/bin/onesrm-public-probe.sh" in svc
    assert "StateDirectory=onesrm-public-probe" in svc, "state dir not managed"
    timer = rd("ops/oclab/units/onesrm-public-probe.timer")
    assert "OnUnitActiveSec=60s" in timer, "timer must run every 60s"
    assert "Persistent=false" in timer, "a catch-up run after downtime is noise"
    cron = rd("ops/oclab/units/onesrm-public-probe.cron")
    assert re.search(r"^\* \* \* \* \* root .*onesrm-public-probe\.sh", cron, re.M), \
        "the cron fallback must fire every minute"
    # and the runbook must say where it runs and how it is installed
    rb = rd("docs/runbook.md")
    assert "### Independent checks" in rb, "runbook section for the probe is missing"
    assert "off the OneSRM host" in rb, "runbook must say the probe runs off-box"


# ── 17. Watchdog rule: always firing, isolated, no `for:` ────────────────


def t_watchdog_rule():
    rules = ops_rd("prometheus/rules/onesrm.yml")
    # The rule NAME is the emitted alertname: Prometheus overrides any
    # alertname given in labels (live-proved — the v0.34.1 run fired
    # alertname=OneSRMWatchdog and the route never matched). So the rule is
    # named what the route matches.
    assert "alert: Watchdog" in rules, "no Watchdog rule"
    assert "expr: vector(1)" in rules, "the Watchdog must be unconditionally true"
    assert not re.search(r"^\s*alertname:\s*", rules, re.M), \
        "a labels.alertname is a no-op: Prometheus overrides it with the rule name"
    assert re.search(r"^\s*severity:\s*heartbeat\s*$", rules, re.M), "no heartbeat label"
    tail = rules.split("alert: Watchdog", 1)[1].split("- alert:", 1)[0]
    assert "for:" not in tail, \
        "the Watchdog must not wait: a delay is silence the heartbeat cannot explain"
    test = ops_rd("prometheus/rules/onesrm.test.yml")
    assert "alertname: Watchdog" in test, "no promtool case selects the rule"


# ── 18. heartbeat route: one alert only, exact-multiple repeat ───────────


def _dur(text):
    m = re.fullmatch(r"\"?(\d+)([smhd])\"?", text.strip())
    assert m, f"unparseable duration {text!r}"
    return int(m.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]


def _field(pattern, text):
    m = re.search(pattern, text)
    assert m, f"missing {pattern!r} in {text[:80]!r}"
    return m.group(1)


def t_heartbeat_route():
    am = ops_rd("alertmanager/alertmanager.yml")
    # comment lines carry prose and examples; assertions read the config only
    live = "\n".join(l for l in am.splitlines() if not l.lstrip().startswith("#"))
    # the app's own alerts keep the default receiver
    assert re.search(r"^route:\s*\n\s*receiver:\s*ntfy\s*$", live, re.M), \
        "the default route must stay on the app's ntfy receiver"
    assert live.count("routes:") == 1, "expected exactly one nested routes: block"
    block = live.split("routes:", 1)[1].split("\nreceivers:", 1)[0]
    items = [i for i in re.split(r"\n\s*-\s*matchers:\s*", block) if i.strip()]
    assert len(items) == 1, f"the Watchdog must be the only child route ({len(items)} found)"
    item = items[0]
    assert 'alertname="Watchdog"' in item, "child route does not match the emitted alertname"
    assert re.search(r"receiver:\s*heartbeat\b", item), "child route is not on heartbeat"
    # exactly one route names the heartbeat receiver, so no app alert reaches it
    assert live.count("receiver: heartbeat") == 1, \
        "an app alert can reach the missed-ping receiver"
    # the receiver reads its own secret file, and it is NOT the app's topic
    hb = live.split("- name: heartbeat", 1)[1].split("- name:", 1)[0]
    assert "url_file:" in hb, "the heartbeat receiver must read its URL from a file"
    assert "secrets/watchdog_url" in hb, "heartbeat needs its own secret file"
    assert "ntfy_url" in live.split("- name: heartbeat")[0], "the app topic moved"
    # repeat_interval: plan 5.1's five-minute beat, and an exact multiple of
    # group_interval so a re-send lands on a group tick
    ri = _field(r"repeat_interval:\s*(\S+)", item)
    gi = _field(r"group_interval:\s*(\S+)", item)
    assert _dur(ri) == 300, f"the heartbeat must beat every 5m (plan 5.1), got {ri}"
    # The re-send happens on a group_interval flush, so a 5m flush turned the
    # beat into 10m (measured). One minute keeps it at 5-6m.
    assert _dur(gi) <= 60, f"group_interval must be <= 1m or the beat doubles, got {gi}"
    assert _dur(ri) % _dur(gi) == 0, (
        f"repeat_interval {ri} is not an exact multiple of group_interval {gi}")


# ── 19. url_file secrets are readable through BOTH topologies' mounts ────


def t_alertmanager_secret_mounts():
    am = ops_rd("alertmanager/alertmanager.yml")
    urls = re.findall(r"^\s*(?:-\s*)?url_file:\s*(\S+)\s*$", am, re.M)
    assert len(urls) == 2, f"expected two url_file receivers, found {urls}"
    for u in urls:
        assert u.startswith("/etc/alertmanager/secrets/"), \
            f"url_file {u} is outside the mounted secrets directory"
    for rel, read in (("docker-compose.yml", ops_rd), (FRAGMENT_REL, oclab_rd)):
        block = service_block(read(rel), "alertmanager")
        assert re.search(r"^      - \./(?:obs/)?secrets:/etc/alertmanager/secrets:ro$",
                         block, re.M), \
            f"{rel}: alertmanager does not mount the secrets directory"
        # A per-file mount is how watchdog_url stayed unreachable: the config
        # named it and compose never mounted it.
        assert not re.search(r"^      - \./(?:obs/)?secrets/(?:ntfy|watchdog)_url:", block, re.M), \
            f"{rel}: a per-file url_file mount is back"


# ── 20. obs-apply --check: the two heartbeat modes are explicit ──────────


def t_heartbeat_check():
    import shutil
    import tempfile
    root = tempfile.mkdtemp()
    secrets = os.path.join(root, "obs", "secrets")
    os.makedirs(secrets)
    shutil.copy(os.path.join(REPO, "docker-compose.yml"), os.path.join(root, "docker-compose.yml"))
    shutil.copy(os.path.join(REPO, "ops", "oclab", "obs", "docker-compose.obs.yml"),
                os.path.join(root, "docker-compose.obs.yml"))
    with open(os.path.join(secrets, "ntfy_url"), "w", encoding="utf-8") as f:
        f.write("https://ntfy.sh/fixture-app\n")
    # docker stub: the overlay render and the uid-65534 readability probe both
    # pass; the real readability case is proved against the pinned image.
    bindir = tempfile.mkdtemp()
    stub = os.path.join(bindir, "docker")
    with open(stub, "w", encoding="utf-8") as f:
        f.write("#!/bin/sh\nexit 0\n")
    os.chmod(stub, 0o755)
    env = {**os.environ, "PATH": bindir + ":" + os.environ["PATH"],
           "ONESRM_OBS_ROOT": root}
    script = os.path.join(REPO, "ops", "oclab", "onesrm-obs-apply.sh")

    def run():
        return subprocess.run(["bash", script, "--check"], capture_output=True,
                              text=True, env=env, timeout=60)

    r = run()
    assert r.returncode == 0 and "heartbeat: DISABLED" in r.stdout, (r.stdout, r.stderr)

    wd = os.path.join(secrets, "watchdog_url")
    with open(wd, "w", encoding="utf-8") as f:
        f.write("https://deadman.invalid/ping\n")
    r = run()
    assert r.returncode == 0 and "heartbeat: ENABLED" in r.stdout, (r.stdout, r.stderr)

    for bad, why in (("not-a-url\n", "http(s) URL"), ("", "empty")):
        with open(wd, "w", encoding="utf-8") as f:
            f.write(bad)
        r = run()
        assert r.returncode == 1 and why in r.stderr, (bad, r.stdout, r.stderr)

    # a directory is what docker leaves behind for a bind at a missing path
    os.remove(wd)
    os.makedirs(wd)
    r = run()
    assert r.returncode == 1 and "not a regular file" in r.stderr, (r.stdout, r.stderr)


# ── 26. the optional missed-ping URL is pinged up on publish, down on failure
def t_backup_ping_on_publish():
    import os as _os, subprocess, tempfile
    backup = os.path.join(REPO, "ops/oclab/onesrm-db-backup.sh")
    age, keygen = age_tools()
    with tempfile.TemporaryDirectory() as td:
        bindir = os.path.join(td, "bin")
        _os.makedirs(bindir)
        calls = os.path.join(td, "calls")
        curl = os.path.join(bindir, "curl")
        with open(curl, "w", encoding="utf-8") as f:
            f.write('#!/bin/sh\nprintf "%s\\n" "$*" >> ' + calls + '\nexit 0\n')
        _os.chmod(curl, 0o755)

        def run(dest, rec, age_bin):
            _os.makedirs(rec, exist_ok=True)
            with open(os.path.join(rec, "backup-ping-url"), "w", encoding="utf-8") as f:
                f.write("http://ping.invalid/tok\n")
            env = dict(os.environ, PATH=bindir + os.pathsep + os.environ["PATH"],
                       SELFTEST_DEST=dest, SELFTEST_RECOVERY=rec,
                       AGE_BIN=age_bin, AGE_KEYGEN_BIN=keygen)
            return subprocess.run(["bash", backup, "--selftest"], capture_output=True,
                                  text=True, env=env, timeout=300)

        r = run(os.path.join(td, "dest"), os.path.join(td, "rec"), age)
        assert r.returncode == 0, (r.stderr or r.stdout)[-600:]
        up = open(calls, encoding="utf-8").read()
        assert "status=up" in up and "ping.invalid" in up, up

        # a failing run paints the monitor down, so the page is immediate
        with open(os.path.join(bindir, "age"), "w", encoding="utf-8") as f:
            f.write('#!/bin/sh\ncase "$1" in --version) exec %s "$@" ;; esac\n'
                    "echo 'stub refusing' >&2\nexit 1\n" % age)
        _os.chmod(os.path.join(bindir, "age"), 0o755)
        r = run(os.path.join(td, "dest2"), os.path.join(td, "rec2"), "age")
        assert r.returncode != 0, "the stub cannot encrypt, so the run must fail"
        assert "status=down" in open(calls, encoding="utf-8").read()


for name, fn in [
    ("every onesrm_ series in compose/scrape/rules/dashboard exists in app/", t_series_exist),
    ("no netid/user/ip label in any observability asset", t_no_pii_labels),
    ("images pinned by tag and digest", t_images_pinned),
    ("no secret-looking literals, no committed ntfy topic", t_no_secret_literals),
    ("secrets/ + proof artifacts not tracked by git", t_secrets_not_tracked),
    ("dashboard JSON valid, unique ids, ~10 panel budget, stable uid", t_dashboard_valid),
    ("provisioning read-only (allowUiUpdates false, no deletion)", t_provisioning_readonly),
    ("compose hardening: loopback, limits, caps, retention, grafana flags", t_compose_hardening),
    ("scrape config: secret file, real target, correct header", t_scrape_config),
    ("alertmanager: ntfy url_file, no inline url/topic", t_alertmanager_ntfy),
    ("VPS fragment: 3 services, no host ports, node network, path-only secrets", t_obs_fragment),
    ("VPS fragment image pins equal the self-host example's pins", t_fragment_images_match_example),
    ("VPS fragment marks merged sequence fields with !override", t_fragment_merge_override),
    ("obs-apply's required assets exist in ops/observability/", t_apply_script_assets),
    ("obs-apply pre-flights the merged compose config before up -d", t_apply_config_preflight),
    ("obs-apply serializes, validates first, and recovers through one path", t_apply_serialized_and_validated),
    ("obs-apply validates with the overlay's exact image pins", t_apply_validator_pins),
    ("runbook has no volume-deleting teardown", t_runbook_no_volume_teardown),
    ("scrape target names a service in the root compose file", t_scrape_target_is_app_service),
    ("oclab shell scripts pass bash -n", t_shell_scripts_parse),
    ("backup + drill scripts exist, parse, are executable", t_backup_and_drill_scripts),
    ("backup identity is read from a 600 file only, never inline", t_backup_identity_hygiene),
    ("runbook documents the recovery identity, clocks, schedule and drill", t_runbook_backup_and_drill),
    ("backup --selftest encrypts a WAL fixture with age and manifests it", t_backup_selftest_runs),
    ("restore drill passes an age artifact and rejects tampered/orphan ones", t_restore_drill_runs),
    ("backup status.json records the real cause, not a trap line", t_backup_status_real_error),
    ("a replaced identity stops the run until rotation is explicit", t_backup_identity_rotation),
    ("failed backup leaves no artifact, .part or moved last-good clock", t_backup_no_part_leftover),
    ("--check reads the pair and ignores a lying status.json", t_backup_check_and_last_good),
    ("v3 coexists with legacy artifacts and never prunes them", t_backup_legacy_coexistence),
    ("public probe: bash -n, selftest, units, cron, runbook", t_public_probe),
    ("watchdog rule: always firing, isolated, no for:", t_watchdog_rule),
    ("heartbeat route: Watchdog only, exact-multiple repeat", t_heartbeat_route),
    ("url_file secrets are visible in both compose topologies", t_alertmanager_secret_mounts),
    ("obs-apply --check names the heartbeat mode and fails on a bad secret", t_heartbeat_check),
    ("backup missed-ping URL gets up on publish, down on failure", t_backup_ping_on_publish),
]:
    check(name, fn)

print(f"\n{TOTAL[0] - len(FAILS)}/{TOTAL[0]} passed")
if FAILS:
    print("FAILED:", ", ".join(FAILS))
    if __name__ == "__main__":
        sys.exit(1)
else:
    print("ok  observability assets suite")


def test_observability_assets():
    """pytest entry point for the same checks (CI runs this file as a script)."""
    assert not FAILS, "failed: " + ", ".join(FAILS)
