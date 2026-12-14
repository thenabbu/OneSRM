#!/usr/bin/env bash
# Proof that the real alertmanager.yml and the real Watchdog rule put each
# alert on its own receiver, and that the beat stops when the sender stops.
#
# Pinned images, two local stubs over a throwaway docker network, no published
# ports, no real receiver. Manual, not in gates.sh: it needs docker and about
# 12 minutes, because the real 5m repeat_interval is part of what it proves.
#
#   bash scripts/obs_delivery_proof.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PROM_IMG="prom/prometheus:v3.13.4@sha256:87861b8cf91579109319ebc300f3f1060e6da9c05d6ae8ad15a20c879e84e32e"
AM_IMG="prom/alertmanager:v0.34.1@sha256:e9733bafb1bdef9b00e25a21f8f99dc26a22224bf16641ad754d1649f4c3357a"
STUB_IMG="python:3.12-slim"
SUFFIX="$$"
NET="osrm-proof-net-$SUFFIX"
STUB="osrm-proof-stub-$SUFFIX"
PROM="osrm-proof-prom-$SUFFIX"
AM="osrm-proof-am-$SUFFIX"
WORK="$(mktemp -d)"

cleanup() {
  docker rm -f "$STUB" "$PROM" "$AM" >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT

say() { printf '\n== %s\n' "$*"; }
die() { echo "FAIL: $*" >&2; exit 1; }
beats() { docker logs "$STUB" 2>&1 | grep -c "$1" || true; }

say "fixtures in $WORK"
mkdir -p "$WORK/prom/rules" "$WORK/am/secrets" "$WORK/stub"
cp "$ROOT/ops/observability/prometheus/rules/onesrm.yml" "$WORK/prom/rules/"
cp "$ROOT/ops/observability/alertmanager/alertmanager.yml" "$WORK/am/"

cat > "$WORK/prom/prometheus.yml" <<'YML'
global:
  evaluation_interval: 1s
rule_files:
  - /etc/prometheus/rules/onesrm.yml
  - /etc/prometheus/rules/proof.yml
# Same shape as ops/observability/prometheus/prometheus.yml; the target is the
# stub network alias below.
alerting:
  alertmanagers:
    - static_configs:
        - targets: ["alertmanager:9093"]
scrape_configs: []
YML

# One ordinary alert: it matches no child route, so it must take the default.
cat > "$WORK/prom/rules/proof.yml" <<'YML'
groups:
  - name: proof
    rules:
      - alert: OneSRMProofApp
        expr: vector(1)
        labels:
          severity: critical
        annotations:
          summary: "proof: an ordinary alert"
YML

printf 'http://stub:8000/app\n' > "$WORK/am/secrets/ntfy_url"
printf 'http://stub:8000/hb\n' > "$WORK/am/secrets/watchdog_url"

# Records the path and alertname of every delivery; the assertions read it.
cat > "$WORK/stub/stub.py" <<'PY'
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n).decode("utf-8", "replace")
        try:
            p = json.loads(body)
            name = p.get("commonLabels", {}).get("alertname")
            status = p.get("status")
        except ValueError:
            name, status = "?", "?"
        print(f"POST {self.path} alertname={name} status={status}", flush=True)
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

ThreadingHTTPServer(("0.0.0.0", 8000), H).serve_forever()
PY

# The containers run as their production uids; 644 is enough for both to read.
chmod -R a+rX "$WORK"

say "starting the stub, prometheus and alertmanager"
docker network create "$NET" >/dev/null
docker create --name "$STUB" --network "$NET" --network-alias stub --entrypoint python3 "$STUB_IMG" /stub.py >/dev/null
tar -C "$WORK/stub" -cf - stub.py | docker cp - "$STUB:/"
docker start "$STUB" >/dev/null

docker create --name "$PROM" --network "$NET" --user 65534:65534 "$PROM_IMG" \
  --config.file=/etc/prometheus/prometheus.yml --storage.tsdb.path=/tmp/prom \
  --web.listen-address=:9090 >/dev/null
tar -C "$WORK/prom" -cf - . | docker cp - "$PROM:/etc/prometheus"
docker start "$PROM" >/dev/null

docker create --name "$AM" --network "$NET" --network-alias alertmanager --user 65534:65534 "$AM_IMG" \
  --config.file=/etc/alertmanager/alertmanager.yml --storage.path=/tmp/am \
  --web.listen-address=:9093 >/dev/null
tar -C "$WORK/am" -cf - . | docker cp - "$AM:/etc/alertmanager"
docker start "$AM" >/dev/null

say "waiting for one delivery on each receiver"
deadline=$((SECONDS + 120))
until [ "$(beats '/hb')" -ge 1 ] && [ "$(beats '/app')" -ge 1 ]; do
  [ "$SECONDS" -lt "$deadline" ] || die "no delivery on both receivers within 120s: $(docker logs "$STUB" 2>&1 | tail -5)"
  sleep 3
done
docker logs "$STUB" 2>&1 | grep -q 'POST /hb alertname=Watchdog' \
  || die "the Watchdog did not arrive on the heartbeat receiver"
docker logs "$STUB" 2>&1 | grep -q 'POST /app alertname=OneSRMProofApp' \
  || die "the ordinary alert did not arrive on the app receiver"
docker logs "$STUB" 2>&1 | grep '/hb' | grep -q 'OneSRMProofApp' \
  && die "an ordinary alert reached the missed-ping receiver"
docker logs "$STUB" 2>&1 | grep '/app' | grep -q 'Watchdog' \
  && die "the Watchdog reached the app receiver"
echo "ok  Watchdog -> /hb, every other alert -> /app, no crossover"

say "waiting out one beat (5-6m: 5m repeat on a 1m flush)"
first=$(beats '/hb')
sleep 390
second=$(beats '/hb')
[ "$second" -gt "$first" ] \
  || die "the beat did not repeat within 6m30s ($first -> $second)"
echo "ok  the beat repeated: $first -> $second deliveries"

say "stopping Alertmanager: the pings must stop"
docker stop "$AM" >/dev/null
before=$(beats '/hb')
sleep 390
after=$(beats '/hb')
[ "$after" = "$before" ] || die "pings continued after the sender stopped ($before -> $after)"
echo "ok  no beat for 6m30s after the sender stopped"
echo "PENDING: the page itself belongs to the missed-ping provider, which is"
echo "         deliberately not installed here. Wire watchdog_url to one and"
echo "         its own grace (15m) produces that page."

say "config checks (the same commands CI runs)"
docker exec "$PROM" promtool check config /etc/prometheus/prometheus.yml
tar -C "$WORK/am" -cf - . | docker run --rm -i --entrypoint sh "$AM_IMG" -c '
  set -e
  mkdir -p /tmp/c
  tar -xf - -C /tmp/c
  amtool check-config /tmp/c/alertmanager.yml'
echo "proof complete"
