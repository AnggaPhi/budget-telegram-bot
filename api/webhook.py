"""
Budget Bot — Telegram Webhook Handler (Vercel-safe)

CRITICAL: Only Flask and stdlib are imported at module level.
All telegram & services imports happen inside functions to prevent
Vercel cold-start crashes.
"""

import os
import sys
import json
import logging
import asyncio
import traceback
import re
from datetime import datetime

# ── Fix import path so Vercel can find the services/ folder ──────────────────
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from flask import Flask, request, Response

# ── Logging ───────────────────────────────────────────────────────────────────
logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# ── Config ────────────────────────────────────────────────────────────────────
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")

CATEGORIES = [
    "Food & Drinks", "Groceries", "Transport", "Shopping",
    "Bills & Utilities", "Entertainment", "Health",
    "Personal Care", "Education", "Others",
]

# ── Flask App (this is what Vercel detects as the WSGI interface) ─────────────
app = Flask(__name__)

# ── Lazy Telegram Application (only built on first real request) ──────────────
_bot_app = None


def get_bot_app():
    """Build the Telegram Application once per cold start."""
    global _bot_app
    if _bot_app is None:
        from telegram.ext import (
            Application, CommandHandler, MessageHandler,
            CallbackQueryHandler, filters,
        )
        if not BOT_TOKEN:
            raise RuntimeError("TELEGRAM_BOT_TOKEN is not set.")
        _bot_app = (
            Application.builder()
            .token(BOT_TOKEN)
            .updater(None)
            .build()
        )
        _bot_app.add_handler(CommandHandler("start", cmd_start))
        _bot_app.add_handler(CommandHandler("help", cmd_help))
        _bot_app.add_handler(CommandHandler("summary", cmd_summary))
        _bot_app.add_handler(CommandHandler("balance", cmd_balance))
        _bot_app.add_handler(CommandHandler("sisa", cmd_balance))
        _bot_app.add_handler(CommandHandler("credit", cmd_credit))
        _bot_app.add_handler(CommandHandler("debt", cmd_credit))
        _bot_app.add_handler(CommandHandler("hutang", cmd_credit))
        _bot_app.add_handler(CommandHandler("link", cmd_link))
        _bot_app.add_handler(CommandHandler("sheet", cmd_link))
        _bot_app.add_handler(CommandHandler("spreadsheet", cmd_link))
        _bot_app.add_handler(MessageHandler(filters.PHOTO, handle_photo))
        _bot_app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
        _bot_app.add_handler(CallbackQueryHandler(handle_callback))
        logger.info("Telegram Application built OK.")
    return _bot_app


async def _process_update(payload):
    """Run update inside proper application async lifecycle context."""
    from telegram import Update
    bot_app = get_bot_app()
    async with bot_app:
        update = Update.de_json(payload, bot_app.bot)
        await bot_app.process_update(update)



# ── Session store (ephemeral, resets on cold start) ───────────────────────────
sessions = {}


# ── Helpers ───────────────────────────────────────────────────────────────────

def normalize_date(date_str: str) -> str:
    """Normalize date to M/D/YYYY so Google Sheets formats it correctly as Sep-19."""
    if not date_str:
        now = datetime.now()
        return f"{now.month}/{now.day}/{now.year}"
    
    s = str(date_str).strip()
    # Try ISO YYYY-MM-DD
    m_iso = re.match(r'^(\d{4})[/-](\d{1,2})[/-](\d{1,2})$', s)
    if m_iso:
        yr, mth, day = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        return f"{mth}/{day}/{yr}"
        
    # Try DD/MM/YYYY or M/D/YYYY
    m = re.match(r'^(\d{1,2})[/-](\d{1,2})[/-](\d{4})$', s)
    if m:
        p1, p2, yr = int(m.group(1)), int(m.group(2)), int(m.group(3))
        # If p1 > 12, it must be DD/MM/YYYY -> return MM/DD/YYYY
        if p1 > 12:
            return f"{p2}/{p1}/{yr}"
        # If p2 > 12, it must be M/D/YYYY -> return M/D/YYYY
        elif p2 > 12:
            return f"{p1}/{p2}/{yr}"
        else:
            # Ambiguous (e.g. 9/5/2026 vs 5/9/2026). If month is around now, guess p1 is month.
            now = datetime.now()
            if p1 == now.month:
                return f"{p1}/{p2}/{yr}"
            elif p2 == now.month:
                return f"{p2}/{p1}/{yr}"
            return f"{p1}/{p2}/{yr}"
    return s


def format_amount(amount):
    try:
        amt = int(amount)
        if amt < 0:
            return f"-Rp {abs(amt):,}".replace(",", ".")
        return f"Rp {amt:,}".replace(",", ".")
    except (TypeError, ValueError):
        return str(amount)


