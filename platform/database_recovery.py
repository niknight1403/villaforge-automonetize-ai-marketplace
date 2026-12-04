"""PostgreSQL logical backup and guarded restore into a NEW recovery database.

Uses libpq PGHOST/PGPORT/PGUSER/PGPASSWORD/PGSSLMODE, not passwords on CLI.
No DROP, --clean, --create, or in-place production restore.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from datetime import datetime, timezone

import psycopg

def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()

def run(args, **kwargs):
    try:
        subprocess.run(args,check=True,timeout=600,stderr=subprocess.DEVNULL,**kwargs)
    except (subprocess.SubprocessError,OSError):
        raise RuntimeError("PostgreSQL backup utility failed") from None

def backup(destination):
    destination=Path(destination)
    manifest=destination.with_suffix(destination.suffix+".json")
    if destination.exists() or manifest.exists():
        raise FileExistsError("Backup destination already exists")
    if not os.getenv("PGDATABASE"):
        raise ValueError("PGDATABASE must be explicit")
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        dump=Path(tmp)/"backup.dump"
        with dump.open("xb") as out:
            run(["pg_dump","--format=custom","--no-password"],stdout=out)
        dump.chmod(0o600)
        run(["pg_restore","--list",str(dump)],stdout=subprocess.DEVNULL)
        meta={"format":"postgres-custom-v1","sha256":sha256(dump),"bytes":dump.stat().st_size,
              "created_at":datetime.now(timezone.utc).isoformat()}
        info=Path(tmp)/"manifest.json"
        info.write_text(json.dumps(meta,sort_keys=True)+"\n")
        info.chmod(0o600)
        os.link(dump,destination)
        try:
            os.link(info,manifest)
        except OSError:
            destination.unlink()
            raise
    return meta

def restore(archive):
    archive=Path(archive)
    if os.getenv("AMS_ALLOW_RECOVERY_RESTORE")!="1":
        raise ValueError("Explicit recovery restore approval required")
    name=os.getenv("PGDATABASE","")
    if not re.fullmatch(r"ams_restore_[a-z0-9_]{1,40}",name):
        raise ValueError("Only a dedicated ams_restore_ database is allowed")
    meta=json.loads(archive.with_suffix(archive.suffix+".json").read_text())
    if meta.get("format")!="postgres-custom-v1" or meta.get("bytes")!=archive.stat().st_size or meta.get("sha256")!=sha256(archive):
        raise ValueError("Backup integrity verification failed")
    # Require an empty target, even on a retry. The dedicated target must
    # not be reachable by other writers while the operator restores it.
    with psycopg.connect("",connect_timeout=5) as conn:
        actual,exists=conn.execute("""SELECT current_database(), EXISTS(
            SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname NOT IN ('pg_catalog','information_schema')
              AND n.nspname NOT LIKE 'pg_toast%'
              AND n.nspname NOT LIKE 'pg_temp%')""").fetchone()
        if actual!=name or exists:
            raise ValueError("Recovery target must be an empty dedicated database")
    run(["pg_restore","--no-password","--single-transaction","--exit-on-error","--no-owner",
         "--dbname",name,str(archive)],stdout=subprocess.DEVNULL)
    return meta

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("action",choices=("backup","restore"))
    parser.add_argument("archive")
    args=parser.parse_args()
    result=backup(args.archive) if args.action=="backup" else restore(args.archive)
    print(json.dumps(result,sort_keys=True))
