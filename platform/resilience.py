"""PostgreSQL-backed circuit breaker. Admission and quota reservation are atomic."""
import os
import math
from fastapi import HTTPException

def config():
    try:
        threshold=int(os.getenv("GATEWAY_BREAKER_FAILURES","3"))
        cooldown=int(os.getenv("GATEWAY_BREAKER_COOLDOWN_SECONDS","30"))
        if not 1<=threshold<=20 or not 1<=cooldown<=600:
            raise ValueError()
    except ValueError:
        raise HTTPException(503,"Invalid circuit breaker configuration") from None
    return threshold,cooldown

def admit(conn,job_id):
    config()
    conn.execute("INSERT INTO villa_circuit_breakers(job_id) VALUES (%s) ON CONFLICT DO NOTHING",(job_id,))
    row=conn.execute("SELECT *,clock_timestamp() AS db_now FROM villa_circuit_breakers WHERE job_id=%s FOR UPDATE",(job_id,)).fetchone()
    if row["state"]=="closed":
        return row["epoch"]
    if row["retry_at"] and row["retry_at"]>row["db_now"]:
        seconds=max(1,math.ceil((row["retry_at"]-row["db_now"]).total_seconds()))
        raise HTTPException(503,"Villa circuit unavailable",headers={"Retry-After":str(seconds)})
    return conn.execute("UPDATE villa_circuit_breakers SET state='half_open',epoch=epoch+1,retry_at=clock_timestamp()+interval '180 seconds',updated_at=clock_timestamp() WHERE job_id=%s RETURNING epoch",(job_id,)).fetchone()["epoch"]

def finish(conn,job_id,epoch,success):
    threshold,cooldown=config()
    row=conn.execute("SELECT * FROM villa_circuit_breakers WHERE job_id=%s FOR UPDATE",(job_id,)).fetchone()
    if not row or row["epoch"]!=epoch or row["state"]=="open":
        return
    if success:
        conn.execute("UPDATE villa_circuit_breakers SET state='closed',failures=0,retry_at=NULL,epoch=epoch+CASE WHEN state='half_open' THEN 1 ELSE 0 END,updated_at=clock_timestamp() WHERE job_id=%s",(job_id,))
    elif row["state"]=="half_open" or row["failures"]+1>=threshold:
        conn.execute("UPDATE villa_circuit_breakers SET state='open',failures=failures+1,epoch=epoch+1,retry_at=clock_timestamp()+%s*interval '1 second',updated_at=clock_timestamp() WHERE job_id=%s",(cooldown,job_id))
    else:
        conn.execute("UPDATE villa_circuit_breakers SET failures=failures+1,updated_at=clock_timestamp() WHERE job_id=%s",(job_id,))
