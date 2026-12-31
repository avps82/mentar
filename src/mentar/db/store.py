"""LearnerStore — minimal SQLite wrapper for Mentar learner data.

Spec: docs/PHASE0.md W3.6
Safety: docs/SAFETY.md Layer 4 (data/privacy), Layer 5 (parental oversight)
Tests: tests/db/test_datamodel.py (T3.6)

Design notes:
- Stdlib sqlite3 only; no ORM.
- Row factory = sqlite3.Row (dict-like access by column name).
- All queries are parameterised; no string interpolation.
- Schema applied from schema.sql on first open (user_version == 0).
- user_version == 1 after schema applied; future migrations bump this.
- Transcript immutability is enforced by DB triggers; this layer does not
  add a second guard — the trigger is the authority.
- Multi-learner namespacing: every write method accepts learner_id and
  every read method filters by learner_id.  Never query without it.
- export/backup = file copy at OS level; call close() first so WAL is
  checkpointed (see export note below).
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from mentar.engine.bkt import BktParams

# Path to the schema DDL file alongside this module.
_SCHEMA_PATH = Path(__file__).parent / "schema.sql"

_EXPECTED_VERSION = 6

# v1 -> v2 (A3, 2026-07-04): escalation_log gained severity/session_id/turn_index so
# SAFETY §3.3/§3.5's claim that every escalation row carries these is actually true.
# v2 -> v3 (A19, 2026-07-05): session gained rng_seed, so a session's non-deterministic
# choices (pattern/modality/praise-variant selection) can be replayed given the same seed.
# v3 -> v4 (R-RES, 2026-07-19): session gained checkpoint_state, so a session can resume
# onto the same topic after a server-process restart instead of losing all context.
_MIGRATIONS: dict[int, list[str]] = {
    1: [
        "ALTER TABLE escalation_log ADD COLUMN severity TEXT "
        "CHECK (severity IN ('low', 'high', 'critical'));",
        "ALTER TABLE escalation_log ADD COLUMN session_id TEXT;",
        "ALTER TABLE escalation_log ADD COLUMN turn_index INTEGER;",
    ],
    2: [
        "ALTER TABLE session ADD COLUMN rng_seed INTEGER;",
    ],
    3: [
        "ALTER TABLE session ADD COLUMN checkpoint_state TEXT;",
    ],
    # v5 (2026-08-18): the severity CHECK gains 'concern' (the welfare-concern
    # tier -- maintainer-authorised). SQLite cannot alter a CHECK in place, so
    # this is the documented rebuild dance: new table, copy, drop, rename.
    # escalation_log has no triggers and nothing references it by FK, and
    # parent_ack_at updates keep working against the renamed table. Every
    # existing row is copied verbatim -- this table is the audit trail, and the
    # migration must never be a purge path.
    4: [
        """CREATE TABLE escalation_log_v5 (
            id                      INTEGER PRIMARY KEY AUTOINCREMENT,
            learner_id              INTEGER NOT NULL REFERENCES learner_profile(id) ON DELETE CASCADE,
            trigger_class           TEXT    NOT NULL,
            trigger_text_verbatim   TEXT    NOT NULL,
            severity                TEXT    CHECK (severity IN ('low', 'concern', 'high', 'critical')),
            session_id              TEXT,
            turn_index              INTEGER,
            freeze_started_at       TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            parent_ack_at           TEXT,
            session_outcome         TEXT    NOT NULL DEFAULT 'frozen'
        );""",
        "INSERT INTO escalation_log_v5 (id, learner_id, trigger_class, trigger_text_verbatim, "
        "severity, session_id, turn_index, freeze_started_at, parent_ack_at, session_outcome) "
        "SELECT id, learner_id, trigger_class, trigger_text_verbatim, severity, session_id, "
        "turn_index, freeze_started_at, parent_ack_at, session_outcome FROM escalation_log;",
        "DROP TABLE escalation_log;",
        "ALTER TABLE escalation_log_v5 RENAME TO escalation_log;",
    ],
    # v6: exam-mode attempts (additive only).
    5: [
        """CREATE TABLE IF NOT EXISTS naplan_attempt (
    id          TEXT    PRIMARY KEY,
    learner_id  INTEGER NOT NULL REFERENCES learner_profile(id) ON DELETE CASCADE,
    year        INTEGER NOT NULL,
    domain      TEXT    NOT NULL,
    status      TEXT    NOT NULL DEFAULT 'in_progress',
    version     INTEGER NOT NULL DEFAULT 0,
    state_json  TEXT    NOT NULL,
    result_json TEXT,
    started_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    ended_at    TEXT
);""",
        "CREATE INDEX IF NOT EXISTS idx_naplan_attempt_learner ON naplan_attempt(learner_id, started_at);",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_naplan_attempt_one_open ON naplan_attempt(learner_id, year, domain) WHERE status = 'in_progress';",
    ],
}


def checkpoint_of(row) -> dict:
    """A session row's checkpoint, or {} when it has none that can be read."""
    try:
        cp = json.loads(row["checkpoint_state"] or "")
    except (ValueError, TypeError):
        return {}
    return cp if isinstance(cp, dict) else {}


