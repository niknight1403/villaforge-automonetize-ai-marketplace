#!/usr/bin/env bash
# Fail closed on findings and scanner failure. No Docker socket in scanners.
set -euo pipefail
umask 077
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
status=0
arch="${AMS_BUILD_ARCH:-amd64}"
case "$arch" in amd64) machine=x86_64 ;; arm64) machine=aarch64 ;; *) exit 2 ;; esac
platform="linux/$arch"
mkdir -p "$PWD/security-evidence"
evidence="$PWD/security-evidence"
python -m pip_audit -r requirements.txt || status=1
docker build --pull --platform "$platform" -t ams-security-ci:local .
docker save ams-security-ci:local -o "$work/control.tar"
# Scan the generated trusted service image as well as the control plane.
python - "$work" <<'PY'
import sys
from pathlib import Path
from swarm import architect,builder
from worker import verify_and_package
import subprocess
root=Path(sys.argv[1])
plan=architect({"name":"security-ci","objective":"Summarize text","blueprint":"llm-text-v1","planner_mode":"blueprint"})
sha,bundle=verify_and_package(builder(plan))
(root/"villa.bundle").write_bytes(bundle)
subprocess.run(["git","clone","-q",str(root/"villa.bundle"),str(root/"villa")],check=True)
assert subprocess.check_output(["git","-C",str(root/"villa"),"rev-parse","HEAD"],text=True).strip()==sha
PY
docker build --pull --platform "$platform" -t ams-villa-security-ci:local "$work/villa"
docker save ams-villa-security-ci:local -o "$work/villa.tar"
for image in ams-security-ci:local ams-villa-security-ci:local; do
  test "$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$image")" = "$platform"
  docker run --rm --platform "$platform" --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges --entrypoint python "$image" -c 'import os,platform,sys,stat; from pathlib import Path; assert os.getuid()==10001; assert platform.machine()==sys.argv[1]; paths=[p for p in Path("/app").iterdir() if p.is_file()]; assert paths; assert all(p.stat().st_uid==0 and stat.S_IMODE(p.stat().st_mode)==0o444 and os.access(p,os.R_OK) and not os.access(p,os.W_OK) for p in paths)' "$machine"
done
docker run --rm --platform "$platform" --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges --entrypoint python ams-security-ci:local -c 'from core import app; from fastapi.testclient import TestClient; assert TestClient(app).get("/live").json()=={"status":"ok"}'
docker run --rm --platform "$platform" --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges --entrypoint python ams-villa-security-ci:local -c 'from service import app; from fastapi.testclient import TestClient; assert TestClient(app).get("/health").json()=={"status":"ok"}; assert TestClient(app).post("/generate",json={"text":"hello"}).status_code==503'
printf "%s\n" "$arch" > "$evidence/architecture.txt"
for archive in control villa; do
  docker run --rm --mount "type=bind,src=$work,dst=/scan,readonly" \
    aquasec/trivy:0.65.0 image --input "/scan/$archive.tar" \
    --scanners vuln --severity HIGH,CRITICAL --exit-code 1 --timeout 5m || status=1
  docker run --rm --mount "type=bind,src=$work,dst=/scan,readonly" \
    aquasec/trivy:0.65.0 image --input "/scan/$archive.tar" --format cyclonedx --timeout 5m > "$evidence/$archive.cdx.json" || status=1
  sha256sum "$work/$archive.tar" | awk '{print $1}' > "$evidence/$archive.image-archive.sha256"
done
python - "$evidence" <<'PY'
import json,sys
from pathlib import Path
for name in ("control","villa"):
    data=json.loads((Path(sys.argv[1])/(name+".cdx.json")).read_text())
    assert data["bomFormat"]=="CycloneDX" and data["components"], "Missing SBOM components"
PY
(cd "$evidence" && sha256sum *.cdx.json *.image-archive.sha256 architecture.txt > SHA256SUMS && sha256sum -c SHA256SUMS)
if [ "$status" -ne 0 ]; then
  echo REAL_DEPENDENCY_CONTAINER_SECURITY_GATE=FAIL
  exit 1
fi
for archive in control villa; do
  gzip -n -c "$work/$archive.tar" > "$work/$archive.tar.gz"
  test "$(gzip -dc "$work/$archive.tar.gz" | sha256sum | awk '{print $1}')" = "$(cat "$evidence/$archive.image-archive.sha256")"
done
echo "REAL_AUDITED_ARCHIVE_ROUNDTRIP_GATE=$arch:PASS"
python - "$work" "$evidence" "$arch" <<'PY'
import sys
from pathlib import Path
from production_preflight import inspect_archive, TAGS
from release_evidence import digest
work,evidence,arch=Path(sys.argv[1]),Path(sys.argv[2]),sys.argv[3]
for kind in TAGS:
    path=work/(kind+".tar.gz")
    info=inspect_archive(path,arch,kind,{"compressed_sha256":digest(path),"compressed_bytes":path.stat().st_size,"archive_sha256":(evidence/(kind+".image-archive.sha256")).read_text().strip()})
    print(kind,arch,info["image_config_digest"])
print("REAL_AUDITED_IMAGE_IDENTITY_GATE="+arch+":PASS")
PY
if [ "${GITHUB_ACTIONS:-}" = "true" ]; then
  python registry_smoke.py "$work" "$evidence" "$arch"
fi
if [ "${AMS_RETAIN_ARCHIVES:-0}" = "1" ]; then
  mkdir -p "$evidence/archives"
  mv "$work/control.tar.gz" "$work/villa.tar.gz" "$evidence/archives/"
fi
echo REAL_DEPENDENCY_CONTAINER_SECURITY_GATE=PASS
echo "REAL_CONTAINER_ARCHITECTURE_GATE=$arch:PASS"
