import io
from datetime import datetime, timedelta
from functools import partial
from html import escape
from zoneinfo import ZoneInfo

import altair as alt
import pandas as pd
import streamlit as st

import engine as en
import insights as ins
import planner as pl

st.set_page_config(page_title="Supply planner", layout="wide")
IST = ZoneInfo("Asia/Kolkata")
S = st.session_state
COLOR = {pl.RISK: "#B42318", pl.TODAY: "#B45309", pl.WATCH: "#1B48B8", pl.OK: "#1F6F4A",
         pl.HIGH: "#5B4B8A"}
MEANS = {pl.RISK: "Line stops within days, or before new stock can arrive", pl.TODAY: "Must leave the vendor today",
         pl.WATCH: "Needs a dispatch this week", pl.OK: "Enough stock", pl.HIGH: "Hold dispatches"}

st.markdown("""<style>
.block-container{padding-top:2.6rem;max-width:1500px}
.tiles{display:flex;flex-wrap:wrap;gap:12px;margin:.4rem 0 1.2rem}
.tile{flex:1 1 135px;border:1px solid #D9E0E3;border-radius:8px;padding:12px 16px}
.tile b{font-size:30px;line-height:1.1;display:block}.tile span{font-weight:600}
.tile small{display:block;color:#55636B;font-size:13px;margin-top:2px}
</style>""", unsafe_allow_html=True)


def now():
    return datetime.now(IST).replace(tzinfo=None)


def changed(n=1):
    S.unsaved = S.get("unsaved", 0) + n
    S.ver = S.get("ver", 0) + 1
    S.pop("ready", None)


def downloaded():
    S.state["save_no"], S.state["saved_at"], S.unsaved = S.ready["no"], S.ready["at"], 0
    S.pop("ready", None)


def set_lots(new):
    n = en.log_lot_changes(S.state, S.state["lots"], new, now())
    if n:
        S.state["lots"] = new
        S.lot_version = S.get("lot_version", 0) + 1
        changed(n)
    return n


def run_grn_match():
    old = S.state["lots"].copy()
    hits = pl.match_grn(S.state)
    if hits:
        en.log_lot_changes(S.state, old, S.state["lots"], now())
        S.lot_version = S.get("lot_version", 0) + 1
        changed(len(hits))
        done = sum(h[4] == "Received" for h in hits)
        S.grn_note = f"GRNs matched: {done} lots closed, {len(hits) - done} partly received or reopened."


# ---------- sidebar ----------
with st.sidebar:
    st.title("Supply planner")
    up = st.file_uploader("Planner file", type=["xlsx"], key="planner",
                          help="Your latest Planner file. The first time, use the Kanban workbook downloaded as Excel.")
    if up is not None and S.get("file_id") != up.file_id:
        if S.get("unsaved"):
            st.warning(f"Changes not saved: {S.unsaved}. Opening this file drops them.")
        if not S.get("unsaved") or st.button("Open it anyway"):
            try:
                with st.spinner("Reading the file"):
                    loaded = en.load_planner(up.getvalue())
                S.state, S.file_id = loaded, up.file_id
                S.unsaved = 1 if loaded["notes"] else 0
                S.ver, S.lot_version = S.get("ver", 0) + 1, S.get("lot_version", 0) + 1
                for k in ("ready", "grn_note", "messages"):
                    S.pop(k, None)
                run_grn_match()
            except en.PlannerError as e:
                st.error(str(e))
                if "state" in S:
                    st.info("Your current plan is unchanged.")
    if "state" in S:
        if S.state["save_no"]:
            st.caption(f"Save no. {S.state['save_no']}, {S.state['saved_at']}. Check this is your latest file.")
        plan_date = st.date_input("Plan from", value=now().date(), format="DD/MM/YYYY")
        st.divider()
        save_box = st.container()

if "state" not in S:
    st.header("Upload your Planner file to start")
    st.write("Use your latest Planner file, or the Kanban workbook downloaded as Excel if this is the first time. "
             "Download the file again before you close this page. Refreshing clears everything that is not saved.")
    st.stop()

