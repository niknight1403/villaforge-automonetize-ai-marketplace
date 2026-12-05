"""Read-only verification of digest-pinned registry images against signed archives.

No push, token exchange, redirect following or deployment. Supports Docker v2
and OCI single-image manifests with gzip or uncompressed tar layers.
"""
import argparse
import gzip
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives import serialization
from production_preflight import preflight
from release_signing import candidate_bytes

SHA=re.compile(r"sha256:[a-f0-9]{64}\Z")
REPO=re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)*\Z")
MANIFESTS={"application/vnd.oci.image.manifest.v1+json","application/vnd.docker.distribution.manifest.v2+json"}
CONFIGS={"application/vnd.oci.image.config.v1+json","application/vnd.docker.container.image.v1+json"}
GZIP={"application/vnd.oci.image.layer.v1.tar+gzip","application/vnd.docker.image.rootfs.diff.tar.gzip"}
PLAIN={"application/vnd.oci.image.layer.v1.tar","application/vnd.docker.image.rootfs.diff.tar"}
MAX_META=1024*1024
MAX_LAYER=512*1024*1024
MAX_EXPANDED=1024*1024*1024

def base_url(url,ci=False):
    u=urlsplit(url)
    local=ci and os.getenv("GITHUB_ACTIONS")=="true" and u.scheme=="http" and u.hostname=="127.0.0.1"
    if (u.scheme!="https" and not local) or not u.hostname or u.username or u.password or u.path not in ("","/") or u.query or u.fragment:
        raise ValueError("Explicit HTTPS registry origin required")
    return url.rstrip("/")

def checked_digest(value):
    if not isinstance(value,str) or not SHA.fullmatch(value):
        raise ValueError("Invalid SHA256 digest")
    return value

def stream_hash(stream,limit):
    total=0
    h=hashlib.sha256()
    for chunk in iter(lambda:stream.read(1024*1024),b""):
        total+=len(chunk)
        if total>limit:
            raise ValueError("Blob exceeds verification bound")
        h.update(chunk)
    return "sha256:"+h.hexdigest(),total

def fetch(client,url,digest,limit,output,accept=None):
    checked_digest(digest)
    h=hashlib.sha256()
    size=0
    with client.stream("GET",url,headers={"Accept":accept} if accept else {}) as r:
        r.raise_for_status()
        if r.headers.get("Content-Encoding","identity")!="identity":
            raise ValueError("Unexpected content encoding")
        for chunk in r.iter_raw():
            size+=len(chunk)
            if size>limit:
                raise ValueError("Registry object exceeds verification bound")
            h.update(chunk)
            output.write(chunk)
    if "sha256:"+h.hexdigest()!=digest:
        raise ValueError("Registry object digest mismatch")
    output.seek(0)
    return size

def descriptor(obj,media,limit):
    if not isinstance(obj,dict) or obj.get("mediaType") not in media or type(obj.get("size")) is not int or not 0<obj["size"]<=limit or obj.get("urls"):
        raise ValueError("Unsupported or oversized registry descriptor")
    return checked_digest(obj.get("digest")),obj["size"]

def verify_image(client,origin,repository,manifest_digest,expected,architecture):
    if not REPO.fullmatch(repository):
        raise ValueError("Invalid registry repository")
    root=origin+"/v2/"+repository
    with tempfile.TemporaryFile() as f:
        fetch(client,root+"/manifests/"+checked_digest(manifest_digest),manifest_digest,MAX_META,f,", ".join(sorted(MANIFESTS)))
        manifest=json.load(f)
    if manifest.get("schemaVersion")!=2 or manifest.get("mediaType") not in MANIFESTS:
        raise ValueError("Single-image schema 2 manifest required")
    cfg,size=descriptor(manifest.get("config"),CONFIGS,MAX_META)
    if cfg!=expected["image_config_digest"]:
        raise ValueError("Registry image differs from audited configuration")
    with tempfile.TemporaryFile() as f:
        if fetch(client,root+"/blobs/"+cfg,cfg,MAX_META,f)!=size:
            raise ValueError("Config size mismatch")
        spec=json.load(f)
    diff_ids=expected["rootfs_diff_ids"]
    if spec.get("os")!="linux" or spec.get("architecture")!=architecture or spec.get("config",{}).get("User")!="10001:10001" or spec.get("rootfs",{}).get("diff_ids")!=diff_ids:
        raise ValueError("Registry image identity mismatch")
    layers=manifest.get("layers")
    if not isinstance(layers,list) or not 0<len(layers)<=128 or len(layers)!=len(diff_ids):
        raise ValueError("Registry layer count mismatch")
    for layer,diff in zip(layers,diff_ids):
        digest,size=descriptor(layer,GZIP|PLAIN,MAX_LAYER)
        with tempfile.TemporaryFile() as f:
            if fetch(client,root+"/blobs/"+digest,digest,MAX_LAYER,f)!=size:
                raise ValueError("Layer size mismatch")
            if layer["mediaType"] in GZIP:
                with gzip.GzipFile(fileobj=f) as expanded:
                    actual,_=stream_hash(expanded,MAX_EXPANDED)
            else:
                actual,_=stream_hash(f,MAX_EXPANDED)
            if actual!=diff:
                raise ValueError("Registry layer differs from audited root filesystem")
    return {"repository":repository,"manifest_digest":manifest_digest,"image_config_digest":cfg,"verified_layers":len(layers),"architecture":architecture}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ("candidate","signature","public-key","amd64","arm64","expected-sha","expected-run","expected-attempt","registry","references","output"):
        p.add_argument("--"+name,required=True)
    a=p.parse_args()
    origin=base_url(a.registry)
    if origin!=os.getenv("AMS_APPROVED_REGISTRY"):
        raise ValueError("Approved registry origin required")
    key=serialization.load_pem_public_key(Path(a.public_key).read_bytes())
    plan=preflight(candidate_bytes(a.candidate),Path(a.signature).read_bytes(),key,a.amd64,a.arm64,a.expected_sha,a.expected_run,a.expected_attempt)
    refs=json.loads(Path(a.references).read_text())
    if set(refs)!={"amd64","arm64"} or any(set(refs[x])!={"control","villa"} for x in refs):
        raise ValueError("All four digest references required")
    token=os.getenv("AMS_REGISTRY_READ_TOKEN")
    headers={"Accept-Encoding":"identity"}
    if token:
        headers["Authorization"]="Bearer "+token
    images={}
    with httpx.Client(timeout=30,follow_redirects=False,trust_env=False,headers=headers) as client:
        for arch,kinds in refs.items():
            images[arch]={}
            for kind,ref in kinds.items():
                if set(ref)!={"repository","digest"}:
                    raise ValueError("Invalid reference")
                images[arch][kind]=verify_image(client,origin,ref["repository"],ref["digest"],plan["images"][arch][kind],arch)
    result={"schema":1,"kind":"verified-registry-inventory","tested_sha":a.expected_sha,"run_id":a.expected_run,"run_attempt":a.expected_attempt,"registry":origin,"version":plan["version"],"images":images,"registry_digest_verified":True,"production_approved":False,"external_stripe_verified":False,"production_cluster_verified":False}
    with Path(a.output).open("x") as f:
        json.dump(result,f,indent=2,sort_keys=True)
        f.write("\n")
    print("REGISTRY_IMAGE_VERIFICATION=PASS; production not approved")

if __name__=="__main__":
    main()
