"""The actual public probe against a real local TLS server.

`ops/oclab/onesrm-public-probe.sh --selftest` stubs curl, so it proves the
state machine but not the probe's own TLS validation or what a real status code
and body do. This suite proves those: a throwaway CA, two HTTPS servers on
127.0.0.1 (one leaf signed by the CA, one self-signed for the bad-TLS case), and
the probe run as a subprocess with CURL_CA_BUNDLE pointing at the CA. Missing
that CA is what makes an untrusted certificate fail, so a `-k` regression turns
the bad-TLS case red.

No network, no credentials: everything is loopback and a temp dir.

Runner style matches the other suites: plain script, check(name, fn), exit 1 on
any failure. CI: tests.yml unit job (gates.sh derives its list from there).
"""
import ipaddress
import json
import os
import ssl
import subprocess
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PROBE = os.path.join(REPO, "ops", "oclab", "onesrm-public-probe.sh")
# Shape the probe looks for: the login form must carry name="password" and must
# not mention maintenance. Same markup the real template renders.
FORM = '<form method="post" action="/login"><input type="password" name="password" id="pw"></form>'
FAILS = []


def check(name, fn):
    try:
        fn()
        print(f"  ok  {name}")
    except AssertionError as e:
        FAILS.append(name)
        print(f"FAIL  {name}: {e}")


class State:
    """What the fixture serves, and every POST it received."""

    def __init__(self):
        self.health = 200
        self.login = "form"          # form | redirect | maintenance | interstitial
        self.topic = 200             # what the receiver answers
        self.posts = []              # (Title header, body, status served)


class Handler(BaseHTTPRequestHandler):
    server_version = "probe-fixture"

    def log_message(self, *args):
        pass

    def do_HEAD(self):
        self._send(200, "")

    def do_GET(self):
        s = self.server.state
        if self.path == "/healthz":
            self._send(s.health, "ok" if s.health == 200 else "down")
        elif self.path == "/login":
            if s.login == "redirect":
                self._send(302, "", location="/maint")
                return
            body = {"form": FORM,
                    "maintenance": "<h1>Scheduled maintenance</h1>"}.get(
                        s.login, "<h1>Interstitial</h1>")
            self._send(200, body)
        else:
            self._send(200, "home")

    def do_POST(self):
        s = self.server.state
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n).decode("utf-8", "replace")
        s.posts.append((self.headers.get("Title", ""), body, s.topic))
        self._send(s.topic, "queued" if s.topic == 200 else "error")

    def _send(self, code, body, location=None):
        data = body.encode()
        self.send_response(code)
        if location:
            self.send_header("Location", location)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        self.wfile.flush()


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass  # an untrusted certificate aborts the handshake on purpose


