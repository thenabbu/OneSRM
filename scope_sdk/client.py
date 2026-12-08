"""ScopeClient — the public entry point.

    from scope_sdk import Client
    c = Client()
    c.login("ng2776", "secret")
    for row in c.get("attendance"):        # typed: AttendanceRow
        print(row.subject, row.percent)
    raw = c.get("placement-policy", jobid=1)   # alpha -> Raw
"""
import json, os, time, urllib.request, urllib.error
from . import registry, models
from .crypto import encrypt_double, decrypt_double
from .errors import AuthError, ApiError, TransportError

ENDPOINT = os.environ.get(
    "SCOPE_ENDPOINT",
    "https://scopemobileapp.srmist.edu.in/evarsitywebservice/api/aps1")
UA = {"Content-Type": "application/json; charset=utf-8", "User-Agent": "Dart/3.14 (dart:io)"}
IP_LOOKUP = "https://api.ipify.org?format=json"

class Client:
    def __init__(self, session_path=None, device=None):
        self.session_path = session_path or os.path.expanduser("~/.config/scope-cli/session.json")
        self.device = device or {
            "ipaddress": "", "deviceid": "emu64xa", "androidversion": "14",
            "model": "sdk_gphone64_x86_64", "sdkversion": "34", "appversion": "14.6",
            "androidorios": "1", "parentflag": "0"}
        self.sid = None
        self.profile = None
        self._netid = None
        self._password = None

    # ---------- transport ----------
    def _dart(self, d): return "{" + ", ".join(f"{k}: {v}" for k, v in d.items()) + "}"

    def _post(self, payload):
        body = encrypt_double(self._dart(payload).encode()).encode()
        req = urllib.request.Request(ENDPOINT, data=body, method="POST", headers=UA)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                try:
                    raw = r.read().decode()
                except UnicodeDecodeError:
                    raise TransportError("response is not UTF-8 text") from None
        except urllib.error.HTTPError as e:
            raise TransportError(f"HTTP {e.code}") from None
        except urllib.error.URLError as e:
            raise TransportError(str(e.reason)) from None
        try:
            return json.loads(decrypt_double(raw).decode("utf-8", "replace"))
        except Exception:
            raise TransportError("undecodable response (bad ciphertext or empty payload)") from None

    def _public_ip(self):
        try:
            with urllib.request.urlopen(IP_LOOKUP, timeout=5) as r:
                return json.load(r).get("ip", "")
        except Exception:
            return ""

    # ---------- auth ----------
    def login(self, netid, password):
        dev = dict(self.device, ipaddress=self.device.get("ipaddress") or self._public_ip())
        r = self._post({"methodnumber": 1, "username": netid, "password": password,
                        "accesstoken": "x", **dev})
        if not isinstance(r, dict) or not r.get("sid"):
            msg = (r or {}).get("Message") if isinstance(r, dict) else None
            raise AuthError(msg or "login failed")
        self.sid, self.profile = r["sid"], r
        self._netid, self._password = netid, password
        self.save()
        return models.Student.from_row(r)

    def save(self):
        os.makedirs(os.path.dirname(self.session_path) or ".", exist_ok=True)
        fd = os.open(self.session_path, os.O_WRONLY | os.O_CREAT, 0o600)
        os.fchmod(fd, 0o600)
        os.ftruncate(fd, 0)
        with os.fdopen(fd, "w") as f:
            json.dump({"sid": self.sid, "profile": self.profile}, f)

    def load(self):
        try:
            with open(self.session_path) as f:
                d = json.load(f)
        except FileNotFoundError:
            raise AuthError("session file not found") from None
        self.sid, self.profile = d.get("sid"), d.get("profile")
        if not self.sid: raise AuthError("empty session file")
        return self

    # ---------- calls ----------
    def call(self, method, params=None, _retry=True):
        if not self.sid: raise AuthError("not logged in")
        payload = {"methodnumber": method, "studentid": self.sid, "accesstoken": self.sid}
        payload.update(params or {})
        payload.update(self.device)
        payload["methodnumber"] = method
        payload["studentid"] = self.sid
        payload["accesstoken"] = self.sid
        payload["ipaddress"] = self.device.get("ipaddress") or self._public_ip()
        try:
            return self._post(payload)
        except TransportError:
            if _retry and self._password:
                self.login(self._netid, self._password)
                return self.call(method, params, _retry=False)
            raise

    def get(self, name, **params):
        op = registry.OPS.get(name)
        if not op: raise KeyError(f"unknown operation {name!r} (see Client.ops())")
        if op.method == 1: raise ValueError("use Client.login() for method 1")
        payload = self.call(op.method, params)
        if op.shape == "alpha":
            return models.Raw(payload, method=op.method)
        if isinstance(payload, dict) and payload.get("Status") == "Error":
            raise ApiError(payload.get("Message", ""), method=op.method, payload=payload)
        return op.parser(payload)

    def timetable(self):
        """Weekly timetable from the API (method 48 grid + method 50 legend).

        The old StudentTimetableforMobileApp.jsp is retired: it now answers
        403 {"error":"Invalid or expired security token"} even for a fresh sid.
        """
        grid = self.call(48, {})
        time.sleep(0.35)
        legend = self.call(50, {})
        if isinstance(grid, dict) and grid.get("Status") == "Error":
            raise ApiError(grid.get("Message", ""), method=48, payload=grid)
        if isinstance(legend, dict) and legend.get("Status") == "Error":
            raise ApiError(legend.get("Message", ""), method=50, payload=legend)
        if isinstance(grid, dict): grid = grid.get("Data") or []
        if isinstance(legend, dict): legend = legend.get("Data") or []
        hours = (grid[0]["timeformat"].split("$") if grid and grid[0].get("timeformat")
                 else [f"h{i}" for i in range(1, 9)] if grid else [])
        n = len(hours) or 8
        days = {}
        for row in grid:
            name = row.get("rowname", "")
            days[name] = {hours[i] if i < len(hours) else str(i + 1): row.get("h%d" % (i + 1), "-")
                          for i in range(n)}
        leg = {r.get("subjectcode", ""): r.get("subjectdesc", "") for r in legend if r.get("subjectcode")}
        return models.Timetable(hours=hours, days=days, legend=leg, raw={"grid": grid, "legend": legend})

    @staticmethod
    def ops():
        return {n: {"method": o.method, "shape": o.shape, "params": o.params, "hint": o.hint}
                for n, o in registry.OPS.items()}
