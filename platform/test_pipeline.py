import os
import secrets
import subprocess
import uuid
from fastapi.testclient import TestClient
from core import app, initialize
from worker import step


def test_real_postgres_villa_pipeline(tmp_path):
    initialize()
    os.environ["CONTROL_TOKEN"] = secrets.token_hex(32)
    headers = {"Authorization": "Bearer " + os.environ["CONTROL_TOKEN"]}
    body = {"tenant": "ci", "name": "test-" + uuid.uuid4().hex,
            "objective": "Summarize supplied text"}
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert client.post("/villas", json=body).status_code == 401
        result = client.post("/villas", json=body, headers=headers)
        assert result.status_code == 202
        job = result.json()["id"]
        assert client.post("/villas", json=body, headers=headers).json()["id"] == job
        assert client.get(f"/villas/{job}/artifact", headers=headers).status_code == 409
        for _ in range(3):
            assert step()
        status = client.get(f"/villas/{job}", headers=headers).json()
        assert status["state"] == "verified"
        assert len(status["git_sha"]) == 40
        events = client.get(f"/villas/{job}/events", headers=headers).json()
        assert [x["state"] for x in events] == ["queued","planned","built","verified"]
        result = client.get(f"/villas/{job}/artifact", headers=headers)
        assert result.status_code == 200
        bundle = tmp_path / "villa.bundle"
        bundle.write_bytes(result.content)
        subprocess.run(["git","clone",str(bundle),str(tmp_path / "clone")], check=True)
        assert (tmp_path / "clone" / "service.py").is_file()


def test_scheduler_atomic_and_cancel(monkeypatch):
    from datetime import datetime, timezone
    from concurrent.futures import ThreadPoolExecutor
    from scheduler import tick
    from core import db
    initialize()
    monkeypatch.setenv("CONTROL_TOKEN", secrets.token_hex(32))
    headers = {"Authorization":"Bearer "+os.environ["CONTROL_TOKEN"]}
    tenant = "sched-"+uuid.uuid4().hex
    with TestClient(app) as client:
        body = {"tenant":tenant,"objective":"Summarize text","interval_seconds":60,
                "runs":2,"start_at":datetime.now(timezone.utc).isoformat()}
        assert client.post("/schedules",json=body).status_code == 401
        r = client.post("/schedules",json=body,headers=headers)
        assert r.status_code == 201
        sid = r.json()["id"]
        with ThreadPoolExecutor(max_workers=4) as pool:
            outcomes = list(pool.map(lambda _:tick(),range(4)))
        assert sum(outcomes)==1
        assert client.get("/schedules/"+sid,headers=headers).json()["remaining"]==1
        with db() as conn:
            jobs = conn.execute("SELECT id FROM villa_jobs WHERE tenant=%s",(tenant,)).fetchall()
        assert len(jobs)==1
        for _ in range(3):
            assert step()
        event = client.get("/villas/"+str(jobs[0]["id"])+"/events",headers=headers).json()
        assert [x["agent_role"] for x in event]==["scheduler","planner-architect","builder","qa-verifier"]
        assert client.delete("/schedules/"+sid,headers=headers).status_code==204
        assert client.get("/schedules/"+sid,headers=headers).json()["remaining"]==0
        assert not tick()


def test_live_planner_fails_closed(monkeypatch):
    import pytest
    from swarm import planner, PlanningError
    monkeypatch.setenv("SWARM_PLANNER_MODE","live")
    monkeypatch.delenv("APPROVED_LLM_URL",raising=False)
    with pytest.raises(PlanningError):
        planner({"name":"test","objective":"hello"})


def test_trusted_source_repair(monkeypatch):
    from core import db
    initialize()
    monkeypatch.setenv("CONTROL_TOKEN", secrets.token_hex(32))
    monkeypatch.setenv("SWARM_PLANNER_MODE","blueprint")
    headers={"Authorization":"Bearer "+os.environ["CONTROL_TOKEN"]}
    with TestClient(app) as client:
        result=client.post("/villas",headers=headers,json={"tenant":"ci",
            "name":"repair-"+uuid.uuid4().hex,"objective":"Summarize text"})
        assert result.status_code==202
        job=result.json()["id"]
        assert step()
        assert step()
        with db() as conn:
            conn.execute("UPDATE villa_jobs SET source=%s WHERE id=%s",
                         ("raise RuntimeError('untrusted source')",job))
        assert step()
        assert client.get("/villas/"+job,headers=headers).json()["state"]=="verified"
        event=client.get("/villas/"+job+"/events",headers=headers).json()
        assert any(x["agent_role"]=="trusted-repair" for x in event)


