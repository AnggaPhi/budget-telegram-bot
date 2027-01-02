"""
AI Extraction Service (OpenRouter & Gemini)
Extracts structured transaction data from receipt images or free text.
Supports OpenRouter (free vision models) and Google Gemini.
"""

import os
import sys
import json
import re
import base64
import urllib.request
from datetime import datetime

CATEGORIES = [
    "Food & Drinks",
    "Shopping",
    "Bills & Utilities",
    "Entertainment",
    "Groceries",
    "Education",
    "Health",
    "Personal Care",
    "Transport",
    "Others",
]

TRANSACTION_TYPES = ["expense", "income", "debt", "credit", "asset"]

SYSTEM_PROMPT = f"""
You are a financial assistant helping to log transactions into a personal budget spreadsheet.

Today's date is: {datetime.now().strftime("%d %B %Y")}
Currency: Indonesian Rupiah (IDR/Rp)
Available expense categories: {", ".join(CATEGORIES)}
Transaction types: expense, income, debt (money I owe someone), credit (money someone owes me), asset (stock/gold/crypto update)

Analyze the message or receipt/screenshot and extract ALL transactions.
- If there is 1 transaction (or a single store receipt with an overall grand total), extract that 1 transaction.
- If there are multiple transactions (e.g. multiple distinct purchases mentioned in text, a bank mutation statement, e-wallet transaction history, or multiple slips), extract EACH transaction separately.

Return ONLY a valid JSON object with a "transactions" list containing the transaction objects:
{{
  "transactions": [
    {{
      "type": "expense" | "income" | "debt" | "credit" | "asset",
      "date": "M/D/YYYY",
      "merchant": "store, item or person name",
      "amount": 12345 (raw integer only, no currency symbol, no dots/commas),
      "category": "one of the categories above (for expense only)",
      "payment_method": "cash" | "bank" | "gopay" | "coin" | "spaylater" | "spaypinjam" | "gopaylater" | "gopaypinjam" | "tiktokpaylater" | null,
      "debt_provider": "SPL" | "SPP" | "GPL" | "GPP" | "TPL" | null,
      "debt_action": "purchase" | "repayment" | null,
      "notes": "brief description",
      "confidence": "high" | "medium" | "low"
    }}
  ]
}}

Rules:
- Format date strictly as Month/Day/Year (e.g., 9/19/2026, 9/25/2026).
- Understand Indonesian number shorthands:
  * "k", "rb", "ribu" = thousand (e.g. "12k" -> 12000, "12.5k" -> 12500, "25rb" -> 25000, "500k" -> 500000)
  * "jt", "juta", "m" = million (e.g. "1.5jt" -> 1500000, "2jt" -> 2000000)
- Always convert amount to a clean integer (e.g. 12k must become 12000, not 12)
- Payment Method detection per transaction:
  * "tunai", "cash", "uang fisik", "pecahan" -> "cash"
  * "transfer", "bank", "bca", "jago", "rekening", "debit", "qris" -> "bank"
  * "gopay" alone -> "gopay"
  * "gopaylater", "GPL", "cicilan GoPayLater" -> payment_method "gopaylater", debt_provider "GPL"
  * "gopaypinjam", "GPP", "pinjaman GoPay" -> payment_method "gopaypinjam", debt_provider "GPP"
  * "spaylater", "SPL", "Shopee PayLater" -> payment_method "spaylater", debt_provider "SPL"
  * "spaypinjam", "SPP", "Shopee Pinjam" -> payment_method "spaypinjam", debt_provider "SPP"
  * "tiktokpaylater", "TikTok PayLater", "TPL" -> payment_method "tiktokpaylater", debt_provider "TPL"
  * "coin", "koin" -> "coin"
  * A purchase paid with a debt facility must use debt_action "purchase". A payment/repayment of an existing bill must use debt_action "repayment".
  * If no payment method is mentioned, set null.
- Single store receipt handling: If an image is a single supermarket/store receipt (e.g. Indomaret, Alfamart) or restaurant bill with itemized line items and a grand total at the bottom, treat it as ONE transaction with the store name as merchant and the grand total as amount.
- Transaction history / mutation handling: If an image or text contains multiple distinct transactions (e.g. m-banking mutasi, GoPay/Shopee transaction list, or text listing multiple separate expenses), extract EACH as a separate item in "transactions".
- For income: merchant = source of income (e.g. "Salary", "Freelance")
- For debt: merchant = person I borrowed from, notes = what for
- For credit: merchant = person who owes me, notes = what for  
- For asset: merchant = asset type (Stock/Gold/Crypto), notes = asset name and action
- If a field cannot be determined, use null
- Return ONLY the JSON object, do not wrap in markdown or explain.
"""


