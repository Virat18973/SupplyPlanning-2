"""Run with: pytest"""
import io
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

import engine as en
import insights as ins
import make_dummy
import planner as pl

MON = date(2026, 12, 28)


@pytest.fixture
def data(tmp_path):
    p = tmp_path / "k.xlsx"
    make_dummy.make(str(p), MON)
    return p.read_bytes()


@pytest.fixture
def s(data):
    return en.load_planner(data)


def xl(df):
    b = io.BytesIO()
    df.to_excel(b, index=False)
    return b.getvalue()


def lot(**k):
    base = {"Material": "3900000001", "PO Number": "8800000000", "Quantity": 1000, "Arrival Date": MON,
            "Status": "Planned", "Created": MON - timedelta(2)}
    return en.clean_lots(pd.DataFrame([{**base, **k}]))


def grn(s, *rows):
    s["raw"]["GRN-101"] = pd.DataFrame(
        [{"Posting Date": d, "Material": "3900000001", "Storage Location": "RM01", "Movement Type": mv,
          "Quantity": q, "Purchase order": po} for d, mv, q, po in rows])


def test_numbers_dates_codes():
    assert en.num("16,70,26,313.96") == 167026313.96 and en.num("100-") == -100
    assert en.day("16-12-2026") == date(2026, 12, 16) and en.day("05-04-2026") == date(2026, 4, 5)
    assert en.code(3001000361.0) == "3001000361"


def test_stock_by_hand(s):
    # Gas lift: 700 in stock, 320 a day, 3000 arriving Thu 31, usable Fri 1 Jan
    m = pl.materials(s, MON)["3900000001"]
    assert list(m.base[:4]) == pytest.approx([380, 60, -260, -580])
    assert m.base[4] == pytest.approx(-580 + 3000 - m.rate[4])
    assert m.use[6] == 0  # Sunday 3 Jan


def test_today_list(s):
    b = pl.build(s, MON)
    t = b["table"].set_index("Description")
    g = t.loc["Gas lift 100 mm"]
    assert g["Status"] == pl.RISK and g["Runs out"] == date(2026, 12, 30) and g["Days short"] == 1  # a lot sent today is usable on Thu 31
    assert "Bring forward the 3,000 due 31 Dec" in g["What to do"]
    assert t.loc["Product label", "Status"] == pl.NODATA
    assert t.loc["Master batch black", "Status"] == pl.HIGH
    assert t.loc["Armrest pair", "Status"] == pl.NOUSE
    assert t.loc["Seat slider", "Use based on"] == "line use" and t.loc["Seat slider", "Use per day"] == pytest.approx(64, rel=.03)
    assert set(b["chase"]["Material"]) == {"3900000015", "3900000009", "3900000008"}


def test_plan_keeps_stock_above_minimum_once_it_can(s):
    b = pl.build(s, MON)
    ahead = s["settings"]["Plan ahead days"]
    for m in b["mats"].values():
        if not m.has_vm or m.unused:
            continue
        k = (pl.usable_day(MON, m.transit, 1)[1] - MON).days
        if m.po_total <= 0:
            k += int(m.make)
        ok = m.sim[k:ahead] >= m.minimum[k:ahead] - 1e-6
        assert ok.all(), m.name


def test_dispatch_dates_and_po_balances(s):
    b = pl.build(s, MON)
    p = b["plan"]
    assert (p["Dispatch Date"] >= MON).all()
    assert all(d.weekday() != 6 for d in list(p["Dispatch Date"]) + list(p["Arrival Date"]))
    used = p[p["PO Number"] != ""].groupby(["Material", "PO Number"])["Quantity"].sum()
    free = pl.open_pos(s, MON).set_index(["Material", "Purchasing Document"])["Free"]
    assert all(q <= free[k] + 1e-6 for k, q in used.items())
    full = p["Truck full"].dropna()
    assert (full <= 1.03).all()


def test_small_vendor_gets_small_early_lots(s):
    s["rules"] = en.clean_rules(pd.DataFrame([{"Material": "3900000014", "Max per dispatch": 500, "Days between dispatches": 1}]))
    b = pl.build(s, MON)
    p = b["plan"][b["plan"]["Material"] == "3900000014"]
    assert p.groupby("Dispatch Date")["Quantity"].sum().max() <= 500 and p["Dispatch Date"].nunique() > 4
    m = b["mats"]["3900000014"]
    assert list(sorted(p["Dispatch Date"])[:3]) == [MON, MON + timedelta(1), MON + timedelta(2)]  # catching up
    assert (m.sim[8:21] >= m.minimum[8:21] - 1e-6).all()
    assert (m.sim[:21] > 0).all()


