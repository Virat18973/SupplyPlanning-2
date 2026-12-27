"""Turns stock, run rates and lots into today's work: what is running out,
what each vendor should send, what to chase and which POs to raise."""
import math
from datetime import timedelta

import numpy as np
import pandas as pd

import engine as en

N = 150          # days simulated
OTHER_CODE = "GRN booked under"
EXTRA_FILL = 15  # most extra days of cover added to fill a truck

RISK, TODAY, WATCH, OK, HIGH, NODATA, NOUSE = (
    "On the verge", "Dispatch today", "Watch this week", "Healthy", "Too much stock", "Vendor data missing",
    "Not drawn by line")
ORDER = [RISK, TODAY, WATCH, NODATA, HIGH, OK, NOUSE]


def workday(d):
    return d + timedelta(1) if d.weekday() == 6 else d


def usable_day(dispatch, transit, grn):
    """Dispatch day -> day the material can be used, after transit and GRN."""
    arrival = workday(dispatch + timedelta(int(transit)))
    return arrival, en.next_working(arrival, grn)


# ---------- GRN matching ----------
def match_grn(state):
    """Close lots from GRNs on the same PO and material, oldest lot first.

    Only GRNs posted after the lot was created count. Recomputed in full each time,
    so running it twice changes nothing. Returns the lots it changed.
    """
    lots, g = state["lots"], state["raw"]["GRN-101"]
    if lots.empty:
        return []
    rm = g[(g["Storage Location"].astype(str) == "RM01") & g["Movement Type"].isin(["101", "102"])]
    rm_ref = rm["Reference"].map(lambda x: en.norm(en.code(x))) if "Reference" in rm else pd.Series("", index=rm.index)
    g = rm[rm["Material"].isin(lots["Material"])]
    # an invoice names its lot exactly, whenever the GRN was posted
    settled = set()
    changed = []
    ref = g["Reference"].map(lambda x: en.norm(en.code(x))) if "Reference" in g else pd.Series("", index=g.index)
    for i, lot in lots.iterrows():
        inv = en.norm(lot["Invoice No"])
        if not inv or lot["Status"] == "Cancelled":
            continue
        hit = g[(g["Material"] == lot["Material"]) & (ref == inv)]
        if hit.empty:  # same invoice and same quantity, but booked under another material code
            other = rm[(rm_ref == inv) & (rm["Material"] != lot["Material"])].groupby("Material")["Quantity"].sum()
            other = other[(other - lot["Quantity"]).abs() <= 0.005 * lot["Quantity"]]
            if len(other) == 1:
                settled.add(lot["Lot ID"])
                if lot["Status"] != "Received":
                    lots.at[i, "Received Qty"], lots.at[i, "Status"] = lot["Quantity"], "Received"
                    lots.at[i, "Remarks"] = f"{OTHER_CODE} {other.index[0]}. {lot['Remarks']}".strip()
                    changed.append((lot["Lot ID"], lot["Material"], lot["Quantity"], lot["Quantity"], "Received"))
                continue
        old = [d is not None and lot["Created"] is not None and d <= lot["Created"] for d in hit["Posting Date"]]
        net = sum(-abs(q) if m == "102" else q for q, m in zip(hit["Quantity"], hit["Movement Type"]))
        # an older GRN closes the lot only if the quantity agrees; otherwise it is shown as a check
        if hit.empty or (all(old) and abs(net - lot["Quantity"]) > 0.05 * lot["Quantity"]):
            continue
        got = max(0.0, min(net, lot["Quantity"]))
        status = "Received" if got >= 0.95 * lot["Quantity"] else "Arrived, GRN pending" if lot["Status"] == "Received" else lot["Status"]
        settled.add(lot["Lot ID"])
        g = g.drop(hit.index)
        ref = ref.drop(hit.index)
        if (got, status) != (lot["Received Qty"], lot["Status"]):
            lots.at[i, "Received Qty"], lots.at[i, "Status"] = got, status
            changed.append((lot["Lot ID"], lot["Material"], got, lot["Quantity"], status))
    has_po = "Purchase order" in g
    rec = [[m, p if has_po else "", d, -abs(q) if mv == "102" else q] for m, p, d, q, mv in zip(
        g["Material"], g["Purchase order"] if has_po else [""] * len(g), g["Posting Date"],
        g["Quantity"], g["Movement Type"]) if d]
    live = lots[(lots["Status"] != "Cancelled") & ~lots["Lot ID"].isin(settled)]
    far = en.date(9999, 1, 1)
    groups = live.assign(_a=[d or far for d in live["Arrival Date"]]).sort_values(["_a", "Lot ID"])
    # lots with a PO take their receipts first, lots without one take what is left
    for no_po in (False, True):
        part = groups[(groups["PO Number"] == "") == no_po]
        for (m, po), rows in part.groupby(["Material", "PO Number"], sort=False):
            mine = [r for r in rec if r[0] == m and (no_po or r[1] == po or not has_po)]
            for i, lot in rows.iterrows():
                if not lot["Created"]:
                    continue
                ok = [r for r in mine if r[2] > lot["Created"]]
                net = max(0.0, sum(r[3] for r in ok))
                got = min(net, lot["Quantity"])
                left = got
                for r in ok:  # use up what this lot took, reversals included
                    if r[3] < 0:
                        left += -r[3]
                        r[3] = 0
                for r in ok:
                    take = min(left, r[3])
                    r[3] -= take
                    left -= take
                before = (lot["Received Qty"], lot["Status"])
                if got == 0 and lot["Received Qty"] == 0:
                    continue  # includes lots marked Received by hand
                status = lot["Status"]
                if got >= 0.95 * lot["Quantity"]:
                    status = "Received"
                elif status == "Received" and lot["Received Qty"] > got:
                    status = "Arrived, GRN pending"  # the GRN was reversed
                if before != (got, status):
                    lots.at[i, "Received Qty"], lots.at[i, "Status"] = got, status
                    changed.append((lot["Lot ID"], m, got, lot["Quantity"], status))
    return changed