s = S.state
key = (S.ver, plan_date)
if S.get("built_for") != key:
    try:
        with st.spinner("Working out today's plan"):
            S.built = pl.build(s, plan_date)
            S.problems = en.checks(s, plan_date) + pl.data_checks(S.built, s["lots"])
            S.prod = ins.production(s, S.built, plan_date)
        S.build_error = None
    except en.PlannerError as e:
        S.built, S.problems, S.build_error = None, [], str(e)
    S.built_for = key
B = S.built

DATE = st.column_config.DateColumn(format="DD MMM")
NUM = st.column_config.NumberColumn(format="localized")
DAYS = st.column_config.NumberColumn(format="%.1f")
CFG = {**{c: DATE for c in ("Runs out", "Line stops", "Can build until", "Last GRN", "Arrival Date", "Dispatch Date")},
       **{c: NUM for c in ("RM01 stock", "At gate", "QC hold", "Line stock", "On the way", "Late", "Use per day",
                           "Minimum", "Open PO", "Quantity", "PO to raise", "Chairs per day", "Stock value",
                           "Excess value", "BOM says", "Line drew", "Monthly use", "Most you could save a month")},
       **{c: st.column_config.NumberColumn(format="%.2f") for c in ("Drawn / BOM", "Last 2 weeks", "Lowest price", "Highest price")},
       "Days left": DAYS, "What to do": st.column_config.TextColumn(width="large"),
       "Cover after (days)": DAYS, "Truck full": st.column_config.ProgressColumn(format="percent", min_value=0, max_value=1)}


def show(df, cols=None, **kw):
    df = df if cols is None else df[cols]
    num = df.select_dtypes("number").columns
    st.dataframe(df.assign(**{c: df[c].round(3 if c == "Truck full" else 1) for c in num}),
                 hide_index=True, width="stretch", column_config=CFG, **kw)


def vendor_block(vendor, rows, k):
    """Editable suggestion for one vendor, with approve button and message."""
    base = rows.reset_index(drop=True)
    edited = st.data_editor(
        base.assign(Send=[d <= plan_date + timedelta(7) for d in base["Dispatch Date"]])[["Send", "Material", "Description", "Quantity", "Unit", "Dispatch Date", "Arrival Date",
                                "PO Number", "Reason", "Cover after (days)", "Note"]],
        hide_index=True, width="stretch", key=f"{k}_{vendor}_{S.ver}",
        disabled=["Material", "Description", "Unit", "PO Number", "Reason", "Cover after (days)", "Note"],
        column_config={**CFG, "Quantity": st.column_config.NumberColumn(min_value=0, format="localized")})
    for i in edited.index:  # a new dispatch date moves the arrival with it, unless you set that too
        a, b = edited.at[i, "Dispatch Date"], base.at[i, "Dispatch Date"]
        if pd.notna(a) and a != b and edited.at[i, "Arrival Date"] == base.at[i, "Arrival Date"]:
            edited.at[i, "Arrival Date"] = pl.workday(en.day(a) + timedelta(int(B["mats"][base.at[i, "Material"]].transit)))
    pick = edited[edited["Send"] & (edited["Quantity"] > 0)].assign(Vendor=vendor)
    no_po = pick[pick["PO Number"] == ""]
    if len(no_po):
        st.warning(f"{len(no_po)} of the ticked lines have no open PO left. Raise the PO before you send this plan.")
    if st.button(f"Approve {len(pick)} lines", key=f"ok_{k}_{vendor}", type="primary", disabled=pick.empty):
        if pick["Arrival Date"].isna().any() or pick["Dispatch Date"].isna().any():
            st.error("Each line needs a dispatch date and an arrival date.")
        else:
            set_lots(pl.approve(s, pick, now().date()))
            st.rerun()


