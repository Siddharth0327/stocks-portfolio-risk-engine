from pathlib import Path

import pandas as pd
import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def fixtures():
    return FIXTURES


@pytest.fixture
def csv_downloader():
    def dl(symbol, start, end):
        f = FIXTURES / f"yahoo_{symbol}.csv"
        if not f.exists():
            return pd.DataFrame()
        return pd.read_csv(f, parse_dates=["Date"], index_col="Date")
    return dl
