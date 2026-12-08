"""Streamlit pages. Each page reads through `services.queries` and writes through
`services.commands`; none of them touches SQL or the pipeline directly.

Every write passes the version the user was looking at, so a change made in
another tab (or by the worker) is reported instead of silently overwritten.
"""
from __future__ import annotations

import time

import pandas as pd
import streamlit as st

from ..domain.errors import RiskEngineError, StaleVersion, ValidationFailed
from ..services import commands, queries
from . import view
from .context import Ctx, get_ctx

PCT = st.column_config.NumberColumn(format="%.2f%%")
ACTIVE_RUN_POLL_SECONDS = 2


def _pct_frame(df: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
    out = df.copy()
    for c in cols:
        out[c] = out[c].astype("float64") * 100
    return out


def _report(err: Exception) -> None:
    if isinstance(err, StaleVersion):
        st.warning(f"Someone changed this since you opened it: {err}. Reload the page and try again.")
    else:
        st.error(str(err))


def _flash() -> None:
    msg = st.session_state.pop("_flash", None)
    if msg:
        st.success(msg)


def _done(msg: str) -> None:
    st.session_state["_flash"] = msg
    st.rerun()


def _pick_portfolio(ctx: Ctx, key: str, label: str = "Portfolio") -> dict | None:
    ports = queries.portfolios(ctx.conn)
    if not ports:
        return None
    names = {p["name"]: p for p in ports}
    chosen = st.selectbox(label, list(names), key=key)
    return names[chosen]


def _growth_chart(df: pd.DataFrame) -> None:
    import altair as alt

    if df.empty:
        st.caption("No return history in this result.")
        return
    data = df.reset_index(names="date")
    chart = (alt.Chart(data).mark_line(strokeWidth=2)
             .encode(x=alt.X("date:T", title=None),
                     y=alt.Y("Growth of 1:Q", scale=alt.Scale(zero=False), title="Growth of 1"),
                     tooltip=[alt.Tooltip("date:T"), alt.Tooltip("Growth of 1:Q", format=".3f")]))
    st.altair_chart(chart, width="stretch")


# ---- Results -----------------------------------------------------------------------
def results() -> None:
    ctx = get_ctx()
    st.title("Results")
    _flash()
    ports = queries.portfolios(ctx.conn)
    if not ports:
        st.info("No portfolios yet. Add one on the Holdings page, then run the pipeline from Runs.")
        return
    symbols = queries.instrument_symbols(ctx.conn)
    p = _pick_portfolio(ctx, "results_portfolio")
    assert p is not None
    state = view.STATE_LABELS.get(p["latest_state"], p["latest_state"])
    if p["latest_state"] not in (None, "published"):
        reasons = "; ".join(r.get("reason") or r.get("rule") or str(r) for r in p["latest_reasons"])
        st.warning(f"Latest run: {state}." + (f" {reasons}" if reasons else "") + " The figures below are the last published ones.")

    body = queries.published_result(ctx.conn, ctx.dir, p["portfolio_id"])
    if body is None:
        st.info("Nothing published for this portfolio yet.")
        return
    meta, pub = body["meta"], body["publication"]
    rollback_note = " · **rollback**" if pub.get("action") == "rollback" else ""
    st.caption(f"As of **{meta['as_of_date']}** · run `{pub['run_id']}` · published {pub['published_at'][:16]} UTC "
               f"by {pub.get('actor') or 'system'}{rollback_note} · {meta.get('history_sessions')} sessions of history")
    if pub.get("action") == "rollback":
        st.info("This portfolio is showing an earlier result after a rollback. Holdings may have changed since.")

    tiles = view.headline(body["risk"])
    cols = st.columns(len(tiles) + 1)
    cols[0].metric("Portfolio value", f"₹{body['portfolio_value']:,.0f}")
    for col, t in zip(cols[1:], tiles, strict=True):
        loss = None if t["metric"].startswith("vol") else f"{view.money(t['value'], body['portfolio_value'])} loss"
        col.metric(t["label"], f"{t['value']:.2%}", loss, delta_color="off", delta_arrow="off", help=t["help"])

    left, right = st.columns([3, 2])
    with left:
        st.subheader("Portfolio growth, last 260 sessions")
        _growth_chart(view.cumulative_series(body.get("series_tail", {})))
    with right:
        st.subheader("Weights")
        w = view.weights_frame(body["weights"], symbols)
        st.dataframe(_pct_frame(w, ["weight"]), hide_index=True, width="stretch",
                     column_config={"weight": PCT})

    st.subheader("All risk measures")
    st.dataframe(_pct_frame(view.risk_table(body["risk"]), ["Value"]), hide_index=True, width="stretch",
                 column_config={"Value": PCT})
    bt = view.backtest_table(body.get("backtests", []))
    if not bt.empty:
        with st.expander("Backtests (today's weights applied to past returns)"):
            st.dataframe(bt, hide_index=True, width="stretch",
                         column_config={"Kupiec p": st.column_config.NumberColumn(format="%.3f"),
                                        "Christoffersen p": st.column_config.NumberColumn(format="%.3f")})

    with st.expander("Publication history and rollback"):
        pubs = queries.publications(ctx.conn, p["portfolio_id"])
        st.dataframe(pd.DataFrame(pubs)[["publication_id", "as_of_date", "action", "run_id", "published_at", "actor", "note"]],
                     hide_index=True, width="stretch")
        earlier = [x for x in pubs if x["publication_id"] != p["publication_id"]]
        if earlier:
            with st.form("rollback"):
                target = st.selectbox("Roll back to", earlier,
                                      format_func=lambda x: f"#{x['publication_id']} · as of {x['as_of_date']} · {x['action']}")
                note = st.text_input("Why?")
                if st.form_submit_button("Roll back"):
                    try:
                        commands.rollback(ctx.conn, p["portfolio_id"], int(target["publication_id"]), note)
                        _done(f"Rolled back to publication #{target['publication_id']}.")
                    except RiskEngineError as err:
                        _report(err)


# ---- Holdings -----------------------------------------------------------------------
def holdings() -> None:
    ctx = get_ctx()
    st.title("Holdings")
    _flash()
    p = _pick_portfolio(ctx, "holdings_portfolio")
    if p is not None:
        st.caption(f"Holdings version {p['holdings_version']}. Saving creates a new version; old versions are kept.")
        edited = st.data_editor(view.holdings_frame(p["holdings"]), num_rows="dynamic", hide_index=True,
                                width="stretch", key=f"editor_{p['portfolio_id']}_{p['holdings_version']}",
                                column_config={"symbol": st.column_config.TextColumn("Symbol", required=True),
                                               "quantity": st.column_config.NumberColumn("Quantity", min_value=1, step=1,
                                                                                         required=True)})
        c1, c2 = st.columns([1, 3])
        if c1.button("Save holdings", type="primary"):
            try:
                new = commands.set_holdings(ctx.conn, p["portfolio_id"], view.holdings_from_editor(edited),
                                            expected_version=p["holdings_version"])
                _done(f"Saved {p['name']} as holdings version {new}. Run the pipeline to update results.")
            except RiskEngineError as err:
                _report(err)
        auto = c2.toggle("Publish clean runs automatically", value=p["auto_publish"],
                         help="Off: every result waits for your approval on the Review page.")
        if auto != p["auto_publish"]:
            commands.set_auto_publish(ctx.conn, p["portfolio_id"], auto)
            _done("Auto-publish " + ("on." if auto else "off."))

        upload = st.file_uploader("Replace from CSV (columns: symbol, quantity)", type=["csv"], key="holdings_csv")
        if upload is not None and st.button("Replace holdings from file"):
            try:
                new = commands.set_holdings(ctx.conn, p["portfolio_id"], view.parse_holdings_csv(upload.getvalue()),
                                            expected_version=p["holdings_version"])
                _done(f"Replaced holdings from {upload.name}; now version {new}.")
            except RiskEngineError as err:
                _report(err)

    st.divider()
    st.subheader("New portfolio")
    with st.form("new_portfolio", clear_on_submit=False):
        name = st.text_input("Name")
        text = st.text_area("Holdings, one per line", placeholder="RELIANCE, 10\nTCS, 5")
        if st.form_submit_button("Create portfolio"):
            try:
                pid = commands.create_portfolio(ctx.conn, name, view.parse_holdings_text(text))
                _done(f"Created portfolio {name.strip()} (#{pid}).")
            except RiskEngineError as err:
                _report(err)


# ---- Runs -------------------------------------------------------------------------
def _health(ctx: Ctx) -> None:
    h = queries.health(ctx.conn, ctx.dir)
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Worker", "running" if h["worker_alive"] else "not running")
    last = h["last_success"]
    c2.metric("Last good run", last["as_of_date"] if last else "never")
    c3.metric("Queued", h["queued"])
    fail = h["last_failure"]
    c4.metric("Last failure", fail["error_code"] if fail else "none")
    if not h["worker_alive"]:
        st.warning("No worker holds the lock, so queued runs will wait. Start it with `risk-worker`.")


@st.fragment(run_every=ACTIVE_RUN_POLL_SECONDS)
def _active_run_panel() -> None:
    ctx = get_ctx()
    run = queries.active_run(ctx.conn)
    if run is None:
        st.caption("No run in progress.")
        return
    st.markdown(f"**{run['state'].title()}**: `{run['run_id']}` · {run['mode']} · as of {run['as_of_date']}"
                + (" · cancel requested" if run["cancel_requested"] else ""))
    steps = queries.run_steps(ctx.conn, run["run_id"])
    if steps:
        st.dataframe(pd.DataFrame(steps), hide_index=True, width="stretch")
    if not run["cancel_requested"] and st.button("Cancel this run", key=f"cancel_{run['run_id']}"):
        try:
            st.toast(f"Cancel: {commands.cancel_run(ctx.conn, run['run_id'])}")
        except RiskEngineError as err:
            _report(err)


def runs() -> None:
    ctx = get_ctx()
    st.title("Runs")
    _flash()
    _health(ctx)
    c1, c2, _ = st.columns([1, 1, 3])
    for col, mode, label, help_ in ((c1, "normal", "Run now", "Collect, check, compute and publish for the latest session."),
                                    (c2, "preview", "Preview", "Same pipeline, but never publishes or advances accepted data.")):
        if col.button(label, type="primary" if mode == "normal" else "secondary", help=help_):
            try:
                rid, created = commands.trigger_run(ctx.conn, ctx.dir, mode=mode)
                _done(f"Queued {mode} run `{rid}`." if created else f"A matching run is already queued: `{rid}`.")
            except RiskEngineError as err:
                _report(err)

    st.subheader("In progress")
    _active_run_panel()

    st.subheader("Recent runs")
    rs = queries.runs(ctx.conn)
    if rs:
        df = pd.DataFrame(rs)[["run_id", "state", "mode", "trigger", "as_of_date", "created_at", "finished_at",
                               "error_code", "error_message"]]
        st.dataframe(df, hide_index=True, width="stretch")
        chosen = st.selectbox("Steps for run", [r["run_id"] for r in rs], key="steps_run")
        st.dataframe(pd.DataFrame(queries.run_steps(ctx.conn, chosen)), hide_index=True, width="stretch")
    else:
        st.caption("No runs yet.")


# ---- Review ------------------------------------------------------------------------
def review() -> None:
    ctx = get_ctx()
    st.title("Review")
    _flash()

    st.subheader("Results waiting for approval")
    waiting = queries.awaiting_approval(ctx.conn)
    if not waiting:
        st.caption("Nothing waiting.")
    for w in waiting:
        with st.container(border=True):
            st.markdown(f"**{w['name']}** · as of {w['as_of_date']} · run `{w['run_id']}`")
            body = queries.result_for_run(ctx.dir, w["run_id"], w["portfolio_id"])
            if body:
                current = queries.published_result(ctx.conn, ctx.dir, w["portfolio_id"])
                cmp = view.compare_risk(current["risk"] if current else None, body["risk"])
                st.dataframe(_pct_frame(cmp, ["Current", "Proposed", "Change"]), hide_index=True, width="stretch",
                             column_config={c: PCT for c in ("Current", "Proposed", "Change")})
            reason = st.text_input("Reason (needed to reject)", key=f"rej_reason_{w['run_id']}_{w['portfolio_id']}")
            a, r, _ = st.columns([1, 1, 4])
            if a.button("Approve and publish", key=f"approve_{w['run_id']}_{w['portfolio_id']}", type="primary"):
                try:
                    commands.approve_publication(ctx.conn, w["portfolio_id"], w["run_id"])
                    _done(f"Published {w['name']} as of {w['as_of_date']}.")
                except RiskEngineError as err:
                    _report(err)
            if r.button("Reject", key=f"reject_{w['run_id']}_{w['portfolio_id']}"):
                try:
                    if not reason.strip():
                        raise ValidationFailed("a reason is required to reject")
                    commands.reject_result(ctx.conn, w["portfolio_id"], w["run_id"], reason.strip())
                    _done(f"Rejected the {w['as_of_date']} result for {w['name']}.")
                except RiskEngineError as err:
                    _report(err)

    st.subheader("Data findings from the latest run")
    findings = queries.review_queue(ctx.conn)
    if not findings:
        st.caption("No held or blocking findings.")
        return
    open_n = sum(view.needs_decision(f) for f in findings)
    st.caption(f"{open_n} need a decision. BLOCK findings cannot be overridden; fix the data and run again.")
    for f in findings:
        decided = f.get("decision")
        with st.expander(view.finding_summary(f) + (f" · {decided}ed" if decided else ""), expanded=view.needs_decision(f)):
            st.dataframe(view.finding_evidence(f["detail"]), hide_index=True, width="stretch")
            if decided:
                st.caption(f"Decision: {decided} · {f.get('decision_reason')}")
            if f["severity"] != "HOLD":
                continue
            with st.form(f"decide_{f['fingerprint']}"):
                reason = st.text_input("Reason")
                choice = st.radio("Decision", ["accept", "reject"], horizontal=True,
                                  captions=["Use this value", "Treat the value as wrong; keep holding"])
                if st.form_submit_button("Record decision"):
                    try:
                        commands.decide_finding(ctx.conn, f["fingerprint"], choice, reason)
                        _done(f"Recorded {choice} for {view.finding_summary(f)}. It applies on the next run.")
                    except RiskEngineError as err:
                        _report(err)


# ---- What-if ------------------------------------------------------------------------
def what_if() -> None:
    ctx = get_ctx()
    st.title("What-if")
    st.caption("Try different quantities against the accepted data. Nothing is saved.")
    base = _pick_portfolio(ctx, "whatif_portfolio", "Start from")
    start = view.holdings_frame(base["holdings"] if base else [])
    edited = st.data_editor(start, num_rows="dynamic", hide_index=True, width="stretch",
                            key=f"whatif_editor_{base['portfolio_id'] if base else 0}",
                            column_config={"symbol": st.column_config.TextColumn("Symbol"),
                                           "quantity": st.column_config.NumberColumn("Quantity", min_value=1, step=1)})
    if not st.button("Calculate", type="primary"):
        return
    try:
        proposed = view.holdings_from_editor(edited)
        t0 = time.perf_counter()
        comp, version = commands.what_if(ctx.conn, ctx.dir, proposed)
        elapsed = time.perf_counter() - t0
    except RiskEngineError as err:
        _report(err)
        return
    if comp.status != "ok" or comp.assessment is None:
        reasons = "; ".join(r.get("reason", str(r)) for r in comp.reasons)
        st.error(f"Cannot calculate ({comp.status}). {reasons}")
        return
    st.caption(f"Data version `{version}` · as of {comp.as_of} · calculated in {elapsed * 1000:.0f} ms")
    current = queries.published_result(ctx.conn, ctx.dir, base["portfolio_id"]) if base else None
    if current and current["meta"]["as_of_date"] != comp.as_of:
        st.info(f"{base['name']}'s published result is as of {current['meta']['as_of_date']}; this calculation uses "
                f"data as of {comp.as_of}, so part of any change comes from the newer data.")
    tiles = view.headline(comp.assessment.risk_rows)
    cur_rows = current["risk"] if current else []
    cols = st.columns(len(tiles) + 1)
    cols[0].metric("Value", f"₹{comp.value:,.0f}")
    for col, t in zip(cols[1:], tiles, strict=True):
        cur = view.find_risk(cur_rows, t["metric"], t["confidence"])
        delta = None if cur is None or base is None else f"{(t['value'] - cur['value']) * 100:+.2f} pts vs {base['name']}"
        col.metric(t["label"], f"{t['value']:.2%}", delta, delta_color="inverse", help=t["help"])
    st.dataframe(_pct_frame(view.compare_risk(cur_rows or None, comp.assessment.risk_rows), ["Current", "Proposed", "Change"]),
                 hide_index=True, width="stretch", column_config={c: PCT for c in ("Current", "Proposed", "Change")})
    symbols = queries.instrument_symbols(ctx.conn)
    st.dataframe(_pct_frame(view.weights_frame({str(k): v for k, v in comp.weights.items()}, symbols), ["weight"]),
                 hide_index=True, column_config={"weight": PCT})



# ---- Settings and health ---------------------------------------------------------
def _when(iso: str | None) -> str:
    if not iso:
        return "—"
    from datetime import datetime
    return datetime.fromisoformat(iso).strftime("%a %d %b %H:%M")


def _settings_form(ctx: Ctx) -> None:
    version, cur = queries.settings(ctx.conn)
    # the version shown on the previous render is the one the person edited; a save from another
    # tab in between makes the write stale instead of silently merging over what they saw
    viewed = st.session_state.get("_settings_viewed", version)
    st.caption(f"Settings version {version}. Saving stores a new version; runs record the version they used.")
    with st.form("settings"):
        st.markdown("**Schedule and publishing**")
        c1, c2, c3 = st.columns(3)
        schedule_time = c1.text_input("Daily run time (HH:MM)", cur["schedule_time"],
                                      help=f"In {cur['timezone']}. Check that the day's data is out by then.")
        paused = c2.toggle("Pause the schedule", cur["schedule_paused"],
                           help="No scheduled or catch-up runs. Run now still works.")
        manual = c3.toggle("Approve every result by hand", cur["manual_approval"],
                           help="On: nothing publishes until you approve it on the Review page.")

        st.markdown("**Risk model**")
        c1, c2, c3 = st.columns(3)
        levels = c1.text_input("Confidence levels (%)", view.format_levels(cur["confidence_levels"]))
        window = c2.number_input("Window (sessions)", 20, 2000, int(cur["window"]), step=10)
        models = ["historical", "fhs"]
        live = c3.selectbox("Published VaR model", models, models.index(cur["live_var_model"]),
                            format_func={"historical": "Historical", "fhs": "Filtered historical"}.get)

        st.markdown("**Data checks**")
        c1, c2, c3, c4 = st.columns(4)
        move = c1.number_input("Unexplained move (%)", 1.0, 99.0, float(cur["unexplained_move_threshold"]) * 100, step=1.0,
                               help="A one-day move larger than this, with no corporate action, is held for review.")
        mismatch = c2.number_input("Source mismatch (%)", 0.01, 99.0, float(cur["source_mismatch_threshold"]) * 100,
                                   step=0.05, format="%.2f", help="Yahoo vs NSE close difference that raises a finding.")
        stale = c3.number_input("Stale after (sessions)", 2, 60, int(cur["stale_price_sessions"]))
        policies = ["hold", "warn"]
        policy = c4.selectbox("When NSE disagrees", policies, policies.index(cur["reference_policy"]),
                              format_func={"hold": "Hold for review", "warn": "Warn only"}.get)

        st.markdown("**Collection**")
        c1, c2, c3 = st.columns([1, 1, 2])
        retries = c1.number_input("Retries", 0, 10, int(cur["retries"]))
        fetches = c2.number_input("Parallel downloads", 1, 16, int(cur["concurrent_fetches"]))
        watch = c3.text_input("Watchlist (collected but not held)", ", ".join(cur["watchlist"]))

        if st.form_submit_button("Save settings", type="primary"):
            try:
                edited = {"schedule_time": schedule_time.strip(), "schedule_paused": paused, "manual_approval": manual,
                          "confidence_levels": view.parse_levels(levels), "window": int(window), "live_var_model": live,
                          "unexplained_move_threshold": round(move / 100, 6),
                          "source_mismatch_threshold": round(mismatch / 100, 6),
                          "stale_price_sessions": int(stale), "reference_policy": policy, "retries": int(retries),
                          "concurrent_fetches": int(fetches), "watchlist": view.parse_watchlist(watch)}
                changes = view.settings_changes(cur, edited)
                if not changes:
                    st.info("Nothing changed.")
                else:
                    new = commands.update_settings(ctx.conn, changes, expected_version=viewed)
                    _done(f"Saved settings version {new}: {view.describe_change(changes)}.")
            except RiskEngineError as err:
                _report(err)
    st.session_state["_settings_viewed"] = version

    hist = queries.settings_history(ctx.conn)
    if hist:
        with st.expander("Settings changes"):
            st.dataframe(pd.DataFrame([{"Version": x["version"], "Changed": x["changed_at"][:16], "By": x["actor"],
                                        "What": view.describe_change(x["changes"])} for x in hist]),
                         hide_index=True, width="stretch")


def settings() -> None:
    ctx = get_ctx()
    st.title("Settings and health")
    _flash()
    h = queries.system_health(ctx.conn, ctx.dir)
    fresh = queries.data_freshness(ctx.conn, ctx.dir)
    sched = queries.schedule_status(ctx.conn, ctx.dir)

    problems = view.health_warnings(h, fresh, sched)
    for p in problems:
        st.warning(p)
    if not problems:
        st.success("Worker running, data current, schedule on, backup recent.")

    st.subheader("Health")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Worker", "running" if h["worker_alive"] else "not running")
    last = h["last_success"]
    c2.metric("Last good run", last["as_of_date"] if last else "never",
              help=f"finished {last['finished_at'][:16]} UTC" if last else None)
    c3.metric("Queued runs", h["queued"])
    nxt = "paused" if sched["paused"] else (_when(sched["next_run"])[4:] if sched["next_run"] else "—")
    c4.metric("Next scheduled run", nxt, help=f"{_when(sched['next_run'])}. Daily at {sched['time']} {sched['timezone']} on trading days"
              + ("" if sched["has_portfolios"] else "; skipped while there are no portfolios"))
    if h["running"]:
        st.caption(f"In progress: `{h['running']['run_id']}`, last heartbeat {view.age_text(h['heartbeat_age_seconds'])}.")
    fails = h["recent_failures"]
    with st.expander(f"Recent failures ({len(fails)})"):
        if fails:
            st.dataframe(pd.DataFrame(fails), hide_index=True, width="stretch")
        else:
            st.caption("No failed runs.")

    st.subheader("Data freshness")
    c1, c2, c3 = st.columns(3)
    c1.metric("Latest session", fresh["expected_session"])
    dv = fresh["accepted_data_version"]
    c2.metric("Accepted data", dv[:11] if dv else "none",
              help=f"`{dv}`, accepted {fresh['accepted_at'][:16]} UTC" if fresh["accepted_at"] else None)
    c3.metric("Latest NSE file", fresh["latest_reference_date"] or "none",
              help=f"{fresh['reference_files']} bhavcopy file(s) imported")
    if fresh["stocks"]:
        st.dataframe(view.freshness_frame(fresh["stocks"]), hide_index=True, width="stretch")

    with st.expander("Import NSE bhavcopy files"):
        st.caption("Download the day's bhavcopy from NSE and add it here. The next run cross-checks Yahoo against it.")
        files = st.file_uploader("Bhavcopy CSV or ZIP", type=["csv", "zip"], accept_multiple_files=True, key="bhav_files")
        if files and st.button("Import files"):
            done, failed = [], []
            for f in files:
                try:
                    r = commands.import_bhavcopy(ctx.conn, ctx.dir, f.name, f.getvalue())
                    done.append(f"{r['trade_date']}" + (" (already imported)" if r["duplicate"] else ""))
                except RiskEngineError as err:
                    failed.append(f"{f.name}: {err}")
            for msg in failed:
                st.error(msg)
            if done and not failed:
                _done(f"Imported bhavcopy for {', '.join(done)}.")
            elif done:
                st.success(f"Imported bhavcopy for {', '.join(done)}.")
        imports = queries.recent_imports(ctx.conn)
        if imports:
            st.dataframe(pd.DataFrame(imports), hide_index=True, width="stretch")

    st.subheader("Backups")
    bks = queries.backups(ctx.dir)
    c1, c2 = st.columns([3, 1])
    if bks:
        b = bks[0]
        c1.caption(f"Last backup `{b['name']}` · {_when(b['created_at'])} UTC · {b['files']} files, "
                   f"{view.format_bytes(b['bytes'])} · data {b['accepted_data_version'] or '-'}. "
                   "Check one with `risk-backup verify`.")
    else:
        c1.caption(f"No backups in `{ctx.dir.backups}` yet.")
    if c2.button("Back up now"):
        try:
            with st.spinner("Writing backup…"):
                info = commands.back_up_now(ctx.conn, ctx.dir)
            _done(f"Backup {info['name']} written: {info['files']} files, {view.format_bytes(info['bytes'])}.")
        except RiskEngineError as err:
            _report(err)
    if len(bks) > 1:
        with st.expander(f"All backups ({len(bks)})"):
            st.dataframe(pd.DataFrame([{"Backup": x["name"], "Created": (x["created_at"] or "")[:16], "Files": x["files"],
                                        "Size": view.format_bytes(x["bytes"]), "Data": x["accepted_data_version"]}
                                       for x in bks]), hide_index=True, width="stretch")

    st.subheader("Settings")
    _settings_form(ctx)
