#!/usr/bin/env bash
# OneSRM public service probe — the check that survives the OneSRM host.
#
# RUN IT OFF THE BOX. It is installed on the lab host and never on oclab: a
# probe that dies with the machine it watches has proved nothing. See
# ops/oclab/README.md for the install and docs/runbook.md for the operations.
#
# Checks, in order, each capped at 10s: DNS, TLS handshake, GET /healthz == 200,
# GET /login == 200 with no redirect, and the login body is the real form and
# not a maintenance/interstitial page. Two consecutive failures page; the first
# success after a paging streak sends one recovery message, retried on the next
# passing tick if the delivery fails. A notification counts only when the topic
# answers 2xx — a 4xx/5xx over a working transport is not a delivery. The state
# file is a flat JSON written atomically (temp file + rename), and an exclusive
# lock on it serializes overlapping ticks; a state write that cannot land exits 2.
#
# Delivery is its own ntfy topic, read from a file — deliberately NOT the
# Alertmanager route, so a dead Prometheus or Alertmanager cannot silence the
# probe. Both topics are secrets; neither URL appears in this tree.
#
# Exit: 0 healthy (or one failure, still inside the grace window),
#       1 confirmed failing streak, 2 misconfigured.
#   --state PATH   state file (default /var/lib/onesrm-public-probe/state.json)
#   --selftest     stub-curl cases for pass/fail/recovery; 0 all pass, 1 any fail
set -u

BASE=${PROBE_BASE_URL:-https://srm.200871.xyz}
BASE=${BASE%/}
HOST=${BASE#*://}
HOST=${HOST%%/*}
HOST=${HOST%%:*}
NTFY_FILE=${PROBE_NTFY_URL_FILE:-/etc/onesrm-public-probe/ntfy_url}
STATE=/var/lib/onesrm-public-probe/state.json
FAILS_TO_ALERT=2

usage() {
  echo "usage: $0 [--state PATH] [--selftest]" >&2
  echo "  PROBE_BASE_URL       probe target (default https://srm.200871.xyz)" >&2
  echo "  PROBE_NTFY_URL_FILE  operator topic file (default /etc/onesrm-public-probe/ntfy_url)" >&2
}

# ── state ────────────────────────────────────────────────────────────────
# shortcut: the state is read with sed against the exact shape written below,
# because the box has no jq and a bash script should not grow a python
# dependency. Upgrade to jq/python the day the schema gains a nested field.
read_state() {
  F=0; ALERTED=0; MSGS=0
  [ -f "$STATE" ] || return 0
  local v
  v=$(sed -n 's/.*"failures"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p' "$STATE" | head -1)
  [ -n "$v" ] && F=$v
  v=$(sed -n 's/.*"messages"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p' "$STATE" | head -1)
  [ -n "$v" ] && MSGS=$v
  grep -q '"alerted"[[:space:]]*:[[:space:]]*true' "$STATE" && ALERTED=1
  return 0
}

write_state() {  # failures alerted messages result
  mkdir -p "$(dirname "$STATE")" || return 1
  printf '{"failures":%d,"alerted":%s,"messages":%d,"last_check":%s,"last_result":"%s"}\n' \
    "$1" "$([ "$2" = 1 ] && echo true || echo false)" "$3" "$(date +%s)" "$4" \
    > "$STATE.tmp.$$" && mv "$STATE.tmp.$$" "$STATE"
}

# ── delivery ─────────────────────────────────────────────────────────────
notify() {  # title message; 0 only when the topic answered 2xx
  local code
  if [ ! -s "$NTFY_FILE" ]; then
    echo "probe: ntfy url file missing or empty: $NTFY_FILE" >&2
    return 1
  fi
  # curl exits 0 for a 4xx/5xx as long as the transport worked, so the exit
  # code alone is not a delivery. Only a 2xx counts; anything else leaves the
  # alert armed and the next tick retries it.
  code=$(curl -sS -o /dev/null --max-time 10 -w '%{http_code}' \
       -H "Title: $1" -H "Priority: high" -d "$2" "$(cat "$NTFY_FILE")") || {
    echo "probe: delivery to the operator topic failed" >&2
    return 1
  }
  case "$code" in
    2[0-9][0-9]) return 0 ;;
  esac
  echo "probe: operator topic answered $code, not a delivery" >&2
  return 1
}

# ── the five checks ──────────────────────────────────────────────────────
probe_once() {  # 0 = all five passed; 1 = failed, CONDITION says which
  local out
  CONDITION=""
  if ! timeout 10 getent ahosts "$HOST" >/dev/null 2>&1; then
    CONDITION="DNS lookup for $HOST failed"; return 1
  fi
  if ! curl -sS -o /dev/null --max-time 10 --head "$BASE/" 2>/dev/null; then
    CONDITION="TLS handshake to $BASE failed"; return 1
  fi
  out=$(curl -sS -o /dev/null --max-time 10 -w '%{http_code}' "$BASE/healthz" 2>/dev/null) \
    || { CONDITION="/healthz did not answer"; return 1; }
  [ "$out" = 200 ] || { CONDITION="/healthz returned $out"; return 1; }
  out=$(curl -sS -o "$BODY" --max-time 10 -w '%{http_code}' "$BASE/login" 2>/dev/null) \
    || { CONDITION="/login did not answer"; return 1; }
  # 302 included: curl is not following redirects, so any non-200 is the page
  # not being served.
  [ "$out" = 200 ] || { CONDITION="/login returned $out"; return 1; }
  if grep -Eqi 'maintenance|temporarily unavailable' "$BODY" 2>/dev/null; then
    CONDITION="/login served maintenance content"; return 1
  fi
  if ! grep -q 'name="password"' "$BODY" 2>/dev/null; then
    CONDITION="/login body is not the login form"; return 1
  fi
  return 0
}

# ── selftest: stub curl/getent, drive the state machine ──────────────────
selftest() {
  local d fails=0 self RC got_f got_m got_p
  d=$(mktemp -d) || return 1
  mkdir -p "$d/bin"
  self=$(readlink -f "${BASH_SOURCE[0]}")

  cat > "$d/bin/curl" <<'SHIM'
#!/bin/sh
# curl stub: logs the call, then answers by URL from $SHIM_MODE (site) and
# $SHIM_NTFY (delivery).
printf '%s\n' "curl $*" >> "$SHIM_LOG"
mode=$(cat "$SHIM_MODE")
out=/dev/null; prev=""; url=""
for a in "$@"; do
  [ "$prev" = "-o" ] && out=$a
  url=$a; prev=$a
done
case " $* " in
  *" -d "*)
    case "$(cat "$SHIM_NTFY")" in
      down) exit 7 ;;
      # A receiver answering an error is still a curl success (curl exits 0
      # without -f): the probe must read the status, not the exit code. These
      # two modes are that bug, pinned.
      http500) printf 500; exit 0 ;;
      http302) printf 302; exit 0 ;;
    esac
    printf 200; exit 0 ;;
esac
case "$url" in
  */healthz) [ "$mode" = healthz ] && { printf 503; exit 0; }; printf 200; exit 0 ;;
  */login)
    case "$mode" in
      redirect) printf '302'; exit 0 ;;
      maint)    printf '200'; printf '<h1>Scheduled maintenance</h1>\n' > "$out"; exit 0 ;;
      notform)  printf '200'; printf '<h1>Interstitial</h1>\n' > "$out"; exit 0 ;;
    esac
    printf '200'
    printf '<form id="f"><input type="password" name="password"></form>\n' > "$out"
    exit 0 ;;
  *) [ "$mode" = tls ] && exit 35; exit 0 ;;
