"""Deterministic release candidate versions from a committed platform version."""
import argparse
import re
from pathlib import Path

ROOT=Path(__file__).resolve().parent
STABLE=re.compile(r"(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\Z")
SHA=re.compile(r"[a-f0-9]{40}\Z")
NUMBER=re.compile(r"[1-9][0-9]{0,19}\Z")

def base_version(root=ROOT):
    version=(root/"VERSION").read_text().strip()
    if not STABLE.fullmatch(version):
        raise ValueError("VERSION must contain a canonical stable semantic version")
    for chart in ("automonetize","villa"):
        content=(root/"helm"/chart/"Chart.yaml").read_text()
        versions=re.findall(r"^version: ([^\r\n]+)$",content,re.MULTILINE)
        apps=re.findall(r'^appVersion: "([^"\r\n]+)"$',content,re.MULTILINE)
        if versions!=[version] or apps!=[version]:
            raise ValueError("Platform VERSION and Helm chart version mismatch: "+chart)
    return version

def candidate_version(sha,run,attempt,event,root=ROOT):
    if not isinstance(sha,str) or not SHA.fullmatch(sha):
        raise ValueError("Invalid source SHA")
    if any(not isinstance(value,str) or not NUMBER.fullmatch(value) for value in (run,attempt)):
        raise ValueError("Invalid canonical CI run identity")
    if event not in {"push","pull_request"}:
        raise ValueError("Unsupported candidate event")
    base=base_version(root)
    channel="rc" if event=="push" else "pr"
    # Run and attempt distinguish independent builds of the same commit.
    return {"base":base,"candidate":f"{base}-{channel}.{run}.{attempt}.g{sha}",
            "channel":channel,"release_tag_created":False}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check",action="store_true",required=True)
    parser.parse_args()
    print("PLATFORM_VERSION_GATE=PASS",base_version())

if __name__=="__main__":
    main()
