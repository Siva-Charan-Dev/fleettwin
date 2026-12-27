"""Kills a real engine process in the middle of a day and checks that its successor carries on.

    python scripts/crash_test.py            # needs the German dataset
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

from fleettwin.policies import GreedyPolicy
from fleettwin.regions import load_region
from fleettwin.runner import run_day
from fleettwin.world import World

PORT = 8055
URL = f"http://127.0.0.1:{PORT}"


def call(path, body=None):
    req = urllib.request.Request(URL + path, None if body is None else json.dumps(body).encode(), {"content-type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=60).read())


def alive():
    try:
        return bool(call("/healthz"))
    except OSError:
        return False


def start(env):
    exe = sys.executable
    if os.name == "nt" and sys.prefix != sys.base_prefix:
        # A venv's python.exe only launches the real one; killing it would leave the engine running.
        exe, env = sys._base_executable, dict(env, __PYVENV_LAUNCHER__=sys.executable)
    p = subprocess.Popen([exe, "-m", "fleettwin.cli", "engine", "--port", str(PORT)], env=env)
    for _ in range(240):
        try:
            call("/healthz")
            return p
        except OSError:
            if p.poll() is not None:
                raise SystemExit("engine did not start")
            time.sleep(0.25)
    raise SystemExit("engine did not start in time")


def main():
    if alive():
        raise SystemExit(f"port {PORT} is already in use")
    day, rec = load_region("germany").day(100), []
    run_day(World(day), GreedyPolicy(day.net), record=rec)
    batches: dict = {}
    for at, e in rec:
        batches.setdefault(at, []).append(e.to_dict())
    batches = [(t, ev) for t, ev in sorted(batches.items()) if t <= 700]
    half = len(batches) // 2
    with tempfile.TemporaryDirectory() as d:
        env = dict(os.environ, AUDIT_DB=f"{d}/audit.db", JOURNAL_DB=f"{d}/journal.db", REGION="germany")
        p = start(env)
        try:
            for t, ev in batches[:half]:
                call("/events", {"now": t, "events": ev})
            now = batches[half][0]
            before = call(f"/state?now={now}")
            p.kill()                                    # no chance to clean up
            p.wait()
            assert not alive(), "the engine is still running"
            p = start(env)
            after = call(f"/state?now={now}")
            assert after["digest"] == before["digest"], "state differs after the crash"
            assert after["trucks"] == before["trucks"] and after["open_orders"] == before["open_orders"]
            n = call("/audit/verify")["records"]
            for t, ev in batches[half:] + batches[half:half + 3]:          # the last three arrive twice
                call("/events", {"now": t, "events": ev})
            v = call("/audit/verify")
            assert v["intact"] and v["records"] > n
            print(f"OK: recovered {after['recovered_events']} events, state identical, {n} decisions before the crash and {v['records'] - n} after, audit chain intact")
        finally:
            p.kill()
            p.wait()


if __name__ == "__main__":
    main()