class Fixture:
    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="probe-fixture-")
        self.state = State()
        self.state_path = os.path.join(self.dir, "state.json")
        self.topic_path = os.path.join(self.dir, "ntfy_url")
        ca_key, ca_cert = self._ca()
        with open(os.path.join(self.dir, "ca.pem"), "wb") as f:
            f.write(ca_cert.public_bytes(serialization.Encoding.PEM))
        self.ca = os.path.join(self.dir, "ca.pem")
        # a leaf the probe trusts, and one it must not
        trusted = self._serve(self._leaf(ca_key, ca_cert), "trusted")
        untrusted = self._serve(self._leaf(None, None), "untrusted")
        self.url = f"https://127.0.0.1:{trusted.server_address[1]}"
        self.bad_tls_url = f"https://127.0.0.1:{untrusted.server_address[1]}"
        self._servers = (trusted, untrusted)
        # The receiver is the same fixture over TLS: the probe validates it too.
        self._topic(f"{self.url}/topic")

    # ── certs ────────────────────────────────────────────────────────────
    @staticmethod
    def _key():
        return rsa.generate_private_key(public_exponent=65537, key_size=2048)

    @staticmethod
    def _name(cn):
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])

    def _ca(self):
        key = self._key()
        now = datetime.now(timezone.utc)
        cert = (x509.CertificateBuilder()
                .subject_name(self._name("probe-fixture-ca"))
                .issuer_name(self._name("probe-fixture-ca"))
                .public_key(key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(minutes=5))
                .not_valid_after(now + timedelta(days=2))
                .add_extension(x509.BasicConstraints(ca=True, path_length=None),
                               critical=True)
                .sign(key, hashes.SHA256()))
        return key, cert

    def _leaf(self, ca_key, ca_cert):
        """Signed by the CA when one is given, self-signed when it is not."""
        key = self._key()
        now = datetime.now(timezone.utc)
        subject = self._name("127.0.0.1")
        issuer = ca_cert.subject if ca_cert else subject
        cert = (x509.CertificateBuilder()
                .subject_name(subject)
                .issuer_name(issuer)
                .public_key(key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(minutes=5))
                .not_valid_after(now + timedelta(days=2))
                .add_extension(x509.SubjectAlternativeName(
                    [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
                    critical=False)
                .sign(ca_key or key, hashes.SHA256()))
        return key, cert

    def _serve(self, pair, tag):
        key, cert = pair
        cert_path = os.path.join(self.dir, f"{tag}.pem")
        key_path = os.path.join(self.dir, f"{tag}.key")
        with open(cert_path, "wb") as f:
            f.write(cert.public_bytes(serialization.Encoding.PEM))
        with open(key_path, "wb") as f:
            f.write(key.private_bytes(serialization.Encoding.PEM,
                                      serialization.PrivateFormat.TraditionalOpenSSL,
                                      serialization.NoEncryption()))
        httpd = Server(("127.0.0.1", 0), Handler)
        httpd.state = self.state
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        # The fixture must not offer the protocols a scanner (rightly) refuses.
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(cert_path, key_path)
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd

    # ── driving the probe ────────────────────────────────────────────────
    def _topic(self, url):
        with open(self.topic_path, "w", encoding="utf-8") as f:
            f.write(url + "\n")

    def run(self, base=None, extra=None):
        env = os.environ.copy()
        env.update({"PROBE_BASE_URL": base or self.url,
                    "PROBE_NTFY_URL_FILE": self.topic_path,
                    "CURL_CA_BUNDLE": self.ca})
        env.update(extra or {})
        return subprocess.run(["bash", PROBE, "--state", self.state_path],
                              capture_output=True, text=True, timeout=120, env=env)

    def load(self):
        if not os.path.exists(self.state_path):
            return None
        with open(self.state_path, encoding="utf-8") as f:
            return json.load(f)

    def forget(self):
        for p in (self.state_path, self.state_path + ".lock"):
            if os.path.exists(p):
                os.remove(p)
        self.state.posts.clear()

    def close(self):
        for s in self._servers:
            s.shutdown()
            s.server_close()


def expect(fx, rc, failures, alerted, messages, posts, base=None, extra=None):
    """Run the probe once; `posts` counts only the POSTs this run produced."""
    before = len(fx.state.posts)
    r = fx.run(base=base, extra=extra)
    st = fx.load() or {}
    got = (r.returncode, st.get("failures"), st.get("alerted"),
           st.get("messages"), len(fx.state.posts) - before)
    want = (rc, failures, alerted, messages, posts)
    assert got == want, f"want rc/failures/alerted/messages/posts={want}, got {got}\nstderr: {r.stderr[-300:]}"
    return r


def main():
    fx = Fixture()
    try:
        def first_run():
            fx.forget()
            r = expect(fx, 0, 0, False, 0, 0)
            st = fx.load()
            assert st and st["last_result"] == "ok", st
            assert st["last_check"] > 0, st
            assert "RECOVERED" not in r.stderr
        check("first run: no state file, healthy, writes failures=0", first_run)

        def steady():
            expect(fx, 0, 0, False, 0, 0)
        check("steady healthy: no state churn, no message", steady)

        def bad_dns():
            fx.forget()
            expect(fx, 0, 1, False, 0, 0, base="https://probe-fixture.invalid")
            expect(fx, 1, 2, True, 1, 1, base="https://probe-fixture.invalid")
            assert "DNS lookup for probe-fixture.invalid failed" in fx.state.posts[0][1], fx.state.posts[0][1]
        check("bad DNS: grace on the first failure, page names DNS on the second", bad_dns)

        def bad_tls():
            fx.forget()
            expect(fx, 0, 1, False, 0, 0, base=fx.bad_tls_url)
            expect(fx, 1, 2, True, 1, 1, base=fx.bad_tls_url)
            assert "TLS handshake" in fx.state.posts[0][1], fx.state.posts[0][1]
        check("untrusted certificate fails TLS validation (no -k anywhere)", bad_tls)

        def failed_health():
            fx.forget()
            fx.state.health = 503
            expect(fx, 0, 1, False, 0, 0)
            expect(fx, 1, 2, True, 1, 1)
            assert "/healthz returned 503" in fx.state.posts[0][1], fx.state.posts[0][1]
        check("failed health: 503 is a check failure, page names it", failed_health)

        def redirect():
            fx.forget()
            fx.state.health = 200
            fx.state.login = "redirect"
            expect(fx, 0, 1, False, 0, 0)
            expect(fx, 1, 2, True, 1, 1)
            assert "/login returned 302" in fx.state.posts[0][1], fx.state.posts[0][1]
        check("login redirect: a 302 on /login is a failure", redirect)

        def wrong_body():
            fx.forget()
            fx.state.login = "maintenance"
            expect(fx, 0, 1, False, 0, 0)
            expect(fx, 1, 2, True, 1, 1)
            assert "maintenance content" in fx.state.posts[0][1], fx.state.posts[0][1]
            fx.forget()
            fx.state.login = "interstitial"
            expect(fx, 0, 1, False, 0, 0)
            expect(fx, 1, 2, True, 1, 1)
            assert "not the login form" in fx.state.posts[0][1], fx.state.posts[0][1]
        check("wrong login body: maintenance and non-form both fail", wrong_body)

        def receiver_errors():
            fx.forget()
            fx.state.login = "form"
            fx.state.health = 503
            fx.state.topic = 500
            expect(fx, 0, 1, False, 0, 0)                 # grace, no POST
            expect(fx, 1, 2, False, 0, 1)                 # page attempted, 500 is not a delivery
            fx.state.topic = 200
            expect(fx, 1, 3, True, 1, 1)                  # retry lands, armed
            assert "failure 3 of at least 2" in fx.state.posts[-1][1], fx.state.posts[-1][1]
            fx.state.health = 200
            fx.state.topic = 302
            expect(fx, 0, 0, True, 1, 1)                  # 302 is not a delivery either
            fx.state.topic = 200
            expect(fx, 0, 0, False, 2, 1)                 # recovery lands once
            assert fx.state.posts[-1][0].startswith("OneSRM RECOVERED"), fx.state.posts[-1]
            expect(fx, 0, 0, False, 2, 0)                 # and is not sent again
        check("receiver 4xx/5xx/3xx: never a delivery, always retried", receiver_errors)
    finally:
        fx.close()

    print(f"\n{'FAILED: ' + ', '.join(FAILS) if FAILS else 'ok  public probe fixture suite'}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
