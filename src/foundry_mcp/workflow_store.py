"""Durable PostgreSQL checkpoints; no campaign bodies or automatic replay."""

import json
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg.conninfo import conninfo_to_dict

# Database-local advisory lock namespace; separate writer, schema and key locks.
LOCK_NAMESPACE = 0x4D435057


class WorkflowStore:
    """A dedicated MCP database on the existing PostgreSQL cluster."""

    def __init__(self, dsn: str):
        self._dsn = dsn
        self._writer: psycopg.Connection[Any] | None = None
        with self.connect() as db:
            db.execute("SELECT pg_advisory_xact_lock(%s, 1)", (LOCK_NAMESPACE,))
            db.execute(
                "CREATE TABLE IF NOT EXISTS metadata (singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK(singleton), version INTEGER NOT NULL)"
            )
            db.execute("INSERT INTO metadata VALUES (TRUE, 1) ON CONFLICT DO NOTHING")
            row = db.execute("SELECT version FROM metadata WHERE singleton").fetchone()
            if row is None or row[0] != 1:
                raise ValueError("Unsupported workflow ledger schema")
            db.execute("""CREATE TABLE IF NOT EXISTS operations (
                id TEXT PRIMARY KEY, scope TEXT NOT NULL, key TEXT NOT NULL,
                request_hash TEXT NOT NULL, plan_hash TEXT NOT NULL,
                status TEXT NOT NULL, steps TEXT NOT NULL, updated DOUBLE PRECISION NOT NULL,
                UNIQUE(scope, key))""")
            db.execute("""CREATE TABLE IF NOT EXISTS events (
                id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                operation_id TEXT NOT NULL REFERENCES operations(id),
                event TEXT NOT NULL, step INTEGER, created DOUBLE PRECISION NOT NULL)""")
            db.execute(
                "CREATE TABLE IF NOT EXISTS plans (operation_id TEXT PRIMARY KEY REFERENCES operations(id), body TEXT NOT NULL)"
            )

    def _open(self) -> psycopg.Connection[Any]:
        inherited = str(conninfo_to_dict(self._dsn).get("options") or "")
        return psycopg.connect(
            self._dsn,
            autocommit=True,
            connect_timeout=5,
            options=inherited
            + " -c statement_timeout=5000 -c lock_timeout=2000 -c synchronous_commit=on",
            application_name="foundry-mcp-workflows",
        )

    @contextmanager
    def connect(self) -> Iterator[psycopg.Connection[Any]]:
        # During execution use the lock-owning session. Never reconnect a lost writer.
        if self._writer is not None:
            with self._writer.transaction():
                yield self._writer
        else:
            with self._open() as db, db.transaction():
                yield db

    @contextmanager
    def exclusive(self) -> Iterator[None]:
        if self._writer is not None:
            raise ValueError("Workflow lock is already held")
        with self._open() as db:
            acquired = db.execute(
                "SELECT pg_try_advisory_lock(%s, 0)", (LOCK_NAMESPACE,)
            ).fetchone()
            if acquired is None or not acquired[0]:
                raise ValueError("Another workflow is active; inspect status")
            self._writer = db
            try:
                yield
            finally:
                self._writer = None
                # Session close releases the lock, including on connection failure.

    def begin(
        self, scope: str, key: str, request_hash: str, plan_hash: str
    ) -> dict[str, Any]:
        with self.connect() as db:
            db.execute("SELECT pg_advisory_xact_lock(%s, 2)", (LOCK_NAMESPACE,))
            row = db.execute(
                "SELECT id, request_hash FROM operations WHERE scope=%s AND key=%s",
                (scope, key),
            ).fetchone()
            if row:
                if row[1] != request_hash:
                    raise ValueError(
                        "Idempotency key already belongs to a different request"
                    )
                operation_id = row[0]
            else:
                count = db.execute("SELECT count(*) FROM operations").fetchone()
                if count is None or count[0] >= 10000:
                    raise ValueError(
                        "Workflow ledger is full (10000 operations); remove old operations before retrying"
                    )
                operation_id = str(uuid.uuid4())
                db.execute(
                    "INSERT INTO operations VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                    (
                        operation_id,
                        scope,
                        key,
                        request_hash,
                        plan_hash,
                        "planned",
                        "[]",
                        time.time(),
                    ),
                )
                db.execute(
                    "INSERT INTO events(operation_id,event,created) VALUES (%s,%s,%s)",
                    (operation_id, "planned", time.time()),
                )
        return self.get(operation_id, scope)

    def get(self, operation_id: str, scope: str) -> dict[str, Any]:
        with self.connect() as db:
            row = db.execute(
                "SELECT id,key,request_hash,plan_hash,status,steps,updated FROM operations WHERE id=%s AND scope=%s",
                (operation_id, scope),
            ).fetchone()
        if row is None:
            raise ValueError("Operation absent from selected world/client")
        return dict(
            zip(
                (
                    "operation_id",
                    "idempotency_key",
                    "request_sha256",
                    "plan_sha256",
                    "status",
                    "steps",
                    "updated",
                ),
                (*row[:5], json.loads(row[5]), row[6]),
                strict=True,
            )
        )

    def save(
        self, operation: dict[str, Any], event: str, step: int | None = None
    ) -> None:
        with self.connect() as db:
            changed = db.execute(
                "UPDATE operations SET status=%s,steps=%s,updated=%s WHERE id=%s",
                (
                    operation["status"],
                    json.dumps(operation["steps"]),
                    time.time(),
                    operation["operation_id"],
                ),
            )
            if changed.rowcount != 1:
                raise ValueError("Workflow checkpoint target absent")
            db.execute(
                "INSERT INTO events(operation_id,event,step,created) VALUES (%s,%s,%s,%s)",
                (operation["operation_id"], event, step, time.time()),
            )

    def plan(self, operation_id: str) -> dict[str, Any]:
        with self.connect() as db:
            row = db.execute(
                "SELECT body FROM plans WHERE operation_id=%s", (operation_id,)
            ).fetchone()
        return json.loads(row[0]) if row else {}

    def save_plan(self, operation_id: str, plan: dict[str, Any]) -> None:
        with self.connect() as db:
            db.execute(
                "INSERT INTO plans VALUES (%s,%s) ON CONFLICT(operation_id) DO UPDATE SET body=EXCLUDED.body",
                (operation_id, json.dumps(plan)),
            )

    def counts(self) -> dict[str, int]:
        with self.connect() as db:
            return dict(
                db.execute("SELECT status,count(*) FROM operations GROUP BY status")
            )

    def ready(self) -> bool:
        with self.connect() as db:
            row = db.execute("SELECT version FROM metadata WHERE singleton").fetchone()
            return row is not None and row[0] == 1