def parse_amount(val) -> int:
    """Parse integer amount with support for k/rb (thousand) and jt/m (million)."""
    if val is None:
        return 0
    s = str(val).lower().replace("rp", "").replace("idr", "").strip()

    # Match 'k', 'rb', 'ribu'
    m_k = re.search(r'([\d]+(?:[.,]\d+)?)\s*(k|rb|ribu)\b', s)
    if m_k:
        num_str = m_k.group(1).replace(",", ".")
        try:
            return int(float(num_str) * 1000)
        except ValueError:
            pass

    # Match 'jt', 'juta', 'm', 'mio', 'million'
    m_m = re.search(r'([\d]+(?:[.,]\d+)?)\s*(jt|juta|m|mio|million)\b', s)
    if m_m:
        num_str = m_m.group(1).replace(",", ".")
        try:
            return int(float(num_str) * 1000000)
        except ValueError:
            pass

    s = re.sub(r'[,.]00$', '', s)
    digits = re.sub(r'[^\d]', '', s)
    return int(digits) if digits else 0



def format_confirmation(data):
    transactions = data.get("transactions") if isinstance(data, dict) else None
    if transactions and len(transactions) > 1:
        lines = [f"🧾 *Ditemukan {len(transactions)} Transaksi:*\n"]
        total_amount = 0
        emoji_map = {"expense": "💸", "income": "💰", "debt": "🔴", "credit": "🟢", "asset": "📈"}
        pm_labels = {
            "cash": "💵 Cash",
            "bank": "🏦 Bank",
            "gopay": "📱 GoPay",
            "coin": "🪙 Coin"
        }
        for idx, tx in enumerate(transactions, 1):
            tx_type = (tx.get("type") or "expense").lower()
            emoji = emoji_map.get(tx_type, "💸")
            amt = int(tx.get("amount") or 0)
            total_amount += amt
            merch = tx.get("merchant") or "Unknown"
            cat = tx.get("category") or "Others"
            date = tx.get("date") or "Unknown"
            pm = tx.get("payment_method")
            pm_str = f" | {pm_labels.get(str(pm).lower(), str(pm).capitalize())}" if pm else ""
            notes = f"   📝 _{tx.get('notes')}_" if tx.get("notes") else ""

            lines.append(f"{idx}. {emoji} *{merch}* — `{format_amount(amt)}`")
            lines.append(f"   📅 `{date}` | 🗂️ {cat}{pm_str}")
            if notes:
                lines.append(notes)
            lines.append("")

        lines.append(f"📊 *Total:* `{format_amount(total_amount)}`")
        lines.append("\nApakah semua transaksi di atas ingin disimpan?")
        return "\n".join(lines).strip()

    tx_type = (data.get("type") or "expense").lower()
    emoji_map = {"expense": "💸", "income": "💰", "debt": "🔴", "credit": "🟢", "asset": "📈"}
    emoji = emoji_map.get(tx_type, "💸")
    lines = [
        f"{emoji} *{tx_type.capitalize()} Transaction*\n",
        f"📅 Date: `{data.get('date') or 'Unknown'}`",
        f"🏪 Merchant/Source: `{data.get('merchant') or 'Unknown'}`",
        f"💰 Amount: `{format_amount(data.get('amount', 0))}`",
    ]
    if data.get("category"):
        lines.append(f"🗂️ Category: `{data['category']}`")
    
    # Real-time money payment method
    pm = data.get("payment_method")
    if pm:
        pm_labels = {
            "cash": "💵 Cash / Tunai",
            "bank": "🏦 Bank / Transfer",
            "gopay": "📱 GoPay",
            "coin": "🪙 Coin / Koin"
        }
        pm_display = pm_labels.get(str(pm).lower(), str(pm).capitalize())
        lines.append(f"💳 Account: `{pm_display}`")

    if data.get("notes"):
        lines.append(f"📝 Notes: `{data['notes']}`")
    conf = (data.get("confidence") or "medium").lower()
    conf_icon = {"high": "✅", "medium": "⚠️", "low": "❌"}.get(conf, "⚠️")
    lines.append(f"\n{conf_icon} AI Confidence: *{conf.upper()}*")
    lines.append("\nIs this correct?")
    return "\n".join(lines)


def kb_confirm(data=None):
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    txs = data.get("transactions") if isinstance(data, dict) else None
    if txs and len(txs) > 1:
        return InlineKeyboardMarkup([[
            InlineKeyboardButton(f"✅ Simpan Semua ({len(txs)})", callback_data="confirm_save"),
            InlineKeyboardButton("❌ Batalkan", callback_data="confirm_cancel"),
        ]])
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Save", callback_data="confirm_save"),
        InlineKeyboardButton("✏️ Edit", callback_data="confirm_edit"),
        InlineKeyboardButton("❌ Cancel", callback_data="confirm_cancel"),
    ]])


def kb_edit():
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📅 Date", callback_data="edit_date"),
         InlineKeyboardButton("🏪 Merchant", callback_data="edit_merchant")],
        [InlineKeyboardButton("💰 Amount", callback_data="edit_amount"),
         InlineKeyboardButton("🗂️ Category", callback_data="edit_category")],
        [InlineKeyboardButton("💳 Account", callback_data="edit_payment"),
         InlineKeyboardButton("🔄 Type", callback_data="edit_type")],
        [InlineKeyboardButton("📝 Notes", callback_data="edit_notes"),
         InlineKeyboardButton("« Back", callback_data="edit_back")],
    ])