def vendor_message(vendor, k):
    lots, p = s["lots"], B["plan"]
    firm = lots[(lots["Vendor"] == vendor) & (lots["Status"] == "Planned")]
    firm = firm[[d is not None and d >= plan_date for d in firm["Dispatch Date"]]].copy()
    if firm.empty:
        st.caption("Approve lines first. The message to the vendor then appears here.")
        return
    firm["Description"] = [B["mats"][m].name if m in B["mats"] else "" for m in firm["Material"]]
    firm["Unit"] = [B["mats"][m].unit if m in B["mats"] else "" for m in firm["Material"]]
    later = p[(p["Vendor"] == vendor) & (p["Dispatch Date"] > B["start"])]
    st.write("**Message for the vendor.** Use the copy button at the top right.")
    st.code(pl.message(vendor, firm, later, now().date()), language=None)


def report(t=None, p=None, chase=None, prod=None, start=None):
    # everything is passed in: downloads run outside the page session
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="xlsxwriter", date_format="dd-mm-yyyy", datetime_format="dd-mm-yyyy") as w:
        for name, df in (("On the verge", t[t["Status"] == pl.RISK]), ("Dispatch today", p[p["Dispatch Date"] <= start]),
                         ("Chase today", chase), ("POs to raise", t[t["PO to raise"] > 0]),
                         ("Production", prod), ("Vendor plan", p), ("All stock", t)):
            df.round(1).to_excel(w, sheet_name=name, index=False)
            w.sheets[name].autofit()
            w.sheets[name].freeze_panes(1, 0)
    return buf.getvalue()


fix = sum(p[0] == "Fix" for p in S.problems)
names = ["Today", "Production", "Vendor plan", "All stock", "Material", "Trucks and lots", "Improve",
         f"Data ({fix} to fix)" if fix else "Data"]
tab = dict(zip(["today", "prod", "vendor", "stock", "material", "lots", "improve", "data"], st.tabs(names)))

# ---------- today ----------
with tab["today"]:
    if S.build_error:
        st.error(S.build_error)
    if B:
        T, P = B["table"], B["plan"]
        count = T["Status"].value_counts()
        risk = T[T["Status"] == pl.RISK]
        due = P[P["Dispatch Date"] <= B["start"]]
        nv = due["Vendor"].nunique()
        plural = lambda n, w: f"{n} {w}" + ("" if n == 1 else "s")
        st.header(f"{plural(len(risk), 'material')} on the verge, {plural(nv, 'vendor')} to dispatch today")
        stamp = s["updated"].get("Inventory Dump")
        fresh = bool(stamp) and stamp[:10] == now().strftime("%Y-%m-%d")
        st.caption(f"{plan_date:%A %d %B %Y}. " + (f"RM01 stock updated at {stamp[11:]}. " if fresh else "") +
                   (f"No dispatch on Sunday, so 'today' below means {B['start']:%A %d %b}." if B["start"] != plan_date else ""))
        if not fresh:
            st.warning("RM01 stock has not been updated today" + (f" (last {stamp})" if stamp else "") +
                       ". Add today's dumps in the Data tab before you act on this.")
        for n in s["notes"] + ([S.grn_note] if S.get("grn_note") else []):
            st.info(n)
        shown = [pl.RISK, pl.TODAY, pl.WATCH, pl.OK, pl.HIGH]
        st.markdown('<div class="tiles">' + "".join(
            f'<div class="tile"><b style="color:{COLOR[x]}">{count.get(x, 0)}</b><span>{escape(x)}</span>'
            f'<small>{escape(MEANS[x])}</small></div>' for x in shown) + "</div>", unsafe_allow_html=True)

        left_out = [f"{count.get(x, 0)} {w}" for x, w in ((pl.NODATA, "have no vendor data"), (pl.NOUSE, "are in the BOM but not drawn by the line")) if count.get(x)]
        if left_out:
            st.caption("Not planned: " + ", ".join(left_out) + ". See Data.")

        st.subheader("1. On the verge")
        if risk.empty:
            st.success("Nothing is about to run out.")
        else:
            show(risk, ["Material", "Description", "Line stops", "Days left", "Days short", "What to do", "Vendor",
                        "RM01 stock", "Line stock", "On the way", "Chairs per day"])
            st.caption("Line stops counts RM01 and line stock. Days left is RM01 stock alone, in working days. "
                       "Days short is how long you stay empty even if you act now, not counting late trucks.")

        st.subheader("2. Dispatch plan to give today")
        mine = s["lots"][(s["lots"]["Status"] == "Planned") & (s["lots"]["Created"] == now().date())]
        if due.empty and mine.empty:
            st.success("No vendor needs to dispatch today.")
        ready = due[due["PO Number"] != ""]
        if len(ready):
            st.write(f"{len(ready)} of {len(due)} lines have a PO and can go today.")
            if st.button(f"Approve all {len(ready)} lines with a PO"):
                set_lots(pl.approve(s, ready, now().date()))
                st.rerun()
        for v, rows in due.groupby("Vendor"):
            full = rows["Truck full"].iloc[0]
            label = f"**{v}**, {plural(rows['Material'].nunique(), 'material')}, arrives {rows['Arrival Date'].min():%d %b}"
            if pd.notna(full):
                label += f", {plural(int(rows['Trucks'].iloc[0]), 'truck')} {full:.0%} full"
            with st.expander(label, expanded=nv <= 3):
                vendor_block(v, rows, "t")
        for v in sorted(mine["Vendor"].unique()):
            with st.expander(f"Approved today: **{v}**, message ready"):
                vendor_message(v, "t")

        st.subheader("3. Chase today")
        if B["chase"].empty:
            st.success("No late trucks and nothing waiting at the gate.")
        else:
            show(B["chase"])

        st.subheader("4. POs to raise")
        po = T[T["PO to raise"] > 0]
        if po.empty:
            st.success("Open POs cover this month, next month and the minimum stock.")
        else:
            show(po, ["Vendor", "Material", "Description", "PO to raise", "Unit", "Open PO", "RM01 stock", "Days left"])
            st.caption("Same rule as Kanban: this month + next month + minimum stock, less RM01 stock and open PO.")
        st.download_button("Download this morning's report (Excel)",
                           partial(report, T, P, B["chase"], S.prod, B["start"]),
                           f"Morning_report_{plan_date:%Y-%m-%d}.xlsx", on_click="ignore")

