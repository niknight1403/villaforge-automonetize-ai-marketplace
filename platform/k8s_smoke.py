"""Disposable kind cluster acceptance; never target a production context."""
import json
import secrets
import subprocess
import time
import uuid
from pathlib import Path
import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization
from provision_villa import provision
from release_villa import _rollout
from protected_control import upgrade as control_upgrade

CONTEXT = "kind-automonetize-ci"
NS = "automonetize-ci"

def cmd(*args, **kwargs):
    return subprocess.run(args, check=True, timeout=300, **kwargs)

def kube(*args, **kwargs):
    return cmd("kubectl","--context",CONTEXT,"-n",NS,*args,**kwargs)

def apply(resource):
    kube("apply","-f","-",input=json.dumps(resource),text=True,
         stdout=subprocess.DEVNULL)

def resource(kind, name, spec, api="v1"):
    return {"apiVersion":api,"kind":kind,"metadata":{"name":name},"spec":spec}

def wait_http(client, url, process):
    for _ in range(60):
        if process.poll() is not None:
            raise RuntimeError("Port forward exited")
        try:
            r=client.get(url+"/health")
            if r.status_code==200 and r.json()["status"]=="ok":
                return
        except (httpx.HTTPError,ValueError,KeyError):
            pass
        time.sleep(1)
    raise RuntimeError("HTTP readiness timeout")

def forward(service, port):
    return subprocess.Popen(["kubectl","--context",CONTEXT,"-n",NS,"port-forward",
                             "svc/"+service,str(port)+":8000","--address","127.0.0.1"],
                            stdout=subprocess.DEVNULL)