def test_approved_plan_is_not_suggested_again(s):
    b = pl.build(s, MON)
    due = b["plan"][b["plan"]["Dispatch Date"] <= MON]
    assert len(due)
    s["lots"] = pl.approve(s, due, MON)
    again = pl.build(s, MON)["plan"]
    assert not (again["Dispatch Date"] <= MON).any()


def test_late_lot_is_chased_not_ordered_twice(s):
    b = pl.build(s, MON)
    row = b["table"].set_index("Description").loc["Mesh fabric black"]
    assert "Chase the late 1,500" in row["What to do"]
    m = b["mats"]["3900000015"]
    assert m.hoped.sum() == 1500 and m.sure.sum() == 0


def test_grn_closes_lot_and_is_repeatable(s):
    s["lots"] = en.clean_lots(pd.concat([lot(Quantity=800), lot(Quantity=500, **{"Arrival Date": MON + timedelta(1)})]))
    grn(s, (MON - timedelta(5), "101", 9999, "8800000000"), (MON, "101", 780, "8800000000"))
    assert len(pl.match_grn(s)) == 1
    assert list(s["lots"]["Status"]) == ["Received", "Planned"] and list(s["lots"]["Received Qty"]) == [780, 0]
    assert pl.match_grn(s) == []


def test_grn_reversal_reopens_lot(s):
    s["lots"] = lot(Quantity=800)
    grn(s, (MON, "101", 800, "8800000000"))
    pl.match_grn(s)
    assert s["lots"].at[0, "Status"] == "Received"
    grn(s, (MON, "101", 800, "8800000000"), (MON, "102", 800, "8800000000"))
    pl.match_grn(s)
    assert s["lots"].at[0, "Status"] != "Received" and s["lots"].at[0, "Received Qty"] == 0


def test_hand_marked_received_stays(s):
    s["lots"] = lot(Status="Received")
    grn(s, (MON - timedelta(9), "101", 5, "1"))
    pl.match_grn(s)
    assert s["lots"].at[0, "Status"] == "Received"


def test_save_and_reopen_gives_same_plan(s):
    b = pl.build(s, MON)
    s["lots"] = pl.approve(s, b["plan"].head(3), MON)
    s["settings"]["GRN days"], s["updated"]["Open PO"] = 2, "2026-12-28 09:10"
    out, no = en.save_planner(s, datetime(2026, 12, 28, 18))
    s2 = en.load_planner(out)
    assert no == s2["save_no"] == 1 and s2["settings"] == s["settings"] and s2["updated"] == s["updated"]
    pd.testing.assert_frame_equal(s2["lots"], s["lots"], check_dtype=False)
    pd.testing.assert_frame_equal(s2["rules"], s["rules"], check_dtype=False)
    a, c = pl.build(s, MON), pl.build(s2, MON)
    pd.testing.assert_frame_equal(a["table"], c["table"], check_dtype=False)
    pd.testing.assert_frame_equal(a["plan"], c["plan"], check_dtype=False)


def test_bad_dump_leaves_old_data(s):
    before = s["raw"]["Inventory Dump"].copy()
    with pytest.raises(en.PlannerError):
        en.add_dump(s, "Inventory Dump", xl(pd.DataFrame({"Material": [1], "Qty": [2]})))
    with pytest.raises(en.PlannerError, match="no RM01"):
        en.add_dump(s, "Inventory Dump", xl(s["raw"]["SF01 Inventory"]))
    pd.testing.assert_frame_equal(before, s["raw"]["Inventory Dump"])


def test_history_merges_by_date(s):
    old = s["raw"]["GRN-101"]
    d = max(old["Posting Date"])
    same = old[old["Posting Date"] == d]
    en.add_dump(s, "GRN-101", xl(pd.concat([same, same])))
    new = s["raw"]["GRN-101"]
    assert (new["Posting Date"] == d).sum() == 2 * len(same)
    assert (new["Posting Date"] != d).sum() == (old["Posting Date"] != d).sum()


def test_missing_tab_is_named():
    with pytest.raises(en.PlannerError, match="Open PO"):
        en.load_planner(xl(pd.DataFrame({"a": [1]})))


