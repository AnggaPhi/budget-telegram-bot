"""
Google Sheets Service
Reads and writes to the annual budget spreadsheet.

Sheet layout per monthly tab:
  K6:O33   → Expense transactions  (cols: No | Date | Description | Category | Amount)
  C7:E11   → Debt/Credit Priority A allocations
  C14:E18  → Monthly budget allocations (Priority B)
  C21:E25  → Others allocations (Priority C)
  G14:I24  → Income tracker
  G28:I33  → Assets tracker (Stock, Gold, Crypto)

Auth strategy (in priority order):
  1. Application Default Credentials — used automatically on Google Cloud Run
  2. GOOGLE_SERVICE_ACCOUNT_JSON env var — for local development / other hosting
"""

import os
import json
import re
from datetime import datetime

import gspread

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.readonly",
]

SHEET_ID = os.environ.get("GOOGLE_SHEET_ID", "1awiBdcpYRYaBIr7NZ9ELuOt8k8Q77L3rb4NEzLKkS6I")


# Month tab name mapping (handles both English and Indonesian)
MONTH_TABS = {
    1:  ["January", "Jan"],
    2:  ["February", "Feb"],
    3:  ["March", "Mar"],
    4:  ["April", "Apr"],
    5:  ["May", "Mei"],
    6:  ["June", "Jun"],
    7:  ["July", "Juli", "Jul"],
    8:  ["August", "Agt", "Aug"],
    9:  ["September", "Sep"],
    10: ["October", "Okt", "Oct"],
    11: ["November", "Nov"],
    12: ["December", "Des", "Dec"],
}

# Column mapping for expense table (K=11, L=12, M=13, N=14, O=15, P=16)
# Actual sheet columns: K=No, L=Date, M=Title, N=Description, O=Amount, P=Category
EXPENSE_COL_NO = 11     # K  - Row number
EXPENSE_COL_DATE = 12   # L  - Date
EXPENSE_COL_TITLE = 13  # M  - Title / Merchant
EXPENSE_COL_DESC = 14   # N  - Description / Notes
EXPENSE_COL_AMT = 15    # O  - Amount
EXPENSE_COL_CAT = 16    # P  - Category


def get_expense_bounds(month: int = None):
    """Return the 2027 monthly expense table bounds."""
    # The 2027 workbook uses the same formal table layout on every month tab:
    # header K2:P2 and 65 transaction rows K3:P67.
    return 3, 67, 65



def _get_client() -> gspread.Client:
    """Authenticate and return a gspread client."""
    service_account_json = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON")

    if service_account_json:
        from google.oauth2.service_account import Credentials
        try:
            info = json.loads(service_account_json)
        except json.JSONDecodeError:
            # Handle possible escaped JSON string
            info = json.loads(service_account_json.replace("\n", "\\n"))
        creds = Credentials.from_service_account_info(info, scopes=SCOPES)
        return gspread.authorize(creds)

    # Fallback for GCP environments (Cloud Run, Compute Engine)
    try:
        from google.auth import default
        creds, _ = default(scopes=SCOPES)
        return gspread.authorize(creds)
    except Exception:
        raise ValueError(
            "GOOGLE_SERVICE_ACCOUNT_JSON environment variable is not set! "
            "Please paste your Google Service Account JSON in Vercel Settings -> Environment Variables."
        )



def _get_worksheet(month: int = None) -> gspread.Worksheet:
    """Get the worksheet for a given month (default: current month)."""
    if month is None:
        month = datetime.now().month

    client = _get_client()
    spreadsheet = client.open_by_key(SHEET_ID)

    # Try each possible tab name for this month
    for tab_name in MONTH_TABS.get(month, []):
        try:
            return spreadsheet.worksheet(tab_name)
        except gspread.exceptions.WorksheetNotFound:
            continue

    raise ValueError(f"No worksheet found for month {month}. Tried: {MONTH_TABS.get(month)}")


