"""Planning calculations and Excel reading/writing. No Streamlit code in here."""
import io
import math
import re
from datetime import date, datetime, timedelta

import pandas as pd

# tab name -> columns that must be present. Names match the Kanban workbook.
RAW_TABS = {
    "Inventory Dump": ["Material", "Storage location", "Unrestricted", "Quality Inspection"],
    "SF01 Inventory": ["Material", "Unrestricted"],
    "Open PO": ["Material", "Purchasing Document", "Still to be delivered (qty)",
                "Deletion indicator", "Item Category", "Supplier/Supplying Plant", "Document Date"],
    "RM to SF-311": ["Posting Date", "Material", "Storage Location", "Movement Type", "Quantity"],
    "GRN-101": ["Posting Date", "Material", "Storage Location", "Movement Type", "Quantity"],
    "Forecast": ["item_sku", "Material Code", "Current DRR"],
    "Box<>Comp": ["Material", "Component", "Object description",
                  "Base Unit of Measure", "Comp. Qty (BUn)"],
    "VendorMaster1": ["Item Code", "Vendor Code", "Vendor", "Manufacturing", "Transportation",
                      "Total Lead time", "MOQ", "Min Inventory new"],
}
ALIASES = {"VendorMaster1": ["VendorMaster"]}
RARE = ["Forecast", "Box<>Comp", "VendorMaster1"]
HIST = "Plan History"  # chairs planned per SKU and day, kept by the app
DAILY = ["Inventory Dump", "SF01 Inventory", "Open PO", "RM to SF-311", "GRN-101"]
HISTORY = ["RM to SF-311", "GRN-101"]  # merged by date; the others are replaced

LOT_COLS = ["Lot ID", "Material", "Vendor", "PO Number", "Quantity", "Dispatch Date", "Arrival Date",
            "Status", "Invoice No", "Vehicle No", "Received Qty", "Remarks", "Created"]
RULE_COLS = ["Material", "Preferred vendor code", "Max per dispatch", "Days between dispatches",
             "Pack size", "Pieces per full truck", "Use factor"]
STATUSES = ["Planned", "In transit", "Arrived, GRN pending", "Received", "Cancelled"]
OPEN_STATUSES = STATUSES[:3]
LOG_COLS = ["Time", "What", "Item", "Field", "Old", "New"]
SETTINGS = {"Working days per month": 25, "Plan on % of projection": 100, "GRN days": 1, "Cover days per lot": 10,
            "Plan ahead days": 21, "On the verge within days": 5, "Combine within days": 3, "Ignore POs older than days": 365,
            "Fill trucks (1 yes, 0 no)": 1,
            "Count line stock in urgency (1 yes, 0 no)": 1,
            "Correct BOM by line use (1 yes, 0 no)": 1}


class PlannerError(Exception):
    """A problem the user can fix. The message is shown as written."""


# ---------- cleaning ----------
def norm(x):
    return re.sub(r"[^a-z0-9]", "", str(x).lower())


def blank(x):
    return x is None or (isinstance(x, float) and math.isnan(x)) or x is pd.NaT or str(x).strip() == ""


def code(x):
    """Material codes and PO numbers as plain text: 3001000361.0 -> 3001000361"""
    if blank(x):
        return ""
    if isinstance(x, (int, float)):
        return str(int(x)) if float(x).is_integer() else str(x)
    s = str(x).strip()
    return s[:-2] if re.fullmatch(r"\d+\.0", s) else s


def num(x):
    """Numbers as SAP and Sheets write them: 1,828 / 16,70,26,313.96 / 100-"""
    if blank(x):
        return 0.0
    if isinstance(x, (int, float)):
        return float(x)
    s = str(x).replace(",", "").strip()
    if s.endswith("-"):
        s = "-" + s[:-1]
    try:
        return float(s)
    except ValueError:
        return 0.0


def day(x):
    """Dates as Excel dates or day-first text. Returns a date or None."""
    if blank(x):
        return None
    if isinstance(x, datetime):
        return x.date()
    if isinstance(x, date):
        return x
    if isinstance(x, (int, float)):
        return date(1899, 12, 30) + timedelta(days=int(x)) if 30000 < x < 80000 else None
    s = str(x).strip()
    if re.match(r"\d{4}-\d", s):
        d = pd.to_datetime(s, errors="coerce")
    else:
        d = pd.to_datetime(s, errors="coerce", dayfirst=True)
    return None if pd.isna(d) else d.date()


