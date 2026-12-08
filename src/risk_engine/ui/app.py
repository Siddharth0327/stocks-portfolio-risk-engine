"""Dashboard entry point: `risk-ui`, or `streamlit run src/risk_engine/ui/app.py`.

Needs `RISK_DATA_DIR`, the same data directory the worker uses.
"""
from __future__ import annotations

import streamlit as st

from risk_engine.storage import DataDirError
from risk_engine.ui import pages
from risk_engine.ui.context import get_ctx


def main() -> None:
    st.set_page_config(page_title="Portfolio risk", layout="wide")
    try:
        get_ctx()
    except DataDirError as err:
        st.error(f"Cannot open the data directory: {err}")
        st.stop()
    nav = st.navigation([
        st.Page(pages.results, title="Results", default=True),
        st.Page(pages.holdings, title="Holdings", url_path="holdings"),
        st.Page(pages.runs, title="Runs", url_path="runs"),
        st.Page(pages.review, title="Review", url_path="review"),
        st.Page(pages.what_if, title="What-if", url_path="what-if"),
        st.Page(pages.settings, title="Settings and health", url_path="settings"),
    ])
    nav.run()


main()
