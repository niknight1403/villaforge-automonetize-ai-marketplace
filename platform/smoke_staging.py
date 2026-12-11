"""Run two bounded real HTTPS staging workflows; never deploy or enable billing.

Requires AMS_STAGING_URL, AMS_STAGING_TOKEN and AMS_STAGING_ACCEPT=1.
Use only against an approved, isolated staging instance. Creates two durable
test jobs; no retries, deletion, paid inference, or credential output.
"""
import hashlib
import json
import os
import re
import subprocess
import tempfile
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx

MAX_BUNDLE = 8 * 1024 * 1024
MAX_JSON = 256 * 1024


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def configuration():
    require(os.getenv("AMS_STAGING_ACCEPT") == "1", "Explicit staging approval required")
    url = os.getenv("AMS_STAGING_URL", "")
    target = urlsplit(url)
    require(target.scheme == "https" and target.hostname and not target.username
            and not target.password and not target.query and not target.fragment
            and target.path in ("", "/"), "Use a dedicated HTTPS staging origin")
    token = os.getenv("AMS_STAGING_TOKEN", "")
    require(len(token) >= 32 and not any(c.isspace() for c in token), "Missing staging token")
    return url.rstrip("/"), token


def accept(client, token):
    def request(method, path, expected, *, auth=True, body=None, limit=MAX_JSON):
        headers = {"Authorization": "Bearer " + token} if auth else {}
        with client.stream(method, path, headers=headers, json=body) as response:
            require(response.status_code == expected,
                    f"{method} returned {response.status_code}, expected {expected}")
            data = bytearray()
            for chunk in response.iter_bytes():
                require(len(data) + len(chunk) <= limit, "Response size exceeds limit")
                data.extend(chunk)
        return bytes(data)

    def obj(method, path, expected=200, **kw):
        return json.loads(request(method, path, expected, **kw))

    require(obj("GET", "/live", auth=False) == {"status": "ok"}, "Process unhealthy")
    request("GET", "/health", 401, auth=False)
    require(obj("GET", "/health") == {"status": "ok"}, "Database unhealthy")
    request("GET", "/openapi.json", 404, auth=False)
    request("POST", "/billing/checkout", 404, body={})
    request("POST", "/schedules", 404, body={})

    evidence = []
    with tempfile.TemporaryDirectory(prefix="ams-staging-") as directory:
        root = Path(directory)
        for index in range(2):
            run = uuid.uuid4().hex
            body = {"tenant": "accept-" + run, "name": "accept-" + str(index),
                    "objective": "Summarize supplied text"}
            request("POST", "/villas", 401, auth=False, body=body)
            created = obj("POST", "/villas", 202, body=body)
            job = str(uuid.UUID(created["id"]))
            base = "/villas/" + job
            require(created["state"] == "queued", "Job not queued")
            require(obj("POST", "/villas", 202, body=body)["id"] == job,
                    "Duplicate submission produced another job")
            request("GET", base + "/artifact", 409)
            request("POST", base + "/advance", 401, auth=False)
            for state in ("planned", "built", "verified"):
                require(obj("POST", base + "/advance") ==
                        {"job_id": job, "advanced": True, "state": state},
                        "Unexpected stage result")
            status = obj("GET", base)
            sha = status["git_sha"]
            require(status["state"] == "verified" and
                    isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha),
                    "Invalid verified commit")
            events = obj("GET", base + "/events")
            require([e["state"] for e in events] ==
                    ["queued", "planned", "built", "verified"], "Unexpected event history")
            request("GET", base + "/artifact", 401, auth=False)
            data = request("GET", base + "/artifact", 200, limit=MAX_BUNDLE)
            bundle, clone = root / (run + ".bundle"), root / run
            bundle.write_bytes(data)
            git_env = {"PATH": os.environ.get("PATH", os.defpath),
                       "HOME": str(root), "GIT_CONFIG_NOSYSTEM": "1",
                       "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0"}
            subprocess.run(["git", "-c", "core.hooksPath=" + os.devnull,
                            "-c", "protocol.allow=never", "-c", "protocol.file.allow=always",
                            "clone", "--no-checkout", "--template=", str(bundle), str(clone)],
                           env=git_env, check=True, timeout=30, capture_output=True)
            actual = subprocess.check_output(["git", "-C", str(clone), "rev-parse", "HEAD"],
                                             env=git_env, timeout=10, text=True).strip()
            require(actual == sha, "Bundle commit mismatch")
            subprocess.run(["git", "-C", str(clone), "cat-file", "-e", "HEAD:service.py"],
                           env=git_env, check=True, timeout=10, capture_output=True)
            require(obj("POST", base + "/advance") ==
                    {"job_id": job, "advanced": False, "state": "verified"},
                    "Terminal stage is not idempotent")
            evidence.append({"job_id": job, "git_sha": sha,
                             "bundle_sha256": hashlib.sha256(data).hexdigest(),
                             "events": [e["state"] for e in events]})
    require(len({item["job_id"] for item in evidence}) == 2, "Jobs are not independent")
    return {"scope": "deterministic staging workflow", "result": "PASS", "jobs": evidence}


def main():
    try:
        url, token = configuration()
        with httpx.Client(base_url=url, timeout=httpx.Timeout(30, connect=10),
                          follow_redirects=False, trust_env=False) as client:
            evidence = accept(client, token)
            evidence["scope"] = "remote HTTPS deterministic staging only"
            print(json.dumps(evidence, indent=2))
    except Exception as exc:
        # Never print potentially sensitive request details or child process output.
        print("STAGING_ACCEPTANCE_FAILED: " + type(exc).__name__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
