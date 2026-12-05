"""Trusted service template; user objectives are serialized data, never Python source."""
import json

TEMPLATE = '''import os
import json
import secrets
import httpx
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field
from observability import TraceHTTP

SPEC = json.loads({spec!r})
app = FastAPI(title=SPEC["name"])
app.add_middleware(TraceHTTP,accept_parent=True)

class Input(BaseModel):
    text: str = Field(min_length=1, max_length=16000)

@app.get("/health")
def health():
    return {{"status": "ok"}}

@app.post("/generate")
async def generate(body: Input, authorization: str | None = Header(default=None)):
    token = os.environ.get("VILLA_TOKEN")
    if not token or len(token) < 32:
        raise HTTPException(503, "Villa authentication unavailable")
    if not authorization or not secrets.compare_digest(authorization, "Bearer " + token):
        raise HTTPException(401, "Unauthorized")
    url = os.environ.get("APPROVED_LLM_URL")
    key = os.environ.get("APPROVED_LLM_KEY")
    model = os.environ.get("APPROVED_LLM_MODEL")
    local = os.getenv("ALLOW_LOCAL_LLM") == "1" and url == "http://127.0.0.1:11434/v1/chat/completions"
    if not url or not model or (not local and (not url.startswith("https://") or not key)):
        raise HTTPException(503, "Approved LLM route unavailable")
    try:
        async with httpx.AsyncClient(timeout=90 if local else 30, follow_redirects=False, trust_env=False) as client:
            response = await client.post(url, headers={{}} if local else {{"Authorization": "Bearer " + key}},
                json={{"model": model, "messages": [
                    {{"role": "system", "content": SPEC["objective"]}},
                    {{"role": "user", "content": body.text}}], "max_tokens": 128 if local else 512}})
            response.raise_for_status()
            result = response.json()["choices"][0]["message"]["content"]
            if not isinstance(result, str) or not result.strip():
                raise ValueError("empty response")
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
        raise HTTPException(502, "LLM request failed")
    return {{"output": result}}
'''

def generate(plan):
    return TEMPLATE.format(spec=json.dumps(plan, ensure_ascii=True, sort_keys=True))
