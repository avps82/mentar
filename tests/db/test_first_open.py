"""A second request must never see a half-made database.

The web app opens stores from several request threads. schema.sql sets
user_version before it creates the tables, so without one transaction around it
a second opener saw "up to date", skipped creation and found no tables. That
was the intermittent "no such table: learner_profile" in the test suite.
"""

from __future__ import annotations

import sqlite3
import threading
import time

import pytest

from mentar.db import store as store_mod
from mentar.db.store import LearnerStore


def _state(path) -> tuple[int, bool]:
    """What another connection sees: (user_version, tables all there)."""
    conn = sqlite3.connect(str(path))
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        return version, {"learner_profile", "transcript", "escalation_log"} <= names
    finally:
        conn.close()


def test_another_opener_never_sees_a_half_made_database(tmp_path, monkeypatch):
    path, seen = tmp_path / "new.db", []
    real = LearnerStore._new_conn

    def watched(self):
        conn = real(self)
        conn.set_trace_callback(lambda sql: seen.append(_state(path)) if "CREATE" in sql else None)
        return conn

    monkeypatch.setattr(LearnerStore, "_new_conn", watched)
    LearnerStore(path)
    assert seen, "the check never ran"
    assert not [s for s in seen if s[0] and not s[1]]
    assert _state(path) == (store_mod._EXPECTED_VERSION, True)


def test_a_creation_that_fails_partway_leaves_nothing_marked_done(tmp_path, monkeypatch):
    path = tmp_path / "new.db"
    broken = tmp_path / "schema.sql"
    broken.write_text(store_mod._SCHEMA_PATH.read_text(encoding="utf-8") + "\nNOT SQL;\n", encoding="utf-8")
    real = store_mod._SCHEMA_PATH
    monkeypatch.setattr(store_mod, "_SCHEMA_PATH", broken)
    with pytest.raises(sqlite3.OperationalError):
        LearnerStore(path)
    assert _state(path) == (0, False)
    monkeypatch.setattr(store_mod, "_SCHEMA_PATH", real)
    LearnerStore(path)
    assert _state(path) == (store_mod._EXPECTED_VERSION, True)


def test_many_opening_a_new_database_at_once_all_succeed(tmp_path):
    failures = []
    for round_ in range(40):
        path, start = tmp_path / f"{round_}.db", threading.Barrier(8)

        def open_and_read(path=path, start=start):
            start.wait()
            try:
                LearnerStore(path).get_learner_by_name("x")
            except Exception as exc:  # noqa: BLE001 -- collected and reported
                failures.append(repr(exc))

        threads = [threading.Thread(target=open_and_read) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
    assert not failures, failures[:3]


def test_a_database_held_by_something_else_is_given_up_on_quickly(tmp_path):
    path = tmp_path / "held.db"
    holder = sqlite3.connect(str(path))
    holder.execute("BEGIN EXCLUSIVE")
    try:
        started = time.monotonic()
        with pytest.raises(sqlite3.OperationalError):
            LearnerStore(path)
        assert time.monotonic() - started < 12
    finally:
        holder.close()