# ---------- reading ----------
def pick_table(raw, needed, tab):
    """Find the header row and keep the unbroken block of columns it starts.

    Kanban tabs have title rows on top and pivots to the right; both are ignored.
    """
    want = [norm(c) for c in needed]
    best_missing = needed
    for r in range(min(10, len(raw))):
        heads = [norm(v) if not blank(v) else "" for v in raw.iloc[r]]
        missing = [c for c, w in zip(needed, want) if w not in heads]
        if len(missing) < len(best_missing):
            best_missing = missing
        if missing:
            continue
        first = heads.index(want[0])
        lo = hi = first
        while lo > 0 and heads[lo - 1]:
            lo -= 1
        while hi + 1 < len(heads) and heads[hi + 1]:
            hi += 1
        if any(w not in heads[lo:hi + 1] for w in want):
            continue
        names, seen = [], {}
        official = dict(zip(want, needed))
        for c in range(lo, hi + 1):
            v = raw.iat[r, c]
            d = day(v) if not isinstance(v, (int, float)) and re.search(r"\d", str(v)) else None
            name = official.get(heads[c]) or (d.isoformat() if d else str(v).strip())
            seen[name] = seen.get(name, 0) + 1
            names.append(name if seen[name] == 1 else f"{name} ({seen[name]})")
        df = raw.iloc[r + 1:, lo:hi + 1].copy()
        df.columns = names
        key = needed[0] if needed[0] != "Posting Date" else "Material"
        if tab == "Forecast":
            key = "Material Code"
        keep = [not blank(v) and norm(v) != norm(key) for v in df[key]]
        return df[keep].reset_index(drop=True)
    raise PlannerError(f"'{tab}' is missing these columns: {', '.join(best_missing)}")


def tidy(df, tab):
    for c in ("Material", "Component", "Item Code", "Material Code", "Purchasing Document",
              "Purchase order", "Vendor Code"):
        if c in df:
            df[c] = df[c].map(code)
    for c in ("Unrestricted", "Quality Inspection", "Still to be delivered (qty)", "Quantity",
              "Comp. Qty (BUn)", "Manufacturing", "Transportation", "Total Lead time", "MOQ", "Min Inventory new"):
        if c in df:
            df[c] = df[c].map(num)
    if "Movement Type" in df:
        df["Movement Type"] = df["Movement Type"].map(code)
    for c in ("Posting Date", "Document Date"):
        if c in df:
            df[c] = df[c].map(day)
    return df


def read_raw(data, sheet):
    return pd.read_excel(io.BytesIO(data), sheet_name=sheet, header=None, engine="calamine")


def sheet_names(data):
    try:
        return pd.ExcelFile(io.BytesIO(data), engine="calamine").sheet_names
    except Exception:
        raise PlannerError("This file could not be opened. Upload an Excel file (.xlsx).")


def empty_state():
    return {"raw": {}, "lots": pd.DataFrame(columns=LOT_COLS),
            "log": pd.DataFrame(columns=LOG_COLS), "settings": dict(SETTINGS),
            "skipped": pd.DataFrame(), "repairs": pd.DataFrame(), "rules": pd.DataFrame(columns=RULE_COLS), "updated": {},
            "save_no": 0, "saved_at": "", "notes": []}


