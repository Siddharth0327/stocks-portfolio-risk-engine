"""Run a risk report:  python -m risk_engine.report prices.csv weights.csv"""
import argparse

import pandas as pd

from .calc.backtest import count_breaches, kupiec_pvalue, rolling_var
from .data import load_csv
from .calc.metrics import annualized_volatility, max_drawdown
from .calc.returns import portfolio_returns, simple_returns
from .calc.var import historical_cvar, historical_var, parametric_var


def load_weights(path: str) -> pd.Series:
    """CSV with columns 'symbol' and 'weight'."""
    return pd.read_csv(path, index_col="symbol")["weight"]


def build_report(prices: pd.DataFrame, weights: pd.Series,
                 confidence: float = 0.95, window: int = 250) -> dict:
    returns = portfolio_returns(simple_returns(prices), weights)
    report = {
        "observations": len(returns),
        "annualized_volatility": annualized_volatility(returns),
        "max_drawdown": max_drawdown(returns),
        "historical_var": historical_var(returns, confidence),
        "historical_cvar": historical_cvar(returns, confidence),
        "parametric_var": parametric_var(returns, confidence),
        "backtest_days": max(len(returns) - window, 0),
        "breaches": None,
        "expected_breaches": None,
        "kupiec_pvalue": None,
    }
    days = report["backtest_days"]
    if days:
        breaches = count_breaches(returns, rolling_var(returns, window, confidence))
        report["breaches"] = breaches
        report["expected_breaches"] = days * (1 - confidence)
        report["kupiec_pvalue"] = kupiec_pvalue(breaches, days, confidence)
    return report


def format_report(r: dict, confidence: float) -> str:
    c = f"{confidence * 100:g}%"
    lines = [
        f"Daily returns used     {r['observations']}",
        f"Annualized volatility  {r['annualized_volatility']:.2%}",
        f"Max drawdown           {r['max_drawdown']:.2%}",
        f"1-day VaR {c} (hist)   {r['historical_var']:.2%}",
        f"1-day CVaR {c} (hist)  {r['historical_cvar']:.2%}",
        f"1-day VaR {c} (normal) {r['parametric_var']:.2%}",
    ]
    if r["backtest_days"]:
        lines.append(
            f"Backtest               {r['breaches']} breaches in {r['backtest_days']} days "
            f"(expected {r['expected_breaches']:.1f}), Kupiec p = {r['kupiec_pvalue']:.3f}"
        )
    else:
        lines.append("Backtest               skipped: not enough history for the window")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Portfolio risk report")
    parser.add_argument("prices", help="CSV: date plus one column per symbol")
    parser.add_argument("weights", help="CSV: symbol,weight")
    parser.add_argument("--confidence", type=float, default=0.95)
    parser.add_argument("--window", type=int, default=250)
    args = parser.parse_args(argv)
    report = build_report(load_csv(args.prices), load_weights(args.weights),
                          args.confidence, args.window)
    print(format_report(report, args.confidence))


if __name__ == "__main__":
    main()
