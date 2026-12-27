"""Checks a set of twin workers from outside. Usage: cluster_check.py URL [--kill CMD]

1. Sharded results over HTTP equal an in-process run exactly.
2. With --kill, CMD runs while shards are in flight (for example deleting a pod) and the
   results must still be identical.
"""
import argparse
import subprocess
import threading
import time

from fleettwin.engine import FULL, propose
from fleettwin.executor import HttpExecutor, InlineExecutor
from fleettwin.sample import snapshot

p = argparse.ArgumentParser()
p.add_argument("url")
p.add_argument("--kill")
p.add_argument("--scenarios", type=int, default=400)
a = p.parse_args()

snap = snapshot(3, orders=30, trucks=8)
plans = list(propose(snap, FULL, dict(solutions=8, rounds=30)).values())
want = InlineExecutor().run(snap, plans, 7, a.scenarios)
ex = HttpExecutor(a.url.split(","), shard_size=10, retries=8)
t = time.perf_counter()
assert ex.run(snap, plans, 7, a.scenarios) == want, "HTTP result differs from in-process result"
print(f"identical over HTTP, {len(plans)} plans x {a.scenarios} futures in {time.perf_counter() - t:.2f} s")
if a.kill:
    threading.Timer(0.3, lambda: subprocess.run(a.kill, shell=True, check=True)).start()
    for _ in range(5):
        assert ex.run(snap, plans, 7, a.scenarios) == want, "result changed after a worker was killed"
    print(f"identical while a worker was killed, {ex.retried} shard calls retried")
