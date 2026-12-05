"""Validate same-run CI evidence. This is a candidate gate, not a deploy approval."""
import argparse
import hashlib
import gzip
import json
import re
import subprocess
from pathlib import Path
from release_version import candidate_version

REQUIRED={"integration","kubernetes","monitoring-browser","database-recovery","security-audit","security-arm64"}
FILES={"control.cdx.json","villa.cdx.json","control.image-archive.sha256","villa.image-archive.sha256","architecture.txt"}

def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()

def validate(evidence,results,sha,head,run_id,run_attempt,event,arm_evidence,require_archives=False):
    if set(results)!=REQUIRED or any(v!="success" for v in results.values()):
        raise ValueError("Required CI job missing or not successful")
    if not all(re.fullmatch(r"[a-f0-9]{40}",v) for v in (sha,head)):
        raise ValueError("Invalid commit identity")
    if event not in {"push","pull_request"} or not run_id.isdecimal() or not run_attempt.isdecimal():
        raise ValueError("Invalid workflow identity")
    if event=="push" and sha!=head:
        raise ValueError("Push head mismatch")
    images={"amd64":validate_arch(evidence,"amd64",require_archives),"arm64":validate_arch(arm_evidence,"arm64",require_archives)}
    return {"schema":3,"kind":"ci-release-candidate-evidence","tested_sha":sha,"source_head":head,
            "version":candidate_version(sha,run_id,run_attempt,event),
            "event":event,"run_id":run_id,"run_attempt":run_attempt,"jobs":results,"images":images,
            "production_approved":False,"signed":False,"archives_verified":require_archives,
            "external_stripe_verified":False,"production_cluster_verified":False}

def validate_arch(evidence,arch,require_archives=False):
    evidence=Path(evidence)
    expected=FILES|{"SHA256SUMS"}|({"archives"} if require_archives else set())
    if {p.name for p in evidence.iterdir()}!=expected:
        raise ValueError("Unexpected or missing evidence files")
    manifest=evidence/"SHA256SUMS"
    if not manifest.is_file() or manifest.is_symlink():
        raise ValueError("Invalid checksum manifest file")
    declared={}
    for line in manifest.read_text().splitlines():
        match=re.fullmatch(r"([a-f0-9]{64})  ([a-z0-9.\-]+)",line)
        if not match or match[2] not in FILES or match[2] in declared:
            raise ValueError("Invalid checksum manifest")
        declared[match[2]]=match[1]
    if set(declared)!=FILES:
        raise ValueError("Incomplete checksum manifest")
    for name,value in declared.items():
        path=evidence/name
        if not path.is_file() or path.is_symlink() or digest(path)!=value:
            raise ValueError("Evidence checksum mismatch")
    if (evidence/"architecture.txt").read_text().strip()!=arch:
        raise ValueError("Architecture evidence mismatch")
    if require_archives:
        folder=evidence/"archives"
        if folder.is_symlink() or not folder.is_dir() or {p.name for p in folder.iterdir()}!={"control.tar.gz","villa.tar.gz"}:
            raise ValueError("Missing or unexpected archive files")
    images={}
    for name in ("control","villa"):
        sbom=json.loads((evidence/(name+".cdx.json")).read_text())
        checksum=(evidence/(name+".image-archive.sha256")).read_text().strip()
        if sbom.get("bomFormat")!="CycloneDX" or not sbom.get("components") or not re.fullmatch(r"[a-f0-9]{64}",checksum):
            raise ValueError("Invalid SBOM or archive digest")
        images[name]={"archive_sha256":checksum,"sbom_sha256":declared[name+".cdx.json"]}
        if require_archives:
            archive=folder/(name+".tar.gz")
            if not archive.is_file() or archive.is_symlink():
                raise ValueError("Invalid archive file")
            with gzip.open(archive,"rb") as stream:
                if hashlib.file_digest(stream,"sha256").hexdigest()!=checksum:
                    raise ValueError("Audited archive checksum mismatch")
            images[name]["compressed_sha256"]=digest(archive)
            images[name]["compressed_bytes"]=archive.stat().st_size
    return images

def main():
    p=argparse.ArgumentParser()
    for arg in ("evidence","arm-evidence","results","sha","head","run-id","run-attempt","event","output"):
        p.add_argument("--"+arg,required=True)
    p.add_argument("--require-archives",action="store_true")
    a=p.parse_args()
    actual=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip()
    if actual!=a.sha:
        raise ValueError("Checked out source differs from tested commit")
    result=validate(a.evidence,json.loads(a.results),a.sha,a.head,a.run_id,a.run_attempt,a.event,a.arm_evidence,a.require_archives)
    with Path(a.output).open("x") as f:
        json.dump(result,f,indent=2,sort_keys=True)
        f.write("\n")
    print("ALL_REQUIRED_CI_EVIDENCE_GATE=PASS")

if __name__=="__main__":
    main()
