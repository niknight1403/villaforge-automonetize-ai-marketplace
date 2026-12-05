"""Executed inside the isolated CI API container: real HTTP gateway and generated Villa."""
import os
import secrets
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
import httpx
from worker import step
from core import db
from psycopg import sql
from psycopg.conninfo import make_conninfo

def wait(client,url,proc):
    for _ in range(60):
        if proc.poll() is not None:
            raise RuntimeError("Trace service exited")
        try:
            if client.get(url+"/health").status_code==200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(1)
    raise RuntimeError("Trace service readiness timeout")

def main():
    admin={"Authorization":"Bearer "+os.environ["CONTROL_TOKEN"]}
    tenant="trace-"+uuid.uuid4().hex
    villa_token=secrets.token_hex(32)
    children=[]
    login=None
    with tempfile.TemporaryDirectory() as tmp, httpx.Client(timeout=10,trust_env=False) as client:
        try:
            base="http://127.0.0.1:8000"
            r=client.post(base+"/villas",headers=admin,json={"tenant":tenant,"name":tenant,"objective":"CI trace fixture"})
            r.raise_for_status()
            job=r.json()["id"]
            for _ in range(3):
                assert step()
            r=client.get(base+"/villas/"+job+"/artifact",headers=admin)
            r.raise_for_status()
            bundle=Path(tmp)/"artifact.bundle"
            bundle.write_bytes(r.content)
            clone=Path(tmp)/"villa"
            subprocess.run(["git","clone","-q",str(bundle),str(clone)],check=True,timeout=20)
            villa_env=dict(os.environ,AMS_SERVICE_NAME="ams-villa",VILLA_TOKEN=villa_token)
            for key in ("CONTROL_TOKEN","DATABASE_URL","METRICS_TOKEN","APPROVED_LLM_URL","APPROVED_LLM_KEY","APPROVED_LLM_MODEL"):
                villa_env.pop(key,None)
            villa=subprocess.Popen([sys.executable,"-m","uvicorn","service:app","--host","127.0.0.1","--port","18085","--no-access-log"],cwd=clone,env=villa_env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            children.append(villa)
            wait(client,"http://127.0.0.1:18085",villa)
            login="ci_gateway_"+uuid.uuid4().hex
            password=secrets.token_hex(32)
            with db() as conn:
                conn.execute(Path("/app/gateway_role.sql").read_text())
                conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(login),sql.Literal(password)))
                conn.execute(sql.SQL("GRANT ams_gateway_runtime TO {}").format(sql.Identifier(login)))
            genv=dict(os.environ,GATEWAY_DATABASE_URL=make_conninfo(os.environ["DATABASE_URL"],user=login,password=password),AMS_SERVICE_NAME="ams-gateway",GATEWAY_ENABLED="1",
                      GATEWAY_VILLA_ID=job,GATEWAY_VILLA_URL="http://127.0.0.1:18085",
                      GATEWAY_ALLOW_LOOPBACK="1",GATEWAY_VILLA_TOKEN=villa_token)
            for secret_name in ("CONTROL_TOKEN","DATABASE_URL","STRIPE_SECRET_KEY","STRIPE_WEBHOOK_SECRET"):
                genv.pop(secret_name,None)
            gateway=subprocess.Popen([sys.executable,"-m","uvicorn","public_gateway:app","--host","127.0.0.1","--port","18086","--no-access-log"],env=genv,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            children.append(gateway)
            wait(client,"http://127.0.0.1:18086",gateway)
            r=client.post(base+"/villas/"+job+"/api-keys",headers=admin)
            r.raise_for_status()
            key=r.json()["api_key"]
            # The actual private Villa has no approved LLM route, so the real
            # downstream response is 503 and gateway returns 502. No fake LLM.
            marker="AMS_PRIVATE_INPUT_"+uuid.uuid4().hex
            r=client.post("http://127.0.0.1:18086/gateway/villas/"+job+"/generate",
                          headers={"Authorization":"Bearer "+key},json={"text":marker})
            assert r.status_code==502
            trace_id=r.headers["x-ams-trace-id"]
            import json
            # Only the trace ID leaves the isolated container.
            from urllib.parse import quote
            for _ in range(60):
                try:
                    query='{service_name=~"ams-gateway|ams-villa"} |= "'+trace_id+'"'
                    log=client.get("http://loki:3100/loki/api/v1/query_range",params={"query":query,"limit":100})
                    if log.is_success:
                        streams=log.json()["data"]["result"]
                        names={s["stream"].get("service_name") for s in streams}
                        if {"ams-gateway","ams-villa"}<=names:
                            raw=log.text
                            assert marker not in raw and key not in raw and villa_token not in raw and os.environ["CONTROL_TOKEN"] not in raw
                            print("TRACE_ID="+trace_id)
                            return
                except (httpx.HTTPError,ValueError,KeyError):
                    pass
                time.sleep(2)
            raise RuntimeError("Correlated safe logs not found")
        finally:
            for proc in reversed(children):
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            if login:
                with db() as conn:
                    conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(login)))

if __name__=="__main__":
    main()
