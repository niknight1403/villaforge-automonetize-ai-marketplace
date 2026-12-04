"""Opt-in age-encrypted PostgreSQL backups; no plaintext archive at backup time."""
import argparse
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from datetime import datetime, timezone
from database_recovery import sha256,run,restore

def encrypted_backup(destination,recipient_file):
    destination=Path(destination)
    manifest=destination.with_suffix(destination.suffix+".json")
    if destination.exists() or manifest.exists():
        raise FileExistsError("Backup destination already exists")
    if not os.getenv("PGDATABASE"):
        raise ValueError("PGDATABASE must be explicit")
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        encrypted=Path(tmp)/"backup.age"
        with encrypted.open("xb") as out:
            dump=subprocess.Popen(["pg_dump","--format=custom","--no-password"],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
            try:
                run(["age","--encrypt","--recipients-file",str(recipient_file)],stdin=dump.stdout,stdout=out)
                dump.stdout.close()
                if dump.wait(timeout=30)!=0:
                    raise RuntimeError("Database dump failed")
            finally:
                if dump.stdout and not dump.stdout.closed:
                    dump.stdout.close()
                if dump.poll() is None:
                    dump.kill()
                    dump.wait()
        encrypted.chmod(0o600)
        if encrypted.stat().st_size==0:
            raise RuntimeError("Empty encrypted backup")
        meta={"format":"postgres-custom-age-v1","sha256":sha256(encrypted),"bytes":encrypted.stat().st_size,
              "created_at":datetime.now(timezone.utc).isoformat()}
        info=Path(tmp)/"manifest.json"
        info.write_text(json.dumps(meta,sort_keys=True)+"\n")
        info.chmod(0o600)
        os.link(encrypted,destination)
        try:
            os.link(info,manifest)
        except OSError:
            destination.unlink()
            raise
    return meta

def encrypted_restore(archive,identity_file):
    archive=Path(archive)
    if os.getenv("AMS_ALLOW_RECOVERY_RESTORE")!="1" or not re.fullmatch(r"ams_restore_[a-z0-9_]{1,40}",os.getenv("PGDATABASE","")):
        raise ValueError("Explicit approval and dedicated recovery database required")
    meta=json.loads(archive.with_suffix(archive.suffix+".json").read_text())
    if meta.get("format")!="postgres-custom-age-v1" or meta.get("bytes")!=archive.stat().st_size or meta.get("sha256")!=sha256(archive):
        raise ValueError("Encrypted backup integrity verification failed")
    # Fully authenticate the ciphertext before passing any SQL to PostgreSQL.
    # This directory must live on a trusted encrypted filesystem or tmpfs.
    with tempfile.TemporaryDirectory(dir=os.getenv("AMS_RESTORE_TEMP_DIR") or None) as tmp:
        plain=Path(tmp)/"recovery.dump"
        fd=os.open(plain,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,"wb") as out:
            run(["age","--decrypt","--identity",str(identity_file),str(archive)],stdout=out)
        info=plain.with_suffix(".dump.json")
        info.write_text(json.dumps({"format":"postgres-custom-v1","bytes":plain.stat().st_size,"sha256":sha256(plain)}))
        info.chmod(0o600)
        restore(plain)
    return meta

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("action",choices=("backup","restore"))
    parser.add_argument("archive")
    parser.add_argument("key_file",help="age recipients file for backup, identity file for restore")
    args=parser.parse_args()
    result=encrypted_backup(args.archive,args.key_file) if args.action=="backup" else encrypted_restore(args.archive,args.key_file)
    print(json.dumps(result,sort_keys=True))
