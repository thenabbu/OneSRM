#!/usr/bin/env python3
"""Prove an authenticated dashboard render against this checkout's DATA_DIR.

Run by `just smoke` after gunicorn has booted on an empty data dir. Uses the
synthetic seed path only: no portal traffic and no real student data.
"""
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from app import app as A  # noqa: E402  (migrations run at import)
from tests._seed import mint_token, seed  # noqa: E402

seed()
token = mint_token()
client = A.app.test_client()
client.set_cookie("srm_session", token)
r = client.get("/")
assert r.status_code == 200, f"authenticated GET / -> {r.status_code}"
assert b"zz9999" in r.data, "seeded netid missing from authenticated page"
print("authenticated dashboard render: 200")