def kb_payment():
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💵 Tunai (Cash)", callback_data="pay_cash"),
         InlineKeyboardButton("🏦 Transfer (Bank)", callback_data="pay_bank")],
        [InlineKeyboardButton("📱 GoPay", callback_data="pay_gopay"),
         InlineKeyboardButton("🪙 Koin (Coin)", callback_data="pay_coin")],
        [InlineKeyboardButton("🚫 Tanpa Akun (Skip)", callback_data="pay_none")],
        [InlineKeyboardButton("« Back", callback_data="confirm_edit")],
    ])


def kb_category():
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    buttons, row = [], []
    for cat in CATEGORIES:
        row.append(InlineKeyboardButton(cat, callback_data=f"cat_{cat}"))
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append([InlineKeyboardButton("« Back", callback_data="confirm_edit")])
    return InlineKeyboardMarkup(buttons)


def kb_type():
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    types = [
        ("💸 Expense", "type_expense"), ("💰 Income", "type_income"),
        ("🔴 Debt", "type_debt"), ("🟢 Credit", "type_credit"),
        ("📈 Asset", "type_asset"),
    ]
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(lbl, callback_data=cb)] for lbl, cb in types]
        + [[InlineKeyboardButton("« Back", callback_data="confirm_edit")]]
    )


# ── Command Handlers ──────────────────────────────────────────────────────────

async def cmd_start(update, context):
    await update.message.reply_text(
        "👋 *Selamat datang di Budget Bot!*\n\n"
        "Catat pengeluaran & pemasukan harianmu langsung ke Google Sheets.\n\n"
        "📝 *Cara Pakai Cepat:*\n"
        "📸 *Foto struk* → AI baca otomatis\n"
        "💬 *Ketik bebas* → cth: `Makan siang 25k` atau `Bensin 50rb`\n\n"
        "⚡ *Menu Utama:*\n"
        "📊 /summary — Ringkasan keuangan bulan ini\n"
        "💰 /balance — Sisa uang kas liquid\n"
        "💳 /credit — Cek tagihan hutang & cicilan\n"
        "🔗 /link — Buka Google Spreadsheet\n"
        "❓ /help — Panduan lengkap & tips format",
        parse_mode="Markdown",
    )


async def cmd_help(update, context):
    help_text = (
        "🤖 *Budget Bot — Panduan Lengkap*\n\n"
        "Bot asisten keuangan otomatis yang terhubung langsung dengan *Google Sheets*.\n\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "📥 *1. CARA INPUT TRANSAKSI*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "📸 *Foto Struk / Struk Belanja*\n"
        "Kirim foto struk langsung → AI mengekstrak merchant, nominal, tanggal, dan kategori otomatis.\n\n"
        "💬 *Input Teks Bebas*\n"
        "Ketik pengeluaran/pemasukan santai dengan singkatan nominal & metode pembayaran:\n"
        "• *Pengeluaran:* `Makan siang warteg 25k tunai`, `Bensin Shell 50rb transfer`\n"
        "• *Pemasukan:* `Gaji kantor 8jt transfer`, `Dapat cash 500k`\n"
        "• *Auto Real-Time Money:* Tambahkan kata `tunai`/`cash` atau `transfer`/`bank`/`gopay` agar saldo Real-Time Money di sheet langsung terpotong otomatis!\n"
        "• *Hutang / Tagihan:* `Pinjem Budi 150k`, `Bayar GoPayLater 120k`\n"
        "• *Tanggal Custom:* `Kopi Tuku 18k tgl 20/09 tunai`, `Alfamart 45k transfer kemarin`\n\n"
        "🔢 *Shorthand Angka yang Didukung:*\n"
        "• `k` / `rb` / `ribu` = Ribuan (cth: `25k` → `25.000`)\n"
        "• `jt` / `juta` / `m` = Jutaan (cth: `1.5jt` → `1.500.000`)\n\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "⚡ *2. DAFTAR PERINTAH (COMMANDS)*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "📊 /summary — Ringkasan pengeluaran per kategori & total bulan ini\n"
        "💰 /balance atau `/sisa` — Cek sisa uang kas (Income - Expenses)\n"
        "💳 /credit atau `/debt`, `/hutang` — Cek tagihan paylater & cicilan aktif\n"
        "    _(Bisa navigasi bulan: `/credit oct`, `/credit depan`)_\n"
        "🔗 /link atau `/sheet` — Buka link langsung ke Google Sheets\n"
        "🔄 /start — Menu awal\n"
        "❓ /help — Tampilkan panduan ini\n\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "🔘 *3. INTERAKSI & KEAMANAN DATA*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "• *Konfirmasi Tombol:* Setelah AI membaca data, klik *✅ Simpan*, *✏️ Edit*, *🔄 Tipe*, atau *❌ Batal*.\n"
        "• *Anti-Duplikasi:* Transaksi dengan tanggal, nominal, dan toko yang sama dicegah tersimpan ganda.\n"
        "• *Edit Fleksibel:* Kamu bisa mengoreksi tanggal, merchant, nominal, atau kategori sebelum disimpan."
    )
    await update.message.reply_text(help_text, parse_mode="Markdown")


