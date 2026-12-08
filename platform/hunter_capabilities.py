"""Read-only central Hunter catalog for the operator control plane."""
import hashlib
import json
import os
import re
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, ProxyHandler
import threading
import time


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def validate_manifest(data):
    fields = {"schema_version", "catalog_version", "policy", "live_verified",
              "model_discovery_endpoint", "inference_endpoint", "routes", "revision"}
    if not isinstance(data, dict) or set(data) != fields:
        raise ValueError("Invalid manifest fields")
    if type(data["schema_version"]) is not int or data["schema_version"] != 1 or data["policy"] != "STRICT_FREE_ONLY":
        raise ValueError("Unsupported manifest schema or policy")
    if data["live_verified"] is not False or data["model_discovery_endpoint"] != "/v1/models" or data["inference_endpoint"] != "/v1/chat/completions":
        raise ValueError("Unexpected manifest endpoints or verification claim")
    if not isinstance(data["catalog_version"], str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", data["catalog_version"]):
        raise ValueError("Invalid catalog version")
    if not isinstance(data["routes"], list) or len(data["routes"]) > 2000:
        raise ValueError("Invalid route list")
    ids = set()
    for row in data["routes"]:
        if not isinstance(row, dict) or set(row) != {"id", "kind", "label", "capabilities", "configured_status", "execution", "free_only", "cost"}:
            raise ValueError("Invalid route fields")
        if not isinstance(row["id"], str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", row["id"]) or row["id"] in ids:
            raise ValueError("Invalid or duplicate route ID")
        ids.add(row["id"])
        if row["free_only"] is not True or type(row["cost"]) not in (int, float) or row["cost"] != 0:
            raise ValueError("Nonfree route")
        if row["kind"] not in ("llm", "api", "mcp", "plugins", "plugin") or row["execution"] != "cli_only":
            raise ValueError("Unknown route kind or execution mode")
        if not all(isinstance(row[k], str) and len(row[k]) <= 256 for k in ("label", "configured_status")):
            raise ValueError("Invalid route metadata")
        if not isinstance(row["capabilities"], list) or not all(isinstance(c, str) and len(c) <= 128 for c in row["capabilities"]):
            raise ValueError("Invalid capabilities")
    payload = {k: v for k, v in data.items() if k != "revision"}
    expected = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()
    if data["revision"] != expected:
        raise ValueError("Manifest revision mismatch")
    return data


def fetch_manifest(base_url, key):
    base = urlsplit(base_url)
    if base.username or base.password or base.query or base.fragment or base.path not in ("", "/", "/v1", "/v1/"):
        raise ValueError("Invalid gateway base URL")
    if not base.hostname or not (base.scheme == "https" or (base.scheme == "http" and base.hostname in ("localhost", "127.0.0.1", "::1"))):
        raise ValueError("HTTPS required outside loopback")
    if not key and base.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("Gateway key required")
    request = Request(f"{base.scheme}://{base.netloc}/v1/capabilities",
                      headers={"Authorization": "Bearer " + key, "X-Route-Hunter-Free-Only": "1"})
    with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=5) as response:
        raw = response.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError("Manifest exceeds size limit")
    data = validate_manifest(json.loads(raw))
    return data


_lock = threading.Lock()
_cache = None
TTL = 300


def capability_status(env=None, clock=time.monotonic):
    """Only GET metadata; no customer data, prompts or tool execution."""
    global _cache
    env = os.environ if env is None else env
    base = env.get("FREE_ROUTE_HUNTER_BASE_URL", "")
    key = env.get("FREE_ROUTE_HUNTER_API_KEY", "")
    empty = {"status": "not_configured", "revision": None, "route_count": 0, "live_verified": False}
    if not base and not key:
        return empty
    if not base or not key:
        return {**empty, "status": "unavailable"}
    identity = hashlib.sha256(json.dumps([base, key]).encode()).hexdigest()
    with _lock:
        now = clock()
        previous = _cache if _cache and _cache[0] == identity else None
        if previous and 0 <= now - previous[1] < TTL:
            return dict(previous[2])
        try:
            manifest = fetch_manifest(base, key)
            result = {"status": "ready", "revision": manifest["revision"],
                      "route_count": len(manifest["routes"]), "live_verified": False}
        except (OSError, ValueError, TypeError, RecursionError):
            result = {**empty, "status": "unavailable"}
            if previous and previous[2]["revision"]:
                result = {**previous[2], "status": "stale"}
        _cache = (identity, clock(), result)
        return dict(result)
