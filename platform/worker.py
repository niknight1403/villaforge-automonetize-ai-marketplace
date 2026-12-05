"""Transactional queue workers. Row locks prevent duplicate concurrent stage execution."""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from psycopg.types.json import Jsonb
from core import db
from swarm import planner, architect, builder


def git(cwd, *args):
    return subprocess.check_output(["git", "-C", str(cwd), *args],
        stderr=subprocess.DEVNULL, timeout=15)


def verify_and_package(source):
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp)
        (path / "service.py").write_text(source)
        (path / "observability.py").write_text(Path(__file__).with_name("observability.py").read_text())
        (path / "requirements.txt").write_text(
            "fastapi==0.165.1\\nstarlette==1.6.0\\nuvicorn==0.34.2\\nhttpx==0.28.1\\nopentelemetry-sdk==1.45.3\\nopentelemetry-exporter-otlp-proto-http==1.45.3\\n".replace("\\n", "\n"))
        (path / "Dockerfile").write_text(
            "FROM python:3.12.16-alpine3.24\n"
            "RUN apk upgrade --no-cache\n"
            "WORKDIR /app\n"
            "COPY --chown=0:0 --chmod=0444 requirements.txt .\n"
            "RUN pip install --no-cache-dir -r requirements.txt\n"
            "COPY --chown=0:0 --chmod=0444 service.py observability.py .\n"
            "USER 10001:10001\n"
            "ENV PYTHONDONTWRITEBYTECODE=1\n"
            "EXPOSE 8000\n"
            'CMD ["uvicorn","service:app","--host","0.0.0.0","--port","8000"]\n')
        # The source is from our fixed blueprint, not arbitrary model-generated code.
        check = (
            "from fastapi.testclient import TestClient; from service import app;"
            "c=TestClient(app);"
            "assert c.get('/health').json()=={'status':'ok'};"
            "assert c.get('/openapi.json').status_code==200;"
            "assert '/generate' in c.get('/openapi.json').json()['paths'];"
            "assert c.post('/generate',json={'text':'test'}).status_code==503"
        )
        subprocess.run([sys.executable, "-c", check], cwd=path, check=True, timeout=20,
                       env={"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1"},
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        git(path, "init", "-q")
        git(path, "add", "service.py", "observability.py", "requirements.txt", "Dockerfile")
        git(path, "-c", "user.name=AutoMonetizeSuite", "-c",
            "user.email=automation@example.invalid", "commit", "-qm", "Verified blueprint")
        sha = git(path, "rev-parse", "HEAD").decode().strip()
        git(path, "bundle", "create", "villa.bundle", "HEAD")
        git(path, "bundle", "verify", "villa.bundle")
        return sha, (path / "villa.bundle").read_bytes()


def step(job_id=None):
    """Advance at most one eligible job; optionally restrict to an exact UUID."""
    with db() as conn:
        query = ("SELECT * FROM villa_jobs WHERE state IN ('queued','planned','built') "
                 "AND available_at<=now() ")
        params = ()
        if job_id is not None:
            query += "AND id=%s "
            params = (job_id,)
        job = conn.execute(query + "ORDER BY updated_at,id FOR UPDATE SKIP LOCKED LIMIT 1",
                           params).fetchone()
        if not job:
            return False
        state = job["state"]
        try:
            if state == "queued":
                plan = architect(planner(job))
                conn.execute("UPDATE villa_jobs SET plan=%s WHERE id=%s", (Jsonb(plan),job["id"]))
                next_state = "planned"
            elif state == "planned":
                conn.execute("UPDATE villa_jobs SET source=%s WHERE id=%s",
                             (builder(job["plan"]),job["id"]))
                next_state = "built"
            else:
                trusted_source = builder(job["plan"])
                if job["source"] != trusted_source:
                    conn.execute("UPDATE villa_jobs SET source=%s WHERE id=%s", (trusted_source,job["id"]))
                    conn.execute("INSERT INTO villa_events(job_id,state,agent_role) VALUES (%s,\'built\',\'trusted-repair\')", (job["id"],))
                sha, bundle = verify_and_package(trusted_source)
                conn.execute("UPDATE villa_jobs SET git_sha=%s,git_bundle=%s WHERE id=%s",
                             (sha,bundle,job["id"]))
                next_state = "verified"
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            attempts = job["attempts"] + 1
            next_state = "failed" if attempts >= 3 else state
            conn.execute("UPDATE villa_jobs SET attempts=%s,error_code=%s,updated_at=now(),available_at=now()+%s*interval '1 second',state=%s WHERE id=%s",
                         (attempts,type(exc).__name__, min(60, 2**attempts),next_state,job["id"]))
        else:
            conn.execute("UPDATE villa_jobs SET state=%s,error_code=NULL,attempts=0,updated_at=now() WHERE id=%s",
                         (next_state,job["id"]))
        role = {"queued":"planner-architect","planned":"builder","built":"qa-verifier"}[state]
        conn.execute("INSERT INTO villa_events(job_id,state,agent_role) VALUES (%s,%s,%s)", (job["id"],next_state,role))
        return True


if __name__ == "__main__":
    from heartbeat import beat
    while True:
        worked=step()
        beat()
        if not worked:
            time.sleep(1)