async def cmd_summary(update, context):
    from services.sheets_service import get_monthly_summary
    await update.message.reply_text("⏳ Mengambil data...")
    result = get_monthly_summary()
    if not result["success"]:
        await update.message.reply_text(f"❌ Gagal: {result['error']}")
        return

    txs = result["transactions"]
    month_name = datetime.now().strftime("%B %Y")
    if not txs:
        await update.message.reply_text(
            f"📊 *{month_name}*\n\nBelum ada transaksi.", parse_mode="Markdown"
        )
        return

    cat_totals = {}
    grand_total = 0
    for tx in txs:
        amt = parse_amount(tx.get("amount", 0))
        cat = str(tx.get("category") or "").strip() or "Others"
        cat_totals[cat] = cat_totals.get(cat, 0) + amt
        grand_total += amt

    lines = [f"📊 *Ringkasan {month_name}*\n"]
    for cat, total in sorted(cat_totals.items(), key=lambda x: -x[1]):
        lines.append(f"  {cat}: `{format_amount(total)}`")
    lines += [f"\n💸 *Total Pengeluaran (Tabel):* `{format_amount(grand_total)}`"]
    max_tx = result.get("max_transactions", 30)
    if len(txs) >= max_tx:
        lines.append(f"⚠️ *{len(txs)}/{max_tx} transaksi (Penuh!)*")
    else:
        lines.append(f"📋 {len(txs)}/{max_tx} transaksi")

    # Financial balance from Sheet cells: Income (I25) - Total Expenses (I10)
    income = result.get("income", 0)
    expenses = result.get("expenses", 0)
    money_left = result.get("money_left", 0)
    money_icon = "💰" if money_left >= 0 else "🚨"

    lines += [
        "\n━━━━━━━━━━━━━━━━━━",
        f"💵 *Income (I25):* `{format_amount(income)}`",
        f"📉 *Expenses (I10):* `{format_amount(expenses)}`",
        f"{money_icon} *Sisa Uang (Money Left):* `{format_amount(money_left)}`",
    ]
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    from services.sheets_service import SHEET_ID
    sheet_url = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}"
    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📊 Buka Sheet", url=sheet_url),
            InlineKeyboardButton("❌ Tutup", callback_data="close_message"),
        ]
    ])
    await update.message.reply_text("\n".join(lines), parse_mode="Markdown", reply_markup=kb)


async def cmd_balance(update, context):
    from services.sheets_service import get_money_left, SHEET_ID
    await update.message.reply_text("⏳ Menghitung sisa uang...")
    result = get_money_left()
    if not result.get("success"):
        await update.message.reply_text(f"❌ Gagal: {result.get('error')}")
        return

    income = result.get("income", 0)
    expenses = result.get("expenses", 0)
    money_left = result.get("money_left", 0)
    month_name = datetime.now().strftime("%B %Y")
    money_icon = "💰" if money_left >= 0 else "🚨"

    msg = (
        f"💵 *Status Keuangan — {month_name}*\n\n"
        f"📥 *Total Income (I25):* `{format_amount(income)}`\n"
        f"📤 *Total Expenses (I10):* `{format_amount(expenses)}`\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"{money_icon} *Sisa Uang (Money Left):* `{format_amount(money_left)}`"
    )
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    sheet_url = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}"
    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📊 Buka Sheet", url=sheet_url),
            InlineKeyboardButton("❌ Tutup", callback_data="close_message"),
        ]
    ])
    await update.message.reply_text(msg, parse_mode="Markdown", reply_markup=kb)


def kb_credit_nav(month: int):
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    from services.sheets_service import MONTH_NAME_MAP_ID, SHEET_ID
    prev_m = 12 if month == 1 else month - 1
    next_m = 1 if month == 12 else month + 1
    prev_name = MONTH_NAME_MAP_ID.get(prev_m, str(prev_m))[:3]
    next_name = MONTH_NAME_MAP_ID.get(next_m, str(next_m))[:3]
    sheet_url = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}"
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(f"◀️ {prev_name}", callback_data=f"credit_nav_{prev_m}"),
            InlineKeyboardButton(f"{next_name} ▶️", callback_data=f"credit_nav_{next_m}"),
        ],
        [
            InlineKeyboardButton("📊 Buka Sheet", url=sheet_url),
            InlineKeyboardButton("❌ Tutup", callback_data="close_message"),
        ]
    ])


