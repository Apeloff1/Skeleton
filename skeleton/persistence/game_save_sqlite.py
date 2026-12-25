"""SQLite/WAL durable adapter for the GF-B game save plane.

Extend-only: a new adapter module. It does not modify
``skeleton.persistence.core`` (Internal Systems) or the frozen
``skeleton.persist`` shims (#4122). It backs the in-memory ports from
:mod:`skeleton.kernel.game_save_plane` with one SQLite file:

- :class:`SqliteCheckpointStore` — a :class:`CheckpointStore` whose saves
  are written through to SQLite (sealed JSON rows, WAL journal) and
  reloaded on open. Retention prunes rows beyond ``retain``. Seals are
  re-verified on load and on restore, so tampered rows are skipped.
- :class:`SqliteReplayJournal` — a :class:`ReplayJournal` whose frames
  are persisted per stream with the same idempotent/conflict semantics.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections import deque
from contextlib import contextmanager
from typing import Any, Callable, Mapping, Optional

from skeleton.kernel.checkpoint import Checkpoint, CheckpointCorruptError, CheckpointStore
from skeleton.kernel.game_save_plane import (
    GameSavePlane, ReplayConflictError, ReplayJournal, SavePlaneError, content_digest,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS gf_save_checkpoints (
    component TEXT NOT NULL,
    sequence  INTEGER NOT NULL,
    body      TEXT NOT NULL,
    PRIMARY KEY (component, sequence)
);
CREATE TABLE IF NOT EXISTS gf_replay_frames (
    stream TEXT NOT NULL,
    frame  INTEGER NOT NULL,
    digest TEXT NOT NULL,
    event  TEXT NOT NULL,
    PRIMARY KEY (stream, frame)
);
"""