esac
SHIM

  cat > "$d/bin/getent" <<'SHIM'
#!/bin/sh
[ "$(cat "$SHIM_MODE")" = dns ] && exit 2
echo "127.0.0.1 probe.invalid"
SHIM
  chmod +x "$d/bin/curl" "$d/bin/getent"
  printf 'ok' > "$d/mode"
  printf 'ok' > "$d/ntfy"
  : > "$d/calls.log"

  run_case() {  # $1 site mode, $2 delivery ok|down
    : > "$d/calls.log"
    printf '%s' "$1" > "$d/mode"
    printf '%s' "$2" > "$d/ntfy"
    PATH="$d/bin:$PATH" SHIM_MODE="$d/mode" SHIM_NTFY="$d/ntfy" SHIM_LOG="$d/calls.log" \
      PROBE_BASE_URL="https://probe.invalid" PROBE_NTFY_URL_FILE="$d/ntfy_url" \
      "$self" --state "$d/state.json" >/dev/null 2>&1
    RC=$?
  }

  chk() {  # label want_rc want_failures want_messages want_posts
    got_f=$(sed -n 's/.*"failures"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p' "$d/state.json" 2>/dev/null)
    got_m=$(sed -n 's/.*"messages"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p' "$d/state.json" 2>/dev/null)
    got_p=$(grep -c ' -d ' "$d/calls.log" 2>/dev/null)
    if [ "$RC" = "$2" ] && [ "${got_f:-x}" = "$3" ] && [ "${got_m:-x}" = "$4" ] && [ "${got_p:-0}" = "$5" ]; then
      echo "  ok  $1"
    else
      echo "FAIL  $1: rc=$RC failures=${got_f:-none} messages=${got_m:-none} posts=${got_p:-0}" \
           "(want rc=$2 failures=$3 messages=$4 posts=$5)"
      fails=$((fails + 1))
    fi
  }

  echo "https://probe.invalid/operator-topic-fixture" > "$d/ntfy_url"

  run_case ok ok;        chk "fresh state, healthy pass"                 0 0 0 0
  run_case ok ok;        chk "steady healthy, no message"                0 0 0 0
  run_case tls ok;       chk "first failure is inside the grace window"   0 1 0 0
  run_case tls ok;       chk "second failure pages once"                  1 2 1 1
  run_case tls ok;       chk "third failure does not page again"          1 3 1 0
  run_case ok ok;        chk "first success after a streak recovers"      0 0 2 1
  run_case ok ok;        chk "no second recovery message"                 0 0 2 0
  run_case dns ok;       chk "DNS failure counts as a check failure"      0 1 2 0
  run_case healthz ok;   chk "/healthz 503 pages on the second failure"   1 2 3 1
  run_case ok ok;        chk "recovery after a healthz streak"            0 0 4 1
  run_case redirect ok;  chk "/login redirect is a failure"               0 1 4 0
  run_case maint ok;     chk "maintenance body pages on the 2nd failure"  1 2 5 1
  run_case ok ok;        chk "recovery after a maintenance streak"        0 0 6 1
  run_case notform ok;   chk "non-form body is a failure"                 0 1 6 0
  run_case tls down;     chk "failed delivery leaves the alert unarmed"   1 2 6 1
  run_case tls down;     chk "failed delivery is retried next tick"       1 3 6 1
  run_case tls ok;       chk "retry succeeds and arms the alert"          1 4 7 1
  run_case ok ok;        chk "recovery after a late alert"                0 0 8 1
  run_case tls ok;       chk "the first failure of a new streak is grace" 0 1 8 0
  run_case tls ok;       chk "a new streak after a recovery pages once"   1 2 9 1
  run_case ok down;      chk "failed recovery POST stays armed for retry" 0 0 9 1
  run_case ok ok;        chk "the armed recovery is sent once"            0 0 10 1
  run_case ok ok;        chk "the recovery is not sent twice"             0 0 10 0

  # A 4xx/5xx from the receiver is not a delivery: the alert must stay armed
  # and the next tick must retry it. State reset so the numbers read as one
  # story.
  rm -f "$d/state.json"
  run_case tls http500;  chk "receiver 500: first failure is still grace" 0 1 0 0
  run_case tls http500;  chk "receiver 500: the page was not delivered"   1 2 0 1
  run_case tls http302;  chk "receiver 302: a redirect is not a delivery" 1 3 0 1
  run_case tls ok;       chk "receiver 200: the retry lands and arms"     1 4 1 1
  run_case ok http500;   chk "receiver 500: recovery stays armed"         0 0 1 1
  run_case ok ok;        chk "receiver 200: recovery is sent once"        0 0 2 1
  run_case ok ok;        chk "no duplicate recovery"                      0 0 2 0

  # Overlap: while another run holds the state lock, a second invocation must
  # wait rather than race the write.
  (
    exec 9>"$d/state.json.lock"; flock -x 9; sleep 2
  ) &
  HOLDER=$!
  sleep 0.3
  printf 'ok' > "$d/mode"; printf 'ok' > "$d/ntfy"
  T0=$(date +%s%N)
  PATH="$d/bin:$PATH" SHIM_MODE="$d/mode" SHIM_NTFY="$d/ntfy" SHIM_LOG="$d/calls.log" \
    PROBE_BASE_URL="https://probe.invalid" PROBE_NTFY_URL_FILE="$d/ntfy_url" \
    "$self" --state "$d/state.json" >/dev/null 2>&1
  RC=$?
  T1=$(date +%s%N)
  wait "$HOLDER" 2>/dev/null
  WAIT_MS=$(( (T1 - T0) / 1000000 ))
  if [ "$RC" = 0 ] && [ "$WAIT_MS" -ge 1500 ]; then
    echo "  ok  a second run waits for the state lock (${WAIT_MS}ms)"
  else
    echo "FAIL  state lock: rc=$RC waited=${WAIT_MS}ms (want rc=0, >=1500ms)"
    fails=$((fails + 1))
  fi

  printf 'ok' > "$d/mode"
  "$self" --state >/dev/null 2>&1
  RC=$?
  if [ "$RC" = 2 ]; then echo "  ok  --state without a path exits 2"
  else echo "FAIL  --state without a path: rc=$RC (want 2)"; fails=$((fails + 1)); fi

  PATH="$d/bin:$PATH" SHIM_MODE="$d/mode" SHIM_NTFY="$d/ntfy" SHIM_LOG="$d/calls.log" \
    PROBE_BASE_URL="https://probe.invalid" PROBE_NTFY_URL_FILE="$d/absent" \
    "$self" --state "$d/state.json" >/dev/null 2>&1
  RC=$?
  if [ "$RC" = 2 ]; then echo "  ok  missing ntfy file exits 2"
  else echo "FAIL  missing ntfy file: rc=$RC (want 2)"; fails=$((fails + 1)); fi

  # A state write that cannot land must fail the unit on BOTH paths, or the
  # probe is muted while it still reports healthy. "$d/state.json" is a file,
  # so mkdir -p on a path under it fails.
  for mode in ok tls; do
    printf '%s' "$mode" > "$d/mode"
    PATH="$d/bin:$PATH" SHIM_MODE="$d/mode" SHIM_NTFY="$d/ntfy" SHIM_LOG="$d/calls.log" \
      PROBE_BASE_URL="https://probe.invalid" PROBE_NTFY_URL_FILE="$d/ntfy_url" \
      "$self" --state "$d/state.json/nope" >/dev/null 2>&1
    RC=$?
    if [ "$RC" = 2 ]; then echo "  ok  unwritable state path exits 2 ($mode path)"
    else echo "FAIL  unwritable state path ($mode path): rc=$RC (want 2)"; fails=$((fails + 1)); fi
  done

  rm -rf "$d"
  if [ "$fails" -ne 0 ]; then
    echo "selftest: $fails case(s) failed"
    return 1
  fi
  echo "selftest: all cases passed"
  return 0
}