# ---------- inputs per material ----------
class Mat:
    pass


def vendor_code(s):
    return str(s).strip()[:6]


def open_pos(state, plan_date):
    """Open PO lines that can be called off, less lots already planned on them."""
    po = state["raw"]["Open PO"]
    age = state["settings"]["Ignore POs older than days"]
    po = po[po["Deletion indicator"].map(en.blank) & po["Item Category"].map(en.blank)
            & (po["Still to be delivered (qty)"] > 0)]
    po = po[[d is None or (plan_date - d).days <= age for d in po["Document Date"]]]
    ordered = po["Order Quantity"].map(en.num) if "Order Quantity" in po else po["Still to be delivered (qty)"] * 0
    if "Quantity in SKU" in po:
        ordered = po["Quantity in SKU"].map(en.num)
    if {"Quantity in SKU", "Order Quantity"} <= set(po):  # PO unit can differ from the stock unit
        sku, order = po["Quantity in SKU"].map(en.num), po["Order Quantity"].map(en.num)
        po = po.assign(**{"Still to be delivered (qty)": po["Still to be delivered (qty)"] *
                          (sku / order.where(order > 0)).fillna(1).where(sku > 0, 1)})
    po = po.assign(Ordered=ordered.reindex(po.index), Code=po["Supplier/Supplying Plant"].map(vendor_code),
                   Date=[d or en.date(2000, 1, 1) for d in po["Document Date"]])
    po = po.groupby(["Material", "Code", "Purchasing Document"], as_index=False).agg(
        Vendor=("Supplier/Supplying Plant", "first"), Date=("Date", "min"),
        Balance=("Still to be delivered (qty)", "sum"), Ordered=("Ordered", "sum"))
    po = po[po["Balance"] >= 0.05 * po["Ordered"]]  # a PO that is 95% received is finished
    lots = state["lots"]
    live = lots[lots["Status"].isin(en.OPEN_STATUSES)]
    used = (live["Quantity"] - live["Received Qty"]).groupby([live["Material"], live["PO Number"]]).sum()
    po["Free"] = [max(0.0, b - used.get((m, p), 0)) for m, p, b in
                  zip(po["Material"], po["Purchasing Document"], po["Balance"])]
    return po.sort_values("Date")