# ---------- production ----------
with tab["prod"]:
    if B:
        pr = S.prod
        O = ins.output(s, plan_date)
        if O:
            app_rate = pr["Chairs per day"].sum()
            st.subheader("Plan against chairs really made")
            k = st.columns(4)
            k[0].metric("Made per working day, last 4 weeks", f"{O['made']:,.0f}")
            k[1].metric("Daily plan, last 4 weeks", f"{O['planned']:,.0f}")
            k[2].metric("Made / plan", f"{O['made'] / O['planned']:.0%}")
            k[3].metric("App buys material for", f"{app_rate:,.0f} a day")
            d = O["day"].reset_index(names="Date").melt("Date", var_name="Line", value_name="Chairs")
            d["Date"] = pd.to_datetime(d["Date"])
            st.altair_chart(alt.Chart(d).mark_line(strokeWidth=2.2).encode(
                x=alt.X("Date:T", title=None, axis=alt.Axis(format="%d %b")), y=alt.Y("Chairs:Q", title="Chairs"),
                color=alt.Color("Line:N", scale=alt.Scale(domain=["Planned", "Made"], range=["#7A878E", "#1B48B8"]),
                                legend=alt.Legend(orient="top", title=None)),
                tooltip=["Line", alt.Tooltip("Date:T", format="%a %d %b"), alt.Tooltip("Chairs:Q", format=",.0f")]).properties(height=240),
                width="stretch")
            if app_rate > 1.15 * O["made"]:
                st.warning(f"Material is planned for {app_rate:,.0f} chairs a day, but {O['made']:,.0f} are made. If output will not rise, "
                           "lower 'Plan on % of projection' in Data, Settings. Agree the number with production first.")
            with st.expander("By SKU"):
                show(O["sku"].reset_index(names="SKU"))
        week = pr[[d is not None and d <= plan_date + timedelta(7) for d in pr["Can build until"]]]
        k = st.columns(3)
        k[0].metric("Chairs planned per day", f"{pr['Chairs per day'].sum():,.0f}")
        k[1].metric("At risk within 7 days", f"{week['Chairs per day'].sum():,.0f} a day")
        k[2].metric("SKUs at risk", len(week))
        st.subheader("Materials that stop production first")
        bl = ins.blockers(pr, s, B, plan_date)
        if bl.empty:
            st.success("No material stops a SKU in the next 7 days.")
        else:
            show(bl, ["Material", "Description", "Line stops", "Chairs per day", "SKUs", "What to do", "Vendor"])
        st.subheader("How long each SKU can be built")
        show(pr.drop(columns="Has BOM"))
        no_bom = pr[pr["Has BOM"] == "No"]
        st.caption("Uses RM01, line stock and lots on the way, not suggestions you have not approved. Materials shared by several SKUs run out for all of them together."
                   + (f" {len(no_bom)} SKUs have no BOM, so nothing can be said about them." if len(no_bom) else ""))