def test_growth_pricing_ledger(monkeypatch):
    initialize()
    monkeypatch.setenv("CONTROL_TOKEN", secrets.token_hex(32))
    monkeypatch.setenv("SWARM_PLANNER_MODE","blueprint")
    headers={"Authorization":"Bearer "+os.environ["CONTROL_TOKEN"]}
    with TestClient(app) as client:
        r=client.post("/villas",headers=headers,json={"tenant":"ci",
            "name":"growth-"+uuid.uuid4().hex,"objective":"Summarize text"})
        assert r.status_code==202
        job=r.json()["id"]
        path="/villas/"+job+"/pricing-proposals"
        data={"observation_id":str(uuid.uuid4()),"period_start":"2020-01-01T00:00:00Z",
              "period_end":"2020-01-02T00:00:00Z","requests":1000,
              "variable_cost_cents":100,"fixed_cost_cents":200,"included_requests":1000,
              "target_margin_bps":5000,"fee_bps":300,"fee_fixed_cents":30,
              "max_price_cents":1000,"visitors":100,"conversions":5,
              "source_reference":"ci-test-fixture-not-revenue"}
        assert client.post(path,json=data).status_code==401
        assert client.post(path,json=data,headers=headers).status_code==409
        for _ in range(3):
            assert step()
        r=client.post(path,json=data,headers=headers)
        assert r.status_code==201
        result=r.json()
        p=result["proposal"]
        assert p["estimated_cost_cents"]==300
        assert p["estimated_margin_bps"]>=5000
        assert p["conversion_bps"]==500 and p["published"] is False
        assert client.post(path,json=data,headers=headers).json()==result
        assert client.post(path,json={**data,"visitors":101},headers=headers).status_code==409
        bad={**data,"observation_id":str(uuid.uuid4()),"max_price_cents":10}
        assert client.post(path,json=bad,headers=headers).json()["proposal"]["status"]=="margin_infeasible"
        assert len(client.get(path,headers=headers).json())==2
        assert client.post(path,json={**data,"conversions":101},headers=headers).status_code==422


def test_repeatable_concurrent_migration_preserves_data():
    from concurrent.futures import ThreadPoolExecutor
    from core import db
    from release_version import base_version
    initialize()
    tenant="migration-"+uuid.uuid4().hex
    with db() as conn:
        conn.execute("INSERT INTO billing_accounts(tenant,credit_units) VALUES (%s,17)",(tenant,))
    # These are actual concurrent PostgreSQL migration transactions.
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _:initialize(),range(4)))
    with db() as conn:
        row=conn.execute("SELECT credit_units FROM billing_accounts WHERE tenant=%s",(tenant,)).fetchone()
        assert row["credit_units"]==17
        assert conn.execute("SELECT count(*) AS n FROM billing_accounts WHERE tenant=%s",(tenant,)).fetchone()["n"]==1
    with TestClient(app) as client:
        assert client.get("/openapi.json").json()["info"]["version"]==base_version()
        assert client.get("/health").json()=={"status":"ok"}