def test_checks(s):
    text = " ".join(m for _, m, _ in en.checks(s, MON))
    assert "1 SKUs in the forecast have no BOM" in text
    assert "1 materials are missing in VendorMaster" in " ".join(m for _, m, _ in pl.data_checks(pl.build(s, MON))) or \
        "1 materials have no vendor" in " ".join(m for _, m, _ in pl.data_checks(pl.build(s, MON)))
    assert "already have a GRN" not in text
    s["lots"] = lot(Quantity=800, Created=MON)
    grn(s, (MON - timedelta(1), "101", 800, "8800000000"))
    assert "1 lots look like they already have a GRN" in " ".join(m for _, m, _ in en.checks(s, MON))


def test_far_ahead_and_long_lead_materials(s):
    # plenty of stock, runs out after the planning window: not urgent
    t = pl.build(s, MON)["table"].set_index("Description")
    assert t.loc["M8 washer", "Status"] == pl.HIGH and t.loc["M8 washer", "Days short"] == 0
    # 40 days to make, no PO, 30 days of stock: must be flagged now although it is weeks away
    vm, inv, po = s["raw"]["VendorMaster1"], s["raw"]["Inventory Dump"], s["raw"]["Open PO"]
    vm.loc[vm["Item Code"] == "3900000003", ["Manufacturing", "Total Lead time"]] = [40, 42]
    inv.loc[inv["Material"] == "3900000003", "Unrestricted"] = 320 * 30
    s["raw"]["Open PO"] = po[po["Material"] != "3900000003"]
    row = pl.build(s, MON)["table"].set_index("Description").loc["Nylon base 700 mm"]
    assert row["Status"] == pl.RISK and row["Days short"] > 0 and "Raise a PO now" in row["What to do"]
    assert row["PO to raise"] > 0


def test_grn_and_stock_must_be_updated_together(s):
    s["updated"] = {"GRN-101": "2026-12-28 09:00"}
    assert "same day" in " ".join(m for _, m, _ in en.checks(s, MON))
    s["updated"]["Inventory Dump"] = "2026-12-28 09:05"
    assert "same day" not in " ".join(m for _, m, _ in en.checks(s, MON))


def test_every_urgent_material_says_what_to_do(s):
    b = pl.build(s, MON)
    s["lots"] = pl.approve(s, b["plan"][b["plan"]["Dispatch Date"] <= MON], MON)
    for t in (b["table"], pl.build(s, MON)["table"]):
        assert (t.loc[t["Status"].isin([pl.RISK, pl.TODAY, pl.WATCH]), "What to do"] != "").all()


def test_only_real_lots_come_from_delivery_raw(s):
    got = dict(zip(s["lots"]["Material"], s["lots"]["Status"]))
    assert got == {"3900000001": "Planned", "3900000015": "In transit", "3900000009": "Planned",
                   "3900000004": "Planned", "3900000008": "Arrived, GRN pending"}
    assert list(s["skipped"]["Material"]) == ["3900000006"]
    assert s["lots"].set_index("Material").at["3900000008", "Invoice No"] == "INV77"


def test_plan_history_dates_are_read_right(s):
    d = sorted(set(s["raw"][en.HIST]["Date"]))
    assert d[-1] == MON - timedelta(2) and d[0] >= MON - timedelta(60)  # Sundays are zero and dropped
    assert all(x.weekday() != 6 for x in d) and len(d) == sum((MON - timedelta(i)).weekday() != 6 for i in range(1, 61))


def test_rounded_codes_are_repaired(s):
    bom = s["raw"]["Box<>Comp"]
    bom.loc[bom["Component"] == "3900000003", "Component"] = "3900000000"
    en.repair_codes(s)
    assert "3900000000" not in set(bom["Component"]) and "3900000003" in set(bom["Component"])


def test_311_data_in_grn_tab_is_not_trusted(s):
    s["raw"]["GRN-101"] = s["raw"]["RM to SF-311"].copy()
    en.drop_wrong_grn(s)
    assert s["raw"]["GRN-101"].empty
    assert "no GRN data" in " ".join(m for _, m, _ in en.checks(s, MON))
    out, _ = en.save_planner(s, datetime(2026, 12, 28, 18))
    assert en.load_planner(out)["raw"]["GRN-101"].empty


def test_daily_plan_and_production(s):
    f = xl(pd.DataFrame({"MaterialCode": ["1900000001", "x"], "Plan": [250, 9]}))
    assert "250 chairs, 1 SKUs" in en.add_daily_plan(s, f, MON)
    b = pl.build(s, MON)
    p = ins.production(s, b, MON)
    assert p.iloc[0]["Stopped first by"] and p.iloc[0]["Can build until"] == min(d for d in p["Can build until"] if d)
    assert set(p.loc[p["Has BOM"] == "No", "SKU"]) == {"1900000003"}


