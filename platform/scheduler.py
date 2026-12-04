"""Atomic due-schedule claim and enqueue; bounded recurring jobs, no catch-up storm."""
import time
import uuid
from core import db

def tick():
    with db() as conn:
        schedule = conn.execute(
            "SELECT * FROM villa_schedules WHERE remaining>0 AND next_run<=now() "
            "ORDER BY next_run,id FOR UPDATE SKIP LOCKED LIMIT 1").fetchone()
        if not schedule:
            return False
        job_id = uuid.uuid5(schedule["id"], schedule["next_run"].isoformat())
        name = "scheduled-" + job_id.hex
        created = conn.execute(
            "INSERT INTO villa_jobs(id,tenant,name,objective,state) VALUES (%s,%s,%s,%s,'queued') "
            "ON CONFLICT(id) DO NOTHING RETURNING id",
            (job_id,schedule["tenant"],name,schedule["objective"])).fetchone()
        if created:
            conn.execute("INSERT INTO villa_events(job_id,state,agent_role) VALUES (%s,'queued','scheduler')",
                         (job_id,))
        conn.execute("UPDATE villa_schedules SET remaining=remaining-1, "
                     "next_run=now()+interval_seconds*interval '1 second' WHERE id=%s",
                     (schedule["id"],))
        return True

if __name__ == "__main__":
    from heartbeat import beat
    while True:
        worked=tick()
        beat()
        if not worked:
            time.sleep(1)
