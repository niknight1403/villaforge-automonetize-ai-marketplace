"""Owner-approved rollout of a prebuilt digest-pinned Villa image.

This deployer does not create infrastructure, push images, or read Kubernetes
secret values. Run from a trusted operator environment with scoped credentials.
"""
import argparse
import json
import os
import re
import socket
import subprocess
import time
from pathlib import Path

import httpx

CHART = Path(__file__).resolve().parent / "helm" / "villa"
LABEL = re.compile(r"[a-z0-9](?:[-a-z0-9]{0,49}[a-z0-9])?\Z")
DIGEST = re.compile(r"[a-z0-9][a-z0-9./:_-]*@sha256:[a-f0-9]{64}\Z")


def validate(context, namespace, release, secret, image):
    if os.getenv("ALLOW_VILLA_RELEASE") != "1":
        raise ValueError("Explicit release approval required")
    if context != os.getenv("APPROVED_KUBE_CONTEXT") or not context or context.startswith("kind-"):
        raise ValueError("Unapproved production context")
    if namespace != os.getenv("APPROVED_KUBE_NAMESPACE") or namespace in ("default","kube-system","kube-public","kube-node-lease"):
        raise ValueError("Unapproved deployment namespace")
    for value in (namespace, release, secret):
        if not value or not LABEL.fullmatch(value):
            raise ValueError("Invalid resource name")
    prefix = os.getenv("APPROVED_IMAGE_PREFIX","")
    if not prefix or not prefix.endswith("/") or not DIGEST.fullmatch(image) or not image.startswith(prefix):
        raise ValueError("Approved digest-pinned image required")


def run(*args, **kwargs):
    return subprocess.run(args, check=True, timeout=360, **kwargs)


def smoke(context, namespace, release, token):
    # Reserve a candidate loopback port; a collision fails readiness, never passes.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
    process=subprocess.Popen(["kubectl","--context",context,"-n",namespace,
        "port-forward","svc/"+release,f"{port}:8000","--address","127.0.0.1"],
        stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    try:
        base=f"http://127.0.0.1:{port}"
        with httpx.Client(timeout=5,trust_env=False) as client:
            for _ in range(45):
                if process.poll() is not None:
                    raise RuntimeError("Port-forward failed")
                try:
                    r=client.get(base+"/health")
                    if r.status_code==200 and r.json().get("status")=="ok":
                        break
                except (httpx.HTTPError,ValueError):
                    pass
                time.sleep(1)
            else:
                raise RuntimeError("Health check timed out")
            r=client.get(base+"/openapi.json")
            r.raise_for_status()
            if "/generate" not in r.json()["paths"]:
                raise RuntimeError("Inference endpoint missing")
            if client.post(base+"/generate",json={"text":"hello"}).status_code!=401:
                raise RuntimeError("Authentication gate failed")
        with httpx.Client(timeout=100,trust_env=False) as client:
            r=client.post(base+"/generate",json={"text":"Say hello."},
                          headers={"Authorization":"Bearer "+token})
            r.raise_for_status()
            output=r.json().get("output")
            if not isinstance(output,str) or not output.strip():
                raise RuntimeError("Empty model response")
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def release_villa(context, namespace, release, secret, image, token):
    validate(context,namespace,release,secret,image)
    if len(token)<32:
        raise ValueError("Runtime bearer token required")
    _rollout(context, namespace, release, secret, image, token, enable_llm=True)
    print("PRODUCTION_VILLA_HTTP_LLM_GATE=PASS")


def _rollout(context, namespace, release, secret, image, token, *, enable_llm, pull_policy="IfNotPresent"):
    """Internal shared release mechanism. Public entry point enforces production approval."""
    helm=("helm","--kube-context",context,"-n",namespace)
    # List failures are fatal; never treat an unavailable cluster as a new release.
    result=run(*helm,"list","--all","--filter","^"+release+"$","-o","json",
               capture_output=True,text=True)
    records=json.loads(result.stdout)
    previous=None
    if records:
        if len(records)!=1 or records[0]["status"]!="deployed":
            raise RuntimeError("Existing release requires operator recovery")
        previous=str(int(records[0]["revision"]))
    run(*helm,"upgrade","--install",release,str(CHART),"--atomic","--timeout","4m",
        "--set-string","image="+image,"--set-string","existingSecret="+secret,
        "--set-string","imagePullPolicy="+pull_policy,
        "--set","enableLLM="+str(enable_llm).lower())
    try:
        run("kubectl","--context",context,"-n",namespace,"rollout","status",
            "deployment/"+release,"--timeout=120s")
        smoke(context,namespace,release,token)
    except Exception:
        if previous is not None:
            run(*helm,"rollback",release,previous,"--wait","--timeout","4m")
        else:
            run(*helm,"uninstall",release,"--wait","--timeout","4m")
        raise


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("context","namespace","release","secret","image"):
        parser.add_argument("--"+name,required=True)
    args=parser.parse_args()
    release_villa(**vars(args),token=os.environ["VILLA_TOKEN"])


if __name__=="__main__":
    main()