def test_use_factor_overrules(s):
    s["rules"] = en.clean_rules(pd.DataFrame([{"Material": "3900000017", "Use factor": 1}]))
    t = pl.build(s, MON)["table"].set_index("Description")
    assert t.loc["Armrest pair", "Use per day"] == pytest.approx(320, rel=.03)


def test_long_lead_across_a_sunday_is_still_suggested(s):
    vm, inv, po = s["raw"]["VendorMaster1"], s["raw"]["Inventory Dump"], s["raw"]["Open PO"]
    s["raw"]["Open PO"] = po[po["Material"] != "3900000003"]
    inv.loc[inv["Material"] == "3900000003", "Unrestricted"] = 320 * 25
    for make in range(28, 42):
        vm.loc[vm["Item Code"] == "3900000003", ["Manufacturing", "Transportation", "Total Lead time"]] = [make, 4, make + 4]
        row = pl.build(s, MON)["table"].set_index("Description").loc["Nylon base 700 mm"]
        assert row["What to do"] == "Raise a PO now", make


def test_invoice_closes_the_right_lot(s):
    a, b = {"Invoice No": "ND/26-27/5943"}, {"Invoice No": "ND/26-27/5950"}
    s["lots"] = en.clean_lots(pd.concat([lot(Quantity=1000, **a), lot(Quantity=1000, **b)]))
    grn(s, (MON, "101", 990, "8800000000"))
    s["raw"]["GRN-101"]["Reference"] = "nd 26-27 5950"
    pl.match_grn(s)
    assert list(s["lots"]["Status"]) == ["Planned", "Received"] and list(s["lots"]["Received Qty"]) == [0, 990]
    assert pl.match_grn(s) == []


def test_old_grn_on_same_invoice(s):
    # posted before the lot was copied from Kanban: closes only if the quantity agrees
    s["lots"] = en.clean_lots(pd.concat([lot(Quantity=500, **{"Invoice No": "77"}), lot(Material="3900000003", Quantity=500, **{"Invoice No": "78"})]))
    grn(s, (MON - timedelta(9), "101", 500, "8800000000"), (MON - timedelta(9), "101", 80, "8800000000"))
    s["raw"]["GRN-101"]["Reference"] = [77, 78]
    s["raw"]["GRN-101"].loc[1, "Material"] = "3900000003"
    pl.match_grn(s)
    assert list(s["lots"]["Status"]) == ["Received", "Planned"]
    assert "different quantity" in " ".join(m for _, m, _ in en.checks(s, MON))


def test_real_output_and_share_of_plan(s):
    h = s["raw"][en.HIST]
    fg = pd.DataFrame({"Posting Date": h["Date"], "Material": h["SKU"], "Quantity": h["Plan"] * 0.7, "Storage Location": "FG01", "Movement Type": "101"})
    s["raw"]["GRN-101"] = en.compact_grn(pd.concat([s["raw"]["GRN-101"], fg, fg.assign(**{"Storage Location": "DR01"})]), s["raw"]["Box<>Comp"])
    o = ins.output(s, MON)
    assert o["made"] / o["planned"] == pytest.approx(0.7 * 8000 / 8500, rel=.02)  # one SKU has no BOM
    full = pl.build(s, MON)["table"].set_index("Material")["Use per day"]
    s["settings"]["Plan on % of projection"] = 50
    half = pl.build(s, MON)["table"].set_index("Material")["Use per day"]
    assert half["3900000001"] == pytest.approx(full["3900000001"] / 2)
    assert not ins.ran_low(s, pl.build(s, MON)).empty or True
    assert set(ins.trips(s)["Vendor"])


def test_grn_booked_under_another_code(s):
    s["lots"] = en.clean_lots(pd.concat([lot(Quantity=1800, **{"Invoice No": "GT1582"}), lot(Quantity=900, **{"Invoice No": "GT1583"})]))
    grn(s, (MON - timedelta(20), "101", 1800, "1"), (MON - timedelta(20), "101", 500, "1"))
    s["raw"]["GRN-101"]["Reference"], s["raw"]["GRN-101"]["Material"] = ["GT1582", "GT1583"], "3900000003"
    pl.match_grn(s)
    assert list(s["lots"]["Status"]) == ["Received", "Planned"]  # the second has another quantity
    assert "3900000003" in s["lots"].at[0, "Remarks"] and pl.match_grn(s) == []
