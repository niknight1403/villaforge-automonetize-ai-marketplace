import hashlib
import json
import hunter_capabilities as hunter

def test_read_only_cache_and_stale(monkeypatch):
    env = {"FREE_ROUTE_HUNTER_BASE_URL":"https://hunter.example.test/v1",
           "FREE_ROUTE_HUNTER_API_KEY":"fixture-key","LIVE_TRADING":"false"}
    manifest = {"schema_version":1,"catalog_version":"2.1.1","policy":"STRICT_FREE_ONLY",
                "live_verified":False,"model_discovery_endpoint":"/v1/models",
                "inference_endpoint":"/v1/chat/completions","routes":[]}
    manifest["revision"] = hashlib.sha256(json.dumps(manifest,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode()).hexdigest()
    calls = []
    def fetch(base,key):
        calls.append((base,key))
        if len(calls)>1: raise OSError("offline")
        return hunter.validate_manifest(manifest)
    monkeypatch.setattr(hunter,"fetch_manifest",fetch)
    monkeypatch.setattr(hunter,"_cache",None)
    assert hunter.capability_status(env,lambda:0)["status"]=="ready"
    assert hunter.capability_status(env,lambda:299)["status"]=="ready"
    assert len(calls)==1
    assert hunter.capability_status(env,lambda:301)["status"]=="stale"
    assert hunter.capability_status({**env,"FREE_ROUTE_HUNTER_API_KEY":"rotated"},lambda:302)["revision"] is None
    assert hunter.capability_status({})["status"]=="not_configured"


def test_control_endpoint_authentication(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import control_center
    monkeypatch.setattr(control_center, "capability_status", lambda: {"status": "ready", "revision": "a"*64, "route_count": 1, "live_verified": False})
    monkeypatch.setenv("CONTROL_TOKEN", "test-operator-token-123456789012345")
    app = FastAPI()
    app.include_router(control_center.router)
    client = TestClient(app)
    assert client.get("/control/hunter/capabilities").status_code == 401
    res = client.get("/control/hunter/capabilities", headers={"Authorization":"Bearer test-operator-token-123456789012345"})
    assert res.status_code == 200
    assert res.json()["route_count"] == 1