def load_planner(data):
    """Read a Planner file, or the Kanban workbook the first time."""
    sheets = {norm(s): s for s in sheet_names(data)}
    st = empty_state()
    problems = []
    for tab, needed in RAW_TABS.items():
        s = next((sheets[norm(n)] for n in [tab, *ALIASES.get(tab, [])] if norm(n) in sheets), None)
        if s is None:
            problems.append(f"Tab '{tab}' is not in the file.")
            continue
        try:
            st["raw"][tab] = tidy(pick_table(read_raw(data, s), needed, tab), tab)
        except PlannerError as e:
            problems.append(str(e))
    if problems:
        raise PlannerError("\n\n".join(problems))
    drop_wrong_grn(st)
    repair_codes(st)
    st["raw"]["GRN-101"] = compact_grn(st["raw"]["GRN-101"], st["raw"]["Box<>Comp"])
    if norm(HIST) in sheets:
        h = pd.read_excel(io.BytesIO(data), sheet_name=sheets[norm(HIST)], engine="calamine")
        st["raw"][HIST] = pd.DataFrame({"Date": h["Date"].map(day), "SKU": h["SKU"].map(code), "Plan": h["Plan"].map(num)})
    else:
        st["raw"][HIST] = plan_history(read_raw(data, sheets["forecast"]))
    if "applots" in sheets:
        lots = pd.read_excel(io.BytesIO(data), sheet_name=sheets["applots"], engine="calamine")
        st["lots"] = clean_lots(lots)
        if "applog" in sheets:
            log = pd.read_excel(io.BytesIO(data), sheet_name=sheets["applog"], engine="calamine")
            st["log"] = log.reindex(columns=LOG_COLS)
        if "appmaterialrules" in sheets:
            st["rules"] = clean_rules(pd.read_excel(io.BytesIO(data), engine="calamine",
                                                    sheet_name=sheets["appmaterialrules"]))
        if "appsettings" in sheets:
            s = pd.read_excel(io.BytesIO(data), sheet_name=sheets["appsettings"], engine="calamine")
            for k, v in zip(s["Setting"], s["Value"]):
                if k in SETTINGS:
                    st["settings"][k] = int(num(v))
        if "appinfo" in sheets:
            i = pd.read_excel(io.BytesIO(data), sheet_name=sheets["appinfo"], engine="calamine")
            info = dict(zip(i["Item"], i["Value"]))
            st["save_no"] = int(num(info.get("Save number")))
            st["saved_at"] = str(info.get("Saved at", ""))
            st["updated"] = {t: str(info[t]) for t in DAILY if not blank(info.get(t))}
    elif "deliveryraw" in sheets:
        st["lots"], st["skipped"] = lots_from_delivery_raw(read_raw(data, sheets["deliveryraw"]))
        dates = [d for t in HISTORY for d in st["raw"][t]["Posting Date"] if d]
        st["lots"]["Created"] = max(dates) if dates else None
        vm = sheets.get("vendormaster1") or sheets["vendormaster"]
        st["rules"] = rules_from_vendor_master(read_raw(data, vm))
        st["notes"].append(f"First use: {len(st['lots'])} lots on the way were copied from Delivery_Raw, and it is not read again. "
                           f"{len(st['skipped'])} lots that were only ideas were left out, because the app plans those itself.")
    return st


def clean_lots(df):
    df = df.reindex(columns=LOT_COLS).copy()
    df["Material"] = df["Material"].map(code)
    df["PO Number"] = df["PO Number"].map(code)
    df["Quantity"] = df["Quantity"].map(num)
    df["Received Qty"] = df["Received Qty"].map(num)
    for c in ("Dispatch Date", "Arrival Date", "Created"):
        df[c] = df[c].map(day).astype(object)
        df[c] = df[c].where(df[c].notna(), None)
    for c in ("Lot ID", "Vendor", "Remarks", "Invoice No", "Vehicle No"):
        df[c] = df[c].map(lambda v: "" if blank(v) else str(v))
    df["Status"] = [s if s in STATUSES else "Planned" for s in df["Status"]]
    df = df[df["Material"] != ""].reset_index(drop=True)
    used = [int(m.group(1)) for m in (re.fullmatch(r"L(\d+)", x) for x in df["Lot ID"]) if m]
    n, seen = max(used, default=0), set()
    for i in df.index:
        lot = df.at[i, "Lot ID"]
        if not lot or lot in seen:
            n += 1
            df.at[i, "Lot ID"] = f"L{n:05d}"
        seen.add(df.at[i, "Lot ID"])
    return df


def clean_rules(df):
    df = df.reindex(columns=RULE_COLS).copy()
    for c in RULE_COLS[:2]:
        df[c] = df[c].map(code).astype(object)
    for c in RULE_COLS[2:]:
        df[c] = df[c].map(num).astype(float)
    df = df[(df["Material"] != "") & ((df["Preferred vendor code"] != "") | (df[RULE_COLS[2:]].sum(axis=1) > 0))]
    return df.drop_duplicates("Material", keep="last").reset_index(drop=True)


def rules_from_vendor_master(raw):
    """The left table of VendorMaster1 has a truck capacity per material. Use it where filled."""
    try:
        d = pick_table(raw, ["Material", "FM Vehicle Capacity (Units)"], "VendorMaster1")
    except PlannerError:
        return pd.DataFrame(columns=RULE_COLS)
    return clean_rules(pd.DataFrame({"Material": d["Material"],
                                     "Pieces per full truck": d["FM Vehicle Capacity (Units)"]}))