def main():
    password=secrets.token_hex(24)
    token=secrets.token_hex(32)
    villa_token=secrets.token_hex(32)
    cmd("kubectl","--context",CONTEXT,"create","namespace",NS)
    apply({"apiVersion":"v1","kind":"Secret","metadata":{"name":"automonetize-runtime"},
           "stringData":{"POSTGRES_PASSWORD":password,"CONTROL_TOKEN":token,
                         "DATABASE_URL":"postgresql://villas:"+password+"@postgres:5432/villas",
                         "VILLA_TOKEN":villa_token}})
    apply(resource("Service","postgres",{"selector":{"app":"postgres"},
                                         "ports":[{"port":5432}]}))
    pg={"name":"postgres","image":"postgres:16","env":[
        {"name":"POSTGRES_USER","value":"villas"},{"name":"POSTGRES_DB","value":"villas"},
        {"name":"POSTGRES_PASSWORD","valueFrom":{"secretKeyRef":{
            "name":"automonetize-runtime","key":"POSTGRES_PASSWORD"}}}],
        "readinessProbe":{"exec":{"command":["pg_isready","-U","villas","-d","villas"]},
                          "periodSeconds":3},"resources":{"limits":{"memory":"512Mi","cpu":"1"}}}
    apply(resource("Deployment","postgres",{"replicas":1,"selector":{"matchLabels":{"app":"postgres"}},
        "template":{"metadata":{"labels":{"app":"postgres"}},"spec":{
            "automountServiceAccountToken":False,"containers":[pg]}}},"apps/v1"))
    kube("rollout","status","deployment/postgres","--timeout=180s")
    cmd("helm","--kube-context",CONTEXT,"-n",NS,"upgrade","--install","suite",
        "helm/automonetize","--atomic","--timeout","4m")
    for role in ("api","worker","scheduler"):
        kube("rollout","status","deployment/suite-"+role,"--timeout=120s")
    forwards=[]
    try:
        p=forward("suite-api",18082)
        forwards.append(p)
        with httpx.Client(timeout=5,trust_env=False) as client:
            base="http://127.0.0.1:18082"
            wait_http(client,base,p)
            headers={"Authorization":"Bearer "+token}
            r=client.post(base+"/villas",headers=headers,json={
                "tenant":"ci","name":"kubernetes-smoke","objective":"Summarize text"})
            r.raise_for_status()
            job=r.json()["id"]
            for _ in range(90):
                r=client.get(base+"/villas/"+job,headers=headers)
                r.raise_for_status()
                if r.json()["state"]=="verified":
                    break
                if r.json()["state"]=="failed":
                    raise RuntimeError("Kubernetes worker failed")
                time.sleep(1)
            else:
                raise RuntimeError("Kubernetes worker timed out")
            result=provision(base=base,token=token,job_id=job,context=CONTEXT,
                             namespace=NS,release="generated-villa",secret="automonetize-runtime")
            assert result["git_sha"] == r.json()["git_sha"]
            kube("rollout","status","deployment/generated-villa","--timeout=180s")
            p=forward("generated-villa",18083)
            forwards.append(p)
            base="http://127.0.0.1:18083"
            wait_http(client,base,p)
            assert client.get(base+"/openapi.json").status_code==200
            assert client.post(base+"/generate",json={"text":"hello"}).status_code==401
            assert client.post(base+"/generate",json={"text":"hello"},
                headers={"Authorization":"Bearer "+villa_token}).status_code==503
            print("KUBERNETES_HTTP_GATE=PASS; LIVE_LLM_GATE=NOT_RUN")
            # Deliberately roll out a different runtime token in this disposable
            # cluster. The real authenticated HTTP smoke must fail with 401,
            # and the release mechanism must restore the previous revision.
            p.terminate()
            p.wait(timeout=10)
            forwards.remove(p)
            apply({"apiVersion":"v1","kind":"Secret","metadata":{"name":"villa-rollback-test"},
                   "stringData":{"VILLA_TOKEN":secrets.token_hex(32)}})
            helm=("helm","--kube-context",CONTEXT,"-n",NS)
            def history():
                result=cmd(*helm,"history","generated-villa","-o","json",
                           capture_output=True,text=True)
                return json.loads(result.stdout)
            previous=int(history()[-1]["revision"])
            try:
                _rollout(CONTEXT,NS,"generated-villa","villa-rollback-test",
                         result["image"],villa_token,enable_llm=False,pull_policy="Never",architecture="amd64")
            except httpx.HTTPStatusError as exc:
                assert exc.response.status_code==401
            else:
                raise RuntimeError("Unexpected success with wrong runtime token")
            records=history()
            assert int(records[-1]["revision"])==previous+2
            assert records[-1]["status"]=="deployed"
            state= kube("get","deployment/generated-villa","-o","json",
                        capture_output=True,text=True)
            env=json.loads(state.stdout)["spec"]["template"]["spec"]["containers"][0]["env"]
            assert next(e for e in env if e["name"]=="VILLA_TOKEN")["valueFrom"]["secretKeyRef"]["name"]=="automonetize-runtime"
            p=forward("generated-villa",18083)
            forwards.append(p)
            wait_http(client,base,p)
            assert client.post(base+"/generate",json={"text":"hello"},
                headers={"Authorization":"Bearer "+villa_token}).status_code==503
            print("KUBERNETES_REAL_ROLLBACK_GATE=PASS")
            # Exercise controller-managed replacement in the disposable cluster.
            # Do not use any privileged agent, cluster token, or forced deletion.
            p.terminate()
            p.wait(timeout=10)
            forwards.remove(p)
            def pods(selector):
                data=kube("get","pods","-l",selector,"-o","json",capture_output=True,text=True)
                return json.loads(data.stdout)["items"]
            def replace_pod(selector,deployment):
                old=pods(selector)
                victim=next(x for x in old if not x["metadata"].get("deletionTimestamp"))
                uid=victim["metadata"]["uid"]
                kube("delete","pod",victim["metadata"]["name"],"--wait=true","--timeout=90s")
                kube("rollout","status","deployment/"+deployment,"--timeout=180s")
                for _ in range(90):
                    current=pods(selector)
                    if any(x["metadata"]["uid"] not in {y["metadata"]["uid"] for y in old}
                           and any(c["type"]=="Ready" and c["status"]=="True" for c in x.get("status",{}).get("conditions",[]))
                           for x in current):
                        assert all(x["metadata"]["uid"]!=uid for x in current)
                        return
                    time.sleep(2)
                raise RuntimeError("Controller did not replace ready pod")
            replace_pod("app.kubernetes.io/instance=generated-villa","generated-villa")
            p=forward("generated-villa",18083)
            forwards.append(p)
            wait_http(client,base,p)
            assert client.post(base+"/generate",json={"text":"hello"}).status_code==401
            assert client.post(base+"/generate",json={"text":"hello"},
                headers={"Authorization":"Bearer "+villa_token}).status_code==503
            replace_pod("app.kubernetes.io/instance=suite,app.kubernetes.io/component=worker","suite-worker")
            # Reopen the API forward in case its selected pod was replaced later.
            control="http://127.0.0.1:18082"
            assert client.get(control+"/villas/"+job,headers=headers).json()["state"]=="verified"
            created=client.post(control+"/villas",headers=headers,json={
                "tenant":"ci","name":"kubernetes-after-recovery","objective":"Summarize text"})
            created.raise_for_status()
            recovered=created.json()["id"]
            for _ in range(90):
                status=client.get(control+"/villas/"+recovered,headers=headers)
                status.raise_for_status()
                if status.json()["state"]=="verified":
                    break
                assert status.json()["state"]!="failed"
                time.sleep(1)
            else:
                raise RuntimeError("Post-recovery worker failed to verify new job")
            print("KUBERNETES_CONTROLLER_SELF_HEAL_GATE=PASS")
            # Exercise the actual control-plane Helm upgrade and migration hook.
            # No production database or external payment provider is used.
            before=client.get(control+"/villas/"+job,headers=headers)
            before.raise_for_status()
            original=before.json()
            bundle=client.get(control+"/villas/"+job+"/artifact",headers=headers)
            bundle.raise_for_status()
            usage={"tenant":"ci-upgrade","request_id":str(uuid.uuid4()),"units":7}
            debit=client.post(control+"/billing/usage",headers=headers,json=usage)
            debit.raise_for_status()
            assert debit.json()["remaining"]==93
            for proc in list(forwards):
                proc.terminate()
                proc.wait(timeout=10)
                forwards.remove(proc)
            cmd(*helm,"upgrade","suite","helm/automonetize","--atomic","--timeout","4m",
                "--set-string","architecture=amd64","--set","apiReplicas=1")
            for role in ("api","worker","scheduler"):
                kube("rollout","status","deployment/suite-"+role,"--timeout=120s")
                deployment=json.loads(kube("get","deployment/suite-"+role,"-o","json",
                                           capture_output=True,text=True).stdout)
                assert deployment["spec"]["template"]["spec"]["nodeSelector"]["kubernetes.io/arch"]=="amd64"
            p=forward("suite-api",18082)
            forwards.append(p)
            wait_http(client,control,p)
            assert client.get(control+"/openapi.json").json()["info"]["version"]==Path("VERSION").read_text().strip()
            assert client.get(control+"/villas/"+job,headers=headers).json()==original
            assert client.get(control+"/villas/"+job+"/artifact",headers=headers).content==bundle.content
            duplicate=client.post(control+"/billing/usage",headers=headers,json=usage)
            duplicate.raise_for_status()
            assert duplicate.json()["duplicate"] is True
            assert client.get(control+"/billing/accounts/ci-upgrade",headers=headers).json()["used"]==7
            print("REAL_CONTROL_PLANE_HELM_UPGRADE_PERSISTENCE_GATE=PASS")
            p.terminate()
            p.wait(timeout=10)
            forwards.remove(p)
            version=Path("VERSION").read_text().strip()
            control_upgrade(CONTEXT,NS,"suite","automonetize-runtime","automonetize-phase1:ci",
                            "amd64",token,job,"ci-upgrade",version,ci=True)
            # Same real database, intentionally wrong API token in disposable
            # test namespace. Helm succeeds, authenticated HTTP acceptance fails.
            apply({"apiVersion":"v1","kind":"Secret","metadata":{"name":"control-rollback-test"},
                   "stringData":{"DATABASE_URL":"postgresql://villas:"+password+"@postgres:5432/villas",
                                 "CONTROL_TOKEN":secrets.token_hex(32)}})
            try:
                control_upgrade(CONTEXT,NS,"suite","control-rollback-test","automonetize-phase1:ci",
                                "amd64",token,job,"ci-upgrade",version,ci=True)
            except httpx.HTTPStatusError as exc:
                assert exc.response.status_code==401
            else:
                raise RuntimeError("Unexpected successful control rollout with wrong token")
            print("REAL_PROTECTED_CONTROL_UPGRADE_ROLLBACK_GATE=PASS")
            # Real customer pod with a separate non-owner PostgreSQL login.
            reader_password=secrets.token_hex(32)
            sql=Path("customer_reader.sql").read_text()+"\nCREATE ROLE ams_ci_customer LOGIN PASSWORD '"+reader_password+"';\nGRANT ams_customer_reader TO ams_ci_customer;\n"
            kube("exec","-i","deployment/postgres","--","psql","-U","villas","-d","villas","-v","ON_ERROR_STOP=1",
                 input=sql,text=True,stdout=subprocess.DEVNULL)
            private=rsa.generate_private_key(public_exponent=65537,key_size=2048)
            pem=private.public_key().public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo).decode()
            apply({"apiVersion":"v1","kind":"ConfigMap","metadata":{"name":"customer-issuer-key"},"data":{"public.pem":pem}})
            apply({"apiVersion":"v1","kind":"Secret","metadata":{"name":"customer-reader-runtime"},
                   "stringData":{"CUSTOMER_DATABASE_URL":"postgresql://ams_ci_customer:"+reader_password+"@postgres:5432/villas"}})
            issuer="https://issuer.example.test"
            audience="ams-ci"
            cmd(*helm,"upgrade","suite","helm/automonetize","--reuse-values","--atomic","--timeout","4m",
                "--set","customer.enabled=true","--set-string","customer.existingSecret=customer-reader-runtime",
                "--set-string","customer.publicKeyConfigMap=customer-issuer-key",
                "--set-string","customer.issuer="+issuer,"--set-string","customer.audience="+audience)
            kube("rollout","status","deployment/suite-customer","--timeout=120s")
            p=forward("suite-api",18082)
            forwards.append(p)
            wait_http(client,control,p)
            cp=forward("suite-customer",18084)
            forwards.append(cp)
            customer="http://127.0.0.1:18084"
            wait_http(client,customer,cp)
            for tenant,subject in (("ci","subject-a"),("ci-upgrade","subject-b")):
                r=client.post(control+"/identities",headers=headers,json={"tenant":tenant,"subject":subject})
                assert r.status_code==201
            def customer_auth(subject):
                now=int(time.time())
                return {"Authorization":"Bearer "+jwt.encode({"iss":issuer,"aud":audience,"sub":subject,
                    "iat":now,"exp":now+300,"token_use":"access","tenant":"other"},private,algorithm="RS256")}
            assert client.get(customer+"/customer/me").status_code==401
            assert client.get(customer+"/customer/me",headers=customer_auth("subject-a")).json()["account"]["tenant"]=="ci"
            assert client.get(customer+"/customer/me",headers=customer_auth("subject-b")).json()["account"]["tenant"]=="ci-upgrade"
            assert job in {v["id"] for v in client.get(customer+"/customer/villas",headers=customer_auth("subject-a")).json()}
            assert client.get(customer+"/customer/villas",headers=customer_auth("subject-b")).json()==[]
            assert client.get(customer+"/control/snapshot",headers=headers).status_code==404
            assert client.get(customer+"/openapi.json").status_code==404
            assert client.post(control+"/identities/revoke",headers=headers,json={"tenant":"ci","subject":"subject-a"}).status_code==204
            assert client.get(customer+"/customer/me",headers=customer_auth("subject-a")).status_code==403
            print("REAL_KUBERNETES_CUSTOMER_ISOLATION_GATE=PASS")
            # Exercise the isolated gateway deployment and admission boundaries.
            # The generated Villa in this drill does not provide TLS or live LLM.
            # Exhaust the free quota before testing; no outbound inference is claimed.
            gateway_password=secrets.token_hex(32)
            sql=Path("gateway_role.sql").read_text()+"\nCREATE ROLE ams_ci_gateway LOGIN PASSWORD '"+gateway_password+"';\nGRANT ams_gateway_runtime TO ams_ci_gateway;\n"
            kube("exec","-i","deployment/postgres","--","psql","-U","villas","-d","villas","-v","ON_ERROR_STOP=1",
                 input=sql,text=True,stdout=subprocess.DEVNULL)
            apply({"apiVersion":"v1","kind":"Secret","metadata":{"name":"gateway-runtime"},
                   "stringData":{"GATEWAY_DATABASE_URL":"postgresql://ams_ci_gateway:"+gateway_password+"@postgres:5432/villas",
                                 "GATEWAY_VILLA_ID":job,"GATEWAY_VILLA_URL":"https://generated-villa.automonetize-ci.svc.cluster.local:8000",
                                 "GATEWAY_VILLA_TOKEN":villa_token}})
            for proc in list(forwards):
                proc.terminate()
                proc.wait(timeout=10)
                forwards.remove(proc)
            cmd(*helm,"upgrade","suite","helm/automonetize","--reuse-values","--atomic","--timeout","4m",
                "--set","gateway.enabled=true","--set-string","gateway.existingSecret=gateway-runtime")
            kube("rollout","status","deployment/suite-gateway","--timeout=120s")
            spec=json.loads(kube("get","deployment/suite-gateway","-o","json",capture_output=True,text=True).stdout)["spec"]["template"]["spec"]
            names={e["name"] for e in spec["containers"][0]["env"]}
            assert not names.intersection({"DATABASE_URL","CONTROL_TOKEN","STRIPE_SECRET_KEY","STRIPE_WEBHOOK_SECRET","CUSTOMER_DATABASE_URL"})
            assert spec["automountServiceAccountToken"] is False
            p=forward("suite-api",18082)
            forwards.append(p)
            wait_http(client,control,p)
            gp=forward("suite-gateway",18085)
            forwards.append(gp)
            gateway="http://127.0.0.1:18085"
            wait_http(client,gateway,gp)
            account=client.get(control+"/billing/accounts/ci",headers=headers)
            account.raise_for_status()
            remaining=account.json()["remaining"]
            if remaining:
                client.post(control+"/billing/usage",headers=headers,json={"tenant":"ci","request_id":str(uuid.uuid4()),"units":remaining}).raise_for_status()
            issued=client.post(control+"/villas/"+job+"/api-keys",headers=headers)
            issued.raise_for_status()
            key=issued.json()
            path=gateway+"/gateway/villas/"+job+"/generate"
            auth={"Authorization":"Bearer "+key["api_key"]}
            assert client.post(path,json={"text":"hello"}).status_code==401
            assert client.post(path,headers=auth,json={"text":"hello"}).status_code==402
            assert client.get(gateway+"/control/snapshot",headers=headers).status_code==404
            assert client.get(gateway+"/openapi.json").status_code==404
            assert client.delete(control+"/villas/"+job+"/api-keys/"+key["id"],headers=headers).status_code==204
            assert client.post(path,headers=auth,json={"text":"hello"}).status_code==401
            assert client.get(control+"/billing/accounts/ci",headers=headers).json()["remaining"]==0
            print("REAL_KUBERNETES_RESTRICTED_GATEWAY_ADMISSION_GATE=PASS")
    finally:
        for p in forwards:
            p.terminate()
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()

if __name__=="__main__":
    main()