def format_credit_message(result: dict) -> str:
    if not result.get("success"):
        err = result.get("error", "Terjadi kesalahan.")
        return f"❌ Gagal mengambil data hutang & cicilan:\n`{err}`"

    month_name = result.get("month_name", "Bulan ini")
    year = datetime.now().year
    items = result.get("items", [])
    total = result.get("total", 0)

    lines = [
        f"💳 *Daftar Tagihan Hutang & Cicilan*",
        f"📅 Periode: *{month_name} {year}*",
        "━━━━━━━━━━━━━━━━━━",
    ]

    unpaid = [it for it in items if it["amount"] > 0]
    paid = [it for it in items if it["amount"] == 0]

    if not items:
        lines.append("ℹ️ _Tidak ada data hutang/cicilan pada sheet bulan ini._")
    else:
        if unpaid:
            for it in unpaid:
                due = f" *(Jatuh tempo: {it['due_date']})*" if it.get("due_date") else ""
                lines.append(f"🔴 *{it['label']}*: `{format_amount(it['amount'])}`{due}")
        else:
            lines.append("🎉 *Semua tagihan lunas untuk bulan ini!*")

        if paid:
            lines.append("\n*Sudah Lunas / Rp 0:*")
            for it in paid:
                lines.append(f"  🟢 {it['label']}: `Rp 0`")

    lines += [
        "━━━━━━━━━━━━━━━━━━",
        f"💰 *Total Tagihan (Priority A):* `{format_amount(total)}`",
    ]
    return "\n".join(lines)


async def cmd_credit(update, context):
    from services.sheets_service import get_debt_and_credit, parse_month_arg
    arg = " ".join(context.args).strip() if context.args else None
    target_month = parse_month_arg(arg)

    msg = await update.message.reply_text("⏳ Mengambil data hutang & cicilan...")
    result = get_debt_and_credit(target_month)
    msg_text = format_credit_message(result)
    reply_markup = kb_credit_nav(target_month)
    await msg.edit_text(msg_text, parse_mode="Markdown", reply_markup=reply_markup)


async def cmd_link(update, context):
    from services.sheets_service import SHEET_ID
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    sheet_url = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}"
    msg = (
        "📊 *Google Spreadsheet Keuangan*\n\n"
        "Klik tombol di bawah atau link berikut untuk membuka spreadsheet Anda:\n"
        f"🔗 [Buka Google Sheets]({sheet_url})"
    )
    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📊 Buka Google Sheets", url=sheet_url),
            InlineKeyboardButton("❌ Tutup", callback_data="close_message"),
        ]
    ])
    await update.message.reply_text(msg, parse_mode="Markdown", reply_markup=kb)


# ── Message Handlers ──────────────────────────────────────────────────────────

async def handle_photo(update, context):
    from services.gemini_service import extract_from_image
    user_id = update.effective_user.id
    msg = await update.message.reply_text("📸 Membaca struk... ⏳")
    photo = update.message.photo[-1]
    file = await context.bot.get_file(photo.file_id)
    image_bytes = bytes(await file.download_as_bytearray())
    data = extract_from_image(image_bytes)
    if "error" in data:
        await msg.edit_text(
            f"❌ Gagal membaca struk:\n`{data['error']}`\n\nCoba kirim teks saja.",
            parse_mode="Markdown",
        )
        return
    sessions[user_id] = {"data": data, "editing_field": None}
    await msg.edit_text(format_confirmation(data), parse_mode="Markdown", reply_markup=kb_confirm(data))


async def handle_text(update, context):
    from services.gemini_service import extract_from_text
    user_id = update.effective_user.id
    text = update.message.text.strip()
    session = sessions.get(user_id)
    if session and session.get("editing_field"):
        await _apply_edit_input(update, session, text)
        return
    msg = await update.message.reply_text("🤖 Menganalisis... ⏳")
    data = extract_from_text(text)
    if "error" in data:
        await msg.edit_text(
            f"❌ Gagal memproses:\n`{data['error']}`\n\nCoba tulis lebih detail.",
            parse_mode="Markdown",
        )
        return
    sessions[user_id] = {"data": data, "editing_field": None}
    await msg.edit_text(format_confirmation(data), parse_mode="Markdown", reply_markup=kb_confirm(data))


async def _apply_edit_input(update, session, text):
    field = session["editing_field"]
    data = session["data"]
    if field == "amount":
        clean = "".join(c for c in text if c.isdigit())
        data["amount"] = int(clean) if clean else data["amount"]
    elif field in ("date", "merchant", "notes", "category", "payment_method"):
        data[field] = text

    if "transactions" in data and len(data["transactions"]) == 1:
        data["transactions"][0][field] = data[field]

    session["editing_field"] = None
    await update.message.reply_text(
        "✅ Diupdate!\n\n" + format_confirmation(data),
        parse_mode="Markdown",
        reply_markup=kb_confirm(data),
    )


# ── Callback Query Handler ────────────────────────────────────────────────────