def append_expense(date: str, merchant: str, category: str, amount: int, notes: str = "", month: int = None) -> dict:
    """
    Append a new expense row to the transaction table.
    Columns:
      K: No
      L: Date
      M: Title (Merchant)
      N: Description (Notes)
      O: Amount
      P: Category
    December bounds: K3:P130 (max 128). October-November: K3:P66 (max 64). Legacy bounds: K5:P65 (max 60).
    """
    try:
        if month is None:
            month = datetime.now().month

        start_row, end_row, max_tx = get_expense_bounds(month)
        ws = _get_worksheet(month)

        existing = ws.get(f"K{start_row}:P{end_row}")

        used_count = 0
        next_row = start_row
        last_no = 0

        # Deduplication check
        clean_merchant_new = re.sub(r'[^\w]', '', merchant.lower())

        for i, row in enumerate(existing):
            # Check for duplicate
            if row and any(row):
                r_date = str(row[1]).strip() if len(row) > 1 else ""
                r_merchant = str(row[2]).strip() if len(row) > 2 else ""
                r_amt_str = str(row[4]).strip() if len(row) > 4 else "0"
                r_amt = _parse_cell_number(r_amt_str)

                if r_amt == amount:
                    clean_merchant_exist = re.sub(r'[^\w]', '', r_merchant.lower())
                    if clean_merchant_new and clean_merchant_exist and (clean_merchant_new in clean_merchant_exist or clean_merchant_exist in clean_merchant_new):
                        if (not date) or (not r_date) or (date.strip() == r_date):
                            return {
                                "success": False,
                                "duplicate": True,
                                "error": f"⚠️ Duplikat Terdeteksi: Transaksi '{r_merchant}' sebesar Rp {amount:,} pada tanggal '{r_date}' sudah tercatat di baris {start_row + i}."
                            }

            # Check if this row has any content in any column
            row_is_used = bool(row and any(str(c).strip() for c in row))
            if row_is_used:
                val = row[0] if len(row) > 0 else ""
                if str(val).strip():
                    try:
                        parsed_no = int(str(val).strip())
                        last_no = max(last_no, parsed_no)
                    except ValueError:
                        last_no += 1
                else:
                    last_no += 1
                used_count += 1
                next_row = start_row + i + 1
            else:
                next_row = start_row + i
                break

        if used_count >= max_tx or next_row > end_row:
            return {
                "success": False,
                "error": f"⚠️ Batas maksimal {max_tx} transaksi tercapai (K{start_row}:P{end_row} penuh). Silakan hapus atau arsipkan transaksi lama di spreadsheet terlebih dahulu."
            }

        new_no = last_no + 1
        title = merchant
        description = notes or ""

        # Write the row: K=No, L=Date, M=Title, N=Description, O=Amount, P=Category
        ws.update(
            f"K{next_row}:P{next_row}",
            [[new_no, date, title, description, amount, category]]
        )

        return {"success": True, "row": next_row, "no": new_no}

    except Exception as e:
        return {"success": False, "error": str(e)}


