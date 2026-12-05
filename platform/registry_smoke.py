"""Exercise real registry verification with the already audited local CI images."""
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
from production_preflight import inspect_archive, TAGS
from release_evidence import digest
from registry_verify import base_url, verify_image

def docker(*args):
    return subprocess.check_output(["docker",*args],text=True,timeout=240,stderr=subprocess.STDOUT).strip()

def main(work,evidence,arch):
    if os.getenv("GITHUB_ACTIONS")!="true" or arch not in {"amd64","arm64"}:
        raise ValueError("Disposable CI registry only")
    work,evidence=Path(work),Path(evidence)
    name="ams-registry-ci-"+uuid.uuid4().hex[:12]
    docker("run","--detach","--name",name,"-p","127.0.0.1::5000","registry:2.8.3")
    try:
        binding=docker("port",name,"5000/tcp")
        if not re.fullmatch(r"127\.0\.0\.1:[0-9]+",binding):
            raise RuntimeError("Unexpected registry port binding")
        origin=base_url("http://"+binding,ci=True)
        with httpx.Client(timeout=30,follow_redirects=False,trust_env=False,headers={"Accept-Encoding":"identity"}) as client:
            for _ in range(60):
                try:
                    if client.get(origin+"/v2/").status_code==200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(1)
            else:
                raise RuntimeError("Disposable registry did not become ready")
            for kind,tag in TAGS.items():
                path=work/(kind+".tar.gz")
                expected=inspect_archive(path,arch,kind,{"compressed_sha256":digest(path),"compressed_bytes":path.stat().st_size,"archive_sha256":(evidence/(kind+".image-archive.sha256")).read_text().strip()})
                repository="ams-ci/"+kind
                remote=binding+"/"+repository+":"+arch
                docker("tag",tag,remote)
                try:
                    output=docker("push",remote)
                    matches=re.findall(r"digest: (sha256:[a-f0-9]{64})",output)
                    if len(matches)!=1:
                        raise RuntimeError("Expected one immutable registry manifest digest")
                    result=verify_image(client,origin,repository,matches[0],expected,arch)
                    assert result["image_config_digest"]==expected["image_config_digest"]
                    print(kind,arch,result["manifest_digest"],"layers",result["verified_layers"])
                    wrong=dict(expected,image_config_digest="sha256:"+"0"*64)
                    try:
                        verify_image(client,origin,repository,matches[0],wrong,arch)
                    except ValueError as exc:
                        if "differs from audited configuration" not in str(exc):
                            raise
                    else:
                        raise AssertionError("Wrong audited image configuration accepted")
                    wrong=dict(expected,rootfs_diff_ids=["sha256:"+"0"*64]*len(expected["rootfs_diff_ids"]))
                    try:
                        verify_image(client,origin,repository,matches[0],wrong,arch)
                    except ValueError as exc:
                        if "identity mismatch" not in str(exc):
                            raise
                    else:
                        raise AssertionError("Wrong audited filesystem accepted")
                finally:
                    docker("image","rm",remote)
        print("REAL_LOCAL_REGISTRY_IMAGE_VERIFICATION_GATE="+arch+":PASS")
    finally:
        docker("rm","-f","-v",name)

if __name__=="__main__":
    main(*sys.argv[1:])
