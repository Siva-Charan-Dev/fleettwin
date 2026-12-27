"""Append-only, hash-chained record of every decision, with exact replay."""
import hashlib
import json
import sqlite3
import zlib


def canon(x) -> str:
    return json.dumps(x, sort_keys=True, separators=(",", ":"))


class AuditLog:
    def __init__(self, path=":memory:"):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.executescript("""
            create table if not exists decisions(id integer primary key, prev text, hash text, body blob);
            create table if not exists models(version text primary key, body blob);""")

    def __len__(self):
        return self.db.execute("select count(*) from decisions").fetchone()[0]

    def append(self, rec: dict) -> int:
        """The model table and road network are large and rarely change: store them once, by hash."""
        snap = dict(rec["snapshot"])
        blob = canon([snap.pop("eta"), snap.pop("net")])
        snap["model_ref"] = hashlib.sha256(blob.encode()).hexdigest()
        self.db.execute("insert or ignore into models values(?,?)", (snap["model_ref"], zlib.compress(blob.encode())))
        body = canon(dict(rec, snapshot=snap))
        row = self.db.execute("select hash from decisions order by id desc limit 1").fetchone()
        prev = row[0] if row else ""
        h = hashlib.sha256((prev + body).encode()).hexdigest()
        cur = self.db.execute("insert into decisions(prev,hash,body) values(?,?,?)", (prev, h, zlib.compress(body.encode())))
        self.db.commit()
        return cur.lastrowid

    def get(self, i: int) -> dict:
        row = self.db.execute("select body from decisions where id=?", (i,)).fetchone()
        if row is None:
            raise KeyError(i)
        rec = json.loads(zlib.decompress(row[0]))
        ref = rec["snapshot"].pop("model_ref")
        blob = zlib.decompress(self.db.execute("select body from models where version=?", (ref,)).fetchone()[0])
        if hashlib.sha256(blob).hexdigest() != ref:
            raise ValueError(f"model table {ref[:12]} was modified")
        rec["snapshot"]["eta"], rec["snapshot"]["net"] = json.loads(blob)
        return rec

    def verify(self) -> int | None:
        """Id of the first record that breaks the chain, or None if it is intact."""
        prev = ""
        for i, p, h, body in self.db.execute("select id,prev,hash,body from decisions order by id"):
            try:
                text = zlib.decompress(body).decode()
            except zlib.error:
                return i
            if p != prev or hashlib.sha256((prev + text).encode()).hexdigest() != h:
                return i
            prev = h
        return None

    def replay(self, i: int) -> dict:
        """Recompute a decision from its stored inputs and compare the outcome."""
        from .engine import decide
        rec = self.get(i)
        snap = rec["snapshot"]
        snap["plan"] = {int(k): v for k, v in snap["plan"].items()}
        snap["active"] = {int(k): v for k, v in snap["active"].items()}
        new = decide(snap, rec["action"], rec["config"], rec["seed"])
        # Through JSON first: integer truck ids sort differently from the stored strings ("10" < "2").
        same = canon(json.loads(canon(new["candidates"]))) == canon(rec["candidates"]) and new["chosen"] == rec["chosen"]
        return dict(id=i, identical=same, recorded=rec["chosen"], recomputed=new["chosen"])
