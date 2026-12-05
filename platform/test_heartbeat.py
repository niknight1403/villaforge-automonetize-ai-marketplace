"""Real local filesystem heartbeat tests; no clock mocks."""
import time
import heartbeat

def test_missing_stale_and_fresh_heartbeat(tmp_path,monkeypatch):
    path=tmp_path/"heartbeat"
    monkeypatch.setattr(heartbeat,"PATH",path)
    assert not heartbeat.healthy()
    heartbeat.beat()
    assert heartbeat.healthy()
    assert not path.with_suffix(".tmp").exists()
    path.write_text(str(time.monotonic()-300))
    assert not heartbeat.healthy()
    heartbeat.beat()
    assert heartbeat.healthy()
    path.write_text(str(time.monotonic()+300))
    assert not heartbeat.healthy()
    path.write_text("invalid")
    assert not heartbeat.healthy()