# ---------- vendor plan ----------
with tab["vendor"]:
    if B:
        P = B["plan"]
        planned = s["lots"][s["lots"]["Status"].isin(en.OPEN_STATUSES)]
        names = list(dict.fromkeys(list(P["Vendor"]) + sorted(v for v in planned["Vendor"].unique() if v)))
        if not names:
            st.info("No dispatch is needed in the days being planned.")
        else:
            nxt = P.groupby("Vendor")["Dispatch Date"].min()
            v = st.selectbox("Vendor", names, format_func=lambda x: f"{x}, next dispatch {nxt[x]:%d %b}" if x in nxt else x)
            t = B["table"]
            st.write("**Stock of this vendor's materials**")
            show(t[t["Vendor"] == v], ["Status", "Material", "Description", "Days left", "Runs out", "RM01 stock",
                                       "On the way", "Use per day", "Minimum", "Open PO"])
            st.write(f"**Suggested dispatches, next {s['settings']['Plan ahead days']} days.** "
                     "The next 7 days are ticked. Later lines are a forecast for the vendor. Change what you need, then approve.")
            rows = P[P["Vendor"] == v]
            if rows.empty:
                st.success("Nothing more to plan for this vendor.")
            else:
                vendor_block(v, rows, "v")
            vendor_message(v, "v")
            with st.expander("Vendor limits and truck size"):
                st.write("Fill these where you know them. Pieces per full truck turns on truck filling. "
                         "Max per dispatch is for vendors who can only send small lots.")
                codes = [m.code for m in B["mats"].values() if m.vendor == v]
                r = s["rules"].set_index("Material").reindex(codes).reset_index()
                r.insert(1, "Description", [B["mats"][c].name for c in codes])
                r["Preferred vendor code"] = r["Preferred vendor code"].fillna("").astype(str)
                ed = st.data_editor(r, hide_index=True, width="stretch", key=f"rules_{v}_{S.ver}",
                                    disabled=["Material", "Description"])
                if st.button("Save limits"):
                    rest = s["rules"][~s["rules"]["Material"].isin(codes)]
                    s["rules"] = en.clean_rules(ed if rest.empty else pd.concat([rest, ed], ignore_index=True))
                    changed()
                    st.rerun()

# ---------- all stock ----------
with tab["stock"]:
    if B:
        T = B["table"]
        c = st.columns([2, 2])
        want = c[0].multiselect("Status", [x for x in pl.ORDER if x in set(T["Status"])], placeholder="All")
        find = c[1].text_input("Find", placeholder="Code, description or vendor")
        view = T[T["Status"].isin(want)] if want else T
        if find:
            text = view["Material"] + " " + view["Description"] + " " + view["Vendor"]
            view = view[text.str.contains(find, case=False, regex=False)]
        k = st.columns(3)
        k[0].metric("Materials shown", len(view))
        k[1].metric("RM01 stock value", f"₹{view['Stock value'].sum() / 1e5:,.1f} lakh")
        k[2].metric("Tied up in too much stock", f"₹{view['Excess value'].sum() / 1e5:,.1f} lakh")
        show(view, height=560)

