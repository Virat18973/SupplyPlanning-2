"""Ideas the daily lists do not show: what can be built, and where money is stuck."""
from datetime import timedelta

import pandas as pd

import engine as en
import planner as pl


def production(state, built, plan_date):
    """Per SKU: how long can it be built, and which material stops it first."""
    mats, bom = built["mats"], state["raw"]["Box<>Comp"]
    rate = en.sku_rates(state["raw"], state["settings"], plan_date)
    month = [m for m in rate.columns if m <= built["start"]]
    rate = rate[month[-1] if month else rate.columns[0]]
    names = bom.drop_duplicates("Material").set_index("Material")["Material Description"] \
        if "Material Description" in bom else pd.Series(dtype=str)
    parts = bom[bom["Comp. Qty (BUn)"] > 0].drop_duplicates(["Material", "Component"]).groupby("Material")["Component"].agg(list)
    out_day = {}
    for m in mats.values():
        i = None if m.unused else pl.first_below(m.base + m.line * state["settings"]["Count line stock in urgency (1 yes, 0 no)"], 0)  # stock on the line can still be used
        out_day[m.code] = plan_date + timedelta(i) if i is not None else None
    rows = []
    for sku, r in rate[rate > 0].items():
        stops = sorted((out_day[c], c) for c in parts.get(sku, []) if out_day.get(c))
        soon = [c for d, c in stops if d <= plan_date + timedelta(7)]
        first = stops[0] if stops else (None, "")
        ok = pl.work_days_between(plan_date, first[0]) if first[0] else None
        rows.append({"SKU": sku, "Description": str(names.get(sku, "")), "Chairs per day": r, "Can build until": first[0],
                     "Working days covered": ok, "Stopped first by": mats[first[1]].name if first[1] else "",
                     "Material": first[1], "Materials short within 7 days": len(soon),
                     "Has BOM": "Yes" if sku in parts.index else "No"})
    df = pd.DataFrame(rows)
    far = en.date(9999, 1, 1)
    df["_d"] = [d or far for d in df["Can build until"]]
    return df.sort_values(["_d", "Chairs per day"], ascending=[True, False]).drop(columns="_d").reset_index(drop=True)


def blockers(prod, state, built, plan_date):
    """Materials ranked by how many chairs a day they stop."""
    t = built["table"]
    t = t[t["Status"] != pl.NOUSE]
    t = t[[d is not None and d <= plan_date + timedelta(7) for d in t["Line stops"]]]
    return t.sort_values("Chairs per day", ascending=False)


def dead_stock(state):
    """RM01 stock that no BOM uses and the line has not drawn."""
    inv, bom, mv = state["raw"]["Inventory Dump"], state["raw"]["Box<>Comp"], state["raw"]["RM to SF-311"]
    name = next((c for c in inv if en.norm(c) == "materialdescription"), None)
    kind = next((c for c in inv if en.norm(c) == "materialtype"), None)
    d = inv[(inv["Unrestricted"] > 0) & ~inv["Material"].isin(bom["Component"]) & ~inv["Material"].isin(mv["Material"])]
    if kind:  # consumables and spares are not in a BOM by nature
        d = d[d[kind].isin(["ROH", "VERP", "HALB"])]
    val = d["Value Unrestricted"].map(en.num) if "Value Unrestricted" in d else 0.0
    return pd.DataFrame({"Material": d["Material"], "Description": d[name] if name else "", "RM01 stock": d["Unrestricted"],
                         "Stock value": val}).sort_values("Stock value", ascending=False).reset_index(drop=True)


def price_gaps(state, built, plan_date, days=240):
    """Same material bought from two vendors at different latest prices."""
    po = state["raw"]["Open PO"]
    po = po.rename(columns={c: "Price unit" for c in po if en.norm(c) == "priceunit"})
    if not {"Net Price", "Price unit", "Currency", "Order Unit"} <= set(po):
        return pd.DataFrame()
    po = po[po["Item Category"].map(en.blank) & po["Deletion indicator"].map(en.blank) & (po["Currency"] == "INR")]
    po = po[[d is not None and (plan_date - d).days <= days for d in po["Document Date"]]]
    po = po.assign(Price=po["Net Price"].map(en.num) / po["Price unit"].map(en.num).replace(0, 1),
                   Code=po["Supplier/Supplying Plant"].map(pl.vendor_code))
    last = po[po["Price"] > 0].sort_values("Document Date").drop_duplicates(["Material", "Code"], keep="last")
    rows = []
    for m, g in last.groupby("Material"):
        x = built["mats"].get(m)
        if x is None or x.unused or len(g) < 2 or g["Order Unit"].nunique() > 1:
            continue
        g = g.sort_values("Price")
        lo, hi = g.iloc[0], g.iloc[-1]
        gap = hi["Price"] - lo["Price"]
        if gap / hi["Price"] < 0.02:
            continue
        rows.append({"Material": m, "Description": x.name, "Lowest price": lo["Price"], "Lowest vendor": lo["Supplier/Supplying Plant"],
                     "Highest price": hi["Price"], "Highest vendor": hi["Supplier/Supplying Plant"], "Gap %": 100 * gap / hi["Price"],
                     "Monthly use": x.rate[0] * state["settings"]["Working days per month"],
                     "Most you could save a month": gap * x.rate[0] * state["settings"]["Working days per month"]})
    return pd.DataFrame(rows).sort_values("Most you could save a month", ascending=False).reset_index(drop=True) if rows else pd.DataFrame()


