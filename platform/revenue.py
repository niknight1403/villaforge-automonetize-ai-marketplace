"""Conservative gross recurring test-mode run rate, not recognized revenue."""
from datetime import datetime, timezone, timedelta
from decimal import Decimal, ROUND_HALF_UP
import os

def recurring_metadata(sub):
    items=sub.get("items",{}).get("data",[])
    if len(items)!=1 or sub.get("items",{}).get("has_more") or items[0].get("quantity")!=1:
        return (None,None,None,None,True)
    item=items[0]
    price=item.get("price",{})
    recurring=price.get("recurring") or {}
    amount=price.get("unit_amount")
    interval=recurring.get("interval")
    count=recurring.get("interval_count")
    discounted=bool(sub.get("discount") or sub.get("discounts") or item.get("discounts"))
    if (price.get("currency")!="usd" or type(amount) is not int or amount<0
        or interval not in ("month","year") or type(count) is not int or not 1<=count<=36
        or recurring.get("usage_type")!="licensed" or price.get("billing_scheme")!="per_unit"
        or price.get("type")!="recurring" or price.get("transform_quantity") is not None):
        return (None,None,None,None,True)
    return amount,"usd",interval,count,discounted

def aggregate(rows,now=None):
    now=now or datetime.now(timezone.utc)
    total=Decimal(0)
    active=excluded=trial=0
    configured=os.getenv("STRIPE_PRO_PRICE_ID","")
    for row in rows:
        if row["status"]=="trialing":
            trial+=1
            continue
        if row["status"]!="active":
            continue
        synced=row["subscription_synced_at"]
        end=row["current_period_end"]
        count=row["recurring_interval_count"]
        interval=row["recurring_interval"]
        amount=row["recurring_amount_cents"]
        if (not configured or row["price_id"]!=configured or not synced or
            not now-timedelta(minutes=15)<=synced<=now+timedelta(seconds=30) or not end or end<=now or
            row["recurring_currency"]!="usd" or row["recurring_discounted"] or
            amount is None or amount<0 or interval not in ("month","year") or not count or count<1):
            excluded+=1
            continue
        total+=Decimal(amount)/Decimal(count*(12 if interval=="year" else 1))
        active+=1
    rounded=lambda value:int(value.quantize(Decimal("1"),rounding=ROUND_HALF_UP))
    return {"test_gross_mrr_cents":rounded(total),"test_gross_arr_cents":rounded(total*12),
            "included_active_subscriptions":active,"excluded_active_subscriptions":excluded,
            "trialing_subscriptions":trial,
            "coverage_complete":excluded==0,
            "definition":"gross recurring list-price run rate, excluding trials, discounts and stale or unsupported records; not paid revenue"}
