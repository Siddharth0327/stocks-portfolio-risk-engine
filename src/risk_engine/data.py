"""Price loading. Every source returns the same shape:
a DataFrame indexed by date, one column per symbol, holding close prices.
A Groww source can be added later without touching the risk code.
"""
import pandas as pd


def validate_prices(prices: pd.DataFrame) -> pd.DataFrame:
    """Sort by date and reject bad data. Gaps are never silently filled."""
    if prices.empty:
        raise ValueError("no price data")
    if prices.index.has_duplicates:
        raise ValueError("duplicate dates")
    if prices.isna().any().any():
        bad = list(prices.columns[prices.isna().any()])
        raise ValueError(f"missing prices for: {bad}")
    if (prices <= 0).any().any():
        raise ValueError("prices must be positive")
    return prices.sort_index()


def load_csv(path: str) -> pd.DataFrame:
    """CSV with a 'date' column plus one column per symbol."""
    return validate_prices(pd.read_csv(path, parse_dates=["date"], index_col="date"))


def load_yahoo(symbols: list[str], start: str, end: str | None = None) -> pd.DataFrame:
    """NSE symbols take a '.NS' suffix, e.g. 'INFY.NS'. `end` is exclusive."""
    import yfinance as yf

    raw = yf.download(symbols, start=start, end=end, auto_adjust=True, progress=False)
    return validate_prices(raw["Close"].dropna(how="all"))
