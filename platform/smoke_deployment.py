"""Real HTTP and Docker smoke; optional explicitly approved live LLM gate."""
import os
import secrets
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import httpx
from core import initialize, db
from gateway_test_support import create_gateway_login, drop_gateway_login

def run(*args, **kwargs):
    return subprocess.run(args, check=True, timeout=180, **kwargs)

def wait_health(client, url, process=None):
    for _ in range(60):
        if process is not None and process.poll() is not None:
            raise RuntimeError("Backend exited before readiness")
        try:
            if client.get(url + "/health").json() == {"status": "ok"}:
                return
        except (httpx.HTTPError, ValueError):
            pass
        time.sleep(1)
    raise RuntimeError("Readiness timeout")

def main():
    live = os.getenv("RUN_LIVE_LLM") == "1"
    config = ["APPROVED_LLM_URL", "APPROVED_LLM_KEY", "APPROVED_LLM_MODEL"]
    local = live and os.getenv("ALLOW_LOCAL_LLM") == "1" and os.getenv("APPROVED_LLM_URL") == "http://127.0.0.1:11434/v1/chat/completions"
    required = [k for k in config if k != "APPROVED_LLM_KEY" or not local]
    if live and not all(os.getenv(k) for k in required):
        raise RuntimeError("Approved LLM configuration required for live gate")
    initialize()
    control_token = secrets.token_hex(32)
    villa_token = secrets.token_hex(32)
    env = dict(os.environ, CONTROL_TOKEN=control_token)
    env["SWARM_PLANNER_MODE"] = "blueprint"
    for k in config + ["ALLOW_LOCAL_LLM"]:
        env.pop(k, None)
    worker_env = dict(env)
    if live:
        worker_env.update({k: os.environ[k] for k in config + ["ALLOW_LOCAL_LLM"] if k in os.environ})
        worker_env["SWARM_PLANNER_MODE"] = "live"
    uid = uuid.uuid4().hex[:12]
    image = "automonetize-villa:" + uid
    container = "automonetize-villa-" + uid
    api = subprocess.Popen([sys.executable, "-m", "uvicorn", "core:app",
                            "--host", "127.0.0.1", "--port", "18081"], env=env)
    worker = subprocess.Popen([sys.executable, "worker.py"], env=worker_env)
    gateway = None
    gateway_login = None
    try:
        with httpx.Client(timeout=5, trust_env=False) as client, tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = "http://127.0.0.1:18081"
            wait_health(client, base, api)
            headers = {"Authorization": "Bearer " + control_token}
            r = client.post(base + "/villas", headers=headers, json={
                "tenant": "ci-" + uid, "name": "network-" + uid,
                "objective": "Respond to the user concisely."})
            r.raise_for_status()
            job = r.json()["id"]
            for _ in range(220 if live else 60):
                r = client.get(base + "/villas/" + job, headers=headers)
                r.raise_for_status()
                if r.json()["state"] == "verified":
                    break
                if r.json()["state"] == "failed" or worker.poll() is not None:
                    raise RuntimeError("Villa build failed")
                time.sleep(1)
            else:
                raise RuntimeError("Villa queue timed out")
            if live:
                with db() as conn:
                    plan = conn.execute("SELECT plan FROM villa_jobs WHERE id=%s",(job,)).fetchone()["plan"]
                assert plan["planner_mode"] == "live" and plan["purpose"].strip()
                print("LIVE_PLANNER_GATE=PASS")
            r = client.get(base + "/villas/" + job + "/artifact", headers=headers)
            r.raise_for_status()
            bundle = root / "villa.bundle"
            bundle.write_bytes(r.content)
            run("git", "clone", str(bundle), str(root / "villa"))
            run("docker", "build", "-t", image, str(root / "villa"))
            docker_env = dict(os.environ, VILLA_TOKEN=villa_token)
            flags = ["-e", "VILLA_TOKEN"]
            for key in config + ["ALLOW_LOCAL_LLM"]:
                if live:
                    if key in docker_env:
                        flags.extend(["-e", key])
                else:
                    docker_env.pop(key, None)
            networking = ["--network", "host"] if local else ["-p", "127.0.0.1::8000"]
            run("docker", "run", "-d", "--name", container, "--read-only",
                "--tmpfs", "/tmp", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges", "--cpus", "1",
                "--memory", "256m", "--pids-limit", "64", *networking,
                *flags, image, *(["uvicorn","service:app","--host","127.0.0.1","--port","8000"] if local else []), env=docker_env)
            binding = "127.0.0.1:8000" if local else subprocess.check_output(
                ["docker", "port", container, "8000/tcp"], text=True, timeout=10).strip()
            villa = "http://" + binding
            wait_health(client, villa)
            assert client.get(villa + "/openapi.json").status_code == 200
            assert client.post(villa + "/generate", json={"text":"hello"}).status_code == 401
            with httpx.Client(timeout=110 if live else 40, trust_env=False) as llm:
                response = llm.post(villa + "/generate", json={"text": "Say hello."},
                     headers={"Authorization": "Bearer " + villa_token})
                if live:
                    response.raise_for_status()
                    assert response.json()["output"].strip()
                    print("LIVE_LLM_GATE=PASS")
                else:
                    assert response.status_code == 503
                    print("LIVE_LLM_GATE=NOT_RUN; missing-route failure verified")
            print("REAL_HTTP_DOCKER_GATE=PASS")
            if live:
                tenant="ci-"+uid
                gateway_login,gateway_url=create_gateway_login()
                gateway_env=dict(env,GATEWAY_DATABASE_URL=gateway_url,GATEWAY_ENABLED="1",GATEWAY_VILLA_ID=job,
                    GATEWAY_VILLA_URL=villa,GATEWAY_VILLA_TOKEN=villa_token,GATEWAY_ALLOW_LOOPBACK="1",GATEWAY_REQUESTS_PER_MINUTE="1")
                for secret_name in ("CONTROL_TOKEN","DATABASE_URL","STRIPE_SECRET_KEY","STRIPE_WEBHOOK_SECRET"):
                    gateway_env.pop(secret_name,None)
                gateway=subprocess.Popen([sys.executable,"-m","uvicorn","public_gateway:app",
                    "--host","127.0.0.1","--port","18084"],env=gateway_env)
                gbase="http://127.0.0.1:18084"
                wait_health(client,gbase,gateway)
                for private_path in ("/control/snapshot","/billing/revenue-summary","/villas/"+job,"/openapi.json"):
                    assert client.get(gbase+private_path,headers=headers).status_code==404
                assert client.post(gbase+"/billing/checkout",headers=headers,json={"tenant":tenant}).status_code==404
                issued=client.post(base+"/villas/"+job+"/api-keys",headers=headers)
                issued.raise_for_status()
                key=issued.json()
                auth={"Authorization":"Bearer "+key["api_key"]}
                path=gbase+"/gateway/villas/"+job+"/generate"
                assert client.post(path,json={"text":"hello"}).status_code==401
                with httpx.Client(timeout=110,trust_env=False) as g:
                    resp=g.post(path,headers=auth,json={"text":"Say hello."})
                    resp.raise_for_status()
                    assert resp.json()["output"].strip()
                    rid=resp.json()["request_id"]
                with db() as conn:
                    row=conn.execute("SELECT source,outcome,units FROM billing_usage WHERE tenant=%s AND request_id=%s",(tenant,rid)).fetchone()
                    assert row=={"source":"inference","outcome":"succeeded","units":1}
                assert client.post(path,headers=auth,json={"text":"hello"}).status_code==429
                fill_units=99
                if local:
                    gateway.terminate()
                    gateway.wait(timeout=10)
                    gateway_env.update(GATEWAY_REQUESTS_PER_MINUTE="30",
                                       GATEWAY_BREAKER_FAILURES="2",GATEWAY_BREAKER_COOLDOWN_SECONDS="10")
                    gateway=subprocess.Popen([sys.executable,"-m","uvicorn","public_gateway:app",
                        "--host","127.0.0.1","--port","18084"],env=gateway_env)
                    wait_health(client,gbase,gateway)
                    run("docker","stop","-t","2",container)
                    for _ in range(2):
                        assert client.post(path,headers=auth,json={"text":"hello"}).status_code==502
                    rejected=client.post(path,headers=auth,json={"text":"hello"})
                    assert rejected.status_code==503 and int(rejected.headers["Retry-After"])>0
                    with db() as conn:
                        assert conn.execute("SELECT state FROM villa_circuit_breakers WHERE job_id=%s",(job,)).fetchone()["state"]=="open"
                        assert conn.execute("SELECT count(*) AS n FROM billing_usage WHERE tenant=%s",(tenant,)).fetchone()["n"]==3
                    run("docker","start",container)
                    wait_health(client,villa)
                    time.sleep(11)
                    with httpx.Client(timeout=110,trust_env=False) as g:
                        recovered=g.post(path,headers=auth,json={"text":"Say hello."})
                        recovered.raise_for_status()
                        assert recovered.json()["output"].strip()
                    with db() as conn:
                        state=conn.execute("SELECT state,failures FROM villa_circuit_breakers WHERE job_id=%s",(job,)).fetchone()
                        assert state=={"state":"closed","failures":0}
                        assert conn.execute("SELECT count(*) AS n FROM billing_usage WHERE tenant=%s",(tenant,)).fetchone()["n"]==4
                    fill_units=96
                    print("REAL_CONTAINER_OUTAGE_CIRCUIT_RECOVERY_GATE=PASS")
                resp=client.post(base+"/billing/usage",headers=headers,json={
                    "tenant":tenant,"units":fill_units,"request_id":str(uuid.uuid4())})
                resp.raise_for_status()
                assert client.post(path,headers=auth,json={"text":"hello"}).status_code==402
                assert client.delete(base+"/villas/"+job+"/api-keys/"+key["id"],headers=headers).status_code==204
                assert client.post(path,headers=auth,json={"text":"hello"}).status_code==401
                print("REAL_GATEWAY_METERING_PAYWALL_GATE=PASS")
                print("REAL_RESTRICTED_GATEWAY_INFERENCE_GATE=PASS")
    finally:
        subprocess.run(["docker", "rm", "-f", container], capture_output=True, timeout=15)
        subprocess.run(["docker", "image", "rm", image], capture_output=True, timeout=15)
        for process in (api, worker, gateway):
            if process is None:
                continue
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        if gateway_login:
            drop_gateway_login(gateway_login)

if __name__ == "__main__":
    main()