def materials(state, plan_date):
    raw, cfg = state["raw"], state["settings"]
    rates = en.run_rates(raw, cfg, plan_date)
    use, _ = en.line_use(raw)
    use = use.to_dict("index")
    fix = cfg["Correct BOM by line use (1 yes, 0 no)"]
    inv = raw["Inventory Dump"]
    inv = inv[inv["Storage location"].astype(str) == "RM01"]
    stock = inv.groupby("Material")["Unrestricted"].sum()
    qc = inv.groupby("Material")["Quality Inspection"].sum()
    val = inv["Value Unrestricted"].map(en.num) if "Value Unrestricted" in inv else inv["Unrestricted"] * 0
    value = val.groupby(inv["Material"]).sum()
    line = raw["SF01 Inventory"].groupby("Material")["Unrestricted"].sum()
    bom = raw["Box<>Comp"]
    first = bom.drop_duplicates("Component").set_index("Component")
    vm = raw["VendorMaster1"].assign(Code=raw["VendorMaster1"]["Vendor Code"].map(vendor_code))
    typical = {k: tuple(x) for k, x in vm.groupby("Code")[["Manufacturing", "Transportation", "Min Inventory new"]].median().iterrows()}
    vm = dict(tuple(vm.groupby("Item Code")))
    pos = open_pos(state, plan_date)
    po_by = dict(tuple(pos.groupby("Material")))
    rules = state["rules"].set_index("Material")
    lots = state["lots"]
    live = lots[lots["Status"].isin(en.OPEN_STATUSES)]
    lots_by = dict(tuple(live.groupby("Material")))
    dates = [plan_date + timedelta(i) for i in range(N)]
    work = np.array([d.weekday() != 6 for d in dates])
    out = {}
    for code, r in rates.iterrows():
        if r.max() <= 0:
            continue
        m = Mat()
        m.code, m.name, m.unit = code, str(first["Object description"].get(code, "")), str(
            first["Base Unit of Measure"].get(code, ""))
        m.stock, m.qc, m.line = (float(x.get(code, 0)) for x in (stock, qc, line))
        m.value = float(value.get(code, 0))
        rule = rules.loc[code] if code in rules.index else None
        g = lambda c: float(rule[c]) if rule is not None else 0.0
        factor = g("Use factor")
        # in the BOM, but the line has not drawn any for weeks: replaced, made in-house or a BOM error
        seen = use.get(code)
        m.unused = bool(fix and not factor and seen and seen["Drawn"] <= 0)
        m.source = "your factor" if factor else "plan"
        if fix and not factor and seen and seen["Expected"] > 0 and seen["Drawn"] > 0:
            old, new = seen["Ratio"], en.num(seen["Recent ratio"])
            if max(old, new) < 0.4:  # far less than the BOM says, lately too
                factor, m.source = max(old, new), "line use"
            elif min(old, new) > 2:  # far more than the BOM says, lately too
                factor, m.source = min(old, new), "line use"
        m.rate = np.array([en.rate_on(r, workday(d)) for d in dates]) * (factor or 1.0)  # per working day
        m.use = m.rate * work
        v = vm.get(code)
        m.has_vm = v is not None
        m.min_days = float(v["Min Inventory new"].max()) if m.has_vm else 0.0
        m.minimum = m.min_days * m.rate
        m.max_disp, m.gap, m.pack, m.truck = (g(c) for c in en.RULE_COLS[2:6])
        m.gap = int(m.gap) or 1
        # vendor: your choice, else the newest open PO, else the vendor master
        p = po_by.get(code)
        want = rule["Preferred vendor code"] if rule is not None else ""
        free = p[p["Free"] > 0] if p is not None else None
        m.vcode, m.vendor = "", ""
        if want:
            m.vcode = vendor_code(want)
        elif free is not None and len(free):
            m.vcode = free.iloc[-1]["Code"]
        elif p is not None and v is None:
            m.vcode = p.iloc[-1]["Code"]
        elif m.has_vm:
            m.vcode = v.sort_values("Total Lead time").iloc[0]["Code"]
        if p is not None and (p["Code"] == m.vcode).any():
            m.vendor = str(p[p["Code"] == m.vcode].iloc[-1]["Vendor"])
        elif m.has_vm and (v["Code"] == m.vcode).any():
            m.vendor = str(v[v["Code"] == m.vcode].iloc[0]["Vendor"])
        else:
            m.vendor = m.vcode
        m.pos = [[x["Purchasing Document"], x["Free"]] for _, x in free[free["Code"] == m.vcode].iterrows()] \
            if free is not None else []
        m.po_free = sum(x[1] for x in m.pos)
        m.po_total = float(p["Balance"].sum()) if p is not None else 0.0
        if m.has_vm:
            row = v[v["Code"] == m.vcode]
            row = row if len(row) else v
            m.make, m.transit = float(row["Manufacturing"].max()), float(row["Transportation"].max())
            total = float(row["Total Lead time"].max())
            if m.make + m.transit == 0:  # only the total is filled in
                m.transit = min(total, 3)
                m.make = total - m.transit
            m.moq = float(row["MOQ"].max())
        else:
            m.make = m.transit = m.moq = 0.0
        m.assumed = False
        if not m.has_vm and m.vcode in typical:  # borrow the usual days of this vendor
            m.make, m.transit, m.min_days = typical[m.vcode]
            m.minimum = m.min_days * m.rate
            m.has_vm = m.assumed = True
        # lots on the way. A late lot is a risk, but it should not be ordered twice.
        m.sure, m.hoped, m.lots, m.late, m.gate = np.zeros(N), np.zeros(N), [], 0.0, 0.0
        for _, x in lots_by.get(code, lots.iloc[:0]).iterrows():
            q = max(0.0, x["Quantity"] - x["Received Qty"])
            d = x["Arrival Date"]
            if x["Status"] == "Arrived, GRN pending":
                day, kind = en.next_working(plan_date, cfg["GRN days"]), "sure"
                m.gate += q
            elif d is None or d < plan_date:
                m.late += q
                day, kind = en.next_working(workday(plan_date + timedelta(1)), cfg["GRN days"]), "hoped"
                if d is None or (plan_date - d).days > 7:
                    kind = "stale"
            else:
                day, kind = en.next_working(workday(d), cfg["GRN days"]), "sure"
            i = (day - plan_date).days
            m.lots.append((day, q, x["Status"], d, kind))
            if i < N and kind != "stale":
                m.hoped[i] += q
                if kind == "sure":
                    m.sure[i] += q
        m.base = m.stock + np.cumsum(m.sure - m.use)  # what is certain
        m.sim = m.stock + np.cumsum(m.hoped - m.use)  # used to suggest lots
        m.new, m.first = np.zeros(N), None
        out[code] = m
    return out