def test_on_demand_staging_isolation(monkeypatch, tmp_path):
    import pytest
    from staging import app as staging_app
    initialize()
    monkeypatch.setenv("CONTROL_TOKEN", secrets.token_hex(32))
    monkeypatch.setenv("SWARM_PLANNER_MODE", "blueprint")
    for key in ("STRIPE_SECRET_KEY", "APPROVED_LLM_KEY", "BILLING_TEST_ENABLED",
                "GATEWAY_ENABLED", "GATEWAY_TEST_ENTITLEMENTS", "GATEWAY_TEST_PAYG",
                "AMS_RENDER_STAGING"):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(RuntimeError, match="opt-in"):
        with TestClient(staging_app):
            pass
    monkeypatch.setenv("AMS_RENDER_STAGING", "1")
    monkeypatch.setenv("SWARM_PLANNER_MODE", "live")
    with pytest.raises(RuntimeError, match="blueprint"):
        with TestClient(staging_app):
            pass
    monkeypatch.setenv("SWARM_PLANNER_MODE", "blueprint")
    token = {"Authorization": "Bearer " + os.environ["CONTROL_TOKEN"]}
    tenant = "staging-" + uuid.uuid4().hex
    with TestClient(staging_app) as client:
        assert client.get("/live").json() == {"status": "ok"}
        assert client.get("/health").status_code == 401
        assert client.get("/health", headers=token).json() == {"status": "ok"}
        assert client.get("/openapi.json").status_code == 404
        assert client.post("/billing/checkout", headers=token).status_code == 404
        assert client.post("/schedules", headers=token).status_code == 404
        def submit(name):
            body = {"tenant": tenant, "name": name, "objective": "Summarize text"}
            assert client.post("/villas", json=body).status_code == 401
            response = client.post("/villas", json=body, headers=token)
            assert response.status_code == 202
            return response.json()["id"]
        a, b = submit("a"), submit("b")
        assert client.post(f"/villas/{b}/advance").status_code == 401
        assert client.post(f"/villas/{uuid.uuid4()}/advance", headers=token).status_code == 404
        for expected in ("planned", "built", "verified"):
            response = client.post(f"/villas/{b}/advance", headers=token)
            assert response.status_code == 200
            assert response.json() == {"job_id": b, "advanced": True, "state": expected}
            assert client.get(f"/villas/{a}", headers=token).json()["state"] == "queued"
        assert client.post(f"/villas/{b}/advance", headers=token).json()["advanced"] is False
        assert client.get(f"/villas/{b}/artifact").status_code == 401
        assert client.get(f"/villas/{a}/artifact", headers=token).status_code == 409
        def verify_artifact(job_id):
            state = client.get(f"/villas/{job_id}", headers=token)
            assert state.status_code == 200
            assert state.json()["state"] == "verified"
            expected_sha = state.json()["git_sha"]
            assert len(expected_sha) == 40
            result = client.get(f"/villas/{job_id}/artifact", headers=token)
            assert result.status_code == 200
            bundle = tmp_path / f"{job_id}.bundle"
            bundle.write_bytes(result.content)
            clone = tmp_path / f"clone-{job_id}"
            subprocess.run(["git", "clone", str(bundle), str(clone)], check=True)
            actual_sha = subprocess.check_output(
                ["git", "-C", str(clone), "rev-parse", "HEAD"], text=True
            ).strip()
            assert actual_sha == expected_sha
            assert (clone / "service.py").is_file()
            events = client.get(f"/villas/{job_id}/events", headers=token)
            assert events.status_code == 200
            assert [x["state"] for x in events.json()] == [
                "queued", "planned", "built", "verified"]
            replay = client.post(f"/villas/{job_id}/advance", headers=token)
            assert replay.status_code == 200
            assert replay.json() == {"job_id": job_id, "advanced": False, "state": "verified"}
        verify_artifact(b)
        for expected in ("planned", "built", "verified"):
            response = client.post(f"/villas/{a}/advance", headers=token)
            assert response.status_code == 200
            assert response.json() == {"job_id": a, "advanced": True, "state": expected}
        verify_artifact(a)


def test_dual_staging_acceptance_runner(monkeypatch):
    from smoke_staging import accept
    from staging import app as staging_app
    initialize()
    token = secrets.token_hex(32)
    monkeypatch.setenv("CONTROL_TOKEN", token)
    monkeypatch.setenv("AMS_RENDER_STAGING", "1")
    monkeypatch.setenv("SWARM_PLANNER_MODE", "blueprint")
    for key in ("STRIPE_SECRET_KEY", "APPROVED_LLM_KEY", "BILLING_TEST_ENABLED",
                "GATEWAY_ENABLED", "GATEWAY_TEST_ENTITLEMENTS", "GATEWAY_TEST_PAYG"):
        monkeypatch.delenv(key, raising=False)
    with TestClient(staging_app) as client:
        evidence = accept(client, token)
    assert evidence["result"] == "PASS"
    assert len(evidence["jobs"]) == 2
    assert len({job["job_id"] for job in evidence["jobs"]}) == 2
    assert all(len(job["bundle_sha256"]) == 64 for job in evidence["jobs"])


def test_dual_staging_over_real_loopback_http():
    """Exercise the restricted API through a real TCP server, not ASGI TestClient."""
    import socket
    import sys
    import time
    from pathlib import Path
    import httpx
    from smoke_staging import accept

    initialize()
    token = secrets.token_hex(32)
    env = dict(os.environ, CONTROL_TOKEN=token, AMS_RENDER_STAGING="1",
               SWARM_PLANNER_MODE="blueprint")
    for key in ("STRIPE_SECRET_KEY", "APPROVED_LLM_KEY", "BILLING_TEST_ENABLED",
                "GATEWAY_ENABLED", "GATEWAY_TEST_ENTITLEMENTS", "GATEWAY_TEST_PAYG"):
        env.pop(key, None)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "staging:app", "--host", "127.0.0.1",
         "--port", str(port)], cwd=Path(__file__).resolve().parent, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}",
                          timeout=httpx.Timeout(30, connect=1),
                          follow_redirects=False, trust_env=False) as client:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError("Restricted staging server exited before readiness")
                try:
                    if client.get("/live").json() == {"status": "ok"}:
                        break
                except (httpx.HTTPError, ValueError):
                    pass
                time.sleep(0.2)
            else:
                raise RuntimeError("Restricted staging server readiness timed out")
            evidence = accept(client, token)
            assert evidence["result"] == "PASS"
            assert len({job["job_id"] for job in evidence["jobs"]}) == 2
            assert process.poll() is None
            for job in evidence["jobs"]:
                response = client.get("/villas/" + job["job_id"],
                                      headers={"Authorization": "Bearer " + token})
                assert response.status_code == 200
                assert response.json()["git_sha"] == job["git_sha"]
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
