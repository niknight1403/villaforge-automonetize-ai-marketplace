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


def smoke(context, namespace, release, token, *, expect_model=True):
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
            if not expect_model:
                if r.status_code != 503:
                    raise RuntimeError("Expected unconfigured-model response during recovery")
                return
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


def release_villa(*args, **kwargs):
    raise ValueError("Direct production rollout disabled; use protected_release.py with signed evidence")


def deployment_identity(context, namespace, release):
    result=run("kubectl","--context",context,"-n",namespace,"get","deployment/"+release,"-o","json",capture_output=True,text=True)
    spec=json.loads(result.stdout)["spec"]["template"]["spec"]
    containers=spec["containers"]
    if len(containers)!=1 or containers[0]["name"]!="villa":
        raise RuntimeError("Unexpected Villa deployment topology")
    container=containers[0]
    return {"image":container["image"],"env":container.get("env",[]),
            "nodeSelector":spec.get("nodeSelector",{}),"pullPolicy":container.get("imagePullPolicy")}


def _rollout(context, namespace, release, secret, image, token, *, enable_llm, pull_policy="IfNotPresent", architecture=None):
    """Internal shared release mechanism. Public entry point enforces production approval."""
    helm=("helm","--kube-context",context,"-n",namespace)
    # List failures are fatal; never treat an unavailable cluster as a new release.
    result=run(*helm,"list","--all","--filter","^"+release+"$","-o","json",
               capture_output=True,text=True)
    records=json.loads(result.stdout)
    previous=None
    previous_identity=None
    if records:
        if len(records)!=1 or records[0]["status"]!="deployed":
            raise RuntimeError("Existing release requires operator recovery")
        previous=str(int(records[0]["revision"]))
        previous_identity=deployment_identity(context,namespace,release)
        old_model=any(e["name"]=="APPROVED_LLM_MODEL" for e in previous_identity["env"])
        smoke(context,namespace,release,token,expect_model=old_model)
    architecture_args=[]
    if architecture is not None:
        if architecture not in {"amd64","arm64"}:
            raise ValueError("Unsupported architecture")
        architecture_args=["--set-string","architecture="+architecture]
    def verify_recovery():
        restored=json.loads(run(*helm,"list","--all","--filter","^"+release+"$","-o","json",
                                capture_output=True,text=True).stdout)
        if previous is not None:
            if len(restored)!=1 or restored[0]["status"]!="deployed":
                raise RuntimeError("Rollback release not deployed; operator recovery required")
            run("kubectl","--context",context,"-n",namespace,"rollout","status",
                "deployment/"+release,"--timeout=120s")
            if deployment_identity(context,namespace,release)!=previous_identity:
                raise RuntimeError("Rollback identity mismatch; operator recovery required")
            smoke(context,namespace,release,token,expect_model=old_model)
            print("VERIFIED_VILLA_ROLLBACK_GATE=PASS")
        else:
            resources=run("kubectl","--context",context,"-n",namespace,"get",
                          "deployment/"+release,"service/"+release,"--ignore-not-found","-o","name",
                          capture_output=True,text=True).stdout.strip()
            if restored or resources:
                raise RuntimeError("Failed initial release remains; operator recovery required")
            print("VERIFIED_FAILED_INSTALL_CLEANUP_GATE=PASS")
    try:
        run(*helm,"upgrade","--install",release,str(CHART),"--atomic","--timeout","4m",
            "--set-string","image="+image,"--set-string","existingSecret="+secret,
            "--set-string","imagePullPolicy="+pull_policy,
            "--set","enableLLM="+str(enable_llm).lower(),*architecture_args)
    except subprocess.CalledProcessError:
        # Helm atomic recovery must be verified, not assumed. A process timeout
        # is deliberately not intercepted: its outcome may be indeterminate.
        verify_recovery()
        raise
    try:
        run("kubectl","--context",context,"-n",namespace,"rollout","status",
            "deployment/"+release,"--timeout=120s")
        identity=deployment_identity(context,namespace,release)
        if identity["image"]!=image or (architecture is not None and identity["nodeSelector"].get("kubernetes.io/arch")!=architecture):
            raise RuntimeError("Deployed image or architecture differs from approved target")
        smoke(context,namespace,release,token)
    except Exception:
        if previous is not None:
            run(*helm,"rollback",release,previous,"--wait","--timeout","4m")
        else:
            run(*helm,"uninstall",release,"--wait","--timeout","4m")
        verify_recovery()
        raise


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("context","namespace","release","secret","image"):
        parser.add_argument("--"+name,required=True)
    args=parser.parse_args()
    parser.error("Direct production rollout disabled; use protected_release.py with signed evidence")


if __name__=="__main__":
    main()