def append_expenses_batch(items: list, month=None) -> dict:
    """
    Append multiple expense rows in a single batch operation.
    Each item in items is a dict with: date, merchant, category, amount, notes.
    """
    if not items:
        return {"success": False, "error": "No items to append."}

    try:
        target_month = int(month) if month else datetime.now().month

        start_row, end_row, max_tx = get_expense_bounds(target_month)
        ws = _get_worksheet(target_month)

        existing = ws.get(f"K{start_row}:P{end_row}")

        used_count = 0
        next_row = start_row
        last_no = 0

        # Build list of existing transactions for duplicate detection
        existing_records = []
        for i, row in enumerate(existing):
            if row and any(str(c).strip() for c in row):
                r_date = str(row[1]).strip() if len(row) > 1 else ""
                r_merchant = str(row[2]).strip() if len(row) > 2 else ""
                r_amt_str = str(row[4]).strip() if len(row) > 4 else "0"
                r_amt = _parse_cell_number(r_amt_str)
                existing_records.append((r_date, re.sub(r'[^\w]', '', r_merchant.lower()), r_amt))

                val = row[0] if len(row) > 0 else ""
                if str(val).strip():
                    try:
                        parsed_no = int(str(val).strip())
                        last_no = max(last_no, parsed_no)
                    except ValueError:
                        last_no += 1
                else:
                    last_no += 1
                used_count += 1
                next_row = start_row + i + 1
            else:
                next_row = start_row + i
                break

        if used_count + len(items) > max_tx or (next_row + len(items) - 1) > end_row:
            return {
                "success": False,
                "error": f"⚠️ Tidak cukup ruang untuk {len(items)} transaksi (sisa slot: {max_tx - used_count})."
            }

        rows_to_write = []
        saved_items = []
        skipped_duplicates = []

        for item in items:
            date = str(item.get("date") or "")
            merchant = str(item.get("merchant") or "Unknown")
            category = str(item.get("category") or "Others")
            amount = int(item.get("amount") or 0)
            notes = str(item.get("notes") or "")

            # Duplicate check
            clean_merch = re.sub(r'[^\w]', '', merchant.lower())
            is_dup = False
            for (e_date, e_merch, e_amt) in existing_records:
                if e_amt == amount and clean_merch and e_merch and (clean_merch in e_merch or e_merch in clean_merch):
                    if (not date) or (not e_date) or (date.strip() == e_date):
                        is_dup = True
                        break

            if is_dup:
                skipped_duplicates.append(f"{merchant} (Rp {amount:,})")
                continue

            last_no += 1
            rows_to_write.append([last_no, date, merchant, notes, amount, category])
            saved_items.append(item)
            existing_records.append((date, clean_merch, amount))

        if not rows_to_write:
            return {
                "success": False,
                "error": f"Semua transaksi ({len(skipped_duplicates)}) terdeteksi duplikat dan dilewati."
            }

        end_write_row = next_row + len(rows_to_write) - 1
        ws.update(f"K{next_row}:P{end_write_row}", rows_to_write)

        return {
            "success": True,
            "count": len(rows_to_write),
            "start_row": next_row,
            "end_row": end_write_row,
            "items": saved_items,
            "skipped_duplicates": skipped_duplicates
        }

    except Exception as e:
        return {"success": False, "error": str(e)}


DEBT_TABLES = {
    "GPL": "GoPayLater",
    "TPL": "TikTokPayLater",
    "GPP": "GoPayPinjam",
    "SPL": "SPayLater",
    "SPP": "SPayPinjam",
}


def append_debt_purchase(
    provider: str,
    date: str,
    merchant: str,
    amount: int,
    notes: str = "",
    month: int = None,
) -> dict:
    """Append a debt-funded purchase to its provider-specific debt table."""
    provider = str(provider or "").upper().strip()
    if provider not in DEBT_TABLES:
        return {"success": False, "error": f"Unknown debt provider: {provider}"}
    try:
        label = DEBT_TABLES[provider]
        target_month = int(month) if month else datetime.now().month
        ws = _get_worksheet(target_month)
        suffix = MONTH_TABS[target_month][-1]
        table_name = f"{provider}_{suffix}"
        metadata = ws.spreadsheet.fetch_sheet_metadata()
        sheet_meta = next(s for s in metadata["sheets"] if s["properties"]["sheetId"] == ws.id)
        table = next((t for t in sheet_meta.get("tables", []) if t["name"] == table_name), None)
        if not table:
            return {"success": False, "error": f"Debt table {table_name} tidak ditemukan."}
        table_range = table["range"]
        header_row = table_range["startRowIndex"] + 1
        start_row = header_row + 1
        end_row = table_range["endRowIndex"]
        transaction_slots = end_row - header_row - 1
        if transaction_slots < 1:
            return {"success": False, "error": f"Debt table {table_name} has no transaction slots."}
        rows = ws.get(f"K{start_row}:P{end_row}")
        # Google Sheets API omits trailing blank rows from a ValueRange.
        # Pad the response to the formal table capacity before locating the next slot.
        rows = list(rows) + [[] for _ in range(max(0, transaction_slots - len(rows)))]
        used = []
        for idx, row in enumerate(rows):
            if row and any(str(cell).strip() for cell in row):
                used.append((idx, row))
                existing_date = str(row[1]).strip() if len(row) > 1 else ""
                existing_title = str(row[2]).strip() if len(row) > 2 else ""
                existing_amount = _parse_cell_number(row[4] if len(row) > 4 else 0)
                clean_new = re.sub(r"[^\\w]", "", str(merchant).lower())
                clean_old = re.sub(r"[^\\w]", "", existing_title.lower())
                if existing_amount == int(amount) and clean_new and clean_new == clean_old and existing_date == str(date).strip():
                    return {
                        "success": False,
                        "duplicate": True,
                        "error": f"⚠️ Duplikat {label}: '{merchant}' sebesar Rp {amount:,} pada {date} sudah tercatat.",
                    }

        next_row = next((start_row + i for i, row in enumerate(rows) if not row or not any(str(cell).strip() for cell in row)), None)
        if next_row is None:
            return {"success": False, "error": f"Tabel {label} penuh ({start_row}:{end_row})."}

        next_no = 1
        for _, row in used:
            try:
                next_no = max(next_no, int(str(row[0]).strip()) + 1)
            except (ValueError, TypeError):
                next_no += 1

        debt_note = notes.strip() if notes else "Pembelian menggunakan " + label
        ws.update(
            f"K{next_row}:P{next_row}",
            [[next_no, date, merchant, debt_note, int(amount), "Cicilan"]],
            raw=False,
        )
        return {"success": True, "row": next_row, "no": next_no, "provider": provider, "label": label}
    except Exception as e:
        return {"success": False, "error": str(e)}