def lots_from_delivery_raw(raw):
    """Copy only lots that are really on the way. Future ideas are planned by the app instead."""
    cols = ["Component", "Dispatching Vendor", "From PO", "Remarks", "Qunatity", "Coming On"]
    # 'Coming On' and 'Coming on' both exist; pick_table keeps the first, which is the typed one
    d = pick_table(raw, cols, "Delivery_Raw")
    d = d[d["Qunatity"].map(num) > 0].copy()
    note = d["Remarks"].map(lambda x: "" if blank(x) else str(x))
    has_po = d["From PO"].map(code) != ""
    gate = note.str.contains(r"gr[nm]\s*pending", case=False)
    road = note.str.contains(r"in.?tran?sit", case=False)
    firm = note.str.contains(r"forwarder align|picked|loading", case=False) & has_po
    idea = note.str.contains(r"to be|projection|release|dispatch after|expected", case=False)
    done = note.str.contains(r"grn\s*done", case=False)
    keep = (gate | road | firm | (has_po & ~idea)) & ~done
    out = pd.DataFrame({
        "Lot ID": "", "Material": d["Component"], "Vendor": d["Dispatching Vendor"], "PO Number": d["From PO"],
        "Quantity": d["Qunatity"].map(num), "Arrival Date": d["Coming On"],
        "Status": ["Arrived, GRN pending" if g else "In transit" if r else "Planned" for g, r in zip(gate, road)],
        "Invoice No": note.str.extract(r"\(([^)]+)\)")[0].fillna(note.str.extract(r"\b([A-Z]{2,3}\d{3,})\b")[0]), "Remarks": note})
    if "Dispatch Date" in d:
        out["Dispatch Date"] = d["Dispatch Date"]
    return clean_lots(out[keep]), clean_lots(out[~keep]).drop(columns=["Lot ID", "Received Qty", "Created"])


# ---------- repairing the files ----------
def drop_wrong_grn(st):
    """GRN-101 must hold 101 movements. A wrong dump is emptied, not trusted."""
    g = st["raw"]["GRN-101"]
    if len(g) and not g["Movement Type"].isin(["101", "102"]).any():
        st["raw"]["GRN-101"] = g.iloc[:0]
        st["notes"].append("The GRN-101 tab held 311 movements, not 101, so it was not used. Upload the right MB51 export in Data.")


def compact_grn(g, bom):
    """Keep every RM01 receipt. Finished chairs are booked one by one, so those are
    added up per day and SKU. Other receipts are not used."""
    if g.empty:
        return g
    loc = g["Storage Location"].astype(str)
    keep = g[loc == "RM01"]
    fg = g[(loc == "FG01") & g["Material"].isin(bom["Material"]) & g["Movement Type"].isin(["101", "102"])]
    if fg.empty:
        return keep.reset_index(drop=True)
    fg = fg.assign(Quantity=[-abs(q) if m == "102" else q for q, m in zip(fg["Quantity"], fg["Movement Type"])])
    fg = fg.groupby(["Posting Date", "Material", "Storage Location"], as_index=False)["Quantity"].sum()
    fg["Movement Type"] = "101"
    return pd.concat([keep, fg], ignore_index=True)


def chairs_made(raw):
    """Chairs booked into FG01, one row per day and SKU."""
    g = raw["GRN-101"]
    g = g[(g["Storage Location"].astype(str) == "FG01") & g["Material"].isin(raw["Box<>Comp"]["Material"])]
    return pd.DataFrame({"Date": g["Posting Date"], "SKU": g["Material"], "Plan": g["Quantity"]}).reset_index(drop=True)


def repair_codes(st):
    """Excel turns 3007013262 into 3.01E+09 when a code is stored as a number and
    copied as text. Such codes end in six or more zeros. Where the description
    belongs to exactly one real code, put that code back."""
    bom, raw = st["raw"]["Box<>Comp"], st["raw"]
    bad = bom["Component"].str.fullmatch(r"\d{3,4}0{6,7}")
    if not bad.any():
        return
    key = lambda s: s.astype(str).str.replace("\u00a0", " ").str.strip().str.lower()
    names = {}
    sources = [(bom[~bad], "Component", "Object description"), (raw["VendorMaster1"], "Item Code", "Item Name"),
               (raw["Open PO"], "Material", "Short Text")]
    sources += [(raw[t], "Material", next((c for c in raw[t] if norm(c) == "materialdescription"), None))
                for t in ("Inventory Dump", "SF01 Inventory", "RM to SF-311")]
    for df, c, n in sources:
        if n and n in df:
            for a, d in zip(df[c], key(df[n])):
                if not re.fullmatch(r"\d{3,4}0{6,7}", a):
                    names.setdefault(d, set()).add(a)
    fixed = [next(iter(names[d])) if len(names.get(d, ())) == 1 else "" for d in key(bom.loc[bad, "Object description"])]
    rep = pd.DataFrame({"Description": bom.loc[bad, "Object description"], "Code in file": bom.loc[bad, "Component"],
                        "Repaired to": fixed}).drop_duplicates()
    bom.loc[bad, "Component"] = [f or c for f, c in zip(fixed, bom.loc[bad, "Component"])]
    st["repairs"] = rep.reset_index(drop=True)
    st["notes"].append(f"{sum(f != '' for f in fixed)} BOM rows had rounded material codes and were repaired by description.")


