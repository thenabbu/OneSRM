"""Unit: supply-chain CI surface — pins the image-tag/rollback contract and the
blocking scan workflow. Static file checks, no server, no network.

Guards the two halves of the deploy story:
  1. compose must keep its default render byte-identical (OPENSRM_TAG unset =
     :latest) while allowing an explicit pin to roll the deploy back;
  2. build.yml must tag the image with the VERSION file's value next to
     :latest and the commit sha, and label the image with the same version;
  3. scans.yml must keep all four scans BLOCKING (gitleaks, pip-audit,
     pnpm audit, trivy) with SHA-pinned actions and read-only permissions — a
     silent drop back to report-only would change merge behaviour without a
     review-visible diff, and the accepted-finding allowlist must stay an
     explicit list of named advisories rather than a severity floor.
"""
import re
from pathlib import Path

import pytest

R = Path(__file__).resolve().parents[2]


def rd(p):
    return (R / p).read_text()


@pytest.fixture(scope="module")
def compose():
    return rd("docker-compose.yml")


@pytest.fixture(scope="module")
def build():
    return rd(".github/workflows/build.yml")


@pytest.fixture(scope="module")
def scans():
    return rd(".github/workflows/scans.yml")


@pytest.fixture(scope="module")
def scan_jobs(scans):
    jobs = re.findall(r"^  (\w[\w-]*):", scans.split("jobs:", 1)[1], re.M)
    blocks = {}
    for job in jobs:
        block = re.split(rf"^  {job}:\n", scans, flags=re.M)[1]
        blocks[job] = re.split(r"^  \w", block, flags=re.M)[0]
    return blocks


@pytest.fixture(scope="module")
def web_deps_block(scans):
    return re.split(r"^  web-deps:\n", scans, flags=re.M)[1].split("\n  image:")[0]


@pytest.fixture(scope="module")
def oclab():
    return rd(".github/workflows/cd-oclab.yml")


@pytest.fixture(scope="module")
def workflows():
    return sorted(p.name for p in (R / ".github/workflows").glob("*.yml"))


# ── 1. compose: pin-able image, byte-identical default ──────────────────────
def test_compose_image_line_is_opensrm_tag_interpolated(compose):
    assert re.search(
        r"^    image: ghcr\.io/thenabbu/opensrm:\$\{OPENSRM_TAG:-latest\}$",
        compose, re.M) is not None


def test_compose_rollback_doc_names_the_project_env_file(compose):
    assert "/docker/opensrm/.env" in compose and "docker compose pull" in compose


def test_compose_default_stays_latest(compose):
    # the interpolating form must still render :latest when the var is unset —
    # that equivalence is asserted by the string itself: ${VAR:-latest} is the
    # compose-documented "unset -> latest" operator, so pinning the literal here
    # is the contract; the rendered-config proof lives in the PR body.
    assert ":-latest" in compose


def test_compose_log_level_default_info_still_present(compose):
    # test_logging_telemetry's passthrough assertions must survive (regression
    # guard against a compose rewrite dropping the env lines it checks)
    assert "LOG_LEVEL=${LOG_LEVEL:-INFO}" in compose


def test_compose_ntfy_alert_url_passthrough_still_present(compose):
    assert "NTFY_ALERT_URL=${NTFY_ALERT_URL:-}" in compose


# ── 2. build.yml: VERSION tag + OCI labels ──────────────────────────────────
def test_build_reads_version_from_the_file(build):
    assert re.search(r"cat VERSION", build) is not None, (
        "the image tag must derive from the VERSION file (single source of truth)")


def test_build_tags_raw_version_value(build):
    assert re.search(r"type=raw,value=\$\{\{ steps\.version\.outputs\.version \}\}",
                     build) is not None


def test_build_publishes_latest_and_version_and_no_sha_tag(build):
    assert "type=raw,value=latest" in build and "type=sha" not in build, (
        "a sha tag makes GHCR name the package version after the commit "
        "(page read 'a9c2598' instead of '2.12.0')")