def _call_openrouter(messages: list, is_vision: bool = False) -> str:
    """Send chat completions request to OpenRouter API with multi-provider fallback batches (max 3 per batch)."""
    api_key = os.environ.get("OPENROUTER_API_KEY")
    if not api_key:
        raise RuntimeError("OPENROUTER_API_KEY environment variable is not set.")

    if is_vision:
        batches = [
            ["openrouter/free", "qwen/qwen3.8-27b:free", "thinkingmachines/inkling:free"],
            ["dots-studio/dots-3-note-preview:free", "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free", "google/gemma-4-31b-it:free"],
            ["google/gemini-2.0-flash-001", "meta-llama/llama-3.2-11b-vision-instruct"],
        ]
    else:
        batches = [
            ["openrouter/free", "qwen/qwen3.8-27b:free", "inclusionai/ling-3.0-flash-fin:free"],
            ["thinkingmachines/inkling:free", "liquid/lfm-2.5-2.6b:free", "google/gemma-4-31b-it:free"],
            ["google/gemini-2.0-flash-001"],
        ]

    custom_model = os.environ.get("OPENROUTER_MODEL")
    if custom_model:
        batches[0] = [custom_model] + [m for m in batches[0] if m != custom_model][:2]

    headers = {
        "Authorization": f"Bearer {api_key.strip()}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://github.com/AnggaPhi/budget-telegram-bot",
        "X-Title": "Budget Telegram Bot",
    }

    last_error = None
    for batch in batches:
        payload = {
            "model": batch[0],
            "models": batch[:3],  # OpenRouter requires maximum 3 items in models array
            "messages": messages,
            "temperature": 0.1,
        }

        req = urllib.request.Request(
            "https://openrouter.ai/api/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )

        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                res_data = json.loads(resp.read().decode("utf-8"))
                choices = res_data.get("choices", [])
                if choices:
                    content = choices[0]["message"]["content"]
                    if content and content.strip():
                        return content
                    # Empty content — treat as failure, try next batch
                    last_error = "Model returned empty response"
                    continue
        except urllib.error.HTTPError as e:
            err_msg = e.read().decode("utf-8", errors="ignore")
            last_error = f"OpenRouter error {e.code}: {err_msg}"
            continue
        except Exception as e:
            last_error = str(e)
            continue

    raise RuntimeError(last_error or "OpenRouter failed on all fallback models.")



def _call_gemini(prompt: str, image_bytes: bytes = None, mime_type: str = "image/jpeg") -> str:
    """Fallback to Gemini API if configured."""
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("Neither OPENROUTER_API_KEY nor GEMINI_API_KEY is set.")

    import google.generativeai as genai
    genai.configure(api_key=api_key)
    model = genai.GenerativeModel("gemini-2.0-flash")

    if image_bytes:
        image_part = {"mime_type": mime_type, "data": image_bytes}
        res = model.generate_content([prompt, image_part])
    else:
        res = model.generate_content(prompt)
    return res.text


def extract_from_image(image_bytes: bytes, mime_type: str = "image/jpeg") -> dict:
    """Extract transaction data from a receipt image or transaction history screenshot."""
    prompt = SYSTEM_PROMPT + "\n\nAnalyze this receipt image or transaction history screenshot and extract all transaction details."

    res = None
    # 1. Prioritize native Gemini if GEMINI_API_KEY is available (fastest & high limits)
    if os.environ.get("GEMINI_API_KEY"):
        try:
            raw = _call_gemini(prompt, image_bytes=image_bytes, mime_type=mime_type)
            res = _parse_response(raw)
        except Exception as e:
            # If native Gemini fails, log and fallback to OpenRouter
            pass

    # 2. Fallback to OpenRouter
    if not res or "error" in res:
        if os.environ.get("OPENROUTER_API_KEY"):
            try:
                base64_img = base64.b64encode(image_bytes).decode("utf-8")
                data_uri = f"data:{mime_type};base64,{base64_img}"
                messages = [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {
                                "type": "image_url",
                                "image_url": {"url": data_uri}
                            }
                        ]
                    }
                ]
                raw = _call_openrouter(messages, is_vision=True)
                res = _parse_response(raw)
            except Exception as e:
                err_str = str(e)
                if "429" in err_str:
                    err_str = (
                        f"{err_str}\n\n"
                        "💡 *Solusi:* Model gratisan OpenRouter sedang kuota terbatas (Rate-limited upstream).\n"
                        "Silakan pasang `GEMINI_API_KEY` gratis dari https://aistudio.google.com ke Vercel Settings -> Environment Variables untuk OCR instan & stabil."
                    )
                if not res:
                    return {"error": err_str}

    if not res:
        return {"error": "Neither GEMINI_API_KEY nor OPENROUTER_API_KEY is configured."}

    if isinstance(res, dict) and "transactions" in res:
        for tx in res["transactions"]:
            enrich_transaction(tx, f"{tx.get('merchant', '')} {tx.get('notes', '')}")
        if len(res["transactions"]) == 1:
            res.update({k: v for k, v in res["transactions"][0].items() if k in ("payment_method", "debt_provider", "debt_action")})
    elif isinstance(res, dict):
        enrich_transaction(res)

    return res


