# Supply planner

Works out when each material runs out, from the Kanban tabs and SAP dumps. The plan is kept in one Excel file that you upload at the start and download at the end.

**Never put a real Kanban or Planner file in this repository.** `.gitignore` blocks Excel and CSV files when you use Git, but not when you drag files into the GitHub website.

## Put it online

1. On GitHub, create a new **private** repository.
2. Upload all the files from the zip. If your computer hides `.streamlit` and `.gitignore`, the app still works, only the colours differ.
3. Go to share.streamlit.io, sign in with GitHub and allow access to private repositories.
4. Create an app: pick the repository, branch `main`, main file `app.py`.
5. In the app's settings, open **Sharing** and check that only specific people can view it. Open the link in a private browser window to confirm it asks for a sign-in.

## Run it on a computer

    pip install -r requirements.txt
    streamlit run app.py

## First use

Upload the Kanban workbook, or any Excel with these tabs: Inventory Dump, SF01 Inventory, Open PO, RM to SF-311, GRN-101, Forecast, Box<>Comp and VendorMaster. If Delivery_Raw is there, lots that are really on the way are copied once. After that the app never needs Delivery_Raw, Box<>Comp_Bhanu or Consolidated_Bhanu.

## Your morning

1. Upload your latest Planner file.
2. **Data**: add the five SAP exports and the daily production plan as .xlsx files. GRNs close their lots. Update RM01 stock and GRN together.
3. **Today**: work down the four lists. On the verge, dispatch plan, chase, POs to raise.
4. Approve lines and copy the message to each vendor.
5. **Trucks and lots**: when an invoice comes, set the lot to In transit. When the truck arrives, set it to Arrived, GRN pending.
6. Press **Prepare file to save**, then **Download**.

Weekly: look at **Production** and **Improve**.

## How it calculates

- **Use per working day** = monthly projection / 25, by SKU. This month it uses the average of the last 7 days' plan if that is higher, over days that had a plan. Sundays use nothing. Other holidays are not known to the app.
- **BOM corrected by line use**: BOM use is compared with 311 issues from RM01 over 8 weeks. If the line drew under 40% or over 200% of the BOM, over 8 weeks and also in the last 2, the app plans on what the line draws. If it drew nothing, the material is not planned. A use factor in Improve overrules this. It can be switched off in Settings.
- **Stock** = RM01 unrestricted. Dispatches are planned to keep RM01 above the minimum. Urgency also counts SF01 line stock, which can be switched off.
- **On the verge** = the line stops within 5 working days, or before new stock can arrive.
- **Dispatch date** = the latest date that still keeps stock above the minimum after transit and GRN days.
- **Quantity** = enough to stay above the minimum for the cover days in Settings. MOQ applies only to the part that needs a new PO.
- **Vendor** = your preferred vendor, else the newest open PO with balance, else the shortest lead time in VendorMaster. If a material is not in VendorMaster, the usual days of the same vendor are used.
- **POs**: oldest first. A PO that is 95% received counts as finished.
- **Trucks**: a vendor's materials due within 3 days go together. If every one has "Pieces per full truck", spare space is filled so they last about equally long.
- **Small vendors**: set "Max per dispatch" and the need is split into small lots that start early.
- **POs to raise** = this month + next month + minimum, less stock and open PO, as in Kanban.
- If a PO has balance, the app assumes the vendor can dispatch today. If there is no PO, it adds the manufacturing days.
- **GRNs close lots** by invoice number and material first. Without an invoice number, by PO and material, oldest lot first, only if posted after the lot was created. 95% received counts as complete. If the same invoice and quantity were booked under another material code, the lot is closed and listed in Data.
- **Real output** = chairs booked into FG01 (movement 101). It is compared with the plan in Production, and used for the BOM check.
- **Plan on % of projection** scales all material use. 100 buys for the full plan.
- Material codes that Excel rounded in the BOM (like 3010000000) are repaired where the description matches one real code.

## Tests

    pip install pytest
    pytest

`python make_dummy.py` makes a dummy workbook dated today to try the app with.