def append_income(date: str, source: str, amount: int, notes: str = "", month: int = None) -> dict:
    """
    Append a new income entry to the income tracker (G14:I24).
    Columns: G=Source, H=Notes, I=Amount
    """
    try:
        ws = _get_worksheet(month)

        INCOME_START_ROW = 14
        INCOME_END_ROW = 24

        existing = ws.get(f"G{INCOME_START_ROW}:I{INCOME_END_ROW}")
        next_row = INCOME_START_ROW
        for i, row in enumerate(existing):
            val = row[0] if row else ""
            if str(val).strip():
                next_row = INCOME_START_ROW + i + 1
            else:
                next_row = INCOME_START_ROW + i
                break

        if next_row > INCOME_END_ROW:
            return {"success": False, "error": "Income table is full (G14:I24)."}

        ws.update(f"G{next_row}:I{next_row}", [[source, notes or date, amount]])
        return {"success": True, "row": next_row}

    except Exception as e:
        return {"success": False, "error": str(e)}


def append_asset(asset_type: str, name: str, amount: int, notes: str = "", month: int = None) -> dict:
    """
    Append an asset entry to the assets tracker (G28:I33).
    Columns: G=Type, H=Name/Notes, I=Value
    """
    try:
        ws = _get_worksheet(month)

        ASSET_START_ROW = 28
        ASSET_END_ROW = 33

        existing = ws.get(f"G{ASSET_START_ROW}:I{ASSET_END_ROW}")
        next_row = ASSET_START_ROW
        for i, row in enumerate(existing):
            val = row[0] if row else ""
            if str(val).strip():
                next_row = ASSET_START_ROW + i + 1
            else:
                next_row = ASSET_START_ROW + i
                break

        if next_row > ASSET_END_ROW:
            return {"success": False, "error": "Asset table is full (G28:I33)."}

        ws.update(f"G{next_row}:I{next_row}", [[asset_type, name or notes, amount]])
        return {"success": True, "row": next_row}

    except Exception as e:
        return {"success": False, "error": str(e)}


def update_debt_credit(row: int, label: str, amount: int, month: int = None) -> dict:
    """
    Update a debt/credit entry in Priority A allocations (C7:E11).
    row: 1-5 (relative row within C7:E11)
    Columns: C=Label, D=separator, E=Amount
    """
    try:
        ws = _get_worksheet(month)

        ALLOC_START_ROW = 7
        actual_row = ALLOC_START_ROW + (row - 1)

        if actual_row > 11:
            return {"success": False, "error": "Row out of range for debt/credit table (C7:E11)."}

        ws.update(f"C{actual_row}:E{actual_row}", [[label, ":", amount]])
        return {"success": True, "row": actual_row}

    except Exception as e:
        return {"success": False, "error": str(e)}