async def handle_callback(update, context):
    from services.sheets_service import (
        append_expense, append_income, append_asset, update_realtime_money,
        append_expenses_batch, update_realtime_money_batch, append_debt_purchase
    )
    query = update.callback_query
    await query.answer()
    user_id = update.effective_user.id
    session = sessions.get(user_id)
    cb = query.data

    if cb == "confirm_save":
        if not session:
            await query.edit_message_text("⚠️ Session habis. Kirim ulang transaksi.")
            return
        data = session["data"]
        transactions = data.get("transactions") or [data]

        # ── MULTI-TRANSACTION BATCH SAVE ──
        if len(transactions) > 1:
            await query.edit_message_text(f"💾 Menyimpan {len(transactions)} transaksi ke Google Sheets... ⏳")

            expense_items = []
            non_expense_items = []
            payments = []

            for tx in transactions:
                tx_type = (tx.get("type") or "expense").lower()
                date = normalize_date(tx.get("date"))
                merchant = tx.get("merchant") or "Unknown"
                amount = int(tx.get("amount") or 0)
                category = tx.get("category") or "Others"
                payment_method = tx.get("payment_method")
                debt_provider = tx.get("debt_provider")
                debt_action = tx.get("debt_action")
                notes = tx.get("notes") or ""

                item_dict = {
                    "type": tx_type,
                    "date": date,
                    "merchant": merchant,
                    "amount": amount,
                    "category": category,
                    "payment_method": payment_method,
                    "debt_provider": debt_provider,
                    "debt_action": debt_action,
                    "notes": notes,
                }

                # Debt-funded purchases are routed to their provider table,
                # not the ordinary expense transaction log.
                if debt_provider and debt_action != "repayment":
                    non_expense_items.append(item_dict)
                elif tx_type == "expense":
                    expense_items.append(item_dict)
                else:
                    non_expense_items.append(item_dict)

                # Debt-funded purchases do not reduce liquid Real-Time Money;
                # they are recorded in the provider debt log instead.
                if payment_method and not debt_provider:
                    payments.append({
                        "payment_method": payment_method,
                        "amount": amount,
                        "is_expense": (tx_type != "income")
                    })

            saved_details = []
            total_saved_amount = 0
            errors = []

            # 1. Batch append expenses
            if expense_items:
                batch_res = append_expenses_batch(expense_items)
                if batch_res.get("success"):
                    for item in batch_res.get("items", []):
                        amt = item["amount"]
                        total_saved_amount += amt
                        pm_str = f" ({item['payment_method']})" if item.get("payment_method") else ""
                        saved_details.append(f"• {item['merchant']}: {format_amount(amt)}{pm_str}")
                    if batch_res.get("skipped_duplicates"):
                        for dup in batch_res["skipped_duplicates"]:
                            errors.append(f"• [Duplikat] {dup}")
                else:
                    errors.append(f"Gagal batch expense: {batch_res.get('error')}")

            # 2. Append non-expense items (income, asset, etc.)
            for item in non_expense_items:
                tx_type = item["type"]
                amt = item["amount"]
                if item.get("debt_provider") and item.get("debt_action") != "repayment":
                    res = append_debt_purchase(
                        item["debt_provider"], item["date"], item["merchant"], amt, item["notes"]
                    )
                elif tx_type == "income":
                    res = append_income(item["date"], item["merchant"], amt, item["notes"])
                elif tx_type == "asset":
                    res = append_asset(item["merchant"], item["notes"], amt)
                else:
                    cat = f"{item['category']} ({tx_type.capitalize()})"
                    res = append_expense(item["date"], item["merchant"], cat, amt, item["notes"])

                if res.get("success"):
                    total_saved_amount += amt
                    destination = f" → {res.get('label')} debt log" if res.get("provider") else ""
                    pm_str = f" ({item['payment_method']})" if item.get("payment_method") else ""
                    saved_details.append(f"• {item['merchant']}: {format_amount(amt)}{pm_str}{destination}")
                else:
                    errors.append(f"• {item['merchant']}: {res.get('error')}")

            # 3. Batch update Real-Time Money
            rt_msg = ""
            if payments and saved_details:
                try:
                    rt_res = update_realtime_money_batch(payments)
                    if rt_res.get("success") and rt_res.get("updates"):
                        rt_lines = [f"{u['account']}: {format_amount(u['old_value'])} ➔ {format_amount(u['new_value'])}" for u in rt_res["updates"]]
                        rt_msg = "\n💳 *Real-Time Money:*\n" + "\n".join(f"  • {l}" for l in rt_lines)
                except Exception as e:
                    logger.error(f"Batch Real-Time Money update failed: {e}")

            sessions.pop(user_id, None)

            if saved_details:
                summary_text = (
                    f"🎉 *{len(saved_details)} Transaksi Tersimpan!*\n\n"
                    f"✅ Berhasil dicatat ke sheet bulan ini:\n"
                    + "\n".join(saved_details) + "\n\n"
                    f"💰 *Total:* `{format_amount(total_saved_amount)}`"
                    f"{rt_msg}"
                )
                if errors:
                    summary_text += f"\n\n⚠️ Catatan:\n" + "\n".join(errors)
                summary_text += "\n\nKirim foto atau teks berikutnya 📲"
                await query.edit_message_text(summary_text, parse_mode="Markdown")
            else:
                err_msg = "\n".join(errors) if errors else "Terjadi kesalahan."
                await query.edit_message_text(f"❌ Gagal menyimpan transaksi:\n\n{err_msg}")
            return

        # ── SINGLE TRANSACTION SAVE ──
        tx_type = (data.get("type") or "expense").lower()
        date = normalize_date(data.get("date"))
        merchant = data.get("merchant") or "Unknown"
        amount = int(data.get("amount") or 0)
        category = data.get("category") or "Others"
        payment_method = data.get("payment_method")
        notes = data.get("notes") or ""
        await query.edit_message_text("💾 Menyimpan ke Google Sheets... ⏳")
        debt_provider = data.get("debt_provider")
        debt_action = data.get("debt_action")
        if debt_provider and debt_action != "repayment":
            result = append_debt_purchase(debt_provider, date, merchant, amount, notes)
        elif tx_type == "income":
            result = append_income(date, merchant, amount, notes)
        elif tx_type == "asset":
            result = append_asset(merchant, notes, amount)
        else:
            cat = category if tx_type == "expense" else f"{category} ({tx_type.capitalize()})"
            result = append_expense(date, merchant, cat, amount, notes)
        if result.get("success"):
            rt_msg = ""
            if payment_method and not debt_provider:
                is_exp = (tx_type != "income")
                rt_res = update_realtime_money(payment_method, amount, is_expense=is_exp)
                if rt_res.get("success"):
                    acc = rt_res["account"]
                    old_v = format_amount(rt_res["old_value"])
                    new_v = format_amount(rt_res["new_value"])
                    rt_msg = f"\n💳 *Real-Time Money ({acc}):* `{old_v}` ➔ `{new_v}`"

            sessions.pop(user_id, None)
            await query.edit_message_text(
                f"🎉 *Tersimpan!*\n\n✅ Transaksi #{result.get('no','?')} berhasil dicatat.\n"
                f"💰 {format_amount(amount)} → sheet bulan ini{rt_msg}\n\nKirim foto atau teks berikutnya 📲",
                parse_mode="Markdown",
            )
        else:
            err = result.get("error", "Terjadi kesalahan.")
            await query.edit_message_text(f"❌ Gagal menyimpan:\n\n{err}")

    elif cb == "confirm_cancel":
        sessions.pop(user_id, None)
        await query.edit_message_text("❌ Transaksi dibatalkan.")

    elif cb == "confirm_edit":
        await query.edit_message_text("✏️ Pilih field yang ingin diedit:", reply_markup=kb_edit())

    elif cb == "edit_back":
        if not session:
            await query.edit_message_text("⚠️ Session habis.")
            return
        session["editing_field"] = None
        await query.edit_message_text(format_confirmation(session["data"]), parse_mode="Markdown", reply_markup=kb_confirm(session["data"]))

    elif cb == "edit_category":
        await query.edit_message_text("🗂️ Pilih kategori:", reply_markup=kb_category())

    elif cb.startswith("cat_"):
        if session:
            cat_val = cb[4:]
            session["data"]["category"] = cat_val
            if "transactions" in session["data"] and len(session["data"]["transactions"]) == 1:
                session["data"]["transactions"][0]["category"] = cat_val
            session["editing_field"] = None
            await query.edit_message_text(format_confirmation(session["data"]), parse_mode="Markdown", reply_markup=kb_confirm(session["data"]))

    elif cb == "edit_payment":
        await query.edit_message_text("💳 Pilih Akun Real-Time Money:", reply_markup=kb_payment())

    elif cb.startswith("pay_"):
        if session:
            selected_pay = cb[4:]
            pay_val = None if selected_pay == "none" else selected_pay
            session["data"]["payment_method"] = pay_val
            if "transactions" in session["data"] and len(session["data"]["transactions"]) == 1:
                session["data"]["transactions"][0]["payment_method"] = pay_val
            session["editing_field"] = None
            await query.edit_message_text(format_confirmation(session["data"]), parse_mode="Markdown", reply_markup=kb_confirm(session["data"]))

    elif cb == "edit_type":
        await query.edit_message_text("🔄 Pilih tipe transaksi:", reply_markup=kb_type())

    elif cb.startswith("type_"):
        if session:
            type_val = cb[5:]
            session["data"]["type"] = type_val
            if "transactions" in session["data"] and len(session["data"]["transactions"]) == 1:
                session["data"]["transactions"][0]["type"] = type_val
            session["editing_field"] = None
            await query.edit_message_text(format_confirmation(session["data"]), parse_mode="Markdown", reply_markup=kb_confirm(session["data"]))

    elif cb in ("edit_date", "edit_merchant", "edit_amount", "edit_notes"):
        if not session:
            await query.edit_message_text("⚠️ Session habis. Kirim ulang transaksi.")
            return
        field = cb[5:]
        session["editing_field"] = field
        prompts = {
            "date":     "📅 Masukkan tanggal baru (format: DD/MM/YYYY):",
            "merchant": "🏪 Masukkan nama merchant/toko/sumber baru:",
            "amount":   "💰 Masukkan nominal baru (angka saja, contoh: 45000):",
            "notes":    "📝 Masukkan catatan baru:",
        }
        await query.edit_message_text(prompts.get(field, "Masukkan nilai baru:"))

    elif cb.startswith("credit_nav_"):
        try:
            target_month = int(cb.split("_")[2])
        except (IndexError, ValueError):
            target_month = datetime.now().month
        from services.sheets_service import get_debt_and_credit
        result = get_debt_and_credit(target_month)
        msg_text = format_credit_message(result)
        reply_markup = kb_credit_nav(target_month)
        await query.edit_message_text(msg_text, parse_mode="Markdown", reply_markup=reply_markup)

    elif cb == "close_message":
        try:
            await query.message.delete()
        except Exception:
            await query.edit_message_text("❌ Pesan ditutup.")