def plan_history(raw):
    """Daily plan columns to the right in Forecast: one row per SKU and day.

    Headers mix 8/16/2026 text with real dates whose day and month Excel swapped,
    so each header is read as the date that best continues the row."""
    none = pd.DataFrame(columns=["Date", "SKU", "Plan"])
    row = next((r for r in range(min(5, len(raw))) if "Material Code" in list(raw.iloc[r])), None)
    if row is None:
        return none
    head = list(raw.iloc[row])
    mc = head.index("Material Code")
    begin = next((i for i, v in enumerate(head) if norm(v) == "importfromplan"), None)
    if begin is None:
        return none
    cols, prev = [], None
    for i in range(begin + 1, len(head)):
        v, opts = head[i], []
        if isinstance(v, datetime):
            opts = [v.date()] + ([date(v.year, v.day, v.month)] if v.day <= 12 else [])
        else:
            m = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", str(v).strip())
            if m:
                a, b, y = map(int, m.groups())
                opts = [date(y, x, z) for x, z in ((a, b), (b, a)) if x <= 12 and z <= 31]
        if opts:
            best = opts[0] if prev is None else min(opts, key=lambda d: abs((d - prev).days - 1))
            cols.append((i, best))
            prev = best
            if len(cols) == 2 and cols[0][1] > cols[1][1]:
                cols.pop(0)  # the 'today' helper column in front
    body = raw.iloc[row + 1:]
    sku = body[mc].map(code)
    parts = [pd.DataFrame({"Date": d, "SKU": sku, "Plan": body[i].map(num)}) for i, d in cols]
    if not parts:
        return none
    h = pd.concat(parts, ignore_index=True)
    h = h[(h["SKU"] != "") & (h["Plan"] > 0)]
    return h.drop_duplicates(["Date", "SKU"], keep="last").reset_index(drop=True)


def add_daily_plan(state, data, plan_day):
    """A two-column file: material code and chairs planned for that day."""
    raw = read_raw(data, sheet_names(data)[0])
    for r in range(min(10, len(raw))):
        heads = [norm(v) if not blank(v) else "" for v in raw.iloc[r]]
        c = next((i for i, h in enumerate(heads) if h in ("materialcode", "material", "skucode", "sku")), None)
        q = next((i for i, h in enumerate(heads) if h in ("plan", "qty", "quantity", "drr")), None)
        if c is not None and q is not None:
            body = raw.iloc[r + 1:]
            new = pd.DataFrame({"Date": plan_day, "SKU": body[c].map(code), "Plan": body[q].map(num)})
            new = new[new["SKU"].isin(state["raw"]["Box<>Comp"]["Material"]) & (new["Plan"] > 0)]
            if new.empty:
                raise PlannerError("No material codes in the daily plan match the BOM. Nothing was changed.")
            new = new.groupby(["Date", "SKU"], as_index=False)["Plan"].sum()
            h = state["raw"][HIST]
            state["raw"][HIST] = pd.concat([h[[d != plan_day for d in h["Date"]]], new], ignore_index=True)
            return f"Daily plan for {plan_day:%d %b}: {new['Plan'].sum():,.0f} chairs, {len(new)} SKUs."
    raise PlannerError("The daily plan needs two columns named Material Code and Plan.")