def update_realtime_money(payment_method: str, amount: int, is_expense: bool = True, month: int = None) -> dict:
    """
    Update Real-Time Money section (G3:I6) based on payment_method:
      - 'cash' / 'tunai': matches label containing 'Cash' or 'Tunai'
      - 'bank' / 'transfer': matches label containing 'Bank', 'Backup', or 'Rekening'
      - 'gopay': matches label containing 'GoPay'
      - 'coin': matches label containing 'Coin' or 'Koin'
    """
    if not payment_method or not amount:
        return {"success": False, "error": "No payment method or amount specified."}

    pm = str(payment_method).lower().strip()
    try:
        ws = _get_worksheet(month)
        rows = ws.get("G3:I6")

        target_row_idx = None
        account_name = None
        old_value = 0

        for i, row in enumerate(rows):
            label = str(row[0]).lower().strip() if len(row) > 0 else ""
            if (pm in ("cash", "tunai") and ("cash" in label or "tunai" in label)) or \
               (pm in ("bank", "transfer", "debit", "qris", "rekening", "jago", "bca") and ("bank" in label or "backup" in label or "rekening" in label)) or \
               (pm in ("gopay", "gopaylater") and "gopay" in label) or \
               (pm in ("coin", "koin") and ("coin" in label or "koin" in label)):
                target_row_idx = 3 + i
                account_name = str(row[0]).strip() if len(row) > 0 else pm.capitalize()
                raw_val = row[2] if len(row) > 2 else "0"
                old_value = _parse_cell_number(raw_val)
                break

        if not target_row_idx:
            return {"success": False, "error": f"Metode bayar '{payment_method}' tidak ditemukan di tabel Real-Time Money (G3:G6)."}

        change = -amount if is_expense else amount
        new_value = old_value + change

        ws.update(f"I{target_row_idx}", [[new_value]])

        return {
            "success": True,
            "account": account_name,
            "old_value": old_value,
            "new_value": new_value,
            "change": change,
        }
    except Exception as e:
        return {"success": False, "error": str(e)}


def update_realtime_money_batch(payments: list, month=None) -> dict:
    """
    Update Real-Time Money section (G3:I6) for multiple payment methods in one read-write pass.
    payments is a list of dicts: [{"payment_method": ..., "amount": ..., "is_expense": True/False}, ...]
    """
    if not payments:
        return {"success": False, "error": "No payments specified."}

    try:
        target_month = int(month) if month else datetime.now().month
        ws = _get_worksheet(target_month)
        rows = ws.get("G3:I6")
        if not rows:
            return {"success": False, "error": "Tabel Real-Time Money kosong."}

        # Calculate net change per row index (0..3 -> G3..G6)
        changes = {0: 0, 1: 0, 2: 0, 3: 0}
        account_names = {}
        old_values = {}

        for i, row in enumerate(rows):
            account_names[i] = str(row[0]).strip() if len(row) > 0 else f"Account {i+1}"
            raw_val = row[2] if len(row) > 2 else "0"
            old_values[i] = _parse_cell_number(raw_val)

        for p in payments:
            pm = str(p.get("payment_method") or "").lower().strip()
            amt = int(p.get("amount") or 0)
            is_exp = p.get("is_expense", True)
            if not pm or not amt:
                continue

            delta = -amt if is_exp else amt
            for i, row in enumerate(rows):
                label = str(row[0]).lower().strip() if len(row) > 0 else ""
                if (pm in ("cash", "tunai") and ("cash" in label or "tunai" in label)) or \
                   (pm in ("bank", "transfer", "debit", "qris", "rekening", "jago", "bca") and ("bank" in label or "backup" in label or "rekening" in label)) or \
                   (pm == "gopay" and label == "gopay") or \
                   (pm in ("coin", "koin") and ("coin" in label or "koin" in label)):
                    changes[i] += delta
                    break

        updates_summary = []
        for i in range(len(rows)):
            if changes[i] != 0:
                row_idx = 3 + i
                new_val = old_values[i] + changes[i]
                ws.update(f"I{row_idx}", [[new_val]])
                updates_summary.append({
                    "account": account_names[i],
                    "old_value": old_values[i],
                    "new_value": new_val,
                    "change": changes[i]
                })

        return {"success": True, "updates": updates_summary}

    except Exception as e:
        return {"success": False, "error": str(e)}


