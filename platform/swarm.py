"""Bounded planner and architect; model outputs remain data, never executable code."""
import os
import httpx
from pydantic import BaseModel, Field, ValidationError
from blueprint import generate

class PlanningError(ValueError):
    pass

class ModelPlan(BaseModel):
    purpose: str = Field(min_length=1, max_length=2000)
    system_instruction: str = Field(min_length=1, max_length=4000)

def planner(job):
    mode = os.getenv("SWARM_PLANNER_MODE", "blueprint")
    plan = {"name":job["name"], "objective":job["objective"], "blueprint":"llm-text-v1",
            "planner_mode":mode}
    if mode == "blueprint":
        return plan
    if mode != "live":
        raise PlanningError("Unknown planner mode")
    url, key, model = (os.getenv(k) for k in
        ("APPROVED_LLM_URL", "APPROVED_LLM_KEY", "APPROVED_LLM_MODEL"))
    local = os.getenv("ALLOW_LOCAL_LLM") == "1" and url == "http://127.0.0.1:11434/v1/chat/completions"
    if not url or not model or (not local and (not url.startswith("https://") or not key)):
        raise PlanningError("Approved live planner not configured")
    try:
        with httpx.Client(timeout=90 if local else 25, follow_redirects=False, trust_env=False) as client:
            response = client.post(url, headers={} if local else {"Authorization":"Bearer "+key}, json={
                "model":model, "max_tokens":256 if local else 800, "temperature":0,
                **({"response_format":{"type":"json_object"}} if local else {}), "messages":[
                    {"role":"system","content":"Return only a JSON object with purpose and system_instruction. Design a text-only service. Never return executable code or credentials."},
                    {"role":"user","content":job["objective"]}]})
            response.raise_for_status()
            output = ModelPlan.model_validate_json(response.json()["choices"][0]["message"]["content"])
    except (httpx.HTTPError, ValidationError, ValueError, KeyError, TypeError, IndexError):
        raise PlanningError("Live planner response unavailable or invalid") from None
    plan["purpose"] = output.purpose
    plan["objective"] = output.system_instruction
    return plan

def architect(plan):
    if plan["blueprint"] != "llm-text-v1":
        raise PlanningError("Unapproved blueprint")
    return {**plan, "architecture":{"runtime":"fastapi", "entrypoint":"service:app",
             "auth":"operator-configured-bearer", "execution":"trusted-template"}}

def builder(plan):
    if plan.get("architecture", {}).get("execution") != "trusted-template":
        # Previously queued planned jobs have the original trusted blueprint.
        plan = architect(plan)
    return generate(plan)
