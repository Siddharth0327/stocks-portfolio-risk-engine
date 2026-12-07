"""risk-ui: start the Streamlit app bound to localhost.

    risk-ui [--port 8501] [-- extra streamlit args]
"""
from __future__ import annotations

import os
import sys
from importlib import util
from pathlib import Path

from . import common


def app_path() -> Path:
    return Path(__file__).resolve().parent.parent / "ui" / "app.py"


def main(argv: list[str] | None = None) -> int:
    p = common.base_parser("risk-ui", "Start the risk engine web UI (Streamlit, localhost only).")
    p.add_argument("--port", type=int, default=8501)
    p.add_argument("extra", nargs="*", help="further arguments passed to streamlit")
    args = p.parse_args(argv)

    def go() -> int:
        d = common.data_dir(args)  # fail fast on a missing or unusable RISK_DATA_DIR
        app = app_path()
        if not app.exists():
            raise common.CliError(f"the UI is not built yet ({app} is missing)")
        if util.find_spec("streamlit") is None:
            raise common.CliError('the UI needs streamlit: pip install -e ".[ui]"', common.EXIT_USAGE)
        os.environ["RISK_DATA_DIR"] = str(d.root)
        cmd = [sys.executable, "-m", "streamlit", "run", str(app), "--server.address=127.0.0.1",
               f"--server.port={args.port}", "--browser.gatherUsageStats=false", *args.extra]
        os.execv(sys.executable, cmd)
        return common.EXIT_OK  # pragma: no cover - execv does not return

    return common.run_main(go)


if __name__ == "__main__":
    sys.exit(main())