def test_version_is_emitted_last(build):
    """GHCR names a version by a tag it carries."""
    assert build.index("type=raw,value=latest") < build.index(
        "type=raw,value=${{ steps.version.outputs.version }}"), (
        "tag order decides the name a human reads in the package list")


def test_build_labels_version_from_version(build):
    # The gate and the tag list live in one `meta` job now: two build legs and a
    # merge must not each resolve them, or they can disagree about which push is
    # a release. The legs therefore read them as needs.meta.*.
    assert re.search(
        r"org\.opencontainers\.image\.version=\$\{\{ needs\.meta\.outputs\.version \}\}",
        build) is not None


def test_build_labels_revision_from_github_sha(build):
    assert re.search(
        r"org\.opencontainers\.image\.revision=\$\{\{ github\.sha \}\}",
        build) is not None


def test_build_verifies_the_pushed_image_revision_label(build):
    # The labels block only proves the EXPRESSION is in the workflow. Without this
    # step a mislabelled push is green and a deploy cannot say which code runs: the
    # artifact is read back and compared to the commit that built it. Keyed on the
    # pushed digest, never on :latest, which answers for whatever moved it last.
    assert re.search(r"docker inspect -f '\{\{index \.Config\.Labels "
                     r"\"org\.opencontainers\.image\.revision\"\}\}' \"\$img\"",
                     build) is not None \
        and 'steps.build.outputs.digest' in build \
        and '[ "$got" = "${{ github.sha }}" ]' in build, (
        "label expression present but never checked against the built artifact")


def test_revision_check_keys_on_the_digest_not_latest(build):
    assert 'steps.build.outputs.digest' in build \
        and re.search(r"opensrm:latest", build) is None


def test_no_hardcoded_version_literal_in_tags(build):
    # rollback integrity: the version tag must come from the file, not a literal —
    # a hardcoded tag would survive a release bump silently
    assert not re.search(r"type=raw,value=\d+\.\d+\.\d+", build)


def test_version_and_latest_tags_are_gated_on_a_real_version_change(build):
    # :VERSION and :latest may only move on a real VERSION bump; re-pushing them on
    # every main commit makes the version tag a moving target and destroys the
    # rollback point it exists for.
    assert "released == 'true'" in build, (
        "tags must be enable=<VERSION moved>, or :2.11.0 drifts with every commit")


def test_an_unreleased_commit_publishes_nothing(build):
    # Multi-arch pushes each leg by DIGEST and `merge` names the tag, so "publishes
    # nothing" is expressed differently: an unreleased commit falls back to a
    # cache-only build, and the only tag-writing job is skipped outright.
    assert "mode=type=cacheonly" in build \
        and "if: needs.meta.outputs.released == 'true'" in build, (
        "otherwise every docs commit mints an untagged package version")


def test_version_gate_asks_the_registry_instead_of_diffing_history(build):
    # The gate was DEAD for weeks and printed 'moved' on every push: checkout was
    # depth-1, so the baseline commit did not exist and the comparison fell through
    # to the always-released branch. It then broke the OTHER way: comparing
    # HEAD~1:VERSION still skipped a real release when a bump commit is followed by
    # another push to main, because the second push's baseline already carries the
    # new version. Measured on v2.12.1 - a Release exists, :2.12.1 returns 404,
    # :2.12.0 returns 200. Asking the registry is idempotent and repairs a cancelled
    # publish, so that is what this pins.
    assert "imagetools inspect" in build and "HEAD~1:VERSION" not in build, (
        "a history diff misses a bump that is followed by another push to main")


def test_build_records_provenance(build):
    """Provenance + SBOM make the artifact's origin and contents verifiable at
    deploy time instead of trusting a mutable tag."""
    assert "provenance: mode=max" in build


def test_build_records_an_sbom(build):
    assert "sbom: true" in build


def test_build_builds_both_architectures_on_native_runners(build):
    # Multi-arch is the reason this file changed: the package was amd64-only, so the
    # arm64 oclab VPS could not pull ANY published tag and had to build from source
    # on 2 vCPUs. Pin the pairing (platform <-> native runner) and the merge, or a
    # later edit can quietly drop one leg and reintroduce the original failure.
    assert "linux/amd64" in build and "ubuntu-latest" in build \
        and "linux/arm64" in build and "ubuntu-24.04-arm" in build, (
        "an amd64-only package cannot be pulled on the arm64 VPS")