def add_dump(state, tab, data, now=None):
    """Put a fresh SAP export in its tab. Returns a sentence saying what happened."""
    last = None
    for s in sheet_names(data):
        try:
            new = tidy(pick_table(read_raw(data, s), RAW_TABS[tab], tab), tab)
            break
        except PlannerError as e:
            last = e
    else:
        raise last or PlannerError(f"No data found for '{tab}'.")
    if new.empty:
        raise PlannerError(f"The file for '{tab}' has headers but no rows. Nothing was changed.")
    if tab == "RM to SF-311" and "311" not in set(new["Movement Type"]):
        raise PlannerError("This file has no 311 movements, so it was not used for 'RM to SF-311'.")
    if tab == "GRN-101" and "101" not in set(new["Movement Type"]):
        raise PlannerError("This file has no 101 movements, so it was not used for 'GRN-101'.")
    if tab in ("Inventory Dump", "SF01 Inventory"):
        want = "RM01" if tab == "Inventory Dump" else "SF01"
        loc = next((c for c in new if norm(c) == "storagelocation"), None)
        if loc is not None and want not in set(new[loc].astype(str)):
            raise PlannerError(f"This file has no {want} stock, so it was not used for '{tab}'.")
    old = state["raw"].get(tab)
    if tab in HISTORY and old is not None and len(old):
        dates = [d for d in new["Posting Date"] if d]
        if not dates:
            raise PlannerError(f"No posting dates could be read in the file for '{tab}'.")
        lo, hi = min(dates), max(dates)
        kept = old[[d is not None and not (lo <= d <= hi) for d in old["Posting Date"]]]
        new = pd.concat([kept, new], ignore_index=True)
        if tab == "GRN-101":
            new = compact_grn(new, state["raw"]["Box<>Comp"])
        msg = f"{tab}: replaced {lo:%d %b} to {hi:%d %b}, kept {len(kept):,} rows from other dates."
    else:
        msg = f"{tab}: replaced with {len(new):,} rows."
        if tab == "GRN-101":
            new = compact_grn(new, state["raw"]["Box<>Comp"])
    state["raw"][tab] = new
    if tab == "Box<>Comp":
        state["repairs"] = pd.DataFrame()
        repair_codes(state)
    if tab == "Forecast":
        more = plan_history(read_raw(data, s))
        if len(more):
            h = state["raw"][HIST]
            state["raw"][HIST] = pd.concat([h[~h["Date"].isin(set(more["Date"]))], more], ignore_index=True)
    if now:
        state["updated"][tab] = now.strftime("%Y-%m-%d %H:%M")
    return msg


# ---------- saving ----------
def save_planner(state, now):
    """Build the Planner file as bytes. Values only, no formulas."""
    buf = io.BytesIO()
    save_no = state["save_no"] + 1
    with pd.ExcelWriter(buf, engine="xlsxwriter", date_format="dd-mm-yyyy",
                        datetime_format="dd-mm-yyyy",
                        engine_kwargs={"options": {"strings_to_formulas": False,
                                                   "strings_to_urls": False}}) as w:
        for tab in [*RAW_TABS, HIST]:
            state["raw"][tab].to_excel(w, sheet_name=tab, index=False)
        state["lots"].to_excel(w, sheet_name="App_Lots", index=False)
        state["log"].to_excel(w, sheet_name="App_Log", index=False)
        state["rules"].to_excel(w, sheet_name="App_MaterialRules", index=False)
        pd.DataFrame({"Setting": list(state["settings"]),
                      "Value": list(state["settings"].values())}
                     ).to_excel(w, sheet_name="App_Settings", index=False)
        pd.DataFrame({"Item": ["Save number", "Saved at", *state["updated"]],
                      "Value": [save_no, now.strftime("%d %b %Y, %H:%M"), *state["updated"].values()]}
                     ).to_excel(w, sheet_name="App_Info", index=False)
    return buf.getvalue(), save_no


# ---------- calculations ----------
def month_columns(fc):
    """Monthly projections are the date columns to the left of 'Material Code'."""
    cols = []
    for c in list(fc.columns)[:list(fc.columns).index("Material Code")]:
        d = day(c) if re.match(r"\d{4}-\d\d-\d\d", str(c)) else None
        if d:
            cols.append((date(d.year, d.month, 1), c))
    return sorted(cols)


def sku_rates(raw, settings, plan_date=None):
    """Chairs per working day, one row per SKU and one column per month."""
    fc, h = raw["Forecast"], raw[HIST]
    months = month_columns(fc)
    if not months:
        raise PlannerError("No monthly projection dates were found in 'Forecast'.")
    sku = pd.DataFrame({"SKU": fc["Material Code"]})
    for m, c in months:
        sku[m] = fc[c].map(num) / settings["Working days per month"]
    sku = sku.groupby("SKU").sum()
    share = settings["Plan on % of projection"] / 100
    if len(h):  # this month: whichever is higher, projection or the last week's plan
        h = h[[plan_date is None or d <= plan_date for d in h["Date"]]]
    if len(h):
        last = max(h["Date"])
        week = h[[d > last - timedelta(days=7) for d in h["Date"]]]
        pace = week.groupby("SKU")["Plan"].sum() / max(1, week["Date"].nunique())
        now = [m for m, _ in months if plan_date is None or m <= plan_date]
        m = now[-1] if now and plan_date else months[0][0]
        sku[m] = pd.concat([sku[m], pace.reindex(sku.index).fillna(0)], axis=1).max(axis=1)
    return sku * share


def run_rates(raw, settings, plan_date=None):
    """Use per working day, one row per material and one column per month."""
    sku = sku_rates(raw, settings, plan_date)
    j = raw["Box<>Comp"][["Material", "Component", "Comp. Qty (BUn)"]].merge(
        sku, left_on="Material", right_index=True, how="inner")
    for m in sku.columns:
        j[m] = j[m] * j["Comp. Qty (BUn)"]
    return j.groupby("Component")[list(sku.columns)].sum()


