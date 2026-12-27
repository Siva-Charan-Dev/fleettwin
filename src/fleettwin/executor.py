"""Where twin rollouts run. Every executor returns exactly the same numbers because
`simulate` is pure and shards are merged by scenario index, not by arrival order."""
import itertools
import json
import threading
import urllib.request
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

from .twin import simulate


def shards(n: int, size: int) -> list[tuple[int, int]]:
    return [(i, min(n, i + size)) for i in range(0, n, size)]


def merge(parts: list) -> list:
    return [list(itertools.chain.from_iterable(p)) for p in zip(*parts)]


class InlineExecutor:
    def run(self, snap, plans, seed, n):
        return simulate(snap, plans, seed, 0, n)


class PoolExecutor:
    def __init__(self, workers: int):
        self.workers, self.pool = workers, ProcessPoolExecutor(workers)

    def run(self, snap, plans, seed, n):
        size = max(1, -(-n // (self.workers * 2)))
        fs = [self.pool.submit(simulate, snap, plans, seed, lo, hi) for lo, hi in shards(n, size)]
        return merge([f.result() for f in fs])

    def close(self):
        self.pool.shutdown()


class WorkerError(RuntimeError):
    pass


class HttpExecutor:
    """Fans shards out to stateless twin workers (one Service URL in Kubernetes, or
    several local URLs). A failed shard is retried on the next URL; recomputing is safe."""

    def __init__(self, urls: list[str], shard_size=25, parallel=16, retries=4, timeout=60.0):
        self.urls, self.shard_size, self.retries, self.timeout = urls, shard_size, retries, timeout
        self.pool, self.retried = ThreadPoolExecutor(parallel), 0
        self._rr, self._lock = itertools.count(), threading.Lock()

    def _call(self, body: bytes):
        err = None
        for _ in range(self.retries + 1):
            with self._lock:
                url = self.urls[next(self._rr) % len(self.urls)]
            try:
                # One connection per shard, so a Kubernetes Service spreads shards over pods.
                req = urllib.request.Request(url + "/simulate", body, {"Content-Type": "application/json", "Connection": "close"})
                with urllib.request.urlopen(req, timeout=self.timeout) as f:
                    return json.load(f)["results"]
            except OSError as e:
                err = e
                with self._lock:
                    self.retried += 1
        raise WorkerError(f"shard failed after {self.retries + 1} attempts: {err}")

    def run(self, snap, plans, seed, n):
        head = json.dumps(dict(snap=snap, plans=plans, seed=seed))[:-1]
        bodies = [f'{head}, "lo": {lo}, "hi": {hi}}}'.encode() for lo, hi in shards(n, self.shard_size)]
        return merge(list(self.pool.map(self._call, bodies)))

    def close(self):
        self.pool.shutdown()