def test_build_merges_the_legs_into_one_manifest_list(build):
    assert "push-by-digest=true" in build and "imagetools create" in build, (
        "two digests, one tag - or the package is single-arch again")


def test_the_merge_job_fails_when_an_architecture_is_missing(build):
    assert build.count("missing from") >= 2, (
        "a green merge only proves the API accepted it; read the manifest")


# ── 3. scans.yml: report-only surface ───────────────────────────────────────
def test_scans_has_the_four_scan_jobs(scan_jobs):
    assert set(scan_jobs) == {"secrets", "deps", "web-deps", "image"}, \
        str(sorted(scan_jobs))


@pytest.mark.parametrize("job", ["secrets", "deps", "web-deps", "image"])
def test_scan_job_blocks_the_merge(scan_jobs, job):
    # Blocking since 2026-11-05: the baseline was clean, so a finding is now a
    # red check instead of a summary line nobody reads. Re-introducing
    # `continue-on-error` on a scan is a maintainer decision and must be
    # deliberate, which is exactly what this pin makes it.
    assert "continue-on-error: true" not in scan_jobs[job], (
        "a scan that cannot fail the run is not a gate (docs/SCANS.md)")


def test_scans_default_permissions_read_only(scans):
    assert re.search(r"^permissions:\n  contents: read$", scans, re.M) is not None


def test_every_scan_action_is_sha_pinned(scans):
    uses = re.findall(r"uses: (\S+)@([0-9a-f]{40})", scans)
    assert len(uses) >= 4 and all(len(s) == 40 for _, s in uses), str([u for u in uses])


def test_gitleaks_scans_full_history(scans):
    assert "fetch-depth: 0" in scans


def test_pip_audit_audits_the_frozen_export_minus_git_lines(scans):
    assert "uv export --frozen --no-dev" in scans and "grep -v 'git+'" in scans


def test_trivy_filters_high_critical_with_a_fix_available(scans):
    assert "severity: HIGH,CRITICAL" in scans and "ignore-unfixed: true" in scans


def test_trivy_fails_the_job_on_a_fixable_cve(scans):
    assert "exit-code: 1" in scans


def test_pip_audit_raises_on_findings(scans):
    assert "raise SystemExit" in scans


def test_each_scan_writes_a_job_summary(scans):
    assert scans.count("GITHUB_STEP_SUMMARY") >= 3


def test_scans_run_pip_audit_from_the_locked_dev_group(scans):
    # uvx resolves the newest release on every run; the lockfile pins it.
    assert "uv run --locked pip-audit" in scans


def test_no_uvx_in_ci_or_gates():
    assert "uvx ruff" not in rd(".github/workflows/scans.yml") \
        and "uvx ruff" not in rd(".github/workflows/lint.yml") \
        and "uvx ruff" not in rd("scripts/gates.sh")


# ── 3b. the web-deps job: audits the lockfile, blocks on a new HIGH/CRITICAL ──
def test_pnpm_audit_reads_the_lockfile_and_never_installs(web_deps_block):
    assert "pnpm -C web audit --json" in web_deps_block \
        and "pnpm install" not in web_deps_block, (
        "an install step would run a dependency's postinstall on the runner")


def test_pnpm_audit_fails_the_job_on_an_unaccepted_high_critical(web_deps_block):
    assert "unaccepted HIGH/CRITICAL" in web_deps_block \
        and "sys.exit" in web_deps_block, (
        "pip-audit's lesson: the tool's own exit code is swallowed by `|| true`")


def test_pnpm_audit_fails_when_the_report_is_missing(web_deps_block):
    assert "the audit did not run" in web_deps_block, (
        "an unreachable registry must not read as a clean audit")


def test_pnpm_audit_accepted_set_is_an_explicit_ghsa_allowlist(web_deps_block):
    assert "ACCEPTED" in web_deps_block and "GHSA-fc5q-39xc-vjpf" in web_deps_block, (
        "acceptance is one named advisory, not a severity floor")