# ---------- vendor plan ----------
def step(q, pack):
    """Pack size if known, otherwise a round number that suits the quantity."""
    return pack if pack > 0 else 100 if q >= 1000 else 10 if q >= 100 else 1


def round_up(q, pack):
    s = step(q, pack)
    return math.ceil(round(q / s, 6)) * s


def suggest(state, mats, plan_date):
    """Joint plan per vendor: the most urgent material sets the truck date, the
    vendor's other materials due soon ride along, and spare space is shared out
    so their stock lasts about equally long."""
    cfg = state["settings"]
    grn, ahead, window = cfg["GRN days"], cfg["Plan ahead days"], cfg["Combine within days"]
    span = math.ceil(cfg["Cover days per lot"] * 7 / 6)
    start = workday(plan_date)
    vendors = {}
    for m in mats.values():
        if m.has_vm and m.vcode and not m.unused:
            m.earliest = start if m.po_free > 0 else workday(start + timedelta(int(m.make)))
            m.first = m.earliest
            vendors.setdefault(m.vcode, []).append(m)
    rows = []
    for vcode, ms in vendors.items():
        for trip in range(1, 80):
            due = []
            for m in ms:
                arr, usable = usable_day(m.earliest, m.transit, grn)
                k = (usable - plan_date).days
                if k >= N:
                    continue
                gap = m.minimum[k:] - m.sim[k:]
                bad = np.nonzero(gap > 1e-6)[0]
                if not len(bad):
                    continue
                if m.max_disp:  # a small vendor must start early enough to send it in parts
                    trips = np.ceil(gap[bad] / m.max_disp)  # 7/6 allows for Sundays
                    need = int((k + bad - np.ceil((trips - 1) * m.gap * 7 / 6)).min())
                else:
                    need = k + int(bad[0])
                d = m.earliest  # latest dispatch that is still usable in time
                while True:
                    nxt = workday(d + timedelta(1))
                    if (usable_day(nxt, m.transit, grn)[1] - plan_date).days > need:
                        break
                    d = nxt
                # inside the window, or already as early as this vendor can manage
                if (d - plan_date).days <= ahead or need <= k:
                    due.append((d, m))
            if not due:
                break
            truck_day = min(d for d, _ in due)
            on = [m for d, m in due if d <= truck_day + timedelta(window) and m.earliest <= truck_day]
            load = {}
            for m in on:
                k = (usable_day(truck_day, m.transit, grn)[1] - plan_date).days
                q = float((m.minimum[k:k + span] - m.sim[k:k + span]).max())
                if m.max_disp:
                    q = min(round_up(q, m.pack), m.max_disp)
                else:
                    q = round_up(q, m.pack)
                    if q > m.po_free:  # MOQ matters only for what needs a new PO
                        q = m.po_free + round_up(max(q - m.po_free, m.moq), m.pack)
                load[m.code] = [m, q, k, "Due", q]
            full, trucks = None, None
            if cfg["Fill trucks (1 yes, 0 no)"] and all(x[0].truck > 0 for x in load.values()):
                share = lambda: sum(x[1] / x[0].truck for x in load.values())
                trucks = max(1, math.ceil(share() - 0.02))
                for m in ms:  # materials that may use the spare space
                    if m.code not in load and m.truck > 0 and m.earliest <= truck_day and m.po_free > 0:
                        k = (usable_day(truck_day, m.transit, grn)[1] - plan_date).days
                        if k < N:
                            load[m.code] = [m, 0.0, k, "Fills the truck", 0.0]
                cap = lambda m: m.min_days + cfg["Cover days per lot"] + EXTRA_FILL
                cover = lambda x: (x[0].sim[x[2]] + x[1]) / max(x[0].rate[x[2]], 1e-9)
                stuck = set()
                while len(stuck) < len(load):
                    x = min((x for c, x in load.items() if c not in stuck), key=cover)
                    m = x[0]
                    add = m.pack or m.rate[x[2]]
                    if (share() + add / m.truck > trucks or cover(x) + 1 > cap(m)
                            or x[1] + add > max(m.po_free, 0) or (m.max_disp and x[1] + add > m.max_disp)):
                        stuck.add(m.code)
                    else:
                        x[1] += add
                for x in load.values():  # back down to a round number, never below what is due
                    s = step(x[1], x[0].pack)
                    x[1] = max(x[4], math.floor(round(x[1] / s, 6)) * s)
                load = {c: x for c, x in load.items() if x[1] > 0}
                full = share() / trucks
            for m, q, k, why, _ in load.values():
                arrival, usable = usable_day(truck_day, m.transit, grn)
                left_rate = max(m.rate[k], 1e-9)
                m.sim[k:] += q
                m.new[k] += q
                m.earliest = workday(truck_day + timedelta(m.gap))
                note = ""
                if not m.max_disp and q > 45 * left_rate:
                    note = f"This is {q / left_rate:.0f} days of use because of the MOQ"
                need, parts = q, []
                for p in m.pos:
                    take = min(need, p[1])
                    if take > 0:
                        parts.append((p[0], take))
                        p[1] -= take
                        need -= take
                m.po_free = sum(p[1] for p in m.pos)
                if need > 1e-6:
                    parts.append(("", need))
                for po, part in parts:
                    rows.append({"Vendor": m.vendor, "Material": m.code, "Description": m.name, "Quantity": part,
                                 "Unit": m.unit, "Dispatch Date": truck_day, "Arrival Date": arrival,
                                 "PO Number": po, "Reason": why, "Truck full": full, "Trucks": trucks,
                                 "Cover after (days)": m.sim[k] / left_rate, "Usable": usable,
                                 "Note": ". ".join(x for x in ("" if po else "Raise PO first", note) if x)})
    cols = ["Vendor", "Material", "Description", "Quantity", "Unit", "Dispatch Date", "Arrival Date", "PO Number",
            "Reason", "Truck full", "Trucks", "Cover after (days)", "Usable", "Note"]
    df = pd.DataFrame(rows, columns=cols)
    return df.sort_values(["Dispatch Date", "Vendor", "Material"]).reset_index(drop=True) if len(df) else df