# ── Endpoint Handlers ─────────────────────────────────────────────────────────

def index():
    return Response("Budget Bot is running!", status=200)


def debug():
    """Health check — shows env var status without exposing secrets."""
    checks = {
        "TELEGRAM_BOT_TOKEN": "SET" if os.environ.get("TELEGRAM_BOT_TOKEN") else "MISSING",
        "OPENROUTER_API_KEY": "SET" if os.environ.get("OPENROUTER_API_KEY") else "MISSING",
        "GEMINI_API_KEY": "SET" if os.environ.get("GEMINI_API_KEY") else "MISSING",
        "GOOGLE_SHEET_ID": "SET" if os.environ.get("GOOGLE_SHEET_ID") else "MISSING",
        "GOOGLE_SERVICE_ACCOUNT_JSON": "SET" if os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON") else "MISSING",
        "request.path": request.path,
        "x-matched-path": request.headers.get("x-matched-path", ""),
    }
    try:
        import services.gemini_service
        checks["gemini_service import"] = "OK"
    except Exception as e:
        checks["gemini_service import"] = f"FAIL: {e}"
    try:
        import services.sheets_service
        checks["sheets_service import"] = "OK"
        sheet_info = services.sheets_service.inspect_sheet_structure()
        checks["sheet_rows_J_to_P"] = json.dumps(sheet_info.get("cells", []))
        checks["alloc_B6_E11"] = json.dumps(sheet_info.get("alloc_B6_E11", []))
        credit_sep = services.sheets_service.get_debt_and_credit()
        checks["test_credit_sep"] = f"Total: {credit_sep.get('total')}, items: {len(credit_sep.get('items', []))}"
    except Exception as e:
        checks["sheets_service import"] = f"FAIL: {e}"

    try:
        get_bot_app()
        checks["telegram_bot init"] = "OK"
    except Exception as e:
        checks["telegram_bot init"] = f"FAIL: {e}"

    body = "\n".join(f"{k}: {v}" for k, v in checks.items())
    return Response(body, status=200, mimetype="text/plain")


