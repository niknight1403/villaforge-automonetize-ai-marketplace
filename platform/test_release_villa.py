import pytest
from release_villa import validate

IMAGE="ghcr.io/example/villas/text@sha256:"+"a"*64

def setup_env(monkeypatch):
    monkeypatch.setenv("ALLOW_VILLA_RELEASE","1")
    monkeypatch.setenv("APPROVED_KUBE_CONTEXT","approved-prod")
    monkeypatch.setenv("APPROVED_KUBE_NAMESPACE","villas")
    monkeypatch.setenv("APPROVED_IMAGE_PREFIX","ghcr.io/example/villas/")

def test_explicit_approval_and_pinned_digest(monkeypatch):
    setup_env(monkeypatch)
    validate("approved-prod","villas","text","text-runtime",IMAGE)
    monkeypatch.delenv("ALLOW_VILLA_RELEASE")
    with pytest.raises(ValueError):
        validate("approved-prod","villas","text","text-runtime",IMAGE)

@pytest.mark.parametrize("context,namespace,release,secret,image",[
    ("wrong","villas","text","text-runtime",IMAGE),
    ("approved-prod","default","text","text-runtime",IMAGE),
    ("approved-prod","villas","-bad","text-runtime",IMAGE),
    ("approved-prod","villas","text","bad/secret",IMAGE),
    ("approved-prod","villas","text","text-runtime","ghcr.io/example/villas/text:latest"),
    ("approved-prod","villas","text","text-runtime","ghcr.io/other/text@sha256:"+"a"*64),
])
def test_unapproved_targets_rejected(monkeypatch,context,namespace,release,secret,image):
    setup_env(monkeypatch)
    with pytest.raises(ValueError):
        validate(context,namespace,release,secret,image)
