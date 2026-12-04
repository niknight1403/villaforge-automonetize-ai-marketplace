"""Deterministic pricing advisor. Integer USD cents; no price publication or payment."""
from datetime import datetime
from uuid import UUID
from pydantic import BaseModel, Field, model_validator

def ceildiv(n, d):
    return -(-n // d)

class PricingObservation(BaseModel):
    observation_id: UUID
    period_start: datetime
    period_end: datetime
    requests: int = Field(gt=0, le=10**9)
    variable_cost_cents: int = Field(ge=0, le=10**12)
    fixed_cost_cents: int = Field(ge=0, le=10**12)
    included_requests: int = Field(gt=0, le=10**6)
    target_margin_bps: int = Field(ge=0, le=9500)
    fee_bps: int = Field(ge=0, le=5000)
    fee_fixed_cents: int = Field(ge=0, le=10000)
    max_price_cents: int = Field(gt=0, le=10**8)
    visitors: int = Field(ge=0, le=10**9)
    conversions: int = Field(ge=0, le=10**9)
    source_reference: str = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def check_inputs(self):
        if self.period_start.utcoffset() is None or self.period_end.utcoffset() is None:
            raise ValueError("Timezone required")
        if self.period_end <= self.period_start:
            raise ValueError("Invalid observation interval")
        if self.conversions > self.visitors:
            raise ValueError("Conversions exceed visitors")
        if self.target_margin_bps + self.fee_bps >= 10000:
            raise ValueError("No feasible contribution margin")
        return self

def recommend(observation):
    """Conservative allocation of observed costs; assumes future usage has same unit cost."""
    x = observation
    cost = ceildiv((x.variable_cost_cents+x.fixed_cost_cents)*x.included_requests,x.requests)
    # Reserve one cent for upward rounding of the payment processor percentage fee.
    raw = max(1, ceildiv((cost+x.fee_fixed_cents+1)*10000,
                         10000-x.fee_bps-x.target_margin_bps))
    feasible = raw <= x.max_price_cents
    fee = ceildiv(raw*x.fee_bps,10000)+x.fee_fixed_cents
    return {"currency":"USD","estimated_cost_cents":cost,"minimum_price_cents":raw,
            "recommended_price_cents":raw if feasible else None,
            "estimated_fee_cents":fee,"estimated_margin_bps":(raw-cost-fee)*10000//raw,
            "conversion_bps":x.conversions*10000//x.visitors if x.visitors else None,
            "status":"proposal" if feasible else "margin_infeasible",
            "source":"operator_supplied_observation","published":False}
