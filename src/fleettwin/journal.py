"""Durable event journal: an append-only, offset-addressed log, like one Kafka partition.

The engine writes every delivery here before acting on it. After a crash it reads the journal
from the start and arrives at exactly the state it had. Because the fleet state ignores
duplicates, reading a stretch twice does no harm: at-least-once delivery is enough.
"""
import json
import sqlite3

from .events import Event


class Journal:
    def __init__(self, path=":memory:"):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.executescript("""
            pragma journal_mode=wal;
            pragma synchronous=full;
            create table if not exists log(offset integer primary key autoincrement, arrived real not null, body text not null);""")

    def __len__(self):
        return self.db.execute("select count(*) from log").fetchone()[0]

    def append(self, now: float, events: list[Event]) -> int:
        """All events of one delivery, or none: a crash cannot leave half a batch."""
        with self.db:
            self.db.executemany("insert into log(arrived, body) values(?,?)", [(now, json.dumps(e.to_dict())) for e in events])
        return self.end()

    def end(self) -> int:
        return self.db.execute("select coalesce(max(offset), 0) from log").fetchone()[0]

    def read(self, after: int = 0):
        """(offset, arrival time, event) for everything after an offset, in order."""
        for off, at, body in self.db.execute("select offset, arrived, body from log where offset > ? order by offset", (after,)):
            yield off, at, Event.from_dict(json.loads(body))