def detect_debt_provider(text: str):
    """Detect Indonesian pay-later/pinjam provider codes from text."""
    if not text:
        return None
    t = text.lower()
    if re.search(r'\b(spaypinjam|shopee\s*pinjam|spp)\b', t):
        return "SPP"
    if re.search(r'\b(spaylater|shopee\s*paylater|spl)\b', t):
        return "SPL"
    if re.search(r'\b(gopaypinjam|pinjaman\s*gopay|gpp)\b', t):
        return "GPP"
    if re.search(r'\b(gopaylater|gpl)\b', t):
        return "GPL"
    if re.search(r'\b(tiktok\s*paylater|tiktokpaylater|tpl)\b', t):
        return "TPL"
    return None


def detect_payment_method(text: str):
    """Fallback regex detection for Indonesian payment methods."""
    if not text:
        return None
    provider = detect_debt_provider(text)
    if provider:
        return {"SPP": "spaypinjam", "SPL": "spaylater", "GPP": "gopaypinjam", "GPL": "gopaylater", "TPL": "tiktokpaylater"}[provider]
    t = text.lower()
    if re.search(r'\b(tunai|cash|uang fisik|pecahan)\b', t):
        return "cash"
    if re.search(r'\b(transfer|tf|bank|bca|jago|mandiri|bri|bni|debit|qris|rekening)\b', t):
        return "bank"
    if re.search(r'\b(gopay)\b', t):
        return "gopay"
    if re.search(r'\b(coin|koin)\b', t):
        return "coin"
    return None


