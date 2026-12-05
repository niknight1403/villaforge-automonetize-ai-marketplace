"""Version validation tests; no tags or publications are created."""
import pytest
from release_version import base_version,candidate_version

def test_platform_version_and_unique_identity():
    base=base_version()
    sha="a"*40
    a=candidate_version(sha,"123","1","push")
    b=candidate_version(sha,"123","2","push")
    c=candidate_version(sha,"123","1","pull_request")
    assert a["candidate"]==f"{base}-rc.123.1.g{sha}"
    assert len({x["candidate"] for x in (a,b,c)})==3
    assert a["base"]==base and not a["release_tag_created"]
    assert c["channel"]=="pr"

@pytest.mark.parametrize("sha,run,attempt,event",[
    ("short","1","1","push"),
    ("a"*40,"01","1","push"),
    ("a"*40,"0","1","push"),
    ("a"*40,"1","0","push"),
    ("a"*40,"1","1","schedule"),
])
def test_invalid_candidate_identity(sha,run,attempt,event):
    with pytest.raises(ValueError):
        candidate_version(sha,run,attempt,event)

def test_reject_inconsistent_chart_versions(tmp_path):
    (tmp_path/"VERSION").write_text("0.1.0\n")
    for name in ("automonetize","villa"):
        folder=tmp_path/"helm"/name
        folder.mkdir(parents=True)
        (folder/"Chart.yaml").write_text('version: 0.1.0\nappVersion: "0.1.0"\n')
    assert base_version(tmp_path)=="0.1.0"
    (tmp_path/"helm"/"villa"/"Chart.yaml").write_text('version: 0.1.1\nappVersion: "0.1.0"\n')
    with pytest.raises(ValueError,match="version mismatch"):
        base_version(tmp_path)
    (tmp_path/"VERSION").write_text("01.1.0\n")
    with pytest.raises(ValueError,match="canonical"):
        base_version(tmp_path)