# ---------- today's picture ----------
def first_below(arr, level):
    hit = np.nonzero(arr < level - 1e-6)[0]
    return int(hit[0]) if len(hit) else None


def work_days_between(a, b):
    return sum((a + timedelta(i)).weekday() != 6 for i in range(max(0, (b - a).days)))


def build(state, plan_date):
    """Everything the screens need, in one go."""
    cfg = state["settings"]
    mats = materials(state, plan_date)
    if not mats:
        raise en.PlannerError("No material has any use. Check that 'Forecast' material codes "
                              "match the ones in 'Box<>Comp'.")
    plan = suggest(state, mats, plan_date)
    start = workday(plan_date)
    bom = state["raw"]["Box<>Comp"]
    by_month = en.sku_rates(state["raw"], cfg, plan_date)
    sku_rate = by_month[[m for m in by_month.columns if m <= start][-1] if by_month.columns[0] <= start else by_month.columns[0]]
    skus = bom[bom["Material"].isin(sku_rate[sku_rate > 0].index)].drop_duplicates(["Material", "Component"])
    chairs = skus["Material"].map(sku_rate).groupby(skus["Component"]).agg(["count", "sum"])
    must = plan[plan["Reason"] == "Due"]
    firsts = must.drop_duplicates("Material").set_index("Material") if len(must) else must
    today_qty = plan[plan["Dispatch Date"] <= start].groupby("Material")["Quantity"].sum() if len(plan) else {}
    rows = []
    for m in mats.values():
        out = first_below(m.base, 0)
        low = first_below(m.base - m.minimum, 0)
        out_day = plan_date + timedelta(out) if out is not None else None
        low_day = plan_date + timedelta(low) if low is not None else None
        s = firsts.loc[m.code] if len(must) and m.code in firsts.index else None
        line_out = first_below(m.base + m.line, 0)
        # working days without stock before a lot on the way, or the first possible new one, can be used
        extra = m.line if cfg["Count line stock in urgency (1 yes, 0 no)"] else 0.0
        full = m.base + extra + np.cumsum(m.new)
        out = first_below(m.base + extra, 0)
        gap = 0
        if out is not None and m.first:
            reach = (usable_day(m.first, m.transit, cfg["GRN days"])[1] - plan_date).days
            i, stop = out, min(N, max(reach, cfg["Plan ahead days"]))  # later days are not planned yet
            while i < stop and full[i] < -1e-6:
                gap += m.use[i] > 0
                i += 1
        stop_day = plan_date + timedelta(out) if out is not None else None
        left = work_days_between(plan_date, stop_day) if stop_day else None
        rate = max(m.rate[0], 1e-9)
        alone = first_below(m.stock - np.cumsum(m.use), 0)  # stock only, nothing arriving
        days_left = m.use[:alone].astype(bool).sum() + (m.stock - m.use[:alone].sum()) / m.use[alone] if alone is not None else N
        too_much = m.min_days + max(m.moq / rate, cfg["Cover days per lot"]) + EXTRA_FILL
        if m.unused:
            status = NOUSE
        elif stop_day and (left <= cfg["On the verge within days"] or gap > 0):
            status = RISK
        elif not m.has_vm:
            status = NODATA
        elif s is not None and s["Dispatch Date"] <= start:
            status = TODAY
        elif (low_day and low_day <= plan_date + timedelta(7)) or (
                s is not None and s["Dispatch Date"] <= plan_date + timedelta(7)) or m.late:
            status = WATCH
        elif days_left > too_much:
            status = HIGH
        else:
            status = OK
        # quickest fix first: at the gate, then QC, then a late truck, then a new lot
        do = []
        if status in (RISK, TODAY, WATCH):
            if m.gate:
                do.append(f"Finish GRN for {m.gate:,.0f} at the gate")
            if m.qc and low_day and low_day <= plan_date + timedelta(7):
                do.append(f"Clear {m.qc:,.0f} from QC")
            if m.late:
                do.append(f"Chase the late {m.late:,.0f}")
            sure = sorted(x for x in m.lots if x[4] == "sure" and x[2] != "Arrived, GRN pending")
            if out_day and sure and sure[0][0] > out_day and out_day <= plan_date + timedelta(7):
                do.append(f"Bring forward the {sure[0][1]:,.0f} due {sure[0][3]:%d %b}")
            if s is not None and s["Dispatch Date"] <= start:
                do.append(f"Get {today_qty[m.code]:,.0f} dispatched today")
            elif s is not None and s["PO Number"] == "" and status == RISK:
                do.append("Raise a PO now")
            elif s is not None and s["Dispatch Date"] <= plan_date + timedelta(7):
                do.append(f"Next dispatch {s['Dispatch Date']:%d %b}")
            if not do and sure:
                do.append(f"Make sure the {sure[0][1]:,.0f} due {sure[0][3]:%d %b} is on time")
            if not do and s is None:
                do.append("No vendor or PO found. Arrange supply")
            if not do:
                do.append("Raise a PO" if s["PO Number"] == "" else f"Next dispatch {s['Dispatch Date']:%d %b}")
        elif status == NOUSE:
            do.append("In the BOM, but not drawn for weeks. Check the BOM" if m.stock <= 0 else "Stock is sitting. Check if it is still used")
        elif status == NODATA:
            do.append("Add this material to VendorMaster1")
        elif status == HIGH:
            do.append("Hold dispatches" if m.lots else "Do not call off more")
        if status in (OK, HIGH) and m.code in today_qty:
            status, do = OK, [f"Send {today_qty[m.code]:,.0f} to fill today's truck"]
        # PO need as in Kanban: this month + next month + minimum, less stock, less open PO
        end = (plan_date.replace(day=1) + timedelta(62)).replace(day=1)
        need = m.use[:(end - plan_date).days].sum() + m.minimum[0] - m.stock
        raise_po = need - m.po_total
        raise_po = round_up(max(raise_po, m.moq), m.pack) if m.has_vm and not m.unused and raise_po > 1e-6 else 0
        excess = max(0.0, m.stock - too_much * rate) if status == HIGH else 0.0
        rows.append({
            "Status": status, "Material": m.code, "Description": m.name, "What to do": ". ".join(do),
            "Days left": days_left, "Runs out": out_day,
            "Line stops": plan_date + timedelta(line_out) if line_out is not None else None,
            "Days short": gap, "Vendor": m.vendor, "Unit": m.unit, "RM01 stock": m.stock, "At gate": m.gate,
            "QC hold": m.qc, "Line stock": m.line, "On the way": sum(x[1] for x in m.lots if x[4] != "stale"),
            "Late": m.late, "Use per day": m.rate[0], "Use based on": m.source, "Minimum": m.minimum[0], "Open PO": m.po_total,
            "Chairs per day": float(chairs["sum"].get(m.code, 0)), "SKUs": int(chairs["count"].get(m.code, 0)),
            "Lead time from": "vendor average" if m.assumed else "VendorMaster" if m.has_vm else "",
            "PO to raise": raise_po, "Stock value": m.value,
            "Excess value": m.value * excess / m.stock if m.stock > 0 else 0.0})
    t = pd.DataFrame(rows)
    far = en.date(9999, 1, 1)
    t["_s"] = t["Status"].map(ORDER.index)
    t["_d"] = [d or far for d in t["Line stops"]]
    t = t.sort_values(["_s", "_d", "Days left"]).drop(columns=["_s", "_d"]).reset_index(drop=True)
    return {"table": t, "plan": plan, "mats": mats, "chase": chase(state, plan_date, mats), "start": start}


