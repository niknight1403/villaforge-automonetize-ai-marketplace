"""Target policy regression tests; never contacts a production registry or cluster."""
import pytest
from protected_release import approved_target
from release_villa import release_villa

DIGEST="sha256:"+"a"*64
ARGS=("approved-prod","villas","text","text-runtime","amd64","https://ghcr.io","example/villas/text",DIGEST)

@pytest.fixture
def approval(monkeypatch):
    for name,value in {
        "ALLOW_VILLA_RELEASE":"1","APPROVED_KUBE_CONTEXT":"approved-prod",
        "APPROVED_KUBE_NAMESPACE":"villas","APPROVED_IMAGE_PREFIX":"ghcr.io/example/villas/",
        "AMS_APPROVED_REGISTRY":"https://ghcr.io","APPROVED_VILLA_RELEASE":"text",
        "APPROVED_VILLA_SECRET":"text-runtime","APPROVED_VILLA_ARCHITECTURE":"amd64"
    }.items():
        monkeypatch.setenv(name,value)

def test_approved_target(approval):
    assert approved_target(*ARGS)==("https://ghcr.io","ghcr.io/example/villas/text@"+DIGEST)

@pytest.mark.parametrize("index,value",[
    (0,"kind-ci"),(1,"default"),(2,"other"),(3,"other-secret"),(4,"arm64"),
    (5,"http://ghcr.io"),(5,"https://other.example"),(5,"https://user@ghcr.io"),
    (6,"example/other/text"),(6,"example/villas/../other"),(7,"latest"),
])
def test_unapproved_target(approval,index,value):
    args=list(ARGS)
    args[index]=value
    with pytest.raises(ValueError):
        approved_target(*args)

def test_direct_unsigned_entrypoint_disabled():
    with pytest.raises(ValueError,match="Direct production rollout disabled"):
        release_villa("approved-prod","villas","text","text-runtime","ghcr.io/example/villas/text@"+DIGEST,"x"*32)