def open_game_save_db(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    try:
        if path != ":memory:":
            conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=FULL")
        conn.executescript(_SCHEMA)
        return conn
    except BaseException:
        conn.close()
        raise


@contextmanager
def game_save_transaction(conn: sqlite3.Connection, project_prefix: str, *, write: bool):
    """Hold one snapshot for the whole operation, including batch admission.

    The caller serializes use of this connection. BEGIN IMMEDIATE additionally
    serializes writers in other processes before they load retained state.
    """
    if not project_prefix.endswith("/"):
        raise ValueError("expected a delimited project prefix")
    with conn:
        conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield
        if write:
            # '/' is immediately followed by '0' under SQLite BINARY order.
            # Use exact index ranges, never LIKE on user or tenant names.
            upper = project_prefix[:-1] + "0"
            tag = GameSavePlane.COMPONENT_PREFIX
            slots, saved = conn.execute(
                "SELECT count(DISTINCT component), coalesce(sum(length(CAST(body AS BLOB))),0) "
                "FROM gf_save_checkpoints WHERE component >= ? AND component < ?",
                (tag + project_prefix, tag + upper),
            ).fetchone()
            streams, recorded = conn.execute(
                "SELECT count(DISTINCT stream), coalesce(sum(length(CAST(event AS BLOB))),0) "
                "FROM gf_replay_frames WHERE stream >= ? AND stream < ?",
                (project_prefix, upper),
            ).fetchone()
            if max(slots, streams) > 64 or saved + recorded > 64 * 1024 * 1024:
                raise SavePlaneError("project save capacity exceeded")


class SqliteCheckpointStore(CheckpointStore):
    def __init__(self, conn: sqlite3.Connection, *, retain: int = 8,
                 clock: Optional[Callable[[], float]] = None,
                 component: Optional[str] = None) -> None:
        super().__init__(retain=retain, clock=clock)
        self._conn = conn
        self._lock = threading.Lock()
        self._load(component)

    def _load(self, selected: Optional[str] = None) -> None:
        # Loading a game slot must not materialize other projects' private rows.
        if selected is None:
            rows = self._conn.execute(
                "SELECT component, sequence, body FROM gf_save_checkpoints ORDER BY component, sequence")
        else:
            rows = self._conn.execute(
                "SELECT component, sequence, body FROM gf_save_checkpoints "
                "WHERE component=? ORDER BY sequence", (selected,))
            self._stores.pop(selected, None)
            self._high_seq.pop(selected, None)
        for component, sequence, body in rows:
            data = json.loads(body)
            if data["component"] != component or data["sequence"] != sequence:
                raise CheckpointCorruptError("checkpoint does not match its stored identity")
            ckpt = Checkpoint(component=component, sequence=sequence,
                              state=dict(data["state"]),
                              taken_at=float(data["taken_at"]),
                              seal=data["seal"])
            store = self._stores.setdefault(component, deque(maxlen=self.retain))
            store.append(ckpt)  # restore() walks past invalid seals
            self._high_seq[component] = sequence

    def save(self, component: str, sequence: int,
             state: Mapping[str, Any]) -> Checkpoint:
        with self._lock:
            # Use a savepoint so a request may roll back its quota check too.
            self._conn.execute("SAVEPOINT gf_checkpoint")
            try:
                self._load(component)
                ckpt = super().save(component, sequence, dict(state))
                body = json.dumps(ckpt.to_dict(), sort_keys=True, default=str, allow_nan=False)
                self._conn.execute(
                    "INSERT INTO gf_save_checkpoints VALUES (?,?,?)",
                    (component, sequence, body))
                kept = [c.sequence for c in self._stores[component]]
                self._conn.execute(
                    "DELETE FROM gf_save_checkpoints WHERE component=? AND "
                    f"sequence NOT IN ({','.join('?' * len(kept))})",
                    (component, *kept))
                self._conn.execute("RELEASE gf_checkpoint")
            except BaseException:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK TO gf_checkpoint")
                    self._conn.execute("RELEASE gf_checkpoint")
                self._load(component)
                raise
            return ckpt


def check_replay_capacity(conn: sqlite3.Connection, stream: str) -> None:
    count, size = conn.execute(
        "SELECT count(*), coalesce(sum(length(CAST(event AS BLOB))),0) "
        "FROM gf_replay_frames WHERE stream=?", (stream,)
    ).fetchone()
    if count > 65536 or size > 16 * 1024 * 1024:
        raise SavePlaneError("replay stream capacity exceeded")


class SqliteReplayJournal(ReplayJournal):
    def __init__(self, conn: sqlite3.Connection, stream: str, *,
                 context_window: int = 64) -> None:
        super().__init__(context_window=context_window)
        self._conn = conn
        self.stream = stream
        for frame, digest, event in conn.execute(
                "SELECT frame, digest, event FROM gf_replay_frames WHERE stream=? "
                "ORDER BY frame", (stream,)):
            ev = json.loads(event)
            if content_digest(ev) != digest:
                raise CheckpointCorruptError("replay frame digest mismatch",
                                             context={"stream": stream,
                                                      "frame": frame})
            self._frames[int(frame)] = (digest, ev)

    def append(self, frame: int, event: Mapping[str, Any]) -> str:
        known = frame in self._frames
        digest = super().append(frame, event)
        if not known:
            try:
                inserted = self._conn.execute(
                    "INSERT INTO gf_replay_frames VALUES (?,?,?,?) "
                    "ON CONFLICT(stream,frame) DO NOTHING",
                    (self.stream, frame, digest,
                     json.dumps(dict(event), sort_keys=True, default=str, allow_nan=False)))
                if not inserted.rowcount:
                    prior = self._conn.execute(
                        "SELECT digest FROM gf_replay_frames WHERE stream=? AND frame=?",
                        (self.stream, frame),
                    ).fetchone()
                    if prior != (digest,):
                        raise ReplayConflictError("frame already recorded with different event")
            except BaseException:
                self._frames.pop(frame)
                raise
        return digest


__all__ = ["open_game_save_db", "SqliteCheckpointStore", "SqliteReplayJournal",
           "game_save_transaction", "check_replay_capacity"]