def test_pnpm_audit_runs_the_same_node_pin_as_the_web_job(web_deps_block):
    assert "node-version: '22'" in web_deps_block and "pnpm@9.15.9" in web_deps_block


# ── 4. the deploy path: exactly one, and its identity check is path-aware ────
# Run 44186834763 failed a CORRECT skip. The box already ran 2.12.1 (built from
# 274efc6 by the release merge); the trigger was a later docs merge (f0dbac4)
# that publishes nothing. The step compared the running revision label against
# the run's own commit, so every skip after a non-release push failed, and it
# could never pass: no push after a release can change that image.
#
# Both halves are pinned below - a skip must NOT compare the revision, and a
# real deploy MUST. A "fix" that drops the comparison entirely is the weaker
# version of this test and fails the second check.
def test_revision_is_only_compared_after_a_real_deploy(oclab):
    skip = oclab.find('if [ -n "$ALREADY" ]; then')
    rev = oclab.find('[ "$REV" = "$WANT_SHA" ]')
    assert skip != -1 and rev > skip, (
        "on the skip path the image predates this commit by design")


def test_revision_is_still_compared_after_a_real_deploy(oclab):
    assert oclab.find('[ "$REV" = "$WANT_SHA" ]') != -1, (
        "a mismatch after a real deploy must still fail the run")


def test_deployed_tag_is_asserted_on_both_paths(oclab):
    skip = oclab.find('if [ -n "$ALREADY" ]; then')
    tag = oclab.find('[ "$DEPLOYED" = "$WANT" ]')
    assert tag != -1 and tag < skip, (
        "the skip path asserts the tag instead of nothing")


def test_a_missing_revision_label_fails_the_run(oclab):
    assert '[ -n "$REV" ] || {' in oclab, (
        "an unlabelled image cannot be verified at all")


def test_the_identity_step_prints_what_it_compared(oclab):
    assert "echo \"compared: deployed=" in oclab


def test_only_one_workflow_deploys(workflows):
    # One deploy path. Lab CI deploy was deploy.yml: no secrets ever configured, so
    # it never ran. Pinning the absence stops a second path growing back by habit.
    assert "cd-oclab.yml" in workflows and "deploy.yml" not in workflows, \
        str(workflows)


def test_no_workflow_references_the_retired_lab_deploy_secret(workflows):
    # Match the whole name: OCLAB_DEPLOY_SSH contains LAB_DEPLOY_SSH as a
    # substring, and a plain `in` check fails on the workflow that is supposed to
    # keep working.
    lab_secret = re.compile(r"(?<![A-Z_])LAB_DEPLOY_SSH")
    assert not any(lab_secret.search(rd(f".github/workflows/{w}"))
                   for w in workflows), (
        "the gated lab workflow is gone; a secret name in a workflow is its ghost")


# ── 5. docs ─────────────────────────────────────────────────────────────────
@pytest.fixture(scope="module")
def scans_doc():
    return rd("docs/SCANS.md")


@pytest.mark.parametrize("tool", ["gitleaks", "pip-audit", "pnpm audit", "trivy"])
def test_scans_doc_documents_tool(scans_doc, tool):
    assert tool in scans_doc


def test_scans_doc_says_the_scans_block(scans_doc):
    # The doc said "report-only" for weeks while all four jobs blocked, and the pin
    # that was supposed to catch it asserted the STALE section instead (it required
    # "continue-on-error", which the workflow no longer contains). Pin the claim a
    # reader actually acts on.
    assert "block the merge" in scans_doc \
        and "report-only" not in scans_doc.lower()


def test_scans_doc_records_that_nothing_is_currently_accepted(scans_doc):
    assert "Current acceptances: none" in scans_doc


def test_the_workflow_accepts_no_advisory_right_now(scans):
    assert re.search(r"ACCEPTED = set\(\)", scans) is not None


def test_scans_doc_reports_the_blobatar_git_dep_gap(scans_doc):
    assert "blobatar" in scans_doc