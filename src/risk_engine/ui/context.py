"""Where the dashboard gets its data directory and database connection.

The data directory comes from `RISK_DATA_DIR`, exactly as for the worker. The
schema is migrated once per process; each browser session then gets its own
SQLite connection, so two tabs never share an open transaction.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass

import streamlit as st

from ..storage import DataDir, connect, open_db


@dataclass(frozen=True)
class Ctx:
    dir: DataDir
    conn: sqlite3.Connection


@st.cache_resource(show_spinner=False)
def _prepare(root: str) -> DataDir:
    d = DataDir.from_env({"RISK_DATA_DIR": root})
    open_db(d.control_db, d.backups).close()  # runs pending migrations (with a backup) once
    return d


def get_ctx() -> Ctx:
    import os

    root = os.environ.get("RISK_DATA_DIR", "")
    d = _prepare(root)
    key = f"_risk_conn::{d.root}"
    conn = st.session_state.get(key)
    if conn is None:
        conn = connect(d.control_db)
        st.session_state[key] = conn
    return Ctx(d, conn)