def chase(state, plan_date, mats):
    """Lots that need a call today, most urgent first."""
    lots = state["lots"]
    lots = lots[lots["Status"].isin(en.OPEN_STATUSES)]
    rows = []
    for _, x in lots.iterrows():
        d, s = x["Arrival Date"], x["Status"]
        if s == "Arrived, GRN pending":
            why, rank = "At the gate. Get the GRN done", 1
        elif d is None:
            why, rank = "No arrival date. Ask the vendor", 2
        elif d < plan_date:
            why, rank = f"{(plan_date - d).days} days late. Get a new date", 0
        elif d == plan_date:
            why, rank = "Due today", 3
        elif s == "Planned" and x["Dispatch Date"] and x["Dispatch Date"] <= plan_date:
            why, rank = "Should have been dispatched. Ask for the invoice", 2
        else:
            continue
        m = mats.get(x["Material"])
        rows.append({"Why": why, "Vendor": x["Vendor"], "Material": x["Material"],
                     "Description": m.name if m else "", "Quantity": x["Quantity"] - x["Received Qty"],
                     "Arrival Date": d, "PO Number": x["PO Number"], "Invoice No": x["Invoice No"], "Lot ID": x["Lot ID"],
                     "Remarks": x["Remarks"], "_r": rank})
    cols = ["Why", "Vendor", "Material", "Description", "Quantity", "Arrival Date", "PO Number", "Invoice No", "Lot ID", "Remarks", "_r"]
    return pd.DataFrame(rows, columns=cols).sort_values("_r", kind="stable").drop(columns="_r").reset_index(drop=True)