# ── main ─────────────────────────────────────────────────────────────────
SELFTEST=0
while [ $# -gt 0 ]; do
  case "$1" in
    --state)
      [ $# -ge 2 ] || { usage; exit 2; }
      STATE=$2; shift 2 ;;
    --selftest) SELFTEST=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "probe: unknown argument: $1" >&2; usage; exit 2 ;;
  esac
done

if [ "$SELFTEST" = 1 ]; then
  selftest
  exit $?
fi

if [ ! -s "$NTFY_FILE" ]; then
  echo "probe: misconfigured: no ntfy url file at $NTFY_FILE" >&2
  exit 2
fi

BODY=$(mktemp) || exit 2
trap 'rm -f "$BODY"' EXIT

# One state writer. The 60s timer and the cron fallback (or a hand-run) can
# overlap; two readers would both page and the later write would resurrect a
# stale streak. Wait for the lock instead of skipping the check.
mkdir -p "$(dirname "$STATE")" || { echo "probe: cannot create $(dirname "$STATE")" >&2; exit 2; }
exec 9>"$STATE.lock" || { echo "probe: cannot open the state lock" >&2; exit 2; }
flock -w 60 9 || { echo "probe: another run held the state lock for 60s" >&2; exit 2; }

read_state
if probe_once; then
  if [ "$ALERTED" = 1 ]; then
    # The recovery message is the operator's only all-clear (the probe never
    # sends a resolved signal) and the alert path already retries a failed
    # POST, so this one must retry too: stay armed with failures=0/alerted=1
    # and the next passing tick sends it once, then disarms.
    if notify "OneSRM RECOVERED: $HOST" "The public probe passes again; the failing streak has cleared."; then
      MSGS=$((MSGS + 1))
    else
      write_state 0 1 "$MSGS" ok || { echo "probe: cannot write state" >&2; exit 2; }
      exit 0
    fi
  fi
  write_state 0 0 "$MSGS" ok || { echo "probe: cannot write state" >&2; exit 2; }
  exit 0
fi

F=$((F + 1))
if [ "$F" -ge "$FAILS_TO_ALERT" ] && [ "$ALERTED" = 0 ]; then
  if notify "OneSRM public probe FAILING: $HOST" "$CONDITION (failure $F of at least $FAILS_TO_ALERT)."; then
    ALERTED=1
    MSGS=$((MSGS + 1))
  fi
fi
# A state write that cannot land would mute the probe while it still exits 0,
# so it fails the unit instead.
write_state "$F" "$ALERTED" "$MSGS" fail || { echo "probe: cannot write state" >&2; exit 2; }

# One failure is noise until the next tick; only a confirmed streak is an
# error exit, so a single flake does not mark the unit failed.
[ "$F" -ge "$FAILS_TO_ALERT" ] && exit 1
exit 0