def line_use(raw, days=56):
    """BOM use against what the line really drew from RM01 (311), same dates."""
    made = chairs_made(raw)
    real = len(made) > 0 and (max(made["Date"]) - min(made["Date"])).days >= 28
    h, mv = made if real else raw[HIST], raw["RM to SF-311"]  # chairs really made beat chairs planned
    out = mv[(mv["Storage Location"].astype(str) == "RM01") & (mv["Movement Type"] == "311")]
    cols = ["Expected", "Drawn", "Ratio", "Recent ratio"]
    if h.empty or out.empty:
        return pd.DataFrame(columns=cols), None
    hi = min(max(h["Date"]), max(d for d in out["Posting Date"] if d))
    lo = max(hi - timedelta(days=days), min(h["Date"]), min(d for d in out["Posting Date"] if d))
    if (hi - lo).days < 28:
        return pd.DataFrame(columns=cols), None  # too short to judge
    bom = raw["Box<>Comp"]

    def compare(start):
        chairs = h[[start <= d <= hi for d in h["Date"]]].groupby("SKU")["Plan"].sum()
        want = (bom["Comp. Qty (BUn)"] * bom["Material"].map(chairs).fillna(0)).groupby(bom["Component"]).sum()
        got = -out[[d is not None and start <= d <= hi for d in out["Posting Date"]]].groupby("Material")["Quantity"].sum()
        return want, got.reindex(want.index).fillna(0).clip(lower=0)

    want, got = compare(lo)
    df = pd.DataFrame({"Expected": want, "Drawn": got})
    df["Ratio"] = got / want.where(want > 0)
    want, got = compare(hi - timedelta(days=13))  # the last two weeks show a material being phased in or out
    df["Recent ratio"] = got / want.where(want > 0)
    return df, (lo, hi)


def rate_on(rates_row, d):
    if d.weekday() == 6:  # Sunday
        return 0.0
    months = [m for m in rates_row.index if m <= d]
    return float(rates_row[months[-1]] if months else rates_row.iloc[0])


def next_working(d, n):
    while n > 0:
        d += timedelta(days=1)
        if d.weekday() != 6:
            n -= 1
    return d