def _parse_cell_number(val) -> int:
    """Parse integer number from a sheet cell (handles 'Rp', commas, periods, spaces, negatives)."""
    if val is None:
        return 0
    s = str(val).replace("Rp", "").replace("IDR", "").strip()
    s = re.sub(r'[,.]00$', '', s)
    digits = re.sub(r'[^\d]', '', s)
    if not digits:
        return 0
    is_negative = '-' in str(val) or ('(' in str(val) and ')' in str(val))
    amt = int(digits)
    return -amt if is_negative else amt


def get_money_left(month: int = None) -> dict:
    """
    Calculate how much money is left based on:
    Income (Cell I25) minus Total Expenses (Cell I10).
    """
    try:
        ws = _get_worksheet(month)
        income_raw = ws.acell("I25").value
        expenses_raw = ws.acell("I10").value

        income = _parse_cell_number(income_raw)
        expenses = _parse_cell_number(expenses_raw)
        money_left = income - expenses

        return {
            "success": True,
            "income": income,
            "income_raw": income_raw,
            "expenses": expenses,
            "expenses_raw": expenses_raw,
            "money_left": money_left,
        }
    except Exception as e:
        return {"success": False, "error": str(e)}


def get_monthly_summary(month: int = None) -> dict:
    """
    Read the summary totals for a given month.
    Returns total expenses, debt totals, income totals, and money left (I25 - I10).
    """
    try:
        ws = _get_worksheet(month)

        # Financial summary: Income (I25) minus Total Expenses (I10)
        income_raw = ws.acell("I25").value
        expenses_raw = ws.acell("I10").value

        income = _parse_cell_number(income_raw)
        expenses = _parse_cell_number(expenses_raw)
        money_left = income - expenses

        start_row, end_row, max_tx = get_expense_bounds(month)
        # Read all expense rows
        expense_rows = ws.get(f"K{start_row}:P{end_row}")
        transactions = []
        for row in expense_rows:
            if row and any(str(c).strip() for c in row):
                transactions.append({
                    "no": row[0] if len(row) > 0 else "",
                    "date": row[1] if len(row) > 1 else "",
                    "title": row[2] if len(row) > 2 else "",
                    "description": row[3] if len(row) > 3 else "",
                    "amount": row[4] if len(row) > 4 else "",
                    "category": row[5] if len(row) > 5 and str(row[5]).strip() else "Others",
                })

        return {
            "success": True,
            "income": income,
            "income_raw": income_raw,
            "expenses": expenses,
            "expenses_raw": expenses_raw,
            "money_left": money_left,
            "transactions": transactions,
            "count": len(transactions),
            "max_transactions": max_tx,
        }

    except Exception as e:
        return {"success": False, "error": str(e)}


MONTH_NAME_MAP_ID = {
    1: "Januari", 2: "Februari", 3: "Maret", 4: "April", 5: "Mei", 6: "Juni",
    7: "Juli", 8: "Agustus", 9: "September", 10: "Oktober", 11: "November", 12: "Desember"
}

MONTH_KEYWORDS = {
    1: ["januari", "january", "jan"],
    2: ["februari", "february", "feb"],
    3: ["maret", "march", "mar"],
    4: ["april", "apr"],
    5: ["mei", "may"],
    6: ["juni", "june", "jun"],
    7: ["juli", "july", "jul"],
    8: ["agustus", "august", "agt", "aug"],
    9: ["september", "sep"],
    10: ["oktober", "october", "okt", "oct"],
    11: ["november", "nov"],
    12: ["desember", "december", "des", "dec"],
}


