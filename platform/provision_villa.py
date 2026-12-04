"""Provision a verified Villa into an explicitly named disposable kind cluster.

The operator must supply the trusted control-plane URL and bearer token.
This tool does not push an image to a registry or target production.
"""
import argparse
import os
import re
import subprocess
import tempfile
from pathlib import Path
from uuid import UUID

import httpx

CHART = Path(__file__).resolve().parent / "helm" / "villa"
DNS_LABEL = re.compile(r"[a-z0-9](?:[-a-z0-9]{0,49}[a-z0-9])?\Z")


def run(*args, **kwargs):
    return subprocess.run(args, check=True, timeout=300, **kwargs)


def provision(*, base, token, job_id, context, namespace, release, secret):
    job_id = str(UUID(str(job_id)))
    for value in (namespace, release, secret):
        if not DNS_LABEL.fullmatch(value):
            raise ValueError("Invalid Kubernetes resource name")
    if context != "kind-automonetize-ci":
        raise ValueError("Only the disposable CI cluster is permitted")
    if base != "http://127.0.0.1:18082":
        raise ValueError("Only the local authenticated CI control plane is permitted")
    headers = {"Authorization": "Bearer " + token}
    with httpx.Client(timeout=30, trust_env=False, follow_redirects=False) as client:
        response = client.get(base + "/villas/" + job_id, headers=headers)
        response.raise_for_status()
        status = response.json()
        sha = status.get("git_sha") or ""
        if status["state"] != "verified" or not re.fullmatch(r"[a-f0-9]{40,64}", sha):
            raise RuntimeError("Villa artifact has not been verified")
        image = "automonetize-generated:" + sha
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle = root / "villa.bundle"
            with client.stream("GET", base + "/villas/" + job_id + "/artifact", headers=headers) as response:
                response.raise_for_status()
                size = 0
                with bundle.open("wb") as file:
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > 10 * 1024 * 1024:
                            raise RuntimeError("Villa artifact exceeds limit")
                        file.write(chunk)
            work = root / "villa"
            run("git", "-c", "core.hooksPath=/dev/null", "clone", "--no-local", str(bundle), str(work))
            actual = subprocess.check_output(["git","-C",str(work),"rev-parse","HEAD"],text=True,timeout=10).strip()
            if actual != sha:
                raise RuntimeError("Artifact commit mismatch")
            run("docker","build","-t",image,str(work))
            run("kind","load","docker-image",image,"--name","automonetize-ci")
        run("helm","--kube-context",context,"-n",namespace,"upgrade","--install",release,str(CHART),
            "--set-string","image="+image,"--set-string","existingSecret="+secret,
            "--set-string","imagePullPolicy=Never","--atomic","--timeout","3m")
        return {"release":release,"image":image,"git_sha":sha,"namespace":namespace}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_id")
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--release", required=True)
    parser.add_argument("--secret", required=True)
    args = parser.parse_args()
    provision(base="http://127.0.0.1:18082", token=os.environ["CONTROL_TOKEN"],
              job_id=args.job_id, context="kind-automonetize-ci", namespace=args.namespace,
              release=args.release, secret=args.secret)


if __name__ == "__main__":
    main()