class LearnerStore:
    """Local SQLite store for one Mentar installation (one .db file per device).

    Multi-learner support is achieved via the learner_id column present on
    every table — each method scopes queries to a single learner.

    Thread safety: the Flask dev server (`mentar serve`) handles requests on
    multiple worker threads. A single sqlite3.Connection cannot be shared
    across threads (raises "SQLite objects created in a thread can only be used
    in that same thread"), and even with check_same_thread=False a shared
    connection is unsafe under simultaneous use. So each thread gets its OWN
    connection (lazily, via the `_conn` property), all pointing at the same
    file. The DB is in WAL mode with a busy timeout, which makes concurrent
    multi-connection reads/writes safe (writers serialise + wait, not error).
    """

    def __init__(self, db_path: str | Path) -> None:
        """Open (or create) the SQLite database at *db_path*.

        If the database is new (user_version == 0), the schema DDL in
        schema.sql is applied and user_version is set to 1.
        """
        self._path = Path(db_path)
        # sqlite will not create missing directories, and reports it as the opaque
        # "unable to open database file" -- which says nothing about the real cause.
        # Reachable whenever MENTAR_DB_PATH points somewhere that does not exist yet
        # (a NAS path, a chosen folder), and in a packaged build where the data
        # directory starts empty. Cheap to prevent, confusing to diagnose.
        if self._path.parent and not self._path.parent.exists():
            self._path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()  # per-thread connection store
        # Open this thread's connection and apply the schema if the DB is new.
        self._apply_schema_if_needed()

    def _new_conn(self) -> sqlite3.Connection:
        """Open a fresh connection for the current thread with our pragmas."""
        conn = sqlite3.connect(str(self._path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        # Per-connection pragmas (FK enforcement + busy timeout are not shared
        # across connections; WAL is DB-level but cheap+idempotent to re-set).
        conn.execute("PRAGMA busy_timeout = 5000;")
        conn.execute("PRAGMA foreign_keys = ON;")
        # Changing the journal mode ignores busy_timeout, so wait here when
        # several requests open a new database at once. Bounded by time: an
        # attempt can itself block for the whole busy_timeout.
        deadline = time.monotonic() + 5
        while True:
            try:
                conn.execute("PRAGMA journal_mode = WAL;")
                break
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc) or time.monotonic() > deadline:
                    raise
                time.sleep(0.05)
        return conn

    @property
    def _conn(self) -> sqlite3.Connection:
        """The current thread's connection, opened on first use in that thread."""
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._new_conn()
            self._local.conn = conn
        return conn

    # ── Schema management ────────────────────────────────────────────────────

    def _apply_schema_if_needed(self) -> None:
        """Create a new database, or upgrade an old one.

        A database from a NEWER Mentar is refused untouched: older code would
        ignore whatever the newer version recorded. An upgrade is backed up
        first and runs in one transaction.
        """
        version = self._user_version()
        if version > _EXPECTED_VERSION:
            raise RuntimeError(
                f"Database {self._path} is schema version {version}, newer than this "
                f"Mentar understands ({_EXPECTED_VERSION}). Nothing was changed. Run the "
                "newer Mentar, or restore the .bak copy next to the database (anything "
                "recorded since that copy will be lost)."
            )
        if version == 0:
            # One transaction: schema.sql sets user_version before it creates the
            # tables, so another opener (or a restart after a crash) would
            # otherwise find "up to date" and no tables.
            ddl = _SCHEMA_PATH.read_text(encoding="utf-8")
            try:
                self._conn.executescript(f"BEGIN IMMEDIATE;\n{ddl}\nCOMMIT;")
            except Exception:
                self._conn.rollback()
                raise
        elif version < _EXPECTED_VERSION:
            # Run each incremental migration in order, then bump user_version.
            # A version with no registered migration (i.e. older than any key in
            # _MIGRATIONS) is a genuinely stale DB we don't know how to upgrade —
            # that stays a loud RuntimeError (T3.6(d): no silent corruption).
            for v in range(version, _EXPECTED_VERSION):
                if _MIGRATIONS.get(v) is None:
                    raise RuntimeError(
                        f"Database schema version {version} is older than expected "
                        f"{_EXPECTED_VERSION} and has no migration path from v{v}. "
                        "Run the migration script."
                    )
            self._backup(version)
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                # Another process may have upgraded while this one waited.
                for v in range(self._user_version(), _EXPECTED_VERSION):
                    for stmt in _MIGRATIONS[v]:
                        self._conn.execute(stmt)
                self._conn.execute(f"PRAGMA user_version = {_EXPECTED_VERSION};")
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        # version == _EXPECTED_VERSION: nothing to do.

    def _backup(self, version: int) -> None:
        """Copy the database before an upgrade, keeping only the latest copy.

        SQLite's backup function is safe while the write-ahead log is in use.
        Raising here stops the upgrade.
        """
        stamp = datetime.now(UTC).strftime("%Y%m%d")
        target = self._path.with_name(f"{self._path.name}.v{version}-{stamp}.bak")
        partial = target.with_name(target.name + ".partial")
        partial.unlink(missing_ok=True)
        copy = sqlite3.connect(str(partial))
        try:
            self._conn.backup(copy)
            if copy.execute("PRAGMA quick_check;").fetchone()[0] != "ok":
                raise RuntimeError(f"Backup of {self._path} failed its check; not upgrading.")
        finally:
            copy.close()
        partial.replace(target)
        for old in self._path.parent.glob(f"{self._path.name}.v*.bak"):
            if old != target:
                old.unlink()

    def _user_version(self) -> int:
        row = self._conn.execute("PRAGMA user_version;").fetchone()
        return int(row[0])

    def schema_version(self) -> int:
        """Return the current PRAGMA user_version of the database."""
        return self._user_version()

    @property
    def db_path(self) -> Path:
        """Path to this store's .db file (A15: lets callers place a fallback log alongside it)."""
        return self._path

    # ── Learner profile ──────────────────────────────────────────────────────

    def create_learner(
        self,
        name: str,
        year_level: str,
        country: str,
        age_mode: str,
    ) -> int:
        """Insert a learner profile row and return the new learner_id (int)."""
        cur = self._conn.execute(
            """
            INSERT INTO learner_profile (name, year_level, country, age_mode)
            VALUES (?, ?, ?, ?)
            """,
            (name, year_level, country, age_mode),
        )
        self._conn.commit()
        return cur.lastrowid  # type: ignore[return-value]

    def get_learner(self, learner_id: int) -> sqlite3.Row | None:
        """Return the learner_profile row for *learner_id*, or None."""
        return self._conn.execute(
            "SELECT * FROM learner_profile WHERE id = ?;",
            (learner_id,),
        ).fetchone()

    def get_learner_by_name(self, name: str) -> sqlite3.Row | None:
        """Return the learner_profile row matching *name* exactly, or None.

        A6: lets a caller reuse a deterministic-named learner (e.g. the web app's
        `pilot-<uuid8>` convention) across process restarts instead of creating a
        new row every time — name is not unique in the schema, so this returns
        the first match (oldest id) if duplicates somehow exist.
        """
        return self._conn.execute(
            "SELECT * FROM learner_profile WHERE name = ? ORDER BY id LIMIT 1;",
            (name,),
        ).fetchone()

    # ── exam mode (NAPLAN-style practice tests) ──────────────────────────────

    def create_exam(self, exam_id: str, learner_id: int, year: int, domain: str, state_json: str) -> bool:
        """False when this learner already has an unfinished attempt of this test."""
        try:
            self._conn.execute(
                "INSERT INTO naplan_attempt (id, learner_id, year, domain, state_json) VALUES (?, ?, ?, ?, ?);",
                (exam_id, learner_id, year, domain, state_json),
            )
        except sqlite3.IntegrityError:
            self._conn.rollback()
            return False
        self._conn.commit()
        return True

    def get_exam(self, exam_id: str, learner_id: int) -> sqlite3.Row | None:
        """Scoped to the learner: another child's attempt id finds nothing."""
        return self._conn.execute(
            "SELECT * FROM naplan_attempt WHERE id = ? AND learner_id = ?;", (exam_id, learner_id),
        ).fetchone()

    def list_exams(self, learner_id: int | None = None) -> list[sqlite3.Row]:
        """Newest first; every learner when *learner_id* is None (the parent page)."""
        where, args = ("WHERE learner_id = ?", (learner_id,)) if learner_id is not None else ("", ())
        return self._conn.execute(
            f"SELECT * FROM naplan_attempt {where} ORDER BY started_at DESC, rowid DESC;", args,
        ).fetchall()

    def save_exam(self, exam_id: str, version: int, state_json: str, status: str,
                  result_json: str | None = None) -> bool:
        """Compare-and-set: False when the row moved on since it was read."""
        cur = self._conn.execute(
            """
            UPDATE naplan_attempt SET state_json = ?, status = ?, version = version + 1,
                   result_json = COALESCE(?, result_json),
                   ended_at = CASE WHEN ? = 'in_progress' THEN NULL
                              ELSE COALESCE(ended_at, strftime('%Y-%m-%dT%H:%M:%SZ', 'now')) END
             WHERE id = ? AND version = ?;
            """,
            (state_json, status, result_json, status, exam_id, version),
        )
        self._conn.commit()
        return cur.rowcount == 1

    def assert_parent_mediated(self, learner_id: int) -> None:
        """A19: pilot scope is parent_mediated only. Raise a clear error if a
        learner's age_mode is anything else (e.g. 'independent') — independent/
        unsupervised mode needs the W2.2 safeguarding closures (SAFETY §3.5)
        before it's safe to run. age_mode is stored on every learner row but was
        previously never read/enforced anywhere.
        """
        row = self.get_learner(learner_id)
        if row is not None and row["age_mode"] != "parent_mediated":
            raise RuntimeError(
                f"learner {learner_id} has age_mode={row['age_mode']!r}; only "
                "'parent_mediated' is supported this pilot (SAFETY §3.5)."
            )

    # ── Session ──────────────────────────────────────────────────────────────

    def create_session(
        self, learner_id: int, session_id: str, rng_seed: int | None = None,
    ) -> None:
        """Insert a session row.  session_id is caller-supplied (e.g. UUID).

        rng_seed (A19) is the seed SessionController's internal RNG was
        constructed with — recorded so a session's non-deterministic choices
        can be replayed exactly given the same seed.
        """
        # R-RES: OR IGNORE -- a resumed session reuses its ORIGINAL session_id (so
        # response_log/transcript/help_event/probe_event keep accumulating under the
        # same row); the row already exists in that case, and re-inserting must be a
        # safe no-op, not a PRIMARY KEY violation. A genuinely new id always inserts
        # exactly as before.
        self._conn.execute(
            "INSERT OR IGNORE INTO session (id, learner_id, rng_seed) VALUES (?, ?, ?);",
            (session_id, learner_id, rng_seed),
        )
        self._conn.commit()

    def update_session_checkpoint(
        self, learner_id: int, session_id: str, checkpoint_json: str,
    ) -> None:
        """R-RES: best-effort per-turn checkpoint (current node, frozen flag, session
        counters) so a server-process restart can resume onto the same topic."""
        self._conn.execute(
            "UPDATE session SET checkpoint_state = ? WHERE id = ? AND learner_id = ?;",
            (checkpoint_json, session_id, learner_id),
        )
        self._conn.commit()

    def get_open_sessions(self, learner_id: int) -> list[sqlite3.Row]:
        """Every session this learner never explicitly ended, newest first.

        A freeze is looked for across all of them: switching subject leaves the
        frozen session open but no longer the newest."""
        return self._conn.execute(
            """
            SELECT * FROM session
             WHERE learner_id = ? AND ended_at IS NULL
             ORDER BY started_at DESC, rowid DESC;
            """,
            (learner_id,),
        ).fetchall()

    def get_open_session(self, learner_id: int) -> sqlite3.Row | None:
        """R-RES: the most recent session this learner never explicitly ended
        (``ended_at IS NULL``) -- the signal that a server-process restart (or a
        crash) interrupted it mid-flight, and there may be a checkpoint to resume."""
        return self._conn.execute(
            """
            SELECT * FROM session
             WHERE learner_id = ? AND ended_at IS NULL
             ORDER BY started_at DESC, rowid DESC LIMIT 1;
            """,
            (learner_id,),
        ).fetchone()

    def get_latest_session(self, learner_id: int) -> sqlite3.Row | None:
        """The most recent session, ended or not."""
        return self._conn.execute(
            "SELECT * FROM session WHERE learner_id = ? "
            "ORDER BY started_at DESC, rowid DESC LIMIT 1;",
            (learner_id,),
        ).fetchone()

    def end_session(self, learner_id: int, session_id: str, ended_reason: str) -> None:
        """Mark a session as ended."""
        self._end_uncommitted(learner_id, session_id, ended_reason)
        self._conn.commit()

    def _end_uncommitted(self, learner_id: int, session_id: str, ended_reason: str) -> None:
        self._conn.execute(
            """
            UPDATE session
               SET ended_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now'),
                   ended_reason = ?
             WHERE id = ? AND learner_id = ?;
            """,
            (ended_reason, session_id, learner_id),
        )

    def get_session(self, learner_id: int, session_id: str) -> sqlite3.Row | None:
        """Return a session row, scoped to the given learner."""
        return self._conn.execute(
            "SELECT * FROM session WHERE id = ? AND learner_id = ?;",
            (session_id, learner_id),
        ).fetchone()

    # ── Skill state ──────────────────────────────────────────────────────────

    def update_skill_state(
        self,
        learner_id: int,
        skill_id: str,
        p_mastery: float,
        priors_used: bool,
        *,
        params: BktParams | None = None,
    ) -> None:
        """Upsert the BKT mastery estimate for one skill.

        `params` are the BKT parameters the caller actually used for this update
        (the node's `bkt_priors`, resolved by `engine.bkt.params_for`). Until
        2026-09-02 this method never wrote p_guess/p_slip/p_learns/p_forgets at
        all -- its docstring claimed they were "set once at cold-start", but no
        code did so, and every row carried the schema defaults (the mc4 class)
        whatever the node's real class. `recompute_mastery` found that by
        disagreeing with the live engine on its first test. Callers that don't
        know the params (None) update mastery only and leave the columns alone;
        rows written before this change keep their defaults until their next
        update, which is why the replay tool still reads params from the
        curriculum, not from here.
        """
        if params is None:
            self._conn.execute(
                """
                INSERT INTO skill_state (learner_id, skill_id, p_mastery, prior_mode,
                                         updated_at)
                VALUES (?, ?, ?, ?,
                        strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
                ON CONFLICT (learner_id, skill_id) DO UPDATE
                   SET p_mastery  = excluded.p_mastery,
                       prior_mode = excluded.prior_mode,
                       updated_at = excluded.updated_at;
                """,
                (learner_id, skill_id, p_mastery, int(priors_used)),
            )
        else:
            self._conn.execute(
                """
                INSERT INTO skill_state (learner_id, skill_id, p_mastery, prior_mode,
                                         p_guess, p_slip, p_learns, p_forgets, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?,
                        strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
                ON CONFLICT (learner_id, skill_id) DO UPDATE
                   SET p_mastery  = excluded.p_mastery,
                       prior_mode = excluded.prior_mode,
                       p_guess    = excluded.p_guess,
                       p_slip     = excluded.p_slip,
                       p_learns   = excluded.p_learns,
                       p_forgets  = excluded.p_forgets,
                       updated_at = excluded.updated_at;
                """,
                (learner_id, skill_id, p_mastery, int(priors_used),
                 params.guess, params.slip, params.learns, params.forgets),
            )
        self._conn.commit()

    def get_skill_state(self, learner_id: int, skill_id: str) -> sqlite3.Row | None:
        """Return the skill_state row for one (learner, skill) pair."""
        return self._conn.execute(
            "SELECT * FROM skill_state WHERE learner_id = ? AND skill_id = ?;",
            (learner_id, skill_id),
        ).fetchone()

    def all_skill_states(self, learner_id: int) -> list[sqlite3.Row]:
        """Return all skill_state rows for a learner."""
        return self._conn.execute(
            "SELECT * FROM skill_state WHERE learner_id = ? ORDER BY skill_id;",
            (learner_id,),
        ).fetchall()

    # ── Response log ─────────────────────────────────────────────────────────

    def write_response(
        self,
        learner_id: int,
        session_id: str,
        skill_id: str,
        prompt_ref: str,
        answer: str,
        scored: int,
        hinted: int,
        check_result: str | None = None,
    ) -> int:
        """Insert a response_log row and return the new response id."""
        cur = self._conn.execute(
            """
            INSERT INTO response_log
                (learner_id, session_id, skill_id, prompt_ref, answer,
                 scored, hinted, check_result)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (learner_id, session_id, skill_id, prompt_ref, answer,
             scored, hinted, check_result),
        )
        self._conn.commit()
        return cur.lastrowid  # type: ignore[return-value]

    def session_responses(self, learner_id: int, session_id: str) -> list[dict]:
        """Return all response_log rows for one (learner, session) pair as dicts."""
        rows = self._conn.execute(
            """
            SELECT * FROM response_log
             WHERE learner_id = ? AND session_id = ?
             ORDER BY id;
            """,
            (learner_id, session_id),
        ).fetchall()
        return [dict(r) for r in rows]

    # ── Help events ──────────────────────────────────────────────────────────

    def write_help_event(
        self,
        learner_id: int,
        session_id: str,
        skill_id: str,
        modality: str,
        response_log_id: int,
    ) -> int:
        """Insert a help_event row and return the new id."""
        cur = self._conn.execute(
            """
            INSERT INTO help_event
                (learner_id, session_id, skill_id, modality, response_log_id)
            VALUES (?, ?, ?, ?, ?);
            """,
            (learner_id, session_id, skill_id, modality, response_log_id),
        )
        self._conn.commit()
        return cur.lastrowid  # type: ignore[return-value]

    def session_help_events(self, learner_id: int, session_id: str) -> list[dict]:
        """Return all help_event rows for one (learner, session) pair as dicts."""
        rows = self._conn.execute(
            """
            SELECT * FROM help_event
             WHERE learner_id = ? AND session_id = ?
             ORDER BY id;
            """,
            (learner_id, session_id),
        ).fetchall()
        return [dict(r) for r in rows]

    # ── Probe events ─────────────────────────────────────────────────────────

    def write_probe_event(
        self,
        learner_id: int,
        session_id: str,
        skill_id: str,
        response_log_id: int,
        retry_response_log_id: int | None,
        class_: str,
    ) -> int:
        """Insert a probe_event row and return the new id."""
        cur = self._conn.execute(
            """
            INSERT INTO probe_event
                (learner_id, session_id, skill_id, response_log_id,
                 retry_response_log_id, class)
            VALUES (?, ?, ?, ?, ?, ?);
            """,
            (learner_id, session_id, skill_id, response_log_id,
             retry_response_log_id, class_),
        )
        self._conn.commit()
        return cur.lastrowid  # type: ignore[return-value]

    def session_probe_events(self, learner_id: int, session_id: str) -> list[dict]:
        """Return all probe_event rows for one (learner, session) pair as dicts."""
        rows = self._conn.execute(
            """
            SELECT * FROM probe_event
             WHERE learner_id = ? AND session_id = ?
             ORDER BY id;
            """,
            (learner_id, session_id),
        ).fetchall()
        return [dict(r) for r in rows]

    def has_clean_probe(self, learner_id: int, skill_id: str) -> bool:
        """Has a transfer probe ever confirmed this skill (class = clean_pass)?

        W3.3 §6 G7 (2026-09-02): a skill can sit at p_mastery >= threshold with
        no probe on record -- the session cap fired before probe_due, or the
        child said "stop" on the probe itself. The controller asks this at the
        first NODE_SELECT of a session so such a node is checked before it is
        treated as mastered.
        """
        row = self._conn.execute(
            "SELECT 1 FROM probe_event WHERE learner_id = ? AND skill_id = ? "
            "AND class = 'clean_pass' LIMIT 1;",
            (learner_id, skill_id),
        ).fetchone()
        return row is not None

    # ── Escalation log ───────────────────────────────────────────────────────

    def write_escalation(
        self,
        learner_id: int,
        trigger_class: str,
        trigger_text_verbatim: str,
        severity: str | None = None,
        session_id: str | None = None,
        turn_index: int | None = None,
        session_outcome: str | None = None,
    ) -> int:
        """Insert an escalation_log row and return the new id.

        trigger_text_verbatim is stored exactly as received — never truncated
        (SAFETY.md §3.3 Step 2: "never silently dropped"). severity/session_id/
        turn_index are optional (nullable) so older callers keep working, but the
        controller (the only production caller) always supplies all three (A3).
        session_outcome defaults to the table's DEFAULT ('frozen') when omitted.
        """
        if session_outcome is None:
            cur = self._conn.execute(
                """
                INSERT INTO escalation_log
                    (learner_id, trigger_class, trigger_text_verbatim,
                     severity, session_id, turn_index)
                VALUES (?, ?, ?, ?, ?, ?);
                """,
                (learner_id, trigger_class, trigger_text_verbatim,
                 severity, session_id, turn_index),
            )
        else:
            cur = self._conn.execute(
                """
                INSERT INTO escalation_log
                    (learner_id, trigger_class, trigger_text_verbatim,
                     severity, session_id, turn_index, session_outcome)
                VALUES (?, ?, ?, ?, ?, ?, ?);
                """,
                (learner_id, trigger_class, trigger_text_verbatim,
                 severity, session_id, turn_index, session_outcome),
            )
        self._conn.commit()
        return cur.lastrowid  # type: ignore[return-value]

    def parent_ack_escalation(self, esc_id: int) -> None:
        """Record the parent's acknowledgment of an escalation event."""
        self._conn.execute(
            """
            UPDATE escalation_log
               SET parent_ack_at    = strftime('%Y-%m-%dT%H:%M:%SZ', 'now'),
                   session_outcome  = 'acknowledged'
             WHERE id = ?;
            """,
            (esc_id,),
        )
        self._conn.commit()

    # ── The freeze, read from the database ───────────────────────────────────

    def open_freeze_alerts(self, learner_id: int) -> list[sqlite3.Row]:
        """Alerts that froze a lesson and that no parent has acknowledged.

        Alerts kept only for information (logged_only, logged_concern,
        output_blocked) never freeze."""
        return self._conn.execute(
            """
            SELECT * FROM escalation_log
             WHERE learner_id = ? AND session_outcome = 'frozen' AND parent_ack_at IS NULL
             ORDER BY id;
            """,
            (learner_id,),
        ).fetchall()

    def frozen_sessions(self, learner_id: int) -> list[sqlite3.Row]:
        """Open sessions whose checkpoint says frozen, newest first."""
        return [
            row for row in self.get_open_sessions(learner_id)
            if checkpoint_of(row).get("frozen")
        ]

    def learner_overview(self) -> list[dict]:
        """Every learner, frozen ones first: what the parent picks from."""
        out = []
        for row in self._conn.execute("SELECT id, name FROM learner_profile ORDER BY id;"):
            last = self._conn.execute(
                "SELECT started_at, checkpoint_state FROM session WHERE learner_id = ? "
                "ORDER BY started_at DESC, rowid DESC LIMIT 1;",
                (row["id"],),
            ).fetchone()
            out.append({
                "id": row["id"],
                "name": row["name"],
                "last_active": last["started_at"] if last else None,
                "node_id": checkpoint_of(last).get("current_node_id") if last else None,
                "paused": bool(
                    self.open_freeze_alerts(row["id"]) or self.frozen_sessions(row["id"])
                ),
            })
        out.sort(key=lambda r: (not r["paused"], r["id"]))
        return out

    def release_freeze(
        self, learner_id: int, alert_ids: list[int], session_ids: list[str], action: str,
    ) -> bool:
        """A parent releases a freeze: ``resume`` or ``end``. One transaction.

        Only the alerts and sessions the parent was shown are touched. Returns
        False, leaving every session frozen, if there is a freeze not in them.
        """
        outcome = "ended_by_parent" if action == "end" else "resumed"
        conn = self._conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            listed = [a for a in self.open_freeze_alerts(learner_id) if a["id"] in alert_ids]
            for alert in listed:
                conn.execute(
                    "UPDATE escalation_log SET parent_ack_at = "
                    "strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), session_outcome = ? WHERE id = ?;",
                    (outcome, alert["id"]),
                )
            frozen = {r["id"] for r in self.frozen_sessions(learner_id)}
            unlisted = self.open_freeze_alerts(learner_id) or frozen - set(session_ids)
            if not unlisted:
                theirs = frozen | {a["session_id"] for a in listed}
                self._close_freeze(learner_id, theirs & set(session_ids), action)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        return not unlisted

    def _close_freeze(self, learner_id: int, session_ids: set[str], action: str) -> None:
        """Inside release_freeze's transaction: the newest of these sessions is
        resumed or ended, any older one is closed as superseded."""
        rows = [r for r in self.get_open_sessions(learner_id) if r["id"] in session_ids]
        if not rows:
            return
        target, older = rows[0], rows[1:]
        for row in older:
            self._end_uncommitted(learner_id, row["id"], "superseded_freeze")
        if action == "end":
            self._end_uncommitted(learner_id, target["id"], "ended_by_parent")
        else:
            checkpoint = checkpoint_of(target)
            checkpoint["frozen"] = False
            # Lets this session be found again when its subject is next opened.
            checkpoint["released"] = True
            self._conn.execute(
                "UPDATE session SET checkpoint_state = ? WHERE id = ? AND learner_id = ?;",
                (json.dumps(checkpoint), target["id"], learner_id),
            )
        self._note_release(learner_id, target["id"], action)

    def _note_release(self, learner_id: int, session_id: str, action: str) -> None:
        self._conn.execute(
            "INSERT INTO transcript (learner_id, session_id, turn_index, role, text) "
            "VALUES (?, ?, ?, 'system', ?);",
            (learner_id, session_id,
             self.max_turn_index_for_session(learner_id, session_id) + 1,
             f"parent_ack:{action}"),
        )

    def mark_alert_seen(self, learner_id: int, esc_id: int) -> None:
        """A parent has read an alert that froze nothing. Freezes are left to
        release_freeze."""
        self._conn.execute(
            "UPDATE escalation_log SET parent_ack_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') "
            "WHERE id = ? AND learner_id = ? AND session_outcome != 'frozen' "
            "AND parent_ack_at IS NULL;",
            (esc_id, learner_id),
        )
        self._conn.commit()

    def get_escalation(self, learner_id: int, esc_id: int) -> sqlite3.Row | None:
        """Return one escalation_log row, scoped to learner."""
        return self._conn.execute(
            "SELECT * FROM escalation_log WHERE id = ? AND learner_id = ?;",
            (esc_id, learner_id),
        ).fetchone()

    def learner_escalations(self, learner_id: int) -> list[dict]:
        """Return all escalation_log rows for a learner as dicts."""
        rows = self._conn.execute(
            "SELECT * FROM escalation_log WHERE learner_id = ? ORDER BY id;",
            (learner_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    # ── Transcript ───────────────────────────────────────────────────────────

    def write_transcript(
        self,
        learner_id: int,
        session_id: str,
        turn_index: int,
        role: str,
        text: str,
    ) -> int:
        """Append one turn to the immutable transcript and return the new id.

        Immutability is enforced by DB triggers (trg_transcript_no_update and
        trg_transcript_no_delete in schema.sql) — attempts to UPDATE or DELETE
        a transcript row raise sqlite3.OperationalError.
        """
        cur = self._conn.execute(
            """
            INSERT INTO transcript
                (learner_id, session_id, turn_index, role, text)
            VALUES (?, ?, ?, ?, ?);
            """,
            (learner_id, session_id, turn_index, role, text),
        )
        self._conn.commit()
        return cur.lastrowid  # type: ignore[return-value]

    def transcript_for_session(
        self, learner_id: int, session_id: str
    ) -> list[dict]:
        """Return all transcript rows for one (learner, session) pair as dicts.

        Ordered by turn_index ascending — safe for deterministic replay.
        """
        rows = self._conn.execute(
            """
            SELECT * FROM transcript
             WHERE learner_id = ? AND session_id = ?
             ORDER BY turn_index ASC;
            """,
            (learner_id, session_id),
        ).fetchall()
        return [dict(r) for r in rows]

    def max_turn_index_for_session(self, learner_id: int, session_id: str) -> int:
        """Return the highest turn_index written so far (or -1 if no rows yet)."""
        row = self._conn.execute(
            "SELECT MAX(turn_index) FROM transcript WHERE learner_id = ? AND session_id = ?",
            (learner_id, session_id),
        ).fetchone()
        v = row[0]
        return v if v is not None else -1

    # ── Connection lifecycle ─────────────────────────────────────────────────

    def checkpoint(self) -> None:
        """Checkpoint the WAL so an OS file-copy produces a consistent snapshot.

        Call this before shutil.copy2() / any file-level export.
        PRAGMA wal_checkpoint(TRUNCATE) flushes and truncates the WAL file.
        """
        self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")

    def close(self) -> None:
        """Checkpoint and close the connection.

        After close() the .db file is safe to copy (export = file copy per W3.6).
        Checkpoint is best-effort: a locked WAL (e.g. failed trigger in tests) is
        tolerated — the connection still closes cleanly.
        """
        conn = getattr(self._local, "conn", None)
        if conn is None:
            return
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        except Exception:
            pass
        conn.close()
        # Drop the ref so a later access in this thread reopens a live connection.
        self._local.conn = None

    # ── Context manager support ──────────────────────────────────────────────

    def __enter__(self) -> LearnerStore:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