def checks(state, plan_date):
    """List of (level, message, table or None)."""
    raw, out = state["raw"], []
    fc, bom, vm, inv = raw["Forecast"], raw["Box<>Comp"], raw["VendorMaster1"], raw["Inventory Dump"]
    months = [c for _, c in month_columns(fc)]
    used = fc[fc[months].map(num).sum(axis=1) > 0]
    miss = used[~used["Material Code"].isin(bom["Material"])]
    if len(miss):
        out.append(("Fix", f"{len(miss)} SKUs in the forecast have no BOM. Their materials are not in the plan.",
                    miss[["item_sku", "Material Code"]]))
    if len(state["repairs"]):
        lost = (state["repairs"]["Repaired to"] == "").sum()
        out.append(("Fix" if lost else "Check", f"{len(state['repairs']) - lost} rounded material codes in the BOM were repaired by "
                    f"description{f', {lost} could not be' if lost else ''}. Copy codes as text to avoid this.", state["repairs"]))
    neg_bom = bom[bom["Comp. Qty (BUn)"] < 0]
    if len(neg_bom):
        out.append(("Check", f"{len(neg_bom)} BOM rows have a negative quantity. They reduce the use of that material.",
                    neg_bom[["Material", "Component", "Object description", "Comp. Qty (BUn)"]]))
    if raw["GRN-101"].empty:
        out.append(("Fix", "There is no GRN data. Export MB51 with movement 101 and 102 for RM01, or lots will not close.", None))
    unit = next((c for c in inv if norm(c) == "baseunitofmeasure"), None)
    if unit:
        u = inv.drop_duplicates("Material").set_index("Material")[unit]
        b = bom.drop_duplicates("Component")[["Component", "Object description", "Base Unit of Measure"]].copy()
        b["Stock unit"] = b["Component"].map(u)
        bad = b[b["Stock unit"].notna() & (b["Stock unit"].astype(str) != b["Base Unit of Measure"].astype(str))]
        if len(bad):
            out.append(("Fix", f"{len(bad)} materials use one unit in stock and another in the BOM.", bad))
    neg = inv[inv["Unrestricted"] < 0]
    if len(neg):
        out.append(("Check", f"{len(neg)} stock rows are negative.", neg[["Material", "Unrestricted"]]))
    for tab in HISTORY:
        if raw[tab].empty:
            continue
        ds = [d for d in raw[tab]["Posting Date"] if d]
        if not ds or max(ds) < plan_date - timedelta(days=2):
            when = f"{max(ds):%d %b}" if ds else "unknown"
            out.append(("Fix", f"'{tab}' looks old. Its latest posting date is {when}.", None))
    up = {k: str(v)[:10] for k, v in state["updated"].items()}
    if up and up.get("GRN-101") != up.get("Inventory Dump"):
        out.append(("Fix", "GRN-101 and Inventory Dump were not updated on the same day. Update both together, "
                    "or received material is missed or counted twice.", None))
    if len(raw["GRN-101"]) and "102" not in set(raw["GRN-101"]["Movement Type"]):
        out.append(("Check", "The GRN dump has no 102 movements. If you export only 101, cancelled GRNs still look received.", None))
    lots = state["lots"]
    live = lots[lots["Status"].isin(OPEN_STATUSES[:2])]
    late = live[[d is None or d < plan_date for d in live["Arrival Date"]]]
    if len(late):
        out.append(("Fix", f"{len(late)} lots are past their arrival date or have none. Update the date, or mark them Received.",
                    late[["Lot ID", "Material", "Vendor", "Quantity", "Arrival Date"]]))
    g = raw["GRN-101"]
    if "Purchase order" in g and len(live):
        done = []
        for _, x in live.iterrows():
            if x["Created"] and x["Arrival Date"]:
                hit = g[(g["Material"] == x["Material"]) & (g["Purchase order"] == x["PO Number"])
                        & (g["Movement Type"] == "101")
                        & g["Posting Date"].map(lambda d: d is not None and d == d and
                                                x["Arrival Date"] - timedelta(days=5) <= d <= x["Created"]).astype(bool)]
                done.append(hit["Quantity"].sum() >= 0.9 * x["Quantity"] > 0)
            else:
                done.append(False)
        dup_lots = live[done]
        if len(dup_lots):
            out.append(("Fix", f"{len(dup_lots)} lots look like they already have a GRN. Mark them Received, or they count twice.",
                        dup_lots[["Lot ID", "Material", "PO Number", "Quantity", "Arrival Date"]]))
    if len(lots) and "Reference" in g and "Purchase order" in g:
        ref = g["Reference"].map(lambda x: norm(code(x)))
        rows = []
        for _, x in lots[lots["Status"].isin(OPEN_STATUSES) & (lots["Invoice No"] != "")].iterrows():
            hit = g[(g["Material"] == x["Material"]) & (ref == norm(x["Invoice No"])) & (g["Movement Type"] == "101")]
            if len(hit) and hit["Quantity"].sum() != x["Received Qty"]:
                rows.append((x["Lot ID"], x["Material"], x["Vendor"], x["Invoice No"], x["Quantity"], hit["Quantity"].sum(), max(hit["Posting Date"])))
        if rows:
            out.append(("Fix", f"{len(rows)} open lots have a GRN on the same invoice for a different quantity. Correct the lot or mark it Received.",
                        pd.DataFrame(rows, columns=["Lot ID", "Material", "Vendor", "Invoice No", "Lot quantity", "GRN quantity", "GRN date"])))
    odd = lots[lots["Status"].isin(OPEN_STATUSES) & ~lots["Material"].isin(bom["Component"])]
    if len(odd):
        out.append(("Check", f"{len(odd)} lots are for materials that are not in the BOM.",
                    odd[["Lot ID", "Material", "Quantity"]]))
    return out


def log_lot_changes(state, old, new, now):
    a, b = old.set_index("Lot ID"), new.set_index("Lot ID")
    stamp, rows = now.strftime("%d-%m-%Y %H:%M"), []
    for i in b.index.difference(a.index):
        rows.append((stamp, "Lot added", i, "", "", f"{b.at[i, 'Material']} x {b.at[i, 'Quantity']:g}"))
    for i in a.index.difference(b.index):
        rows.append((stamp, "Lot deleted", i, "", f"{a.at[i, 'Material']} x {a.at[i, 'Quantity']:g}", ""))
    for i in b.index.intersection(a.index):
        for c in b.columns:
            if a.at[i, c] != b.at[i, c]:
                rows.append((stamp, "Lot changed", i, c, str(a.at[i, c]), str(b.at[i, c])))
    if rows:
        add = pd.DataFrame(rows, columns=LOG_COLS)
        state["log"] = add if state["log"].empty else pd.concat([state["log"], add], ignore_index=True)
    return len(rows)