# ---------- material ----------
with tab["material"]:
    if B:
        mats, T = B["mats"], B["table"]
        code = st.selectbox("Material", list(T["Material"]), format_func=lambda x: f"{x}  {mats[x].name}")
        m, row = mats[code], T[T["Material"] == code].iloc[0]
        st.subheader(row["Status"] + (f": {row['What to do']}" if row["What to do"] else ""))
        k = st.columns(5)
        k[0].metric("RM01 stock", f"{m.stock:,.0f}")
        k[1].metric("Use per working day", f"{m.rate[0]:,.0f}")
        k[2].metric("Days left", f"{row['Days left']:,.1f}")
        k[3].metric("Minimum stock", f"{m.minimum[0]:,.0f}")
        k[4].metric("Transit + GRN days", f"{m.transit:.0f} + {s['settings']['GRN days']}")
        n = s["settings"]["Plan ahead days"] + 5
        d = pd.date_range(plan_date, periods=n)
        full = m.base[:n] + m.new.cumsum()[:n]
        long = pd.concat([pd.DataFrame({"Date": d, "Stock": y, "Line": name}) for name, y in (
            ("If you do nothing", m.base[:n]), ("With the suggested lots", full), ("Minimum stock", m.minimum[:n]))])
        names = ["If you do nothing", "With the suggested lots", "Minimum stock"]
        st.altair_chart(alt.Chart(long).mark_line(strokeWidth=2.5).encode(
            x=alt.X("Date:T", title=None, axis=alt.Axis(format="%d %b")), y=alt.Y("Stock:Q", title=f"Stock ({m.unit})"),
            color=alt.Color("Line:N", scale=alt.Scale(domain=names, range=["#B42318", "#1B48B8", "#7A878E"]),
                            legend=alt.Legend(orient="top", title=None)),
            strokeDash=alt.StrokeDash("Line:N", scale=alt.Scale(domain=names, range=[[1, 0], [1, 0], [5, 4]]), legend=None),
            tooltip=["Line", alt.Tooltip("Date:T", format="%a %d %b"), alt.Tooltip("Stock:Q", format=",.0f")])
            .properties(height=330), width="stretch")
        a, b = st.columns(2)
        a.write("**Lots on the way**")
        lots = s["lots"][(s["lots"]["Material"] == code) & s["lots"]["Status"].isin(en.OPEN_STATUSES)]
        with a:
            show(lots, ["Lot ID", "Vendor", "Quantity", "Arrival Date", "Status"])
        b.write("**Suggested lots**")
        with b:
            show(B["plan"][B["plan"]["Material"] == code], ["Vendor", "Quantity", "Dispatch Date", "Arrival Date", "PO Number", "Reason"])

# ---------- lots ----------
with tab["lots"]:
    st.write("When the vendor sends an invoice, set the lot to **In transit** and add the invoice number. When the truck "
             "arrives, set it to **Arrived, GRN pending**. The next GRN dump closes it for you.")
    done = st.toggle("Show received and cancelled lots", value=False)
    every = s["lots"]
    vis = every if done else every[every["Status"].isin(en.OPEN_STATUSES)]
    ed = st.data_editor(
        vis, num_rows="dynamic", hide_index=True, width="stretch", key=f"lots_{S.get('lot_version', 0)}_{done}",
        disabled=["Lot ID", "Received Qty", "Created"],
        column_config={"Material": st.column_config.TextColumn(required=True),
                       "Quantity": st.column_config.NumberColumn(min_value=0, format="localized"),
                       "Received Qty": NUM, "Created": DATE,
                       "Dispatch Date": st.column_config.DateColumn(format="DD/MM/YYYY"),
                       "Arrival Date": st.column_config.DateColumn(format="DD/MM/YYYY"),
                       "Status": st.column_config.SelectboxColumn(options=en.STATUSES, default="Planned")})
    if len(s["skipped"]):
        with st.expander(f"{len(s['skipped'])} lots in Delivery_Raw that were only ideas. Kept here for you to check, not planned."):
            show(s["skipped"])
    if st.button("Apply changes", type="primary"):
        hidden = every[~every["Lot ID"].isin(vis["Lot ID"])]
        new = en.clean_lots(ed if hidden.empty else pd.concat([hidden, ed], ignore_index=True))
        added = ~new["Lot ID"].isin(every["Lot ID"])
        new.loc[added, "Created"] = now().date()
        known = set(s["raw"]["Box<>Comp"]["Component"])
        bad = new[added & ((new["Quantity"] <= 0) | new["Arrival Date"].isna() | ~new["Material"].isin(known))]
        if len(bad):
            st.error("Not applied. Each new lot needs a material code from the BOM, a quantity and an arrival date. "
                     "Check: " + ", ".join(bad["Material"]))
        elif set_lots(new):
            st.rerun()
        else:
            st.info("No changes to apply.")

