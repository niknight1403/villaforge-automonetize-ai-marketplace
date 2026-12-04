import os
import secrets
import subprocess
import uuid
from fastapi.testclient import TestClient
from core import app, initialize
from worker import step


def test_real_postgres_villa_pipeline(tmp_path):
    initialize()
    os.environ["CONTROL_TOKEN"] = secrets.token_hex(32)
    headers = {"Authorization": "Bearer " + os.environ["CONTROL_TOKEN"]}
    body = {"tenant": "ci", "name": "test-" + uuid.uuid4().hex,
            "objective": "Summarize supplied text"}
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert client.post("/villas", json=body).status_code == 401
        result = client.post("/villas", json=body, headers=headers)
        assert result.status_code == 202
        job = result.json()["id"]
        assert client.post("/villas", json=body, headers=headers).json()["id"] == job
        assert client.get(f"/villas/{job}/artifact", headers=headers).status_code == 409
        for _ in range(3):
            assert step()
        status = client.get(f"/villas/{job}", headers=headers).json()
        assert status["state"] == "verified"
        assert len(status["git_sha"]) == 40
        events = client.get(f"/villas/{job}/events", headers=headers).json()
        assert [x["state"] for x in events] == ["queued","planned","built","verified"]
        result = client.get(f"/villas/{job}/artifact", headers=headers)
        assert result.status_code == 200
        bundle = tmp_path / "villa.bundle"
        bundle.write_bytes(result.content)
        subprocess.run(["git","clone",str(bundle),str(tmp_path / "clone")], check=True)
        assert (tmp_path / "clone" / "service.py").is_file()
