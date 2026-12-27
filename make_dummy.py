"""Makes made-up test files in the same layout as the Kanban workbook.

python make_dummy.py            -> dummy_kanban.xlsx, dated around today
"""
import sys
from datetime import date, timedelta

import xlsxwriter

A, B, C, D, E, F = ("900001 ALPHA COMPONENTS", "900002 BETA MECHANISMS", "900003 GAMMA POLYMERS",
                    "900004 DELTA PACKAGING", "900005 EPSILON FASTENERS", "900006 ZETA FABRICS")
MATS = [  # code, name, unit, per chair, stock, qc, lead, min days, moq, vendor, pieces per truck
    ("3900000001", "Gas lift 100 mm", "N", 1, 700, 0, 6, 5, 1000, A, 12000),
    ("3900000002", "Castor wheel 60 mm", "N", 5, 21000, 500, 6, 5, 5000, A, 60000),
    ("3900000003", "Nylon base 700 mm", "N", 1, 3900, 0, 6, 5, 500, A, 4000),
    ("3900000004", "Synchro mechanism", "N", 1, 1500, 600, 7, 5, 500, B, 6000),
    ("3900000005", "Seat slider", "N", 1, 4100, 0, 7, 5, 500, B, 9000),
    ("3900000006", "Nylon granule", "KG", 1.2, 2900, 0, 5, 4, 1000, C, 9000),
    ("3900000007", "PP granule", "KG", 0.9, 5200, 0, 5, 4, 1000, C, 9000),
    ("3900000008", "Master batch black", "KG", 0.02, 900, 0, 5, 4, 100, C, 9000),
    ("3900000009", "Carton box large", "N", 1, 1300, 0, 3, 3, 1000, D, 2500),
    ("3900000010", "Poly pouch", "N", 2, 16500, 0, 3, 3, 5000, D, 90000),
    ("3900000011", "EPE sheet", "N", 1, 3400, 0, 3, 3, 1000, D, 20000),
    ("3900000012", "M8 washer", "N", 4, 60000, 0, 5, 5, 10000, E, 0),
    ("3900000013", "M6x20 bolt", "N", 8, 11000, 0, 5, 5, 10000, E, 0),
    ("3900000014", "Allen key 5 mm", "N", 1, 1900, 0, 5, 5, 2000, E, 0),
    ("3900000015", "Mesh fabric black", "M", 0.8, 650, 0, 4, 4, 500, F, 0),
    ("3900000016", "Seat fabric grey", "M", 0.7, 3300, 0, 4, 4, 500, F, 0),
    ("3900000017", "Armrest pair", "N", 1, 2500, 0, 25, 6, 1000, B, 5000),
    ("3900000018", "Product label", "N", 1, 5000, 0, 3, 3, 1000, "", 0),  # no vendor data, on purpose
]
SKUS = [("DUMMYCHAIRA", "1900000001", 5000), ("DUMMYCHAIRB", "1900000002", 3000),
        ("DUMMYCHAIRC", "1900000003", 500)]  # C has no BOM, on purpose


def month_end(y, m):
    return date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)


