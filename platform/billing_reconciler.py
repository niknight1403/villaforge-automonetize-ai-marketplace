"""Optional test-mode reconciliation worker, using authoritative Stripe reads."""
import time
from fastapi import HTTPException
from billing import database, reconcile_account, stripe_config

def tick():
    stripe_config()
    with database() as conn:
        account=conn.execute(
            "SELECT * FROM billing_accounts WHERE reconcile_after<=now() "
            "AND (checkout_id IS NOT NULL OR stripe_subscription IS NOT NULL) "
            "AND status NOT IN ('canceled','incomplete_expired') "
            "ORDER BY reconcile_after,tenant FOR UPDATE SKIP LOCKED LIMIT 1").fetchone()
        if not account:
            return False
        try:
            reconcile_account(conn,account)
        except HTTPException:
            conn.execute("UPDATE billing_accounts SET reconcile_after=now()+interval '60 seconds' WHERE tenant=%s",(account["tenant"],))
        else:
            conn.execute("UPDATE billing_accounts SET reconcile_after=now()+interval '5 minutes' WHERE tenant=%s",(account["tenant"],))
        return True

if __name__=="__main__":
    stripe_config()
    while True:
        tick()
        time.sleep(2)