def approve(state, picked, today):
    """Turn approved suggestions into lots."""
    add = picked[["Material", "Vendor", "PO Number", "Quantity", "Dispatch Date", "Arrival Date"]].assign(
        Status="Planned", Created=today)
    old = state["lots"]
    return en.clean_lots(add if old.empty else pd.concat([old, add], ignore_index=True))


def message(vendor, firm, later, today):
    """Plain text for WhatsApp or email."""
    name = str(vendor)[6:].strip(" -") or vendor
    out = [f"Dispatch plan for {name}, {today:%d %b %Y}"]
    for title, d in (("Please dispatch:", firm), ("Coming up, quantities may change:", later)):
        if d is None or d.empty:
            continue
        out += ["", title]
        for day, g in d.sort_values("Dispatch Date").groupby("Dispatch Date"):
            out.append(f"{day:%a %d %b}")
            for _, x in g.iterrows():
                po = f", PO {x['PO Number']}" if x["PO Number"] else ""
                out.append(f"  {x['Material']} {x['Description']}: {x['Quantity']:,.0f} {'pcs' if x['Unit'] == 'N' else x['Unit']}{po}")
    out += ["", "Please confirm the quantities and dates, and send the invoice and vehicle number on dispatch."]
    return "\n".join(out)


def data_checks(built, lots=None):
    """Checks that need the finished plan."""
    t, out = built["table"], []
    if lots is not None and len(lots):
        x = lots[lots["Remarks"].str.startswith(OTHER_CODE)]
        if len(x):
            out.append(("Check", f"{len(x)} lots were booked at GRN under a different material code, so they were closed. Check which code is right.",
                        x[["Lot ID", "Material", "Vendor", "Invoice No", "Quantity", "Remarks"]]))
    x = t[t["Status"] == NODATA]
    if len(x):
        out.append(("Fix", f"{len(x)} materials have no vendor, lead time or open PO. Add them to VendorMaster.", x[["Material", "Description", "Days left"]]))
    x = t[(t["Lead time from"] == "vendor average") & (t["Status"] != NOUSE)]
    if len(x):
        out.append(("Check", f"{len(x)} materials are missing in VendorMaster. The app used the usual days of the same vendor.",
                    x[["Material", "Description", "Vendor"]]))
    x = t[t["Use based on"] == "line use"]
    if len(x):
        out.append(("Check", f"{len(x)} materials have a BOM far from real use, so the app plans on what the line draws. See Improve.",
                    x[["Material", "Description", "Use per day"]]))
    x = t[t["Status"] == NOUSE]
    if len(x):
        out.append(("Check", f"{len(x)} BOM materials were not drawn by the line in 8 weeks, so they are not planned.",
                    x[["Material", "Description", "RM01 stock", "Chairs per day"]]))
    return out
