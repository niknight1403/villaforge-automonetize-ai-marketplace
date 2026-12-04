#!/usr/bin/env bash
# Fail closed on findings and scanner failure. No Docker socket in scanners.
set -euo pipefail
umask 077
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
status=0
mkdir -p "$PWD/security-evidence"
evidence="$PWD/security-evidence"
python -m pip_audit -r requirements.txt || status=1
docker build --pull -t ams-security-ci:local .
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
docker build --pull -t ams-villa-security-ci:local "$work/villa"
docker save ams-villa-security-ci:local -o "$work/villa.tar"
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
(cd "$evidence" && sha256sum *.cdx.json *.image-archive.sha256 > SHA256SUMS && sha256sum -c SHA256SUMS)
if [ "$status" -ne 0 ]; then
  echo REAL_DEPENDENCY_CONTAINER_SECURITY_GATE=FAIL
  exit 1
fi
echo REAL_DEPENDENCY_CONTAINER_SECURITY_GATE=PASS
