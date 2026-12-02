"""First quality rules. Thresholds come from settings; defaults match the design."""
import pandas as pd

from risk_engine.domain.types import Severity

from .findings import CheckContext, Finding

DEFAULTS = {"max_daily_move": 0.20, "mismatch_tolerance": 0.005, "stale_sessions": 5}


def _s(ctx: CheckContext, key: str):
    return ctx.settings.get(key, DEFAULTS[key])


class NonPositivePrice:
    rule_id, version = "non_positive_price", 1

    def evaluate(self, ctx: CheckContext) -> list[Finding]:
        bad = ctx.prices[(ctx.prices["close_source"] <= 0) | (ctx.prices["close_adj"] <= 0)]
        return [Finding(self.rule_id, self.version, Severity.BLOCK, r.symbol, r.trade_date,
                        {"close_source": r.close_source, "close_adj": r.close_adj})
                for r in bad.itertuples()]


class DuplicateKey:
    rule_id, version = "duplicate_key", 1

    def evaluate(self, ctx: CheckContext) -> list[Finding]:
        dup = ctx.prices[ctx.prices.duplicated(["symbol", "trade_date", "source"], keep=False)]
        return [Finding(self.rule_id, self.version, Severity.BLOCK, s, d, {})
                for s, d in dup[["symbol", "trade_date"]].drop_duplicates().itertuples(index=False)]


class MissingLatestPrice:
    """A stock lacking prices for an expected session. Held stocks block; others warn."""
    rule_id, version = "missing_price", 1

    def evaluate(self, ctx: CheckContext) -> list[Finding]:
        out = []
        have = ctx.prices.groupby("symbol")["trade_date"].agg(set)
        for symbol in sorted(set(ctx.prices["symbol"]) | ctx.held_symbols):
            present = have.get(symbol, set())
            for d in ctx.expected_dates:
                if d not in present:
                    sev = Severity.BLOCK if symbol in ctx.held_symbols else Severity.WARN
                    out.append(Finding(self.rule_id, self.version, sev, symbol, d))
        return out


class UnexplainedMove:
    """Daily move above the threshold on adjusted close with no split/bonus that day."""
    rule_id, version = "unexplained_move", 1

    def evaluate(self, ctx: CheckContext) -> list[Finding]:
        limit, out = _s(ctx, "max_daily_move"), []
        explained = set(zip(ctx.actions.loc[ctx.actions["type"] == "split", "symbol"],
                            ctx.actions.loc[ctx.actions["type"] == "split", "ex_date"]))
        for symbol, g in ctx.prices.sort_values("trade_date").groupby("symbol"):
            move = g["close_adj"].pct_change()
            for d, m in zip(g["trade_date"], move):
                if pd.notna(m) and abs(m) > limit and (symbol, d) not in explained:
                    out.append(Finding(self.rule_id, self.version, Severity.HOLD, symbol, d,
                                       {"move": round(float(m), 6)}))
        return out


class UnchangedPrice:
    rule_id, version = "unchanged_price", 1

    def evaluate(self, ctx: CheckContext) -> list[Finding]:
        n, out = int(_s(ctx, "stale_sessions")), []
        for symbol, g in ctx.prices.sort_values("trade_date").groupby("symbol"):
            run = g["close_source"].ne(g["close_source"].shift()).cumsum()
            for _, block in g.groupby(run):
                if len(block) >= n:
                    out.append(Finding(self.rule_id, self.version, Severity.WARN, symbol,
                                       block["trade_date"].iloc[-1],
                                       {"sessions": len(block), "close": float(block["close_source"].iloc[0])}))
        return out


class SourceMismatch:
    """Primary vs reference market close, after undoing later splits in the primary.

    Yahoo may restate old closes for splits; bhavcopy does not. For a given trade date the
    primary close is multiplied back by every split ratio with ex_date AFTER that date.
    Dividend-adjusted values are never compared. Reference missing -> HOLD (not cross-checked).
    """
    rule_id, version = "source_mismatch", 1

    def evaluate(self, ctx: CheckContext) -> list[Finding]:
        tol, out = _s(ctx, "mismatch_tolerance"), []
        if ctx.reference is None:
            return [Finding("not_cross_checked", 1, Severity.HOLD, s, d,
                            message="reference source unavailable")
                    for s in sorted(ctx.held_symbols) for d in ctx.expected_dates]
        splits = ctx.actions[ctx.actions["type"] == "split"]
        ref = ctx.reference.set_index(["symbol", "trade_date"])["close_source"]
        for r in ctx.prices.itertuples():
            if r.symbol not in ctx.held_symbols or r.trade_date not in ctx.expected_dates:
                continue
            key = (r.symbol, r.trade_date)
            if key not in ref.index:
                out.append(Finding("reference_missing", 1, Severity.HOLD, r.symbol, r.trade_date))
                continue
            later = splits[(splits["symbol"] == r.symbol) & (splits["ex_date"] > r.trade_date)]
            factor = float(later["ratio"].prod()) if len(later) else 1.0
            restored = r.close_source * factor
            diff = abs(restored - ref[key]) / ref[key]
            if diff > tol:
                out.append(Finding(self.rule_id, self.version, Severity.HOLD, r.symbol, r.trade_date,
                                   {"primary": r.close_source, "reference": float(ref[key]),
                                    "factor": factor, "relative_diff": round(float(diff), 6)}))
        return out


ALL_RULES = [NonPositivePrice(), DuplicateKey(), MissingLatestPrice(), UnexplainedMove(),
             UnchangedPrice(), SourceMismatch()]


def run_rules(ctx: CheckContext, rules=None) -> list[Finding]:
    return [f for r in (rules or ALL_RULES) for f in r.evaluate(ctx)]