def bom_check(state, built):
    """Where BOM use and real line use disagree by more than 40%."""
    use, span = en.line_use(state["raw"])
    if use.empty:
        return use, None
    use = use[(use["Expected"] > 0) & ~use["Ratio"].between(0.6, 1.4)].copy()
    first = state["raw"]["Box<>Comp"].drop_duplicates("Component").set_index("Component")
    rules = state["rules"].set_index("Material")["Use factor"]
    df = pd.DataFrame({"Material": use.index, "Description": first["Object description"].reindex(use.index).values,
                       "BOM says": use["Expected"].values, "Line drew": use["Drawn"].values, "Drawn / BOM": use["Ratio"].values, "Last 2 weeks": use["Recent ratio"].values,
                       "App plans on": [built["mats"][c].source if c in built["mats"] and not built["mats"][c].unused else "not planned" for c in use.index],
                       "Use factor": rules.reindex(use.index).fillna(0).values})
    return df.sort_values("BOM says", ascending=False).reset_index(drop=True), span


def output(state, plan_date):
    """Chairs planned against chairs booked into FG01, by day, and the last four weeks."""
    made, plan = en.chairs_made(state["raw"]), state["raw"][en.HIST]
    if made.empty or plan.empty:
        return None
    # only whole days that both sources cover
    hi = min(max(made["Date"]) - timedelta(1), max(plan["Date"]), plan_date - timedelta(1))
    lo = max(min(made["Date"]), min(plan["Date"]))
    if (hi - lo).days < 14:
        return None
    day = pd.DataFrame({"Planned": plan.groupby("Date")["Plan"].sum(), "Made": made.groupby("Date")["Plan"].sum()}).fillna(0)
    day = day[[lo <= d <= hi for d in day.index]].sort_index()
    last = day[[d > hi - timedelta(28) for d in day.index]]
    work = max(1, int((last["Planned"] > 0).sum()))
    both = pd.DataFrame({"Planned": plan[[lo <= d <= hi for d in plan["Date"]]].groupby("SKU")["Plan"].sum(),
                         "Made": made[[lo <= d <= hi for d in made["Date"]]].groupby("SKU")["Plan"].sum()}).fillna(0)
    both["Made %"] = 100 * both["Made"] / both["Planned"].where(both["Planned"] > 0)
    return {"day": day, "sku": both.sort_values("Planned", ascending=False), "from": lo, "to": hi,
            "made": last["Made"].sum() / work, "planned": last["Planned"].sum() / work}


def receipts(state):
    g = state["raw"]["GRN-101"]
    return g[(g["Storage Location"].astype(str) == "RM01") & (g["Movement Type"] == "101")]


def trips(state):
    """How often each vendor delivers, from invoices in the GRN dump."""
    g = receipts(state)
    if g.empty or not {"Reference", "Purchase order"} <= set(g):
        return pd.DataFrame()
    po = state["raw"]["Open PO"].drop_duplicates("Purchasing Document").set_index("Purchasing Document")
    g = g.assign(Vendor=g["Purchase order"].map(po["Supplier/Supplying Plant"]), Inv=g["Reference"].map(lambda x: en.norm(en.code(x))))
    g = g[g["Vendor"].notna() & ~g["Purchase order"].map(po["Item Category"]).astype(str).eq("U")]
    if g.empty:
        return pd.DataFrame()
    weeks = max(1.0, ((max(g["Posting Date"]) - min(g["Posting Date"])).days + 1) / 7)
    v = g.groupby("Vendor").agg(**{"Invoices": ("Inv", "nunique"), "Days with a GRN": ("Posting Date", "nunique"),
                                   "Materials": ("Material", "nunique"), "Last GRN": ("Posting Date", "max")})
    v["Materials per invoice"] = g.groupby(["Vendor", "Inv"])["Material"].nunique().groupby("Vendor").mean()
    v["GRN days per week"] = v["Days with a GRN"] / weeks
    return v.sort_values("Invoices", ascending=False).reset_index()


def ran_low(state, built):
    """RM01 stock on past days, worked back from today through GRNs and issues."""
    mv, g = state["raw"]["RM to SF-311"], receipts(state)
    out = mv[mv["Storage Location"].astype(str) == "RM01"]
    if g.empty or out.empty:
        return pd.DataFrame()
    lo = max(min(d for d in out["Posting Date"] if d), min(d for d in g["Posting Date"] if d))
    hi = max(d for d in out["Posting Date"] if d)
    days = [lo + timedelta(i) for i in range((hi - lo).days + 1)]
    work = [i for i, d in enumerate(days) if d.weekday() != 6]
    cols = ["Posting Date", "Material", "Quantity"]
    moves = pd.concat([out[cols], g[cols]]).groupby(["Material", "Posting Date"])["Quantity"].sum()
    drawn = -out.groupby("Material")["Quantity"].sum()
    rows = []
    for m in built["mats"].values():
        if m.unused or drawn.get(m.code, 0) <= 0 or m.code not in moves.index:
            continue
        d = moves[m.code].reindex(days).fillna(0).to_numpy()
        close = m.stock - (d[::-1].cumsum()[::-1] - d)
        if close.min() < -0.02 * drawn[m.code]:
            continue  # other movements are missing, so the past cannot be rebuilt
        use = drawn[m.code] / len(work)
        low = sum(close[i] < use for i in work)
        if low:
            rows.append({"Material": m.code, "Description": m.name, "Vendor": m.vendor, "Working days below 1 day of stock": low,
                         "Share of days %": 100 * low / len(work), "Minimum days now": m.min_days, "Days left": m.stock / use})
    return pd.DataFrame(rows).sort_values("Working days below 1 day of stock", ascending=False).reset_index(drop=True) if rows else pd.DataFrame()
