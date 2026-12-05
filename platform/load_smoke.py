"""Bounded real HTTP/DB load acceptance, only on the dedicated CI DB."""
import concurrent.futures
import os
import secrets
import socket
import subprocess
import sys
import time
import uuid
import json
from psycopg.conninfo import conninfo_to_dict
import httpx
from core import initialize,db

def main():
    cfg=conninfo_to_dict(os.environ["DATABASE_URL"])
    if os.getenv("GITHUB_ACTIONS")!="true" or cfg.get("host")!="127.0.0.1" or cfg.get("dbname")!="villas":
        raise RuntimeError("Dedicated CI database required")
    initialize()
    token=secrets.token_hex(32)
    tenant="load-"+uuid.uuid4().hex
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
    env=dict(os.environ,CONTROL_TOKEN=token,BILLING_TEST_ENABLED="0",PAYG_TEST_ENABLED="0",GATEWAY_ENABLED="0")
    process=subprocess.Popen([sys.executable,"-m","uvicorn","core:app","--host","127.0.0.1","--port",str(port),"--no-access-log"],env=env)
    base=f"http://127.0.0.1:{port}"
    headers={"Authorization":"Bearer "+token}
    try:
        with httpx.Client(timeout=10,trust_env=False) as client:
            for _ in range(60):
                if process.poll() is not None:
                    raise RuntimeError("API process exited")
                try:
                    if client.get(base+"/health").status_code==200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(1)
            else:
                raise RuntimeError("API readiness timeout")
            # All duplicate calls share a request ID, while the subsequent
            # 120 independent requests compete for the same monthly quota.
            first=str(uuid.uuid4())
            def submit(rid):
                started=time.monotonic()
                response=client.post(base+"/billing/usage",headers=headers,json={"tenant":tenant,"request_id":rid,"units":1})
                return response.status_code,time.monotonic()-started
            with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
                same=list(pool.map(submit,[first]*20))
                assert all(status==200 for status,_ in same)
                start=time.monotonic()
                results=list(pool.map(submit,[str(uuid.uuid4()) for _ in range(120)]))
                elapsed=time.monotonic()-start
            codes=[status for status,_ in results]
            assert codes.count(200)==99 and codes.count(402)==21
            times=sorted(duration for _,duration in results)
            p95=times[113]
            assert p95<=5, "CI billing p95 exceeds 5 second ceiling"
            with db() as conn:
                row=conn.execute("SELECT count(*) AS requests,sum(units) AS units FROM billing_usage WHERE tenant=%s",(tenant,)).fetchone()
                assert row=={"requests":100,"units":100}
            status=client.get(base+"/billing/accounts/"+tenant,headers=headers)
            status.raise_for_status()
            assert status.json()["remaining"]==0
            assert client.get(base+"/billing/accounts/"+tenant).status_code==401
            print(json.dumps({"requests":140,"parallelism":12,"unique_attempts":121,"accepted_unique":100,"rejected_quota":21,"p95_ms":round(p95*1000),"unique_requests_per_second":round(120/elapsed,2)},sort_keys=True))
            print("REAL_HTTP_BILLING_LOAD_GATE=PASS")
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()

if __name__=="__main__":
    main()
