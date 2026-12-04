"""Local evidence validation regression fixtures, not CI success evidence."""
import hashlib
import json
import pytest
from release_evidence import validate, REQUIRED, FILES

def fixture(tmp_path):
    for name in FILES:
        content=json.dumps({"bomFormat":"CycloneDX","components":[{"name":"fixture"}]}) if name.endswith(".json") else "a"*64+"\n"
        (tmp_path/name).write_text(content)
    (tmp_path/"SHA256SUMS").write_text("".join(hashlib.sha256((tmp_path/name).read_bytes()).hexdigest()+"  "+name+"\n" for name in sorted(FILES)))
    return {name:"success" for name in REQUIRED}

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
