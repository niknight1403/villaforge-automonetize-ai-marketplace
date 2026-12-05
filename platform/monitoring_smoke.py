"""Actual Docker Compose monitoring stack and Chromium acceptance on isolated CI."""
import os
import secrets
import subprocess
import tempfile
import time
from pathlib import Path
from datetime import datetime, timezone
from uuid import uuid4

import httpx
from playwright.sync_api import sync_playwright, expect

def main():
    with tempfile.TemporaryDirectory() as directory:
        root=Path(directory)
        token=secrets.token_hex(32)
        metrics=secrets.token_hex(32)
        password=secrets.token_hex(32)
        db_password=secrets.token_hex(24)
        for name,value in (("metrics",metrics),("grafana",password)):
            f=root/name
            f.write_text(value)
            f.chmod(0o644)
        env=dict(os.environ,CONTROL_TOKEN=token,METRICS_TOKEN=metrics,
                 METRICS_TOKEN_FILE=str(root/"metrics"),GRAFANA_PASSWORD_FILE=str(root/"grafana"),
                 POSTGRES_PASSWORD=db_password,DATABASE_URL="postgresql://villas:"+db_password+"@db:5432/villas",
                 BILLING_TEST_ENABLED="0",PAYG_TEST_ENABLED="0",GATEWAY_ENABLED="0",
                 SWARM_PLANNER_MODE="blueprint")
        compose=["docker","compose","-p","ams-monitoring-ci","-f","compose.yaml",
                 "-f","compose.monitoring.yaml","--profile","monitoring"]
        try:
            subprocess.run(compose+["up","-d","--build","api","prometheus","grafana","loki","tempo"],env=env,check=True,timeout=420)
            base="http://127.0.0.1:8000"
            with httpx.Client(timeout=5,trust_env=False) as client:
                def wait(url, predicate, **kwargs):
                    for _ in range(90):
                        try:
                            r=client.get(url,**kwargs)
                            if r.is_success and predicate(r):
                                return r
                        except (httpx.HTTPError,ValueError,KeyError):
                            pass
                        time.sleep(2)
                    raise RuntimeError("Readiness timed out for "+url)
                wait(base+"/health",lambda r:r.json()["status"]=="ok")
                assert client.get(base+"/metrics").status_code==401
                assert client.get(base+"/metrics",headers={"Authorization":"Bearer "+token}).status_code==401
                assert client.get(base+"/control/snapshot").status_code==401
                auth={"Authorization":"Bearer "+token}
                result=client.post(base+"/control/costs",headers=auth,json={
                    "id":str(uuid4()),"incurred_on":datetime.now(timezone.utc).date().isoformat(),
                    "category":"compute","amount_cents":135,"source_reference":"ci-browser-fixture"})
                result.raise_for_status()
                for _ in range(3):
                    client.get(base+"/health").raise_for_status()
                scrape=client.get(base+"/metrics",headers={"Authorization":"Bearer "+metrics})
                scrape.raise_for_status()
                assert "ams_http_requests_total" in scrape.text
                assert "ams_http_request_duration_seconds_bucket" in scrape.text
                assert token not in scrape.text and metrics not in scrape.text
                prom="http://127.0.0.1:9090"
                def query(expr):
                    return wait(prom+"/api/v1/query",lambda r: bool(r.json()["data"]["result"]) and
                                float(r.json()["data"]["result"][0]["value"][1])>0,params={"query":expr})
                query('up{job="automonetize"}')
                query('sum(ams_http_requests_total{route="/health",status_class="2xx"})')
                rules=wait(prom+"/api/v1/rules",lambda r:len(r.json()["data"]["groups"])>0).json()
                assert any(x["name"]=="ControlPlaneMetricsUnavailable" for g in rules["data"]["groups"] for x in g["rules"])
                graf="http://127.0.0.1:3000"
                wait(graf+"/api/health",lambda r:r.json()["database"]=="ok")
                dash=wait(graf+"/api/dashboards/uid/ams-control",lambda r:len(r.json()["dashboard"]["panels"])==4,auth=("admin",password))
                assert dash.json()["dashboard"]["uid"]=="ams-control"
                source=client.get(graf+"/api/datasources/uid/ams-prometheus",auth=("admin",password))
                source.raise_for_status()
                assert source.json()["url"]=="http://prometheus:9090"
                proxy=client.get(graf+"/api/datasources/proxy/uid/ams-prometheus/api/v1/query",
                                 params={"query":'up{job="automonetize"}'},auth=("admin",password))
                proxy.raise_for_status()
                assert float(proxy.json()["data"]["result"][0]["value"][1])==1
                print("REAL_PROMETHEUS_GRAFANA_GATE=PASS")
                wait("http://127.0.0.1:3100/ready",lambda r:True)
                wait("http://127.0.0.1:3200/ready",lambda r:True)
                for uid,url in (("ams-loki","http://loki:3100"),("ams-tempo","http://tempo:3200")):
                    source=client.get(graf+"/api/datasources/uid/"+uid,auth=("admin",password))
                    source.raise_for_status()
                    assert source.json()["url"]==url
                distributed=subprocess.run(compose+["exec","-T","api","python","-"],
                    input=Path("distributed_smoke.py").read_text(),text=True,capture_output=True,env=env,timeout=240)
                if distributed.returncode:
                    raise RuntimeError("Distributed HTTP/log test failed")
                traces=[line.split("=",1)[1] for line in distributed.stdout.splitlines() if line.startswith("TRACE_ID=")]
                assert len(traces)==1 and len(traces[0])==32
                def has_spans(response):
                    import json
                    data=json.dumps(response.json())
                    return all(value in data for value in ("ams-gateway","ams-villa","villa.inference","POST /generate"))
                trace=wait("http://127.0.0.1:3200/api/traces/"+traces[0],has_spans)
                print("REAL_LOKI_SAFE_LOG_GATE=PASS")
                print("REAL_DISTRIBUTED_OTEL_TEMPO_GATE=PASS")
            with sync_playwright() as pw:
                browser=pw.chromium.launch(headless=True)
                page=browser.new_page(viewport={"width":390,"height":844})
                page.goto(base+"/control/dashboard")
                expect(page.locator("#data")).to_be_hidden()
                page.locator("#token").fill("incorrect")
                page.locator("#connect").click()
                expect(page.locator("#status")).to_contain_text("HTTP 401")
                expect(page.locator("#data")).to_be_hidden()
                page.locator("#token").fill(token)
                page.locator("#connect").click()
                expect(page.locator("#status")).to_have_text("Verbunden",timeout=15000)
                expect(page.locator("#data")).to_be_visible()
                expect(page.locator("#cost")).to_contain_text("1,35")
                expect(page.locator("#token")).to_have_value("")
                assert page.evaluate("localStorage.length + sessionStorage.length")==0
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                with httpx.Client(timeout=5,trust_env=False) as client:
                    client.post(base+"/control/costs",headers=auth,json={
                        "id":str(uuid4()),"incurred_on":datetime.now(timezone.utc).date().isoformat(),
                        "category":"compute","amount_cents":100,"source_reference":"ci-refresh-fixture"}).raise_for_status()
                expect(page.locator("#cost")).to_contain_text("2,35",timeout=25000)
                page.locator("#disconnect").click()
                expect(page.locator("#data")).to_be_hidden()
                expect(page.locator("#status")).to_have_text("Nicht verbunden")
                browser.close()
                print("REAL_CHROMIUM_DASHBOARD_GATE=PASS")
        finally:
            subprocess.run(compose+["down","-v","--remove-orphans"],env=env,check=True,timeout=180)

if __name__=="__main__":
    main()
