import json
import sqlite3
from datetime import datetime, timezone


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def record(conn: sqlite3.Connection, actor: str, action: str, subject: str | None = None,
           before: dict | None = None, after: dict | None = None, reason: str | None = None) -> None:
    """Append an audit event. Call inside the caller's transaction."""
    conn.execute(
        "INSERT INTO audit_log(actor,action,subject,before_json,after_json,reason,at) "
        "VALUES (?,?,?,?,?,?,?)",
        (actor, action, subject,
         json.dumps(before, sort_keys=True) if before is not None else None,
         json.dumps(after, sort_keys=True) if after is not None else None,
         reason, utcnow()))
