"""Local process progress heartbeat. No DB writes or privileged restart actions."""
import os
import time
from pathlib import Path

PATH=Path("/tmp/ams-worker-heartbeat")

def beat():
    tmp=PATH.with_suffix(".tmp")
    tmp.write_text(str(time.monotonic()))
    os.replace(tmp,PATH)

def healthy(max_age=240):
    try:
        age=time.monotonic()-float(PATH.read_text())
        return 0<=age<=max_age
    except (OSError,ValueError):
        return False

if __name__=="__main__":
    raise SystemExit(0 if healthy() else 1)
