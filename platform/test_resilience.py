"""Real PostgreSQL concurrency and circuit generation fencing, no upstream mocks."""
import uuid
from concurrent.futures import ThreadPoolExecutor
from fastapi import HTTPException
from core import db, initialize
from resilience import admit, finish

def test_breaker_concurrent_half_open_and_stale_completion(monkeypatch):
    initialize()
    monkeypatch.setenv("GATEWAY_BREAKER_FAILURES","2")
    monkeypatch.setenv("GATEWAY_BREAKER_COOLDOWN_SECONDS","30")
    jid=uuid.uuid4()
    with db() as conn:
        conn.execute("INSERT INTO villa_jobs(id,tenant,name,objective,state) VALUES (%s,%s,%s,'breaker fixture','verified')",(jid,"breaker-"+jid.hex,"breaker-"+jid.hex))
        epoch=admit(conn,jid)
        assert epoch==0
        finish(conn,jid,epoch,False)
        finish(conn,jid,epoch,False)
    with db() as conn:
        row=conn.execute("SELECT state,epoch FROM villa_circuit_breakers WHERE job_id=%s",(jid,)).fetchone()
        assert row=={"state":"open","epoch":1}
        finish(conn,jid,epoch,True)
        assert conn.execute("SELECT state FROM villa_circuit_breakers WHERE job_id=%s",(jid,)).fetchone()["state"]=="open"
        # Expire the persisted timer in the test fixture, not a wall-clock mock.
        conn.execute("UPDATE villa_circuit_breakers SET retry_at=clock_timestamp()-interval '1 second' WHERE job_id=%s",(jid,))
    def attempt(_):
        try:
            with db() as conn:
                return admit(conn,jid)
        except HTTPException as e:
            assert e.status_code==503
            return None
    with ThreadPoolExecutor(max_workers=8) as pool:
        results=list(pool.map(attempt,range(32)))
    assert results.count(2)==1 and results.count(None)==31
    with db() as conn:
        finish(conn,jid,0,False)
        assert conn.execute("SELECT state FROM villa_circuit_breakers WHERE job_id=%s",(jid,)).fetchone()["state"]=="half_open"
        # Simulate persisted lease expiry after worker death.
        conn.execute("UPDATE villa_circuit_breakers SET retry_at=clock_timestamp()-interval '1 second' WHERE job_id=%s",(jid,))
        newer=admit(conn,jid)
        assert newer==3
        finish(conn,jid,2,True)
        assert conn.execute("SELECT state FROM villa_circuit_breakers WHERE job_id=%s",(jid,)).fetchone()["state"]=="half_open"
        finish(conn,jid,newer,True)
        row=conn.execute("SELECT state,failures,epoch FROM villa_circuit_breakers WHERE job_id=%s",(jid,)).fetchone()
        assert row=={"state":"closed","failures":0,"epoch":4}
