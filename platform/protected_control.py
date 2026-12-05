"""Protected upgrades of an existing control-plane release, not full platform approval."""
import argparse
import hashlib
import json
import os
import socket
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from cryptography.hazmat.primitives import serialization
from production_preflight import preflight
from protected_release import clean_checkout, read_trust_file
from registry_verify import base_url, checked_digest, REPO, verify_image
from release_signing import candidate_bytes
from release_villa import run, LABEL, DIGEST

CHART=Path(__file__).resolve().parent/"helm"/"automonetize"
ROLES=("api","worker","scheduler")

def target(context,namespace,release,secret,architecture,registry,repository,digest):
    origin=base_url(registry)
    for value,name in ((context,"APPROVED_KUBE_CONTEXT"),(namespace,"APPROVED_KUBE_NAMESPACE"),
                       (release,"APPROVED_CONTROL_RELEASE"),(secret,"APPROVED_CONTROL_SECRET"),
                       (architecture,"APPROVED_CONTROL_ARCHITECTURE"),(origin,"AMS_APPROVED_REGISTRY")):
        if not value or value!=os.getenv(name):
            raise ValueError("Unapproved control-plane target")
    if os.getenv("ALLOW_CONTROL_UPGRADE")!="1" or context.startswith("kind-") or namespace in {"default","kube-system","kube-public","kube-node-lease"}:
        raise ValueError("Explicit production control-plane approval required")
    if any(not LABEL.fullmatch(x) for x in (namespace,release,secret)) or len(release)>40:
        raise ValueError("Invalid resource name")
    if architecture not in {"amd64","arm64"} or not REPO.fullmatch(repository):
        raise ValueError("Invalid image reference")
    image=urlsplit(origin).netloc+"/"+repository+"@"+checked_digest(digest)
    prefix=os.getenv("APPROVED_IMAGE_PREFIX","")
    if not prefix.endswith("/") or not DIGEST.fullmatch(image) or not image.startswith(prefix):
        raise ValueError("Unapproved image prefix")
    return origin,image

def identities(context,namespace,release):
    result={}
    for role in ROLES:
        raw=run("kubectl","--context",context,"-n",namespace,"get","deployment/"+release+"-"+role,
                "-o","json",capture_output=True,text=True)
        deployment=json.loads(raw.stdout)
        spec=deployment["spec"]["template"]["spec"]
        containers=spec["containers"]
        if len(containers)!=1 or containers[0]["name"]!=role:
            raise RuntimeError("Unexpected deployment topology")
        c=containers[0]
        result[role]={"image":c["image"],"env":c.get("env",[]),"nodeSelector":spec.get("nodeSelector",{}),
                      "pullPolicy":c.get("imagePullPolicy"),"replicas":deployment["spec"]["replicas"]}
    return result

def ready(context,namespace,release):
    for role in ROLES:
        run("kubectl","--context",context,"-n",namespace,"rollout","status",
            "deployment/"+release+"-"+role,"--timeout=120s")

