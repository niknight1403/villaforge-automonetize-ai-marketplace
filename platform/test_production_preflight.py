"""Local synthetic archive fixtures for negative preflight tests, not CI acceptance."""
import gzip
import hashlib
import io
import json
import tarfile
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from production_preflight import preflight, inspect_archive, TAGS
from release_evidence import validate, REQUIRED, FILES
from release_signing import sign

def make_archive(path,architecture,kind,user="10001:10001"):
    config=json.dumps({"architecture":architecture,"os":"linux","config":{"User":user},"rootfs":{"diff_ids":["sha256:"+"a"*64]}}).encode()
    name=hashlib.sha256(config).hexdigest()+".json"
    manifest=json.dumps([{"Config":name,"RepoTags":[TAGS[kind]],"Layers":["layer.tar"]}]).encode()
    with tarfile.open(path,"w:gz") as tar:
        for member,data in (("manifest.json",manifest),(name,config),("layer.tar",b"fixture")):
            info=tarfile.TarInfo(member)
            info.size=len(data)
            tar.addfile(info,io.BytesIO(data))
    return {"compressed_sha256":hashlib.sha256(path.read_bytes()).hexdigest(),
            "compressed_bytes":path.stat().st_size,"archive_sha256":hashlib.sha256(gzip.decompress(path.read_bytes())).hexdigest()}

def evidence(folder,architecture):
    folder.mkdir()
    (folder/"archives").mkdir()
    (folder/"architecture.txt").write_text(architecture+"\n")
    for kind in TAGS:
        info=make_archive(folder/"archives"/(kind+".tar.gz"),architecture,kind)
        (folder/(kind+".image-archive.sha256")).write_text(info["archive_sha256"]+"\n")
        (folder/(kind+".cdx.json")).write_text(json.dumps({"bomFormat":"CycloneDX","components":[{"name":"fixture"}]}))
    (folder/"SHA256SUMS").write_text("".join(hashlib.sha256((folder/name).read_bytes()).hexdigest()+"  "+name+"\n" for name in sorted(FILES)))

def test_signed_import_plan_and_fail_closed(tmp_path):
    amd,arm=tmp_path/"amd64",tmp_path/"arm64"
    evidence(amd,"amd64")
    evidence(arm,"arm64")
    sha="a"*40
    candidate=validate(amd,{name:"success" for name in REQUIRED},sha,sha,"1","1","push",arm,True)
    raw=json.dumps(candidate).encode()
    key=Ed25519PrivateKey.generate()
    signature=sign(raw,key)
    result=preflight(raw,signature,key.public_key(),amd,arm,sha,"1","1")
    assert result["candidate_signature_verified"] and not result["production_approved"]
    assert not result["registry_digest_verified"]
    assert len(result["images"]["amd64"]["control"]["image_config_digest"])==71
    with pytest.raises(ValueError):
        preflight(raw,signature,key.public_key(),amd,arm,sha,"2","1")
    with pytest.raises(ValueError):
        preflight(raw,signature,Ed25519PrivateKey.generate().public_key(),amd,arm,sha,"1","1")
    (arm/"archives"/"villa.tar.gz").write_bytes(b"tampered")
    with pytest.raises((ValueError,OSError)):
        preflight(raw,signature,key.public_key(),amd,arm,sha,"1","1")

def test_archive_architecture_and_nonroot(tmp_path):
    path=tmp_path/"control.tar.gz"
    info=make_archive(path,"amd64","control")
    with pytest.raises(ValueError,match="architecture mismatch"):
        inspect_archive(path,"arm64","control",info)
    info=make_archive(path,"amd64","control",user="0")
    with pytest.raises(ValueError,match="Nonroot"):
        inspect_archive(path,"amd64","control",info)
