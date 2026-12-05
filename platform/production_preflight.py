"""Offline preflight for an operator-signed, retained release candidate.

No deployment, registry push, secret access or cluster mutation. The result is
an import plan only; a trusted registry digest and live acceptance are separate.
"""
import argparse
import hashlib
import json
import re
import subprocess
import tarfile
from pathlib import Path, PurePosixPath

from cryptography.hazmat.primitives import serialization
from release_signing import candidate_bytes, check_candidate, verify
from release_evidence import digest

TAGS={"control":"ams-security-ci:local","villa":"ams-villa-security-ci:local"}
MAX_METADATA=1024*1024

def metadata(tar,name):
    member=tar.getmember(name)
    if not member.isfile() or member.size>MAX_METADATA:
        raise ValueError("Invalid archive metadata member")
    with tar.extractfile(member) as stream:
        return stream.read()

def inspect_archive(path,architecture,kind,expected):
    """Read only fixed Docker archive metadata; never extract to filesystem."""
    path=Path(path)
    if path.is_symlink() or not path.is_file() or digest(path)!=expected["compressed_sha256"] or path.stat().st_size!=expected["compressed_bytes"]:
        raise ValueError("Archive differs from signed candidate")
    with tarfile.open(path,"r:gz") as tar:
        manifest=json.loads(metadata(tar,"manifest.json"))
        if not isinstance(manifest,list) or len(manifest)!=1:
            raise ValueError("Single-image Docker archive required")
        image=manifest[0]
        if image.get("RepoTags")!=[TAGS[kind]]:
            raise ValueError("Unexpected image tag")
        config=image.get("Config","")
        if not re.fullmatch(r"(?:blobs/sha256/)?[a-f0-9]{64}(?:\.json)?",config):
            raise ValueError("Invalid image configuration path")
        raw=metadata(tar,config)
        config_hash=hashlib.sha256(raw).hexdigest()
        if PurePosixPath(config).name.removesuffix(".json")!=config_hash:
            raise ValueError("Image configuration digest mismatch")
        spec=json.loads(raw)
        if spec.get("os")!="linux" or spec.get("architecture")!=architecture:
            raise ValueError("Image architecture mismatch")
        if spec.get("config",{}).get("User")!="10001:10001":
            raise ValueError("Nonroot image required")
        layers=image.get("Layers")
        diff_ids=spec.get("rootfs",{}).get("diff_ids")
        if not isinstance(layers,list) or not isinstance(diff_ids,list) or not layers or len(layers)!=len(diff_ids) or any(not re.fullmatch(r"sha256:[a-f0-9]{64}",v) for v in diff_ids):
            raise ValueError("Invalid image layer metadata")
        return {"local_tag":TAGS[kind],"image_config_digest":"sha256:"+config_hash,
                "rootfs_diff_ids":diff_ids,"archive_sha256":expected["archive_sha256"],
                "compressed_sha256":expected["compressed_sha256"]}

def preflight(raw,signature,key,amd64,arm64,sha,run,attempt):
    verify(raw,signature,key)
    data=check_candidate(raw,amd64,arm64,sha,run,attempt)
    if not data["archives_verified"]:
        raise ValueError("Retained and verified archives required")
    images={}
    for architecture,root in (("amd64",amd64),("arm64",arm64)):
        images[architecture]={kind:inspect_archive(Path(root)/"archives"/(kind+".tar.gz"),architecture,kind,data["images"][architecture][kind]) for kind in TAGS}
    return {"schema":1,"kind":"verified-release-import-plan","tested_sha":sha,"run_id":run,
            "run_attempt":attempt,"version":data["version"],"images":images,"candidate_signature_verified":True,
            "production_approved":False,"registry_digest_verified":False,
            "external_stripe_verified":False,"production_cluster_verified":False}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ("candidate","signature","public-key","amd64","arm64","expected-sha","expected-run","expected-attempt","output"):
        p.add_argument("--"+name,required=True)
    a=p.parse_args()
    root=Path(__file__).resolve().parent.parent
    actual=subprocess.check_output(["git","rev-parse","HEAD"],cwd=root,text=True,timeout=10).strip()
    if actual!=a.expected_sha or subprocess.check_output(["git","status","--porcelain","--untracked-files=all","--","platform"],cwd=root,text=True,timeout=10).strip():
        raise ValueError("Clean checked-out tested platform source required")
    for path in (Path(a.public_key),Path(a.signature)):
        if path.is_symlink() or not path.is_file() or path.stat().st_size>MAX_METADATA:
            raise ValueError("Invalid trusted key or signature")
    key=serialization.load_pem_public_key(Path(a.public_key).read_bytes())
    result=preflight(candidate_bytes(a.candidate),Path(a.signature).read_bytes(),key,
                     a.amd64,a.arm64,a.expected_sha,a.expected_run,a.expected_attempt)
    with Path(a.output).open("x") as stream:
        json.dump(result,stream,indent=2,sort_keys=True)
        stream.write("\n")
    print("SIGNED_RELEASE_IMPORT_PREFLIGHT=PASS; production not approved")

if __name__=="__main__":
    main()