def snapshot(context,namespace,release,token,job,tenant):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
    process=subprocess.Popen(["kubectl","--context",context,"-n",namespace,"port-forward",
        "svc/"+release+"-api",f"{port}:8000","--address","127.0.0.1"],
        stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    try:
        base=f"http://127.0.0.1:{port}"
        with httpx.Client(timeout=5,trust_env=False,follow_redirects=False) as client:
            for _ in range(45):
                if process.poll() is not None:
                    raise RuntimeError("Control port-forward failed")
                try:
                    if client.get(base+"/health").json()=={"status":"ok"}:
                        break
                except (httpx.HTTPError,ValueError):
                    pass
                time.sleep(1)
            else:
                raise RuntimeError("Control readiness timeout")
            auth={"Authorization":"Bearer "+token}
            path=base+"/villas/"+str(job)
            if client.get(path).status_code!=401:
                raise RuntimeError("Control authentication rejection failed")
            r=client.get(path,headers=auth)
            r.raise_for_status()
            record=r.json()
            if record["state"]!="verified":
                raise RuntimeError("Verified immutable canary Villa required")
            h=hashlib.sha256()
            length=0
            with client.stream("GET",path+"/artifact",headers=auth) as r:
                r.raise_for_status()
                for chunk in r.iter_bytes():
                    length+=len(chunk)
                    if length>64*1024*1024:
                        raise RuntimeError("Canary artifact exceeds bound")
                    h.update(chunk)
            if not length:
                raise RuntimeError("Empty canary artifact")
            r=client.get(base+"/billing/accounts/"+tenant,headers=auth)
            r.raise_for_status()
            account=r.json()
            r=client.get(base+"/openapi.json")
            r.raise_for_status()
            return {"version":r.json()["info"]["version"],"job":record,"artifact_sha256":h.hexdigest(),
                    "account":{k:account[k] for k in ("tenant","used","credit_units","credits_frozen")}}
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()

def upgrade(context,namespace,release,secret,image,architecture,token,job,tenant,version,*,ci=False):
    """Existing release only; operator must quiesce canaries and review migration compatibility."""
    helm=("helm","--kube-context",context,"-n",namespace)
    def records():
        return json.loads(run(*helm,"list","--all","--filter","^"+release+"$","-o","json",
                              capture_output=True,text=True).stdout)
    old=records()
    if len(old)!=1 or old[0]["status"]!="deployed":
        raise RuntimeError("Existing healthy control release required")
    values=json.loads(run(*helm,"get","values",release,"-o","json",capture_output=True,text=True).stdout or "{}") or {}
    if values.get("customer",{}).get("enabled") or values.get("gateway",{}).get("enabled"):
        raise RuntimeError("Customer or gateway-enabled releases require separate acceptance before upgrade")
    revision=str(int(old[0]["revision"]))
    ready(context,namespace,release)
    before=identities(context,namespace,release)
    if not ci:
        for role,identity in before.items():
            if not DIGEST.fullmatch(identity["image"]):
                raise RuntimeError("Previous production image must be digest pinned")
            db=[e for e in identity["env"] if e["name"]=="DATABASE_URL"]
            if len(db)!=1 or db[0].get("valueFrom",{}).get("secretKeyRef",{}).get("name")!=secret:
                raise RuntimeError("Database secret changes not supported")
    baseline=snapshot(context,namespace,release,token,job,tenant)
    def recover():
        restored=records()
        if len(restored)!=1 or restored[0]["status"]!="deployed":
            raise RuntimeError("Control rollback not deployed")
        ready(context,namespace,release)
        if identities(context,namespace,release)!=before or snapshot(context,namespace,release,token,job,tenant)!=baseline:
            raise RuntimeError("Control rollback identity or canary differs; operator recovery required")
        print("VERIFIED_CONTROL_ROLLBACK_GATE=PASS")
    try:
        run(*helm,"upgrade",release,str(CHART),"--reuse-values","--atomic","--timeout","4m",
            "--set-string","image="+image,"--set-string","architecture="+architecture,
            "--set-string","existingSecret="+secret)
    except subprocess.CalledProcessError:
        recover()
        raise
    try:
        ready(context,namespace,release)
        after=identities(context,namespace,release)
        for role in ROLES:
            if after[role]["image"]!=image or after[role]["nodeSelector"].get("kubernetes.io/arch")!=architecture:
                raise RuntimeError("Control image or architecture mismatch")
            if after[role]["replicas"]!=before[role]["replicas"]:
                raise RuntimeError("Unexpected replica count change")
        actual=snapshot(context,namespace,release,token,job,tenant)
        if actual!={**baseline,"version":version}:
            raise RuntimeError("Control version or persisted canary changed")
    except Exception:
        run(*helm,"rollback",release,revision,"--wait","--timeout","4m")
        recover()
        raise
    print("CONTROL_UPGRADE_PERSISTENCE_GATE=PASS")

def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ("candidate","signature","public-key","amd64","arm64","expected-sha","expected-run","expected-attempt",
                 "context","namespace","release","secret","architecture","registry","repository","digest"):
        p.add_argument("--"+name,required=True)
    p.add_argument("--execute",action="store_true")
    p.add_argument("--canary-job",type=UUID)
    p.add_argument("--canary-tenant")
    a=p.parse_args()
    origin,image=target(a.context,a.namespace,a.release,a.secret,a.architecture,a.registry,a.repository,a.digest)
    if a.execute and (os.getenv("AMS_CONTROL_BACKUP_RESTORE_REVIEWED")!="1" or not a.canary_job or not a.canary_tenant or not a.canary_tenant.startswith("ams-acceptance-") or not LABEL.fullmatch(a.canary_tenant) or len(os.getenv("CONTROL_TOKEN",""))<32):
        raise ValueError("Approved compatible migration, tested backup, and dedicated stable canaries required")
    clean_checkout(a.expected_sha)
    approved=os.getenv("AMS_TRUSTED_RELEASE_PUBLIC_KEY")
    if not approved or Path(a.public_key).absolute()!=Path(approved).absolute():
        raise ValueError("Independent approved public key required")
    key=serialization.load_pem_public_key(read_trust_file(a.public_key,1024*1024))
    plan=preflight(candidate_bytes(a.candidate),read_trust_file(a.signature,64),key,
                   a.amd64,a.arm64,a.expected_sha,a.expected_run,a.expected_attempt)
    headers={"Accept-Encoding":"identity"}
    token=os.getenv("AMS_REGISTRY_READ_TOKEN")
    if token:
        headers["Authorization"]="Bearer "+token
    with httpx.Client(timeout=30,follow_redirects=False,trust_env=False,headers=headers) as client:
        verify_image(client,origin,a.repository,a.digest,plan["images"][a.architecture]["control"],a.architecture)
    print("PROTECTED_CONTROL_PREFLIGHT=PASS",plan["version"]["candidate"])
    if not a.execute:
        print("CHECK_ONLY; no cluster changes")
        return
    clean_checkout(a.expected_sha)
    upgrade(a.context,a.namespace,a.release,a.secret,image,a.architecture,os.environ["CONTROL_TOKEN"],
            a.canary_job,a.canary_tenant,plan["version"]["base"])

if __name__=="__main__":
    main()
