"""Local evidence validation regression fixtures, not CI success evidence."""
import hashlib
import json
import pytest
from release_evidence import validate as validate_both, REQUIRED, FILES

def write_fixture(tmp_path,arch):
    for name in FILES:
        content=json.dumps({"bomFormat":"CycloneDX","components":[{"name":"fixture"}]}) if name.endswith(".json") else "a"*64+"\n"
        (tmp_path/name).write_text(arch+"\n" if name=="architecture.txt" else content)
    (tmp_path/"SHA256SUMS").write_text("".join(hashlib.sha256((tmp_path/name).read_bytes()).hexdigest()+"  "+name+"\n" for name in sorted(FILES)))
    return {name:"success" for name in REQUIRED}

def fixture(tmp_path):
    arm=tmp_path.parent/(tmp_path.name+"-arm64")
    arm.mkdir()
    write_fixture(arm,"arm64")
    return write_fixture(tmp_path,"amd64")

def validate(tmp_path,*args):
    return validate_both(tmp_path,*args,tmp_path.parent/(tmp_path.name+"-arm64"))

def test_valid_candidate_never_approves_production(tmp_path):
    results=fixture(tmp_path)
    result=validate(tmp_path,results,"a"*40,"b"*40,"1","1","pull_request")
    assert result["tested_sha"]=="a"*40 and result["source_head"]=="b"*40
    assert not result["production_approved"] and not result["signed"]
    assert not result["external_stripe_verified"]

@pytest.mark.parametrize("failure",["failure","skipped","cancelled","missing"])
def test_failed_or_missing_gate(tmp_path,failure):
    results=fixture(tmp_path)
    if failure=="missing":
        del results["security-audit"]
    else:
        results["security-audit"]=failure
    with pytest.raises(ValueError):
        validate(tmp_path,results,"a"*40,"a"*40,"1","1","push")

def test_tampered_evidence_and_push_sha_mismatch(tmp_path):
    results=fixture(tmp_path)
    with pytest.raises(ValueError):
        validate(tmp_path,results,"a"*40,"b"*40,"1","1","push")
    (tmp_path/"control.cdx.json").write_text("{}")
    with pytest.raises(ValueError):
        validate(tmp_path,results,"a"*40,"a"*40,"1","1","push")


def test_checksum_manifest_real_filename_format(tmp_path):
    results=fixture(tmp_path)
    assert "control.image-archive.sha256" in (tmp_path/"SHA256SUMS").read_text()
    assert validate(tmp_path,results,"a"*40,"a"*40,"1","1","push")["images"]["amd64"]["control"]["archive_sha256"]=="a"*64

@pytest.mark.parametrize("kind",["unknown_name","path_traversal","duplicate","missing"])
def test_invalid_manifest_entries(tmp_path,kind):
    results=fixture(tmp_path)
    manifest=tmp_path/"SHA256SUMS"
    lines=manifest.read_text().splitlines()
    if kind=="unknown_name":
        lines[0]=lines[0].replace(lines[0].split("  ")[1],"unknown.sha256")
    elif kind=="path_traversal":
        lines[0]=lines[0].replace("  ","  ../")
    elif kind=="duplicate":
        lines.append(lines[0])
    else:
        lines.pop()
    manifest.write_text("\n".join(lines)+"\n")
    with pytest.raises(ValueError):
        validate(tmp_path,results,"a"*40,"a"*40,"1","1","push")

def test_manifest_symlink_rejected(tmp_path):
    results=fixture(tmp_path)
    manifest=tmp_path/"SHA256SUMS"
    outside=tmp_path.parent/(tmp_path.name+"-manifest")
    outside.write_bytes(manifest.read_bytes())
    manifest.unlink()
    manifest.symlink_to(outside)
    with pytest.raises(ValueError):
        validate(tmp_path,results,"a"*40,"a"*40,"1","1","push")


def test_both_architectures_required(tmp_path):
    results=fixture(tmp_path)
    result=validate(tmp_path,results,"a"*40,"a"*40,"1","1","push")
    assert set(result["images"])=={"amd64","arm64"}
    arm=tmp_path.parent/(tmp_path.name+"-arm64")
    write_fixture(arm,"amd64")
    with pytest.raises(ValueError,match="Architecture evidence mismatch"):
        validate(tmp_path,results,"a"*40,"a"*40,"1","1","push")

def test_arm64_failure_blocks_candidate(tmp_path):
    results=fixture(tmp_path)
    results["security-arm64"]="failure"
    with pytest.raises(ValueError):
        validate(tmp_path,results,"a"*40,"a"*40,"1","1","push")


def test_exact_audited_archive_bytes(tmp_path):
    import gzip
    results=fixture(tmp_path)
    arm=tmp_path.parent/(tmp_path.name+"-arm64")
    for folder in (tmp_path,arm):
        (folder/"archives").mkdir()
        for name in ("control","villa"):
            payload=(name+"-archive-fixture").encode()
            (folder/"archives"/(name+".tar.gz")).write_bytes(gzip.compress(payload))
            (folder/(name+".image-archive.sha256")).write_text(hashlib.sha256(payload).hexdigest()+"\n")
        (folder/"SHA256SUMS").write_text("".join(hashlib.sha256((folder/name).read_bytes()).hexdigest()+"  "+name+"\n" for name in sorted(FILES)))
    result=validate_both(tmp_path,results,"a"*40,"a"*40,"1","1","push",arm,True)
    assert result["archives_verified"]
    assert result["images"]["amd64"]["control"]["compressed_bytes"]>0
    (arm/"archives"/"villa.tar.gz").write_bytes(gzip.compress(b"tampered"))
    with pytest.raises(ValueError,match="Audited archive checksum mismatch"):
        validate_both(tmp_path,results,"a"*40,"a"*40,"1","1","push",arm,True)
