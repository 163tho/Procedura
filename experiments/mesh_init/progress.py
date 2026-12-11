"""Small local progress records and waiting messages; no extra model calls."""
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import json
import os
from threading import Event, Thread
import time

@contextmanager
def waiting(label, path=None, interval=15):
    start = time.monotonic()
    started_at = datetime.now(timezone.utc).isoformat()
    stop = Event()
    def record(status):
        if path is None:
            return
        target = Path(path)
        data = {"stage": label, "status": status, "started_at": started_at,
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "elapsed_seconds": round(time.monotonic() - start, 1)}
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(target.name + ".tmp")
            temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            os.replace(temporary, target)
        except OSError:
            pass  # Progress reporting must not discard an otherwise valid run.
    def heartbeat():
        while not stop.wait(interval):
            record("waiting")
            print(f"[{label}] still waiting ({time.monotonic() - start:.0f}s elapsed)", flush=True)
    print(f"[{label}] started", flush=True)
    record("waiting")
    thread = Thread(target=heartbeat, daemon=True)
    thread.start()
    status = "failed"
    try:
        yield
        status = "completed"
    finally:
        stop.set()
        thread.join()
        record(status)
        print(f"[{label}] {status} after {time.monotonic() - start:.1f}s", flush=True)
