import pandas as pd
import pytest

from risk_engine.cli.report import main

PRICES = "date,A,B\n2026-01-01,100,50\n2026-01-02,110,49\n2026-01-05,99,51\n2026-01-06,101,50\n"


def run(tmp_path, capsys, *args):
    (tmp_path / "p.csv").write_text(PRICES)
    (tmp_path / "w.csv").write_text("symbol,weight\nA,0.5\nB,0.5\n")
    main([str(tmp_path / "p.csv"), str(tmp_path / "w.csv"), *args])
    return capsys.readouterr().out


def test_report_with_backtest(tmp_path, capsys):
    assert "in 1 days" in run(tmp_path, capsys, "--window", "2")


def test_report_short_history(tmp_path, capsys):
    assert "skipped" in run(tmp_path, capsys)


def test_missing_return_is_rejected():
    from risk_engine.calc.var import historical_var

    with pytest.raises(ValueError):
        historical_var(pd.Series([0.01, float("nan")]))