# ---------- improve ----------
with tab["improve"]:
    if B:
        T = B["table"]
        st.subheader("Money in too much stock")
        hi = T[T["Status"] == pl.HIGH].sort_values("Excess value", ascending=False)
        show(hi, ["Material", "Description", "Vendor", "Days left", "Stock value", "Excess value", "Open PO", "On the way", "What to do"])
        st.caption("Excess is stock above the minimum, one lot and 15 more days. Where Open PO is not zero, ask the vendor to push it out.")
        st.subheader("Stock nothing uses")
        dead = ins.dead_stock(s)
        st.write(f"{len(dead)} materials worth ₹{dead['Stock value'].sum() / 1e5:,.1f} lakh are in no BOM and were not drawn in the 311 history.")
        show(dead)
        low = ins.ran_low(s, B)
        st.subheader("Materials that keep running low")
        if low.empty:
            st.info("Needs GRN and 311 history.")
        else:
            show(low)
            st.caption("Past RM01 stock is worked back from today through GRNs and issues. If a material is often under one day of stock, raise its minimum days or fix its vendor.")
        tr = ins.trips(s)
        st.subheader("How often vendors deliver")
        if tr.empty:
            st.info("Needs GRN data with invoice numbers.")
        else:
            show(tr)
            st.caption("Many invoices with few materials each means freight and GRN work that can be combined.")
        st.subheader("Same material, different vendor price")
        gap = ins.price_gaps(s, B, plan_date)
        if gap.empty:
            st.info("No price differences above 2% in the last 8 months of POs.")
        else:
            show(gap)
            st.caption("Compares each vendor's latest PO price before freight and quality. Import POs in other currencies are left out. "
                       "The saving assumes all of it is bought from the dearest vendor today, so treat it as an upper limit.")
        st.subheader("BOM against what the line draws")
        bc, span = ins.bom_check(s, B)
        if bc.empty:
            st.info("Needs 4 weeks of 311 movements, and chairs made or planned.")
        else:
            st.write(f"{len(bc)} materials differ by more than 40% from {span[0]:%d %b} to {span[1]:%d %b}. "
                     "To overrule the app, type a use factor: 1 means trust the BOM, 0.5 means half of it, 0 lets the app decide.")
            fixed = st.data_editor(bc.round(2), hide_index=True, width="stretch", key=f"bom_{S.ver}",
                                   disabled=[c for c in bc if c != "Use factor"], column_config=CFG)
            if st.button("Save use factors"):
                r = s["rules"].set_index("Material")
                for m, f in zip(fixed["Material"], fixed["Use factor"]):
                    if m in r.index or en.num(f) > 0:
                        r.loc[m, "Use factor"] = en.num(f)
                s["rules"] = en.clean_rules(r.rename_axis("Material").reset_index())
                changed()
                st.rerun()

