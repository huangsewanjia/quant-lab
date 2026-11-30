#!/usr/bin/env python3
"""WeKnora REST helper for WORK-519 (policy library split)."""
import json
import subprocess
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8080/api/v1"
CRED = "/home/moyongkai/.config/multica/secrets/WEKNORA_API_KEY.cred"


def api_key():
    return subprocess.run(
        ["systemd-creds", "--user", "decrypt", CRED, "-"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


KEY = api_key()


def call(method, path, payload=None, timeout=120, retries=3):
    url = BASE + path
    data = json.dumps(payload, ensure_ascii=False).encode() if payload is not None else None
    last = None
    for attempt in range(retries):
        req = urllib.request.Request(
            url, data=data,
            headers={"X-API-Key": KEY, "Content-Type": "application/json"},
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read().decode()
                try:
                    return resp.status, json.loads(body)
                except json.JSONDecodeError:
                    return resp.status, body
        except urllib.error.HTTPError as e:
            body = e.read().decode()
            try:
                parsed = json.loads(body)
            except json.JSONDecodeError:
                parsed = body
            if e.code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                time.sleep(1.5 * (attempt + 1))
                last = (e.code, parsed)
                continue
            return e.code, parsed
        except Exception as e:  # noqa: BLE001
            last = ("ERR", repr(e))
            if attempt < retries - 1:
                time.sleep(1.5 * (attempt + 1))
                continue
            return "ERR", last
    return last
