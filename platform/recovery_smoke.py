"""Disposable PostgreSQL recovery drill: real API data, artifact, ledger, and RLS."""
import os
import fcntl
import secrets
import subprocess
import tempfile
import uuid
from pathlib import Path
from unittest.mock import patch

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo, conninfo_to_dict
from fastapi.testclient import TestClient
from core import app, db, initialize
from worker import step
from database_recovery import backup, restore
from encrypted_recovery import encrypted_backup, encrypted_restore
from backup_schedule import run_once, verify_backup, MANAGED

def main():
    source=os.environ["DATABASE_URL"]
    cfg=conninfo_to_dict(source)
    # This drill is allowed only on the dedicated GitHub Actions service.
    if os.getenv("GITHUB_ACTIONS")!="true" or cfg.get("host")!="127.0.0.1" or cfg.get("dbname")!="villas":
        raise RuntimeError("Disposable CI database required")
    target="ams_restore_"+uuid.uuid4().hex
    target_url=make_conninfo(source,dbname=target)
    login="ci_restore_"+uuid.uuid4().hex
    password=secrets.token_hex(32)
    tenant="restore-"+uuid.uuid4().hex
    subject=uuid.uuid4().hex
    issuer="https://restore.example.test"
    token=secrets.token_hex(32)
    auth={"Authorization":"Bearer "+token}
    pg={"PGHOST":cfg["host"],"PGPORT":cfg.get("port","5432"),"PGUSER":cfg["user"],
        "PGPASSWORD":cfg["password"],"PGDATABASE":cfg["dbname"],"PGSSLMODE":"disable"}
    with psycopg.connect(source,autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(target)))
        conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(login),sql.Literal(password)))
    try:
        with patch.dict(os.environ,{"CONTROL_TOKEN":token,"BILLING_TEST_ENABLED":"0","PAYG_TEST_ENABLED":"0","SWARM_PLANNER_MODE":"blueprint"}):
            initialize()
            with db() as conn:
                conn.execute(Path(__file__).with_name("customer_reader.sql").read_text())
                conn.execute(sql.SQL("GRANT ams_customer_reader TO {}").format(sql.Identifier(login)))
            with TestClient(app) as client:
                body={"tenant":tenant,"name":tenant,"objective":"Recovery drill fixture"}
                created=client.post("/villas",headers=auth,json=body)
                created.raise_for_status()
                jid=created.json()["id"]
                for _ in range(3):
                    assert step()
                original=client.get("/villas/"+jid,headers=auth).json()
                assert original["state"]=="verified"
                artifact=client.get("/villas/"+jid+"/artifact",headers=auth).content
                assert artifact
                events=client.get("/villas/"+jid+"/events",headers=auth).json()
                usage={"tenant":tenant,"request_id":str(uuid.uuid4()),"units":7}
                assert client.post("/billing/usage",headers=auth,json=usage).json()["remaining"]==93
            with db() as conn:
                conn.execute("INSERT INTO tenant_identities(issuer,subject,tenant) VALUES (%s,%s,%s)",(issuer,subject,tenant))
                conn.execute("INSERT INTO villa_circuit_breakers(job_id,state,failures,epoch,retry_at) VALUES (%s,'open',3,1,now()+interval '30 seconds')",(jid,))
            with tempfile.TemporaryDirectory() as tmp:
                archive=Path(tmp)/"recovery.dump"
                identity=Path(tmp)/"age-key"
                wrong=Path(tmp)/"wrong-key"
                recipients=Path(tmp)/"recipients"
                for key in (identity,wrong):
                    subprocess.run(["age-keygen","-o",str(key)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                recipients.write_text(subprocess.check_output(["age-keygen","-y",str(identity)],text=True))
                encrypted=Path(tmp)/"recovery.age"
                with patch.dict(os.environ,pg):
                    encrypted_backup(encrypted,recipients)
                    assert encrypted.stat().st_mode & 0o777==0o600
                    assert encrypted.read_bytes().startswith(b"age-encryption.org/v1")
                    scheduled=Path(tmp)/"scheduled"
                    scheduled.mkdir(mode=0o700)
                    unrelated=scheduled/"operator-note.txt"
                    unrelated.write_text("not managed by scheduler")
                    first=run_once(scheduled,recipients,keep=2)
                    assert first["status"]=="created" and first["pruned"]==0
                    assert run_once(scheduled,recipients)["status"]=="not_due"
                    with (scheduled/".backup.lock").open("rb") as lock:
                        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                        assert run_once(scheduled,recipients,force=True)["status"]=="busy"
                    second=run_once(scheduled,recipients,keep=2,force=True)
                    third=run_once(scheduled,recipients,keep=2,force=True)
                    assert second["pruned"]==third["pruned"]==0
                    assert len([p for p in scheduled.iterdir() if MANAGED.fullmatch(p.name)])==3
                    fourth=run_once(scheduled,recipients,keep=2,prune=True,force=True)
                    assert fourth["status"]=="created" and fourth["pruned"]==2
                    remaining=[p for p in scheduled.iterdir() if MANAGED.fullmatch(p.name)]
                    assert len(remaining)==2 and unrelated.read_text()=="not managed by scheduler"
                    assert not (scheduled/first["archive"]).exists()
                    assert not (scheduled/second["archive"]).exists()
                    scheduled_archive=scheduled/fourth["archive"]
                    assert scheduled_archive.is_file()
                    damaged=scheduled/third["archive"]
                    with damaged.open("ab") as stream:
                        stream.write(b"tamper")
                    try:
                        run_once(scheduled,recipients,keep=2,prune=True,force=True)
                    except ValueError:
                        pass
                    else:
                        raise AssertionError("Corrupt managed backup did not block retention")
                    assert damaged.exists() and scheduled_archive.exists()
                    assert len([p for p in scheduled.iterdir() if MANAGED.fullmatch(p.name)])==2
                    verify_backup(scheduled_archive.parent)
                    meta=backup(archive)
                    assert meta["bytes"]>0
                    assert archive.stat().st_mode & 0o777==0o600
                    try:
                        backup(archive)
                    except FileExistsError:
                        pass
                    else:
                        raise AssertionError("Backup overwrite accepted")
                with patch.dict(os.environ,{**pg,"PGDATABASE":target,"AMS_ALLOW_RECOVERY_RESTORE":"1"}):
                    corrupt=Path(tmp)/"corrupt.dump"
                    corrupt.write_bytes(archive.read_bytes()+b"tamper")
                    corrupt.with_suffix(".dump.json").write_bytes(archive.with_suffix(".dump.json").read_bytes())
                    try:
                        restore(corrupt)
                    except ValueError:
                        pass
                    else:
                        raise AssertionError("Corrupt backup accepted")
                    try:
                        encrypted_restore(encrypted,wrong)
                    except RuntimeError:
                        pass
                    else:
                        raise AssertionError('Wrong identity accepted')
                    encrypted_restore(scheduled_archive,identity)
                    try:
                        restore(archive)
                    except ValueError:
                        pass
                    else:
                        raise AssertionError("Nonempty target accepted")
                with patch.dict(os.environ,{"DATABASE_URL":target_url}):
                    with TestClient(app) as client:
                        assert client.get("/health").status_code==200
                        assert client.get("/villas/"+jid,headers=auth).json()==original
                        assert client.get("/villas/"+jid+"/events",headers=auth).json()==events
                        assert client.get("/villas/"+jid+"/artifact",headers=auth).content==artifact
                        assert client.post("/billing/usage",headers=auth,json=usage).json()["duplicate"]
                        assert client.get("/billing/accounts/"+tenant,headers=auth).json()["used"]==7
                    with db() as conn:
                        assert conn.execute("SELECT state,failures,epoch FROM villa_circuit_breakers WHERE job_id=%s",(jid,)).fetchone()=={"state":"open","failures":3,"epoch":1}
                reader=make_conninfo(target_url,user=login,password=password)
                with psycopg.connect(reader) as conn:
                    assert conn.execute("SELECT tenant FROM villa_jobs").fetchall()==[]
                    conn.execute("SELECT set_config('ams.customer_issuer',%s,true),set_config('ams.customer_subject',%s,true)",(issuer,subject))
                    assert conn.execute("SELECT tenant FROM villa_jobs").fetchall()==[(tenant,)]
                clone=Path(tmp)/"villa"
                bundle=Path(tmp)/"villa.bundle"
                bundle.write_bytes(artifact)
                subprocess.run(["git","clone","-q",str(bundle),str(clone)],check=True,timeout=20)
                assert subprocess.check_output(["git","-C",str(clone),"rev-parse","HEAD"],text=True).strip()==original["git_sha"]
        print("REAL_POSTGRES_BACKUP_RESTORE_GATE=PASS")
        print("REAL_AGE_ENCRYPTED_RECOVERY_GATE=PASS")
        print("REAL_ENCRYPTED_BACKUP_SCHEDULE_GATE=PASS")
    finally:
        with psycopg.connect(source,autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(target)))
            conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(login)))

if __name__=="__main__":
    main()