def parse_month_arg(arg: str = None) -> int:
    """
    Parse an optional month argument into month number (1-12).
    Defaults to current month if None, empty, or unparseable.
    Supports relative terms ("depan", "next", "lalu", "prev", "kemarin").
    """
    curr = datetime.now().month
    if not arg or not str(arg).strip():
        return curr

    t = str(arg).lower().strip()

    # Relative terms
    if any(w in t for w in ("depan", "next")):
        return 1 if curr == 12 else curr + 1
    if any(w in t for w in ("lalu", "prev", "kemarin", "last")):
        return 12 if curr == 1 else curr - 1
    if any(w in t for w in ("ini", "curr", "current", "now")):
        return curr

    # Explicit integer (1-12)
    digits = re.sub(r'[^\d]', '', t)
    if digits:
        try:
            val = int(digits)
            if 1 <= val <= 12:
                return val
        except ValueError:
            pass

    # Named months
    for m_num, aliases in MONTH_KEYWORDS.items():
        for alias in aliases:
            if alias in t:
                return m_num

    return curr


def get_debt_and_credit(month: int = None) -> dict:
    """
    Read Priority A Allocations / Debt rows from B6:E11.
    Row 6: Total A (Cell E6)
    Rows 7-11:
      Col B: Due date (Jatuh tempo)
      Col C: Label / Creditor name
      Col D: ':' separator
      Col E: Amount
    """
    try:
        if month is None:
            month = datetime.now().month

        ws = _get_worksheet(month)
        raw_rows = ws.get("B6:E11")

        total = 0
        total_raw = ""
        items = []

        if raw_rows:
            # Row 6: Total A header
            header_row = raw_rows[0]
            if len(header_row) >= 4:
                total_raw = str(header_row[3]).strip()
                total = _parse_cell_number(total_raw)
            elif len(header_row) >= 2:
                total_raw = str(header_row[-1]).strip()
                total = _parse_cell_number(total_raw)

            # Rows 7 to 11
            for row in raw_rows[1:]:
                due_date = str(row[0]).strip() if len(row) > 0 else ""
                label = str(row[1]).strip() if len(row) > 1 else ""

                if not label or label in ("Total A", "B", "Total B"):
                    continue

                val = row[3] if len(row) > 3 else (row[2] if len(row) > 2 and str(row[2]).strip() != ":" else "")
                amount = _parse_cell_number(val)

                items.append({
                    "label": label,
                    "due_date": due_date,
                    "amount": amount,
                    "raw_amount": str(val).strip(),
                    "is_paid": amount == 0,
                })

        # If total cell was 0 or empty but items have positive amount, calculate sum
        calculated_total = sum(it["amount"] for it in items if it["amount"] > 0)
        if total == 0 and calculated_total > 0:
            total = calculated_total

        return {
            "success": True,
            "month": month,
            "month_name": MONTH_NAME_MAP_ID.get(month, f"Bulan {month}"),
            "total": total,
            "total_raw": total_raw,
            "items": items,
        }

    except Exception as e:
        return {
            "success": False,
            "month": month,
            "month_name": MONTH_NAME_MAP_ID.get(month, f"Bulan {month}") if month else "",
            "error": str(e),
            "items": [],
            "total": 0,
        }


def inspect_sheet_structure(month: int = None) -> dict:
    """Read headers and sample rows to check exact column layout and summary cells."""
    try:
        ws = _get_worksheet(month)
        # Read rows 4 to 8, columns J to Q
        cells = ws.get("J4:Q8")
        alloc_cells = ws.get("B6:E11")
        income_raw = ws.acell("I25").value
        expenses_raw = ws.acell("I10").value
        return {
            "success": True,
            "cells": cells,
            "alloc_B6_E11": alloc_cells,
            "I10_expenses": expenses_raw,
            "I25_income": income_raw,
            "money_left": _parse_cell_number(income_raw) - _parse_cell_number(expenses_raw),
        }
    except Exception as e:
        return {"success": False, "error": str(e)}