def webhook():
    raw = request.get_data()
    if not raw:
        return Response("Empty body", status=400)
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return Response("Invalid JSON", status=400)

    try:
        asyncio.run(_process_update(payload))
    except Exception as e:
        logger.error(f"Webhook error: {e}\n{traceback.format_exc()}")
        return Response(f"Error: {e}", status=500)

    return Response("OK", status=200)


def set_webhook():
    import urllib.request as ur
    host = request.host_url.rstrip("/")
    if host.startswith("http://"):
        host = "https://" + host[7:]
    webhook_url = f"{host}/webhook"
    api_url = f"https://api.telegram.org/bot{BOT_TOKEN}/setWebhook?url={webhook_url}"
    try:
        with ur.urlopen(api_url, timeout=10) as resp:
            result = json.loads(resp.read())
        return Response(
            f"Webhook set to: {webhook_url}\nTelegram response: {json.dumps(result, indent=2)}",
            status=200,
            mimetype="text/plain",
        )
    except Exception as e:
        return Response(f"Failed to set webhook: {e}", status=500, mimetype="text/plain")


def get_webhook_info():
    """Diagnostic endpoint to inspect Telegram's view of this webhook."""
    import urllib.request as ur
    api_url = f"https://api.telegram.org/bot{BOT_TOKEN}/getWebhookInfo"
    try:
        with ur.urlopen(api_url, timeout=10) as resp:
            result = json.loads(resp.read())
        return Response(json.dumps(result, indent=2), status=200, mimetype="application/json")
    except Exception as e:
        return Response(f"Failed to get webhook info: {e}", status=500, mimetype="text/plain")


# ── Request Dispatcher (Handles both direct paths and Vercel rewrites) ────────

def _dispatch(path=""):

    clues = [
        path,
        request.path,
        request.environ.get("PATH_INFO", ""),
        request.headers.get("x-matched-path", ""),
        request.headers.get("x-forwarded-uri", ""),
        request.args.get("action", ""),
    ]
    raw = " ".join(str(c) for c in clues).lower()

    if request.method == "POST":
        return webhook()
    if "debug" in raw:
        return debug()
    if "get_webhook_info" in raw:
        return get_webhook_info()
    if "set_webhook" in raw:
        return set_webhook()
    return index()


@app.route("/", defaults={"path": ""}, methods=["GET", "POST"])
@app.route("/<path:path>", methods=["GET", "POST"])
def catch_all(path=""):
    return _dispatch(path)


@app.errorhandler(404)
def handle_404(e):
    return _dispatch(request.path)


# Explicit WSGI callable for Granian / Vercel
application = app