# ---------- data ----------
with tab["data"]:
    st.subheader("Add today's SAP dumps")
    st.write("Upload the exports as SAP gives them (.xlsx). A file with a problem is not used, and the old data stays.")
    with st.form("dumps", clear_on_submit=True):
        cols = st.columns(len(en.DAILY))
        files = {t: c.file_uploader(t, type=["xlsx"], key="up_" + t) for t, c in zip(en.DAILY, cols)}
        a, b = st.columns([3, 2])
        daily = a.file_uploader("Daily production plan (Material Code, Plan)", type=["xlsx"], key="up_plan")
        daily_for = b.date_input("Plan is for", value=now().date(), format="DD/MM/YYYY")
        st.write("Only when they change:")
        more = st.columns(len(en.RARE))
        files |= {t: c.file_uploader({"Forecast": "Forecast (monthly projection)", "Box<>Comp": "BOM (Box<>Comp)",
                                      "VendorMaster1": "Vendor master"}[t], type=["xlsx"], key="up_" + t)
                  for t, c in zip(en.RARE, more)}
        go = st.form_submit_button("Update data", type="primary")
    if go:
        S.messages = []
        for t, f in files.items():
            if f is None:
                continue
            try:
                S.messages.append((True, en.add_dump(s, t, f.getvalue(), now())))
                changed()
            except en.PlannerError as e:
                S.messages.append((False, str(e)))
        if daily is not None:
            try:
                S.messages.append((True, en.add_daily_plan(s, daily.getvalue(), daily_for)))
                changed()
            except en.PlannerError as e:
                S.messages.append((False, str(e)))
        S.pop("grn_note", None)
        run_grn_match()
        if S.get("grn_note"):
            S.messages.append((True, S.grn_note))
        st.rerun()
    for ok, msg in S.get("messages", []):
        (st.success if ok else st.error)(msg)
    st.caption("Last updated: " + ", ".join(f"{t} {s['updated'].get(t, 'not yet in this app')}" for t in en.DAILY))

    st.subheader("Checks")
    if B and not S.problems:
        st.success("No problems found.")
    for level, msg, tbl in S.problems:
        (st.error if level == "Fix" else st.warning)(msg)
        if tbl is not None:
            with st.expander(f"Show {len(tbl)} rows"):
                st.dataframe(tbl, hide_index=True, width="stretch")

    st.subheader("Settings")
    helps = {"Working days per month": "Monthly projection is divided by this. Kanban uses 25.",
             "Plan on % of projection": "100 buys for the full plan. Lower it if production makes less than planned.",
             "GRN days": "Working days from arrival until the material can be used.",
             "Cover days per lot": "Working days of use each lot should add above the minimum.",
             "Plan ahead days": "How far ahead vendors get a plan.",
             "Combine within days": "Materials due within this many days share a truck.",
             "Ignore POs older than days": "Old POs with small balances are often dead.",
             "Fill trucks (1 yes, 0 no)": "Set 0 if freight is already in the material price.",
             "On the verge within days": "Working days until the line stops that count as urgent.",
             "Count line stock in urgency (1 yes, 0 no)": "Set 0 if SF01 stock in SAP is not reliable.",
             "Correct BOM by line use (1 yes, 0 no)": "Uses real 311 issues where the BOM is far off."}
    yes_no = [k for k in en.SETTINGS if "1 yes" in k]
    low = {"GRN days": 0, "Combine within days": 0, **{k: 0 for k in yes_no}}
    high = {"Working days per month": 31, "Plan on % of projection": 150, "GRN days": 10, "Cover days per lot": 60, "Plan ahead days": 60,
            "Combine within days": 14, "Ignore POs older than days": 3000, "On the verge within days": 15, **{k: 1 for k in yes_no}}
    with st.form("settings"):
        c = st.columns(4)
        new = {k: int(c[i % 4].number_input(k, low.get(k, 1), high[k], s["settings"][k], help=helps[k]))
               for i, k in enumerate(en.SETTINGS)}
        if st.form_submit_button("Save settings"):
            n = sum(new[k] != s["settings"][k] for k in new)
            if n:
                s["settings"] = new
                changed(n)
                st.rerun()
    st.subheader("Change log")
    st.dataframe(s["log"].iloc[::-1].astype(str), hide_index=True, width="stretch")

# ---------- save, drawn last so the count is current ----------
with save_box:
    if S.get("unsaved"):
        st.warning(f"Changes not saved: {S.unsaved}")
    else:
        st.success("Nothing to save")
    if st.button("Prepare file to save", width="stretch"):
        with st.spinner("Writing the Excel file"):
            t = now()
            data, no = en.save_planner(s, t)
            S.ready = {"data": data, "no": no, "at": t.strftime("%d %b %Y, %H:%M"), "name": f"Planner_{t:%Y-%m-%d_%H%M}.xlsx"}
    if "ready" in S:
        st.download_button("Download " + S.ready["name"], S.ready["data"], S.ready["name"],
                           on_click=downloaded, type="primary", width="stretch")
