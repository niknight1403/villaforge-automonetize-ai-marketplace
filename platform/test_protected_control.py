"""Local target policy tests, not production release authorization."""
import pytest
from protected_control import target

D="sha256:"+"a"*64
ARGS=("approved-prod","ams","suite","runtime","amd64","https://ghcr.io","example/ams/control",D)

@pytest.fixture
def approval(monkeypatch):
    for k,v in {"APPROVED_KUBE_CONTEXT":"approved-prod","APPROVED_KUBE_NAMESPACE":"ams",
                "APPROVED_CONTROL_RELEASE":"suite","APPROVED_CONTROL_SECRET":"runtime",
                "APPROVED_CONTROL_ARCHITECTURE":"amd64","AMS_APPROVED_REGISTRY":"https://ghcr.io",
                "ALLOW_CONTROL_UPGRADE":"1","APPROVED_IMAGE_PREFIX":"ghcr.io/example/ams/"}.items():
        monkeypatch.setenv(k,v)

def test_target_policy(approval,monkeypatch):
    assert target(*ARGS)==("https://ghcr.io","ghcr.io/example/ams/control@"+D)
    monkeypatch.delenv("ALLOW_CONTROL_UPGRADE")
    with pytest.raises(ValueError):
        target(*ARGS)

@pytest.mark.parametrize("index,value",[(0,"kind-ci"),(1,"default"),(2,"other"),(3,"other"),(4,"arm64"),
    (5,"http://ghcr.io"),(6,"example/other/control"),(7,"latest")])
def test_unapproved_targets(approval,index,value):
    args=list(ARGS)
    args[index]=value
    with pytest.raises(ValueError):
        target(*args)