def make(path, today):
    wb = xlsxwriter.Workbook(path)
    df = wb.add_format({"num_format": "dd-mm-yyyy"})

    def sheet(name, rows):
        ws = wb.add_worksheet(name)
        for r, row in enumerate(rows):
            for c, v in enumerate(row):
                if isinstance(v, date):
                    ws.write_datetime(r, c, v, df)
                elif v not in ("", None):
                    ws.write(r, c, v)

    inv_h = ["Material description", "Old Material", "Conversion Factor", "Material", "Base Unit of Measure",
             "Material type", "Model", "Material Group", "Plant", "Storage location", "Unrestricted",
             "Transit and Transfer", "Quality Inspection", "Stock in Transit", "Value Unrestricted", "Value in QualInsp."]
    inv = lambda loc, k: [[n, "", "", int(c), u, "ROH", "", "", "TEST", loc, round(s * k), 0,
                           q if loc == "RM01" else 0, 0, round(s * k * (7 if u == 'N' else 90)), 0] for c, n, u, _, s, q, *_ in MATS]
    sheet("Inventory Dump", [[""] * 15 + [7.7], inv_h, inv_h] + inv("RM01", 1))
    sheet("SF01 Inventory '"[:-2], [inv_h, inv_h] + inv("SF01", 0.1))

    po_h = ["Item", "Purchasing Document", "PO history/release documentation", "Purchasing Doc. Type", "Document Date",
            "Order Quantity", "Still to be delivered (qty)", "Supplier/Supplying Plant", "Purch. Doc. Category",
            "Purchasing Group", "Material", "Short Text", "Material Group", "Deletion indicator", "Item Category"]
    po = [[10, 8800000000 + i, "", "ZRPM", today - timedelta(days=20), round(9000 * m[3]), f"{round(7000 * m[3]):,}", m[9] or "900009 OTHER",
           "F", "P01", int(m[0]), m[1], "", "", ""] for i, m in enumerate(MATS)]
    po.append([10, 8800009999, "", "ZRPM", today, 5000, 5000, "900001 VENDOR ALPHA", "F", "P01", int(MATS[0][0]),
               MATS[0][1], "", "L", ""])  # deleted PO, must be ignored
    sheet("Open PO", [po_h + ["", "PO Pick", "", "Material"], po_h] + po)

    mv_h = ["Posting Date", "Plant", "Material", "Material Description", "Storage Location", "Movement Type",
            "Movement Type Text", "Base Unit of Measure", "Quantity", "Amt.in Loc.Cur.", "Cost Center", "Customer",
            "Purchase order", "Reference"]
    issue, grn = [], []
    for d in range(1, 62):
        dt = today - timedelta(days=d)
        if dt.weekday() == 6:
            continue
        for i, m in enumerate(MATS):
            q = 0 if i == 16 else round(320 * m[3] * (0.2 if i == 4 else 1))  # armrest unused, slider far below the BOM
            issue += [[dt.strftime("%d-%m-%Y"), "TEST", int(m[0]), m[1], loc, 311, "", m[2], sign * q, 0]
                      for loc, sign in (("SF01", 1), ("RM01", -1))]
            if d % 18 == i:
                grn.append([dt.strftime("%d-%m-%Y"), "TEST", int(m[0]), m[1], "RM01", 101, "GR goods receipt", m[2],
                            f"{round(5000 * m[3]):,}", 0, "", "", 8800000000 + i, f"INV{d}{i}"])
    sheet("RM to SF-311", [mv_h] + issue)
    sheet("GRN-101", [mv_h, mv_h] + grn)

    m1 = month_end(today.year, today.month)
    m2 = month_end((m1 + timedelta(1)).year, (m1 + timedelta(1)).month)
    m3 = month_end((m2 + timedelta(1)).year, (m2 + timedelta(1)).month)
    hist = [today - timedelta(days=i) for i in range(60, 0, -1)]
    # as Sheets exports them: m/d/Y text, or a real date with day and month swapped when that is possible
    label = lambda d: date(d.year, d.day, d.month) if d.day <= 12 and d.day != d.month else f"{d.month}/{d.day}/{d.year}"
    last7 = [today - timedelta(days=i) for i in range(7)]
    fc = [["", "", "", "Monthly Projections"],
          ["CRM Code", "", "item_sku", m1, m2, m3, "Material Code", "Max (Current vs Projection)", m1, m2, m3,
           "BOM Check", "Current DRR"] + last7 + ["", "", "Import from Plan", "", f"{today.month}-{today.day}-{today.year}"]
          + [label(d) for d in hist]]
    for n, c, q in SKUS:
        fc.append(["", "", n, f"{q:,}", q * 1.1, q * 1.2, int(c), "", q / 25, "", "", "", q / 25]
                  + [0 if d.weekday() == 6 else round(q / 26) for d in last7]
                  + ["", "", "", "", ""] + [0 if d.weekday() == 6 else round(q / 25) for d in hist])
    sheet("Forecast", fc)

    bom = [["Material", "Material Description", "Component", "Object description", "SUB Assembly", "Object description",
            "Base Unit of Measure", "Comp. Qty (BUn)", "", "Forecast Qty"]]
    for n, c, _ in SKUS[:2]:
        bom += [[int(c), n, int(m[0]), m[1], "", "", m[2], m[3]] for m in MATS]
    sheet("Box<>Comp", bom)

    left = {m[0]: m for m in MATS if m[9]}
    vm_left = [["", m[9]] + [""] * 5 + [int(m[0]), m[1]] + [""] * 11 + [m[10] or ""] for m in left.values()]
    vm = [["nu", "Vendor Name", "Local/Import", "Payment Terms", "Source Location", "Plant Location",
           "Distance Source-Plants", "Material", "Material Description", "UOM", "Price",
           "Min Inventory Days (Safety+lead time)", "Order Trigger Days", "Daily Consumption",
           "Inventory Committment Needed", "Inventory Commitment", "Production Lead-Time", "Fulfillment Lead-Time",
           "Transit Lead-Time", "Over All Leat-Time", "FM Vehicle Capacity (Units)"],
          vm_left[0] + [""] * 8 + ["Item Code", "Item Name", "Vendor Code", "Vendor", "Manufacturing",
          "Transportation", "Total Lead time", "MOQ", "No of Vendors", "Used in SKUs", "LATEST BUY ON", "Prices",
          "Min Inventory old", "Min Inventory new"]]
    vm += [(vm_left[i + 1] if i + 1 < len(vm_left) else [""] * 21) + [""] * 8 + [int(m[0]), m[1], int(m[9][:6]), m[9], m[6] - 2, 2, m[6], m[8], "", "", "", "", 99, m[7]]
           for i, m in enumerate(x for x in MATS if x[9])]
    sheet("VendorMaster1", vm)

    dr_h = ["", "Sr. No.", "Component", "Dispatching Vendor", "From PO", "Remarks", "Qunatity", "Coming On",
            "Dispatch Date", "Coming on"]
    lot = lambda i, note, q, d: [2, 1, int(MATS[i][0]), MATS[i][9], 8800000000 + i, note, q, today + timedelta(days=d)]
    dr = [lot(0, "", 3000, 3), lot(14, "In transit", 1500, -2), lot(8, "", 1500, 0), lot(3, "", 1200, 8),
          lot(5, "Dispatch to be planned - PO to be released", 900, 6), lot(7, "GRN Pending - (INV77) - 20-Dec", 50, -1),
          [2, 3, int(MATS[2][0]), "", "", "", "", ""]]
    sheet("Delivery_Raw", [["", "Projection DRR"], dr_h] + dr)
    wb.close()


if __name__ == "__main__":
    make(sys.argv[1] if len(sys.argv) > 1 else "dummy_kanban.xlsx", date.today())
