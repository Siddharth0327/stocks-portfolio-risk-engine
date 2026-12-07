import pandas as pd
import pytest

from risk_engine.cli.report import load_csv


def test_load_csv_sorts_by_date(tmp_path):
    f = tmp_path / "p.csv"
    f.write_text("date,A\n2026-01-02,11\n2026-01-01,10\n")
    assert list(load_csv(str(f))["A"]) == [10, 11]


def test_load_csv_rejects_gaps(tmp_path):
    f = tmp_path / "p.csv"
    f.write_text("date,A,B\n2026-01-01,10,\n")
    with pytest.raises(ValueError, match="missing"):
        load_csv(str(f))
