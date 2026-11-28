"""Références de répétition écrites dans la transaction de la mutation."""

import hashlib
import json
from dataclasses import dataclass
from typing import Annotated

from fastapi import Header, HTTPException

from .store import one

MutationKey = Annotated[str | None, Header(alias="Idempotency-Key", pattern=r"^[A-Za-z0-9._-]{8,128}$",
                                          description="Clé stable à réutiliser après une perte de réponse.")]


@dataclass(frozen=True)
class Mutation:
    key: str | None
    fingerprint: str
    result_kind: str

    @classmethod
    def for_request(cls, key, scope, payload, result_kind):
        if key is None:
            return cls(None, "", result_kind)
        canonical = json.dumps([scope, payload], ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        return cls(hashlib.sha256(key.encode()).hexdigest(),
                   hashlib.sha256(canonical.encode()).hexdigest(), result_kind)

    def replay(self, conn):
        if self.key is None:
            return None
        row = conn.execute("SELECT fingerprint,result_id FROM mutation_receipt WHERE key_hash=?", (self.key,)).fetchone()
        if row is None:
            return None
        if row["fingerprint"] != self.fingerprint:
            raise HTTPException(409, "Cette clé d’idempotence désigne une autre opération ou un contenu différent.")
        if row["result_id"] is None:
            raise HTTPException(410, "Le résultat de cette opération a été supprimé.")
        return row["result_id"]

    def record(self, conn, identifier):
        if self.key is not None:
            conn.execute("INSERT INTO mutation_receipt VALUES (?,?,?,?)",
                         (self.key, self.fingerprint, self.result_kind, identifier))


def replay_job(conn, mutation):
    from .jobs import job_public

    identifier = mutation.replay(conn)
    return job_public(one(conn, "SELECT * FROM job WHERE id=?", (identifier,))) if identifier is not None else None


def replay_many(conn, mutation):
    if mutation.replay(conn) is None:
        return None
    identifiers = [row[0] for row in conn.execute("""SELECT object_id FROM mutation_batch_item
        WHERE key_hash=? ORDER BY position""", (mutation.key,))]
    if None in identifiers:
        raise HTTPException(410, "Ce lot contient un résultat supprimé. Aucun traitement n’a été répété.")
    return identifiers


def record_many(conn, mutation, items):
    if mutation.key is not None:
        mutation.record(conn, len(items))
        conn.executemany("INSERT INTO mutation_batch_item VALUES (?,?,?)",
                         [(mutation.key, position, item["id"]) for position, item in enumerate(items)])


def replay_batch(conn, mutation):
    from .jobs import job_public

    identifiers = replay_many(conn, mutation)
    return {"jobs": [job_public(one(conn, "SELECT * FROM job WHERE id=?", (identifier,)))
                     for identifier in identifiers]} if identifiers is not None else None


def record_batch(conn, mutation, jobs):
    record_many(conn, mutation, jobs)