def enrich_transaction(tx: dict, source_text: str = "") -> dict:
    """Fill provider/payment fields deterministically when the model omits them."""
    if not isinstance(tx, dict):
        return tx
    provider = tx.get("debt_provider") or detect_debt_provider(source_text)
    if provider:
        tx["debt_provider"] = provider
        tx["payment_method"] = tx.get("payment_method") or {
            "SPP": "spaypinjam", "SPL": "spaylater", "GPP": "gopaypinjam", "GPL": "gopaylater", "TPL": "tiktokpaylater"
        }[provider]
        if not tx.get("debt_action"):
            tx["debt_action"] = "repayment" if re.search(r"\b(bayar|bayarkan|lunasi|pelunasan|cicilan|tagihan)\b", source_text.lower()) else "purchase"
    elif not tx.get("payment_method"):
        tx["payment_method"] = detect_payment_method(source_text)
    return tx


def extract_from_text(text: str) -> dict:
    """Extract transaction data from a free-text message (single or multiple)."""
    prompt = SYSTEM_PROMPT + f'\n\nExtract transaction details from this message:\n\n"{text}"'

    res = None
    # 1. Prioritize native Gemini if GEMINI_API_KEY is available
    if os.environ.get("GEMINI_API_KEY"):
        try:
            raw = _call_gemini(prompt)
            res = _parse_response(raw)
        except Exception as e:
            pass

    # 2. Fallback to OpenRouter
    if not res or "error" in res:
        if os.environ.get("OPENROUTER_API_KEY"):
            try:
                messages = [{"role": "user", "content": prompt}]
                raw = _call_openrouter(messages, is_vision=False)
                res = _parse_response(raw)
            except Exception as e:
                if not res:
                    return {"error": str(e)}

    if not res:
        return {"error": "Neither GEMINI_API_KEY nor OPENROUTER_API_KEY is configured."}

    if isinstance(res, dict) and "transactions" in res:
        for tx in res["transactions"]:
            enrich_transaction(tx, text if len(res["transactions"]) == 1 else f"{tx.get('merchant', '')} {tx.get('notes', '')}")
        if len(res["transactions"]) == 1:
            res.update({k: v for k, v in res["transactions"][0].items() if k in ("payment_method", "debt_provider", "debt_action")})
    elif isinstance(res, dict):
        enrich_transaction(res, text)

    return res


def parse_shorthand_amount(val) -> int:
    """Parse number with support for k/rb (thousand) and jt/m (million)."""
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

    # Standard clean up
    s = re.sub(r'[,.]00$', '', s)
    digits = re.sub(r'[^\d]', '', s)
    return int(digits) if digits else 0


def _parse_response(raw: str) -> dict:
    """Clean and parse the JSON response from the AI model (handles single or multiple transactions)."""
    if not raw or not raw.strip():
        return {"error": "AI model returned an empty response. Please try again."}

    raw = raw.strip()
    raw = re.sub(r"^```json\s*", "", raw, flags=re.IGNORECASE)
    raw = re.sub(r"^```\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    raw = raw.strip()

    # Find JSON substring if model included extra commentary
    json_match = re.search(r"(\{.*\}|\[.*\])", raw, flags=re.DOTALL)
    if json_match:
        raw = json_match.group(1)

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        return {"error": f"Failed to parse AI response: {e}", "raw": raw[:500]}

    # Normalize into list of transactions
    transactions = []
    if isinstance(data, list):
        transactions = data
    elif isinstance(data, dict):
        if "transactions" in data and isinstance(data["transactions"], list):
            transactions = data["transactions"]
        else:
            transactions = [data]

    cleaned_txs = []
    for tx in transactions:
        if not isinstance(tx, dict):
            continue
        if tx.get("amount") is not None:
            tx["amount"] = parse_shorthand_amount(tx["amount"])
        else:
            tx["amount"] = 0
        cleaned_txs.append(tx)

    if not cleaned_txs:
        return {"error": "No valid transaction details found in AI response."}

    # Backward-compatible root keys
    result = dict(cleaned_txs[0])
    result["transactions"] = cleaned_txs
    return result


