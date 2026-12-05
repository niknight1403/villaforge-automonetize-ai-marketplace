"""Single-host, opt-in encrypted backup scheduling and retention.

Run periodically using an external timer. Only manages its own private directory.
Never prunes by default, never overwrites a backup, never stores a private age key.
"""
import argparse
import fcntl
import json
import os
import re
import shutil
import stat
import tempfile
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path

from database_recovery import sha256
from encrypted_recovery import encrypted_backup

MANAGED=re.compile(r"ams-backup-[a-f0-9]{32}")
ARCHIVE="database.age"

def private_dir(path):
    path=Path(path)
    if path.is_symlink() or not path.is_dir():
        raise ValueError("An existing private backup directory is required")
    info=path.stat()
    if info.st_uid!=os.geteuid() or stat.S_IMODE(info.st_mode)!=0o700:
        raise ValueError("Backup directory must be owned by the service user, mode 0700")
    return path

def verify_backup(folder):
    private_dir(folder)
    archive=folder/ARCHIVE
    manifest=folder/(ARCHIVE+".json")
    if {p.name for p in folder.iterdir()}!={archive.name,manifest.name}:
        raise ValueError("Unexpected or incomplete managed backup")
    for path in (archive,manifest):
        if path.is_symlink() or not path.is_file() or path.stat().st_uid!=os.geteuid() or stat.S_IMODE(path.stat().st_mode)!=0o600:
            raise ValueError("Invalid backup file permissions or type")
    if manifest.stat().st_size>4096:
        raise ValueError("Invalid backup manifest")
    meta=json.loads(manifest.read_text())
    created=datetime.fromisoformat(meta["created_at"])
    if (created.tzinfo is None or created>datetime.now(timezone.utc)
        or meta.get("format")!="postgres-custom-age-v1"
        or meta.get("bytes")!=archive.stat().st_size or meta.get("sha256")!=sha256(archive)):
        raise ValueError("Managed backup integrity failure")
    return created

def run_once(directory,recipients,interval_hours=24,keep=7,prune=False,force=False):
    if not 1<=interval_hours<=168 or not 2<=keep<=365:
        raise ValueError("Invalid schedule or retention bounds")
    directory=private_dir(directory)
    recipients=Path(recipients)
    if recipients.is_symlink() or not recipients.is_file():
        raise ValueError("Explicit age recipients file required")
    if not os.getenv("PGDATABASE"):
        raise ValueError("Explicit PGDATABASE required")
    fd=os.open(directory/".backup.lock",os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    with os.fdopen(fd,"rb") as lock:
        info=os.fstat(lock.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid() or stat.S_IMODE(info.st_mode)!=0o600:
            raise ValueError("Unsafe backup lock file")
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return {"status":"busy","pruned":0}
        existing=sorted((verify_backup(p),p) for p in directory.iterdir() if MANAGED.fullmatch(p.name))
        if existing and not force and datetime.now(timezone.utc)-existing[-1][0]<timedelta(hours=interval_hours):
            return {"status":"not_due","pruned":0}
        name="ams-backup-"+uuid.uuid4().hex
        with tempfile.TemporaryDirectory(prefix=".staging-",dir=directory) as tmp:
            staging=Path(tmp)/name
            staging.mkdir(mode=0o700)
            encrypted_backup(staging/ARCHIVE,recipients)
            created=verify_backup(staging)
            target=directory/name
            if target.exists() or target.is_symlink():
                raise FileExistsError("Backup destination already exists")
            staging.rename(target)
        existing.append((created,target))
        existing.sort()
        removed=0
        # Explicit opt-in; only after a successfully verified NEW backup.
        # Rename out of the managed set first to avoid partial backup pairs
        # becoming eligible for future retention decisions after a crash.
        if prune:
            for _,old in existing[:-keep]:
                verify_backup(old)
                retired=directory/(".retired-"+uuid.uuid4().hex)
                old.rename(retired)
                shutil.rmtree(retired)
                removed+=1
        return {"status":"created","archive":name+"/"+ARCHIVE,"pruned":removed}

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--directory",required=True)
    parser.add_argument("--recipients",required=True)
    parser.add_argument("--interval-hours",type=int,default=24)
    parser.add_argument("--keep",type=int,default=7)
    parser.add_argument("--prune",action="store_true")
    parser.add_argument("--force",action="store_true")
    a=parser.parse_args()
    print(json.dumps(run_once(a.directory,a.recipients,a.interval_hours,a.keep,a.prune,a.force),sort_keys=True))

if __name__=="__main__":
    main()
