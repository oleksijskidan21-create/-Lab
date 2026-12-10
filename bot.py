import hashlib
import hmac
import html as html_lib
import json
import os
import random
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, quote, unquote, urlparse

from flask import Flask, Response, jsonify, request
import requests
import telebot
from telebot import types

# ==============================================================================
# Конфігурація ЇжLab (Railway Env Variables + Bot + Mini App + API)
# ==============================================================================
BOT_TOKEN = (os.getenv("BOT_TOKEN") or os.getenv("TOKEN") or "").strip()
WEBAPP_BASE_URL = (os.getenv("WEBAPP_URL") or "https://lab-production-6e012614.up.railway.app").strip().rstrip("/")
if WEBAPP_BASE_URL.endswith("/webapp"):
    WEBAPP_BASE_URL = WEBAPP_BASE_URL[:-7].rstrip("/")
WEBAPP_FULL_URL = f"{WEBAPP_BASE_URL}/webapp"

GEMINI_API_KEY = (
    os.getenv("GEMINI_API_KEY")
    or os.getenv("GOOGLE_API_KEY")
    or os.getenv("API_KEY")
    or ""
).strip()
DB_PATH = os.getenv("DB_PATH", "/data/ijlab.db" if os.path.exists("/data") else "ijlab.db")

def _extract_id_from_token(raw_item: str) -> Optional[int]:
    part = (raw_item or "").strip()
    if not part:
        return None
    if ":" in part:
        part = part.split(":", 1)[0].strip()
    if part.isdigit():
        return int(part)
    return None

def parse_premium_duration_seconds(spec: str) -> Optional[int]:
    clean = (spec or "").strip().lower()
    if not clean:
        return None
    if clean.isdigit():
        return int(clean) * 86400
    m = re.fullmatch(r"(\d+)\s*([hdwmy])", clean)
    if not m:
        return None
    val = int(m.group(1))
    unit = m.group(2)
    multipliers = {"h": 3600, "d": 86400, "w": 7 * 86400, "m": 30 * 86400, "y": 365 * 86400}
    return val * multipliers[unit]

ADMIN_IDS = set()
RESTORE_GRANTS: Dict[int, int] = {}
for raw_item in (os.getenv("ADMIN_ID", "") + "," + os.getenv("PREMIUM_RESTORE_IDS", "")).split(","):
    part = raw_item.strip()
    if not part:
        continue
    uid = _extract_id_from_token(part)
    if uid is not None:
        ADMIN_IDS.add(uid)
        if ":" in part:
            dur = parse_premium_duration_seconds(part.split(":", 1)[1])
            if dur:
                RESTORE_GRANTS[uid] = dur

PRICE_30_DAYS_STARS = 150
PRICE_365_DAYS_STARS = 1299
FREE_WEEKLY_LIMIT = int(os.getenv("FREE_WEEKLY_LIMIT", "10"))
WEEK_SECONDS = 7 * 86400

DEFAULT_LANG = "uk"
DEFAULT_CITY = "Запоріжжя"

bot = telebot.TeleBot(BOT_TOKEN or "000000:INVALID_TOKEN", parse_mode="HTML", threaded=False)
app = Flask(__name__)

# ==============================================================================
# База даних SQLite (Persistent Volume /data/ijlab.db)
# ==============================================================================
def get_conn() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

def init_db() -> None:
    with get_conn() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                telegram_id INTEGER PRIMARY KEY,
                tg_first_name TEXT DEFAULT '',
                custom_name TEXT DEFAULT '',
                city TEXT DEFAULT 'Запоріжжя',
                lang TEXT DEFAULT 'uk',
                premium_until INTEGER DEFAULT 0,
                weekly_recipes_used INTEGER DEFAULT 0,
                week_start INTEGER DEFAULT 0,
                active_recipe_uid TEXT DEFAULT '',
                pending_action TEXT DEFAULT NULL,
                updated_at INTEGER DEFAULT 0
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS recipes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                recipe_uid TEXT UNIQUE,
                telegram_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                servings INTEGER DEFAULT 2,
                source_url TEXT DEFAULT '',
                ingredients_json TEXT NOT NULL,
                steps_json TEXT NOT NULL,
                nutrition_json TEXT NOT NULL,
                is_favorite INTEGER DEFAULT 0,
                collection_name TEXT DEFAULT '',
                created_at INTEGER NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS airfryers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id INTEGER NOT NULL,
                model_name TEXT NOT NULL,
                volume_l REAL DEFAULT 5.0,
                power_w INTEGER DEFAULT 1700,
                is_active INTEGER DEFAULT 1
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS user_collections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                UNIQUE(telegram_id, name)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS star_payments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id INTEGER NOT NULL,
                plan_days INTEGER NOT NULL,
                stars_amount INTEGER NOT NULL,
                telegram_payment_charge_id TEXT UNIQUE,
                created_at INTEGER NOT NULL
            )
        """)
        conn.commit()
    print(f"[INIT] SQLite ready at: {os.path.abspath(DB_PATH)}", flush=True)

def ensure_user(telegram_id: int, tg_first_name: str = "") -> Dict[str, Any]:
    now = int(time.time())
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)).fetchone()
        if not row:
            prem = now + RESTORE_GRANTS.get(telegram_id, 0) if telegram_id in RESTORE_GRANTS else 0
            if telegram_id in ADMIN_IDS and prem == 0:
                prem = now + 3650 * 86400
            conn.execute(
                """INSERT INTO users (telegram_id, tg_first_name, custom_name, city, lang, premium_until, weekly_recipes_used, week_start, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)""",
                (telegram_id, tg_first_name or "", "", DEFAULT_CITY, DEFAULT_LANG, prem, now, now),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)).fetchone()
        else:
            updates = []
            params: List[Any] = []
            if tg_first_name and not row["tg_first_name"]:
                updates.append("tg_first_name = ?")
                params.append(tg_first_name)
            if (now - int(row["week_start"] or 0)) >= WEEK_SECONDS:
                updates.append("weekly_recipes_used = 0")
                updates.append("week_start = ?")
                params.append(now)
            if telegram_id in RESTORE_GRANTS and int(row["premium_until"] or 0) <= now:
                updates.append("premium_until = ?")
                params.append(now + RESTORE_GRANTS[telegram_id])
            if updates:
                updates.append("updated_at = ?")
                params.append(now)
                params.append(telegram_id)
                conn.execute(f"UPDATE users SET {', '.join(updates)} WHERE telegram_id = ?", params)
                conn.commit()
                row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)).fetchone()
        return dict(row)

def is_premium_user(user: Dict[str, Any]) -> bool:
    uid = int(user["telegram_id"])
    if uid in ADMIN_IDS:
        return True
    return int(user.get("premium_until") or 0) > int(time.time())

# ==============================================================================
# Криптографічна перевірка Telegram WebApp initData (сувора ізоляція акаунтів)
# ==============================================================================
def verify_telegram_init_data(init_data: str) -> Optional[Dict[str, Any]]:
    if not init_data or not BOT_TOKEN:
        return None
    try:
        parsed = dict(parse_qsl(init_data, keep_blank_values=True))
        received_hash = parsed.pop("hash", None)
        if not received_hash:
            return None
        data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
        secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode("utf-8"), hashlib.sha256).digest()
        calculated_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calculated_hash, received_hash):
            return None
        user_raw = parsed.get("user")
        if not user_raw:
            return None
        user_obj = json.loads(user_raw)
        if not isinstance(user_obj, dict) or not user_obj.get("id"):
            return None
        return user_obj
    except Exception:
        return None

def get_authenticated_user(req) -> Optional[Dict[str, Any]]:
    init_data = (
        req.headers.get("X-Telegram-Init-Data")
        or req.args.get("initData")
        or ((req.get_json(silent=True) or {}).get("initData") if req.is_json else None)
        or ""
    ).strip()
    tg_user = verify_telegram_init_data(init_data)
    if not tg_user:
        return None
    uid = int(tg_user["id"])
    first_name = str(tg_user.get("first_name") or "").strip()
    return ensure_user(uid, first_name)

# ==============================================================================
# Нормалізація кроків та інгредієнтів (захист від [object Object] / {'step': ...})
# ==============================================================================
def normalize_ingredients_list(raw_ings: Any) -> List[Dict[str, str]]:
    if not isinstance(raw_ings, list):
        return []
    cleaned: List[Dict[str, str]] = []
    for item in raw_ings:
        if isinstance(item, dict):
            name_val = item.get("name") or item.get("ingredient") or item.get("title") or item.get("item") or ""
            amt_val = item.get("amount") or item.get("quantity") or item.get("weight") or item.get("measure") or ""
            if isinstance(name_val, dict):
                name_val = next(iter(name_val.values()), "")
            if isinstance(amt_val, dict):
                amt_val = next(iter(amt_val.values()), "")
            name_str = re.sub(r"\s+", " ", str(name_val)).strip()
            amt_str = re.sub(r"\s+", " ", str(amt_val)).strip()
            if name_str:
                cleaned.append({"name": name_str, "amount": amt_str})
        elif isinstance(item, str):
            s = re.sub(r"\s+", " ", item).strip("•- ")
            if s:
                cleaned.append({"name": s, "amount": ""})
    return cleaned

def normalize_steps_list(raw_steps: Any) -> List[str]:
    if not isinstance(raw_steps, list):
        if isinstance(raw_steps, str) and raw_steps.strip():
            return [ln.strip() for ln in raw_steps.splitlines() if ln.strip()]
        return []
    cleaned: List[str] = []
    for st in raw_steps:
        if isinstance(st, dict):
            val = (
                st.get("step")
                or st.get("text")
                or st.get("description")
                or st.get("instruction")
                or st.get("title")
                or ""
            )
            if isinstance(val, dict):
                val = next(iter(val.values()), "")
            s = re.sub(r"\s+", " ", str(val)).strip()
            if s:
                cleaned.append(s)
        elif isinstance(st, (str, int, float)):
            s = re.sub(r"\s+", " ", str(st)).strip()
            if s:
                cleaned.append(s)
    return cleaned

def _sanitize_nutrition_dict(raw_nut: Any, defaults: Dict[str, Any]) -> Dict[str, Any]:
    d = raw_nut if isinstance(raw_nut, dict) else {}
    out = dict(defaults)
    for k, dv in defaults.items():
        if k in d and d[k] is not None and d[k] != "":
            try:
                val = float(d[k])
                out[k] = int(round(val)) if isinstance(dv, int) else round(val, 1)
            except (TypeError, ValueError):
                pass
    return out

def normalize_recipe_dict(recipe: Dict[str, Any], source_url: str = "") -> Dict[str, Any]:
    rec = dict(recipe or {})
    raw_title = rec.get("title") or rec.get("name") or rec.get("dish") or "Рецепт"
    if isinstance(raw_title, dict):
        raw_title = next(iter(raw_title.values()), "Рецепт")
    title = re.sub(r"\s+", " ", str(raw_title)).strip() or "Рецепт"
    try:
        servings = max(1, min(50, int(rec.get("servings") or rec.get("portions") or 2)))
    except (TypeError, ValueError):
        servings = 2
    ings = normalize_ingredients_list(rec.get("ingredients"))
    steps = normalize_steps_list(rec.get("steps") or rec.get("instructions"))
    af_steps = normalize_steps_list(rec.get("airfryer_steps"))
    nps = _sanitize_nutrition_dict(rec.get("nutrition_per_serving"), {"kcal": 320, "weight_g": 280, "p": 22.0, "f": 12.0, "c": 26.0})
    n100 = _sanitize_nutrition_dict(rec.get("nutrition_per_100g"), {"kcal": 115, "p": 8.0, "f": 4.5, "c": 9.5})
    raw_tip = rec.get("airfryer_tip") or ""
    if isinstance(raw_tip, dict):
        raw_tip = next(iter(raw_tip.values()), "")
    return {
        **rec,
        "title": title,
        "servings": servings,
        "source_url": (rec.get("source_url") or source_url or "").strip(),
        "ingredients": ings,
        "steps": steps,
        "airfryer_steps": af_steps,
        "nutrition_per_serving": nps,
        "nutrition_per_100g": n100,
        "airfryer_tip": str(raw_tip).strip(),
    }

# ==============================================================================
# Генерація рецептів через Gemini API (текст або посилання)
# ==============================================================================
def fetch_url_preview(url: str) -> str:
    try:
        headers = {"User-Agent": "Mozilla/5.0 (compatible; IjLabBot/1.0)"}
        resp = requests.get(url, headers=headers, timeout=8)
        text = resp.text[:18000]
        title_m = re.search(r"<title[^>]*>(.*?)</title>", text, re.IGNORECASE | re.DOTALL)
        desc_m = re.search(r'<meta[^>]+(?:name|property)=["\'](?:description|og:description|og:title)["\'][^>]+content=["\'](.*?)["\']', text, re.IGNORECASE | re.DOTALL)
        clean_body = re.sub(r"<script.*?</script>|<style.*?</style>|<[^>]+>", " ", text, flags=re.DOTALL)
        clean_body = re.sub(r"\s+", " ", clean_body).strip()[:3000]
        parts = []
        if title_m:
            parts.append("Title: " + html_lib.unescape(title_m.group(1)).strip())
        if desc_m:
            parts.append("Meta: " + html_lib.unescape(desc_m.group(1)).strip())
        if clean_body:
            parts.append("Text: " + clean_body)
        return "\n".join(parts)
    except Exception:
        return ""

def generate_recipe_with_ai(prompt_text: str, lang: str = "uk", airfryer_info: str = "") -> Dict[str, Any]:
    url_match = re.search(r"https?://\S+", prompt_text)
    source_url = url_match.group(0) if url_match else ""
    context_blob = fetch_url_preview(source_url) if source_url else ""

    if not GEMINI_API_KEY:
        return normalize_recipe_dict({
            "title": "Домашня курка з овочами (демо)",
            "servings": 2,
            "ingredients": [
                {"name": "Куряче філе", "amount": "400 г"},
                {"name": "Болгарський перець", "amount": "150 г"},
                {"name": "Оливкова олія", "amount": "15 мл"},
                {"name": "Спеції та сіль", "amount": "за смаком"},
            ],
            "steps": [
                "Наріжте куряче філе та перець однаковими шматочками.",
                "Змішайте зі спеціями та оливковою олією.",
                "Запікайте 18 хвилин при 190°C до рум'яної скоринки.",
            ],
            "airfryer_steps": [
                "Розігрійте аерогриль до 190°C за 3 хвилини.",
                "Викладіть у кошик в один шар і готуйте 14–16 хвилин, струсивши на половині часу.",
            ],
            "airfryer_tip": "Не переповнюйте кошик, щоб гаряче повітря вільно циркулювало.",
            "nutrition_per_serving": {"kcal": 340, "weight_g": 280, "p": 44.0, "f": 11.0, "c": 8.0},
            "nutrition_per_100g": {"kcal": 121, "p": 15.7, "f": 3.9, "c": 2.9},
        }, source_url=source_url)

    lang_name = {"uk": "українською", "ru": "російською", "en": "англійською"}.get(lang, "українською")
    af_clause = f" Врахуй модель аерогрилю користувача: {airfryer_info}." if airfryer_info else ""
    sys_prompt = (
        f"Ти шеф-кухар та нутриціолог додатку ЇжLab. Відповідай виключно чистим JSON без markdown-обгорток. "
        f"Мова відповіді: {lang_name}.{af_clause} "
        f"Поверни JSON зі структурою: "
        f'{{"title": "Назва страви", "servings": 2, '
        f'"ingredients": [{{"name": "Продукт", "amount": "200 г"}}], '
        f'"steps": ["Крок 1 текстом", "Крок 2 текстом"], '
        f'"airfryer_steps": ["Крок для аерогрилю з температурою та хвилинами"], '
        f'"airfryer_tip": "Коротка порада для аерогрилю", '
        f'"nutrition_per_serving": {{"kcal": 350, "weight_g": 300, "p": 25.0, "f": 14.0, "c": 30.0}}, '
        f'"nutrition_per_100g": {{"kcal": 117, "p": 8.3, "f": 4.7, "c": 10.0}}}}'
    )
    user_content = f"Запит користувача: {prompt_text}"
    if context_blob:
        user_content += f"\n\nДані зі сторінки за посиланням:\n{context_blob}"

    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={GEMINI_API_KEY}"
    payload = {
        "contents": [{"parts": [{"text": sys_prompt + "\n\n" + user_content}]}],
        "generationConfig": {"temperature": 0.4, "responseMimeType": "application/json"},
    }
    resp = requests.post(endpoint, json=payload, timeout=35)
    resp.raise_for_status()
    data = resp.json()
    raw_text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
    raw_text = re.sub(r"^```(?:json)?|```$", "", raw_text, flags=re.MULTILINE).strip()
    parsed = json.loads(raw_text)
    return normalize_recipe_dict(parsed, source_url=source_url)

def save_recipe_for_user(telegram_id: int, rec: Dict[str, Any]) -> Dict[str, Any]:
    uid = f"rec_{telegram_id}_{int(time.time())}_{random.randint(100, 999)}"
    now = int(time.time())
    norm = normalize_recipe_dict(rec)
    nut_bundle = {
        "per_serving": norm["nutrition_per_serving"],
        "per_100g": norm["nutrition_per_100g"],
        "airfryer_steps": norm["airfryer_steps"],
        "airfryer_tip": norm["airfryer_tip"],
    }
    with get_conn() as conn:
        conn.execute(
            """INSERT INTO recipes (recipe_uid, telegram_id, title, servings, source_url, ingredients_json, steps_json, nutrition_json, is_favorite, collection_name, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, '', ?)""",
            (
                uid,
                telegram_id,
                norm["title"],
                norm["servings"],
                norm["source_url"],
                json.dumps(norm["ingredients"], ensure_ascii=False),
                json.dumps(norm["steps"], ensure_ascii=False),
                json.dumps(nut_bundle, ensure_ascii=False),
                now,
            ),
        )
        conn.execute("UPDATE users SET active_recipe_uid = ?, weekly_recipes_used = weekly_recipes_used + 1, updated_at = ? WHERE telegram_id = ?", (uid, now, telegram_id))
        conn.commit()
    norm["recipe_uid"] = uid
    norm["is_favorite"] = 0
    norm["collection_name"] = ""
    return norm

def serialize_recipe_row(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    nut = json.loads(d.get("nutrition_json") or "{}")
    rec = normalize_recipe_dict({
        "title": d["title"],
        "servings": d["servings"],
        "source_url": d["source_url"],
        "ingredients": json.loads(d.get("ingredients_json") or "[]"),
        "steps": json.loads(d.get("steps_json") or "[]"),
        "airfryer_steps": nut.get("airfryer_steps") or [],
        "airfryer_tip": nut.get("airfryer_tip") or "",
        "nutrition_per_serving": nut.get("per_serving") or {},
        "nutrition_per_100g": nut.get("per_100g") or {},
    })
    rec["recipe_uid"] = d["recipe_uid"]
    rec["is_favorite"] = int(d.get("is_favorite") or 0)
    rec["collection_name"] = d.get("collection_name") or ""
    rec["created_at"] = d.get("created_at") or 0
    return rec

# ==============================================================================
# HTML Інтерфейс Telegram Mini App (/ та /webapp)
# ==============================================================================
WEBAPP_HTML = """<!DOCTYPE html>
<html lang="uk">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no" />
  <title>ЇжLab — Кулінарна лабораторія</title>
  <script src="https://telegram.org/js/telegram-web-app.js"></script>
  <style>
    :root {
      --bg: #0f1318;
      --card: #181f27;
      --card2: #202934;
      --text: #f3f6fa;
      --muted: #9aa7b8;
      --accent: #ff7a1a;
      --accent2: #22c55e;
      --border: #2a3544;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
    body { background: var(--bg); color: var(--text); padding: 14px 14px 86px; }
    .header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 14px; }
    .brand { font-size: 20px; font-weight: 800; display: flex; align-items: center; gap: 8px; }
    .badge { font-size: 11px; padding: 4px 9px; border-radius: 999px; font-weight: 700; background: #263140; color: var(--muted); }
    .badge.pro { background: linear-gradient(135deg, #ff7a1a, #ffb347); color: #111; }
    .card { background: var(--card); border: 1px solid var(--border); border-radius: 16px; padding: 14px; margin-bottom: 12px; }
    .row { display: flex; gap: 8px; align-items: center; }
    input, select, textarea {
      width: 100%; background: var(--card2); border: 1px solid var(--border); color: var(--text);
      border-radius: 12px; padding: 11px 12px; font-size: 14px; outline: none;
    }
    textarea { min-height: 76px; resize: vertical; }
    button {
      background: var(--accent); color: #fff; border: none; border-radius: 12px;
      padding: 11px 14px; font-weight: 700; font-size: 14px; cursor: pointer;
    }
    button.sec { background: var(--card2); color: var(--text); border: 1px solid var(--border); }
    button:disabled { opacity: 0.55; }
    .tabs {
      position: fixed; bottom: 0; left: 0; right: 0; background: #131820; border-top: 1px solid var(--border);
      display: grid; grid-template-columns: repeat(4, 1fr); padding: 8px 6px; z-index: 50;
    }
    .tab-btn { background: transparent; color: var(--muted); font-size: 11px; padding: 6px 4px; border-radius: 10px; font-weight: 600; }
    .tab-btn.active { color: var(--accent); background: rgba(255,122,26,0.12); }
    .section { display: none; }
    .section.active { display: block; }
    .kpi-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 6px; margin: 10px 0; }
    .kpi { background: var(--card2); border-radius: 10px; padding: 8px 4px; text-align: center; }
    .kpi b { display: block; font-size: 14px; color: var(--accent); }
    .kpi span { font-size: 11px; color: var(--muted); }
    .ing-item { display: flex; justify-content: space-between; align-items: center; padding: 8px 0; border-bottom: 1px solid var(--border); gap: 8px; }
    .ing-item:last-child { border-bottom: none; }
    .shop-links { display: flex; gap: 5px; flex-wrap: wrap; }
    .shop-links a {
      font-size: 11px; text-decoration: none; padding: 4px 7px; border-radius: 8px;
      background: #273242; color: #dbe7f5; font-weight: 600;
    }
    ol.steps { padding-left: 18px; display: flex; flex-direction: column; gap: 8px; margin-top: 8px; font-size: 14px; line-height: 1.45; }
    .pill { display: inline-block; padding: 5px 10px; border-radius: 999px; background: var(--card2); font-size: 12px; margin: 3px 4px 3px 0; cursor: pointer; border: 1px solid var(--border); }
    .pill.active { border-color: var(--accent); color: var(--accent); }
    .muted { color: var(--muted); font-size: 13px; }
    .title-md { font-size: 16px; font-weight: 700; margin-bottom: 8px; }
  </style>
</head>
<body>
  <div class="header">
    <div class="brand">🥗 ЇжLab</div>
    <div id="planBadge" class="badge">Завантаження...</div>
  </div>

  <!-- Вкладка 1: Генератор -->
  <div id="tab-create" class="section active">
    <div class="card">
      <div class="title-md">Новий рецепт з тексту або посилання</div>
      <textarea id="recipePrompt" placeholder="Вставте посилання на відео/рецепт або напишіть назву страви чи список продуктів..."></textarea>
      <div class="row" style="margin-top: 10px;">
        <button id="genBtn" style="flex:1;" onclick="generateRecipe()">✨ Створити рецепт</button>
      </div>
      <div id="genStatus" class="muted" style="margin-top:8px;"></div>
    </div>

    <div id="activeRecipeCard" class="card" style="display:none;">
      <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:8px;">
        <div>
          <div id="recTitle" class="title-md" style="margin-bottom:4px;"></div>
          <div id="recMeta" class="muted"></div>
        </div>
        <button class="sec" onclick="toggleFav()" id="favBtn">☆</button>
      </div>

      <div class="row" style="margin-top:10px;">
        <span class="muted">Порцій:</span>
        <button class="sec" style="padding:6px 12px;" onclick="changeServings(-1)">−</button>
        <b id="servVal">2</b>
        <button class="sec" style="padding:6px 12px;" onclick="changeServings(1)">+</button>
        <select id="colSelect" style="margin-left:auto; max-width:150px;" onchange="assignCollection()">
          <option value="">Без колекції</option>
        </select>
      </div>

      <div class="kpi-grid" id="nutGrid"></div>

      <div class="title-md" style="margin-top:12px;">🛒 Інгредієнти та ціни у <span id="cityLabel">Запоріжжя</span></div>
      <div id="ingList"></div>

      <div class="title-md" style="margin-top:14px;">👨‍🍳 Покрокове приготування</div>
      <ol class="steps" id="stepsList"></ol>

      <div id="afBlock" style="margin-top:14px; display:none;">
        <div class="title-md">🔥 Режим аерогрилю</div>
        <ol class="steps" id="afStepsList"></ol>
        <div id="afTip" class="muted" style="margin-top:6px;"></div>
      </div>
    </div>
  </div>

  <!-- Вкладка 2: Мої рецепти -->
  <div id="tab-saved" class="section">
    <div class="card">
      <div class="title-md">📁 Колекції</div>
      <div id="collectionsBar"></div>
      <div class="row" style="margin-top:10px;">
        <input id="newColName" placeholder="Нова колекція (напр. Сніданки)" />
        <button onclick="createCollection()">+</button>
      </div>
    </div>
    <div id="savedList"></div>
  </div>

  <!-- Вкладка 3: Аерогриль -->
  <div id="tab-airfryer" class="section">
    <div class="card">
      <div class="title-md">🔥 Мій аерогриль</div>
      <div class="muted" style="margin-bottom:10px;">Вкажіть модель, щоб рецепти автоматично підлаштовували температуру та час.</div>
      <input id="afModel" placeholder="Модель (напр. Philips Airfryer XXL)" style="margin-bottom:8px;" />
      <div class="row" style="margin-bottom:10px;">
        <input id="afVol" type="number" step="0.5" placeholder="Об'єм (л)" value="5.5" />
        <input id="afPow" type="number" placeholder="Потужність (Вт)" value="1700" />
      </div>
      <button onclick="saveAirfryer()" style="width:100%;">Зберегти профіль аерогрилю</button>
      <div id="afSavedInfo" class="muted" style="margin-top:10px;"></div>
    </div>
  </div>

  <!-- Вкладка 4: Профіль -->
  <div id="tab-profile" class="section">
    <div class="card">
      <div class="title-md">👤 Профіль користувача</div>
      <div id="userIdInfo" class="muted" style="margin-bottom:10px;"></div>
      <label class="muted">Ваше ім'я</label>
      <input id="profName" style="margin:4px 0 10px;" />
      <label class="muted">Місто (для пошуку в Сільпо, VARUS, АТБ)</label>
      <input id="profCity" style="margin:4px 0 12px;" />
      <button onclick="saveProfile()" style="width:100%;">Зберегти налаштування</button>
    </div>
  </div>

  <div class="tabs">
    <button class="tab-btn active" onclick="switchTab('create', this)">✨ Рецепт</button>
    <button class="tab-btn" onclick="switchTab('saved', this)">📚 Збережені</button>
    <button class="tab-btn" onclick="switchTab('airfryer', this)">🔥 Аерогриль</button>
    <button class="tab-btn" onclick="switchTab('profile', this)">👤 Профіль</button>
  </div>

  <script>
    const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
    if (tg) { tg.ready(); tg.expand(); }
    const initData = tg ? tg.initData : "";

    let state = { user: null, recipes: [], collections: [], activeRecipe: null, baseServings: 2, currentServings: 2, filterCol: "ALL" };

    async function api(path, method = "GET", body = null) {
      const opts = {
        method,
        headers: {
          "Content-Type": "application/json",
          "X-Telegram-Init-Data": initData
        }
      };
      if (body) opts.body = JSON.stringify({ ...body, initData });
      const res = await fetch(path, opts);
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Помилка сервера");
      return data;
    }

    function switchTab(name, btn) {
      document.querySelectorAll(".section").forEach(s => s.classList.remove("active"));
      document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
      document.getElementById("tab-" + name).classList.add("active");
      if (btn) btn.classList.add("active");
    }

    function stepToText(st) {
      if (typeof st === "string") return st;
      if (st && typeof st === "object") return st.step || st.text || st.description || JSON.stringify(st);
      return String(st || "");
    }

    function scaleAmount(amt, ratio) {
      if (!amt || ratio === 1) return amt || "";
      return amt.replace(/(\d+(?:[.,]\d+)?)/g, (m) => {
        const num = parseFloat(m.replace(",", "."));
        if (isNaN(num)) return m;
        const scaled = Math.round(num * ratio * 10) / 10;
        return String(scaled).replace(/\.0$/, "");
      });
    }

    function renderActiveRecipe() {
      const r = state.activeRecipe;
      const card = document.getElementById("activeRecipeCard");
      if (!r) { card.style.display = "none"; return; }
      card.style.display = "block";
      document.getElementById("recTitle").textContent = r.title;
      document.getElementById("favBtn").textContent = r.is_favorite ? "★" : "☆";
      document.getElementById("servVal").textContent = state.currentServings;
      document.getElementById("cityLabel").textContent = (state.user && state.user.city) || "Запоріжжя";

      const colSel = document.getElementById("colSelect");
      colSel.innerHTML = '<option value="">Без колекції</option>' +
        state.collections.map(c => `<option value="${c}" ${r.collection_name === c ? "selected" : ""}>${c}</option>`).join("");

      const ratio = state.currentServings / (state.baseServings || 1);
      const nps = r.nutrition_per_serving || {};
      document.getElementById("nutGrid").innerHTML = `
        <div class="kpi"><b>${Math.round((nps.kcal || 0) * ratio)}</b><span>ккал</span></div>
        <div class="kpi"><b>${Math.round((nps.p || 0) * ratio)} г</b><span>білки</span></div>
        <div class="kpi"><b>${Math.round((nps.f || 0) * ratio)} г</b><span>жири</span></div>
        <div class="kpi"><b>${Math.round((nps.c || 0) * ratio)} г</b><span>вуглеводи</span></div>
      `;

      const city = encodeURIComponent((state.user && state.user.city) || "Запоріжжя");
      const ingEl = document.getElementById("ingList");
      ingEl.innerHTML = (r.ingredients || []).map(ing => {
        const q = encodeURIComponent(ing.name);
        const amt = scaleAmount(ing.amount, ratio);
        return `
          <div class="ing-item">
            <div>
              <div><b>${ing.name}</b> <span class="muted">${amt}</span></div>
              <div class="shop-links" style="margin-top:4px;">
                <a href="https://silpo.ua/search?find=${q}" target="_blank">Сільпо</a>
                <a href="https://varus.ua/search?q=${q}" target="_blank">VARUS</a>
                <a href="https://www.atbmarket.com/sch?query=${q}" target="_blank">АТБ</a>
                <a href="https://www.google.com/maps/search/${q}+${city}" target="_blank">Карти</a>
              </div>
            </div>
          </div>
        `;
      }).join("");

      document.getElementById("stepsList").innerHTML = (r.steps || []).map(s => `<li>${stepToText(s)}</li>`).join("");

      const afBlock = document.getElementById("afBlock");
      if (r.airfryer_steps && r.airfryer_steps.length) {
        afBlock.style.display = "block";
        document.getElementById("afStepsList").innerHTML = r.airfryer_steps.map(s => `<li>${stepToText(s)}</li>`).join("");
        document.getElementById("afTip").textContent = r.airfryer_tip ? "💡 " + r.airfryer_tip : "";
      } else {
        afBlock.style.display = "none";
      }
    }

    function changeServings(delta) {
      state.currentServings = Math.max(1, Math.min(30, state.currentServings + delta));
      renderActiveRecipe();
    }

    function renderSaved() {
      const bar = document.getElementById("collectionsBar");
      const cols = ["ALL", "FAV", ...state.collections];
      bar.innerHTML = cols.map(c => {
        const label = c === "ALL" ? "Усі" : (c === "FAV" ? "★ Обране" : c);
        return `<span class="pill ${state.filterCol === c ? "active" : ""}" onclick="setFilter('${c}')">${label}</span>`;
      }).join("");

      const filtered = state.recipes.filter(r => {
        if (state.filterCol === "ALL") return true;
        if (state.filterCol === "FAV") return !!r.is_favorite;
        return r.collection_name === state.filterCol;
      });

      const listEl = document.getElementById("savedList");
      if (!filtered.length) {
        listEl.innerHTML = '<div class="card muted">У цій категорії поки немає рецептів.</div>';
        return;
      }
      listEl.innerHTML = filtered.map(r => `
        <div class="card" onclick="openRecipe('${r.recipe_uid}')" style="cursor:pointer;">
          <div style="display:flex; justify-content:space-between;">
            <b>${r.title}</b>
            <span>${r.is_favorite ? "★" : ""}</span>
          </div>
          <div class="muted" style="margin-top:4px;">Порцій: ${r.servings} • ${(r.nutrition_per_serving && r.nutrition_per_serving.kcal) || 0} ккал/порція</div>
        </div>
      `).join("");
    }

    function setFilter(c) { state.filterCol = c; renderSaved(); }

    function openRecipe(uid) {
      const found = state.recipes.find(r => r.recipe_uid === uid);
      if (!found) return;
      state.activeRecipe = found;
      state.baseServings = found.servings || 2;
      state.currentServings = state.baseServings;
      renderActiveRecipe();
      switchTab("create", document.querySelectorAll(".tab-btn")[0]);
    }

    async function loadBootstrap() {
      try {
        const data = await api("/api/bootstrap");
        state.user = data.user;
        state.recipes = data.recipes || [];
        state.collections = data.collections || [];
        const badge = document.getElementById("planBadge");
        if (data.is_premium) {
          badge.textContent = "⭐ PREMIUM";
          badge.classList.add("pro");
        } else {
          badge.textContent = `Free: ${data.user.weekly_recipes_used}/${data.free_limit}`;
        }
        document.getElementById("userIdInfo").textContent = `Telegram ID: ${data.user.telegram_id}`;
        document.getElementById("profName").value = data.user.custom_name || data.user.tg_first_name || "";
        document.getElementById("profCity").value = data.user.city || "Запоріжжя";
        if (data.airfryer) {
          document.getElementById("afModel").value = data.airfryer.model_name || "";
          document.getElementById("afVol").value = data.airfryer.volume_l || 5.5;
          document.getElementById("afPow").value = data.airfryer.power_w || 1700;
          document.getElementById("afSavedInfo").textContent = `Активний: ${data.airfryer.model_name} (${data.airfryer.volume_l} л, ${data.airfryer.power_w} Вт)`;
        }
        if (state.recipes.length) {
          openRecipe(state.recipes[0].recipe_uid);
        }
        renderSaved();
      } catch (e) {
        document.getElementById("planBadge").textContent = "Відкрийте в Telegram";
        document.getElementById("genStatus").textContent = e.message;
      }
    }

    async function generateRecipe() {
      const prompt = document.getElementById("recipePrompt").value.trim();
      if (!prompt) return;
      const btn = document.getElementById("genBtn");
      const st = document.getElementById("genStatus");
      btn.disabled = true;
      st.textContent = "⏳ Аналізую запит та рахую КБЖВ...";
      try {
        const data = await api("/api/generate", "POST", { prompt });
        state.recipes.unshift(data.recipe);
        openRecipe(data.recipe.recipe_uid);
        renderSaved();
        st.textContent = "✅ Рецепт готовий!";
      } catch (e) {
        st.textContent = "❌ " + e.message;
      } finally {
        btn.disabled = false;
      }
    }

    async function toggleFav() {
      if (!state.activeRecipe) return;
      const nextVal = state.activeRecipe.is_favorite ? 0 : 1;
      await api("/api/recipe/update", "POST", { recipe_uid: state.activeRecipe.recipe_uid, is_favorite: nextVal });
      state.activeRecipe.is_favorite = nextVal;
      renderActiveRecipe();
      renderSaved();
    }

    async function assignCollection() {
      if (!state.activeRecipe) return;
      const col = document.getElementById("colSelect").value;
      await api("/api/recipe/update", "POST", { recipe_uid: state.activeRecipe.recipe_uid, collection_name: col });
      state.activeRecipe.collection_name = col;
      renderSaved();
    }

    async function createCollection() {
      const inp = document.getElementById("newColName");
      const name = inp.value.trim();
      if (!name) return;
      const data = await api("/api/collections", "POST", { name });
      state.collections = data.collections || [];
      inp.value = "";
      renderSaved();
      renderActiveRecipe();
    }

    async function saveAirfryer() {
      const model_name = document.getElementById("afModel").value.trim();
      const volume_l = parseFloat(document.getElementById("afVol").value) || 5.0;
      const power_w = parseInt(document.getElementById("afPow").value) || 1700;
      if (!model_name) return;
      await api("/api/airfryer", "POST", { model_name, volume_l, power_w });
      document.getElementById("afSavedInfo").textContent = `Активний: ${model_name} (${volume_l} л, ${power_w} Вт)`;
    }

    async function saveProfile() {
      const custom_name = document.getElementById("profName").value.trim();
      const city = document.getElementById("profCity").value.trim() || "Запоріжжя";
      const data = await api("/api/profile", "POST", { custom_name, city });
      state.user = data.user;
      renderActiveRecipe();
    }

    loadBootstrap();
  </script>
</body>
</html>
"""

# ==============================================================================
# Flask Маршрути (Mini App + Health + API)
# ==============================================================================
@app.route("/", methods=["GET"])
@app.route("/webapp", methods=["GET"])
def serve_webapp():
    return Response(
        WEBAPP_HTML,
        mimetype="text/html",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
    )

@app.route("/health", methods=["GET"])
def health_check():
    return jsonify({"status": "ok", "service": "ijlab", "db": os.path.abspath(DB_PATH)})

@app.route("/api/bootstrap", methods=["GET"])
def api_bootstrap():
    user = get_authenticated_user(request)
    if not user:
        return jsonify({"error": "Невірний або відсутній Telegram initData. Відкрийте додаток з бота."}), 401
    uid = int(user["telegram_id"])
    with get_conn() as conn:
        rec_rows = conn.execute("SELECT * FROM recipes WHERE telegram_id = ? ORDER BY created_at DESC LIMIT 100", (uid,)).fetchall()
        col_rows = conn.execute("SELECT name FROM user_collections WHERE telegram_id = ? ORDER BY name ASC", (uid,)).fetchall()
        af_row = conn.execute("SELECT * FROM airfryers WHERE telegram_id = ? AND is_active = 1 ORDER BY id DESC LIMIT 1", (uid,)).fetchone()
    return jsonify({
        "user": user,
        "is_premium": is_premium_user(user),
        "free_limit": FREE_WEEKLY_LIMIT,
        "recipes": [serialize_recipe_row(r) for r in rec_rows],
        "collections": [r["name"] for r in col_rows],
        "airfryer": dict(af_row) if af_row else None,
    })

@app.route("/api/generate", methods=["POST"])
def api_generate():
    user = get_authenticated_user(request)
    if not user:
        return jsonify({"error": "Авторизуйтесь через Telegram Mini App"}), 401
    uid = int(user["telegram_id"])
    if not is_premium_user(user) and int(user.get("weekly_recipes_used") or 0) >= FREE_WEEKLY_LIMIT:
        return jsonify({"error": f"Вичерпано тижневий ліміт ({FREE_WEEKLY_LIMIT} рецептів). Оформіть Premium у боті."}), 403
    body = request.get_json(silent=True) or {}
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        return jsonify({"error": "Введіть назву страви або посилання"}), 400
    with get_conn() as conn:
        af_row = conn.execute("SELECT * FROM airfryers WHERE telegram_id = ? AND is_active = 1 ORDER BY id DESC LIMIT 1", (uid,)).fetchone()
    af_info = f"{af_row['model_name']}, {af_row['volume_l']} л, {af_row['power_w']} Вт" if af_row else ""
    try:
        rec = generate_recipe_with_ai(prompt, lang=user.get("lang") or "uk", airfryer_info=af_info)
        saved = save_recipe_for_user(uid, rec)
        return jsonify({"recipe": saved})
    except Exception as exc:
        return jsonify({"error": f"Помилка генерації: {exc}"}), 500

@app.route("/api/recipe/update", methods=["POST"])
def api_recipe_update():
    user = get_authenticated_user(request)
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    uid = int(user["telegram_id"])
    body = request.get_json(silent=True) or {}
    recipe_uid = str(body.get("recipe_uid") or "").strip()
    if not recipe_uid:
        return jsonify({"error": "Missing recipe_uid"}), 400
    with get_conn() as conn:
        if "is_favorite" in body:
            conn.execute("UPDATE recipes SET is_favorite = ? WHERE recipe_uid = ? AND telegram_id = ?", (int(bool(body["is_favorite"])), recipe_uid, uid))
        if "collection_name" in body:
            conn.execute("UPDATE recipes SET collection_name = ? WHERE recipe_uid = ? AND telegram_id = ?", (str(body["collection_name"] or "").strip(), recipe_uid, uid))
        conn.commit()
    return jsonify({"ok": True})

@app.route("/api/collections", methods=["POST"])
def api_collections():
    user = get_authenticated_user(request)
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    uid = int(user["telegram_id"])
    body = request.get_json(silent=True) or {}
    name = str(body.get("name") or "").strip()
    if name:
        with get_conn() as conn:
            conn.execute("INSERT OR IGNORE INTO user_collections (telegram_id, name, created_at) VALUES (?, ?, ?)", (uid, name, int(time.time())))
            conn.commit()
    with get_conn() as conn:
        rows = conn.execute("SELECT name FROM user_collections WHERE telegram_id = ? ORDER BY name ASC", (uid,)).fetchall()
    return jsonify({"collections": [r["name"] for r in rows]})

@app.route("/api/airfryer", methods=["POST"])
def api_airfryer():
    user = get_authenticated_user(request)
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    uid = int(user["telegram_id"])
    body = request.get_json(silent=True) or {}
    model_name = str(body.get("model_name") or "").strip()
    volume_l = float(body.get("volume_l") or 5.0)
    power_w = int(body.get("power_w") or 1700)
    with get_conn() as conn:
        conn.execute("UPDATE airfryers SET is_active = 0 WHERE telegram_id = ?", (uid,))
        conn.execute("INSERT INTO airfryers (telegram_id, model_name, volume_l, power_w, is_active) VALUES (?, ?, ?, ?, 1)", (uid, model_name, volume_l, power_w))
        conn.commit()
    return jsonify({"ok": True})

@app.route("/api/profile", methods=["POST"])
def api_profile():
    user = get_authenticated_user(request)
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    uid = int(user["telegram_id"])
    body = request.get_json(silent=True) or {}
    custom_name = str(body.get("custom_name") or "").strip()
    city = str(body.get("city") or DEFAULT_CITY).strip()
    with get_conn() as conn:
        conn.execute("UPDATE users SET custom_name = ?, city = ?, updated_at = ? WHERE telegram_id = ?", (custom_name, city, int(time.time()), uid))
        conn.commit()
        updated = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (uid,)).fetchone()
    return jsonify({"user": dict(updated)})

# ==============================================================================
# Telegram Bot Логіка + Клавіатура + Оплата Telegram Stars
# ==============================================================================
def main_keyboard() -> types.ReplyKeyboardMarkup:
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.row(types.KeyboardButton("🥗 Відкрити ЇжLab", web_app=types.WebAppInfo(url=WEBAPP_FULL_URL)))
    kb.row(types.KeyboardButton("📚 Мої рецепти"), types.KeyboardButton("⭐ Premium"))
    kb.row(types.KeyboardButton("🏙 Змінити місто"), types.KeyboardButton("ℹ️ Профіль"))
    return kb

def format_recipe_message(rec: Dict[str, Any], city: str) -> str:
    nps = rec.get("nutrition_per_serving") or {}
    n100 = rec.get("nutrition_per_100g") or {}
    lines = [
        f"🍽 <b>{html_lib.escape(rec['title'])}</b>",
        f"👥 Порцій: <b>{rec['servings']}</b>",
        f"🔥 Порція: <b>{nps.get('kcal', 0)} ккал</b> (Б: {nps.get('p', 0)}г | Ж: {nps.get('f', 0)}г | В: {nps.get('c', 0)}г)",
        f"⚖️ На 100 г: <b>{n100.get('kcal', 0)} ккал</b> (Б: {n100.get('p', 0)}г | Ж: {n100.get('f', 0)}г | В: {n100.get('c', 0)}г)",
        "",
        "🛒 <b>Інгредієнти:</b>",
    ]
    for ing in rec.get("ingredients") or []:
        amt = f" — {html_lib.escape(ing['amount'])}" if ing.get("amount") else ""
        lines.append(f"• {html_lib.escape(ing['name'])}{amt}")
    lines.append("")
    lines.append("👨‍🍳 <b>Приготування:</b>")
    for idx, st in enumerate(rec.get("steps") or [], 1):
        lines.append(f"{idx}. {html_lib.escape(str(st))}")
    if rec.get("airfryer_steps"):
        lines.append("")
        lines.append("🔥 <b>Для аерогрилю:</b>")
        for idx, st in enumerate(rec["airfryer_steps"], 1):
            lines.append(f"{idx}. {html_lib.escape(str(st))}")
    lines.append(f"\n📍 Ціни та наявність підлаштовані під місто: <b>{html_lib.escape(city)}</b>")
    return "\n".join(lines)

@bot.message_handler(commands=["start"])
def handle_start(message: types.Message):
    user = ensure_user(message.from_user.id, message.from_user.first_name or "")
    try:
        bot.set_chat_menu_button(
            chat_id=message.chat.id,
            menu_button=types.MenuButtonWebApp(text="🥗 ЇжLab", web_app=types.WebAppInfo(url=WEBAPP_FULL_URL)),
        )
    except Exception:
        pass
    name = user.get("custom_name") or user.get("tg_first_name") or "друже"
    bot.send_message(
        message.chat.id,
        f"Привіт, <b>{html_lib.escape(name)}</b>! 👋\n\n"
        f"Надішли мені <b>посилання на рецепт/відео</b> або просто напиши <b>назву страви чи список продуктів</b> — "
        f"я порахую КБЖВ, адаптую під аерогриль і зберу список покупок для <b>{html_lib.escape(user['city'])}</b>.\n\n"
        f"Або відкривай повний інтерфейс <b>ЇжLab</b> кнопкою нижче 👇",
        reply_markup=main_keyboard(),
    )

@bot.message_handler(func=lambda m: m.text == "📚 Мої рецепти")
def handle_my_recipes(message: types.Message):
    user = ensure_user(message.from_user.id, message.from_user.first_name or "")
    with get_conn() as conn:
        rows = conn.execute("SELECT title, servings, created_at FROM recipes WHERE telegram_id = ? ORDER BY created_at DESC LIMIT 15", (user["telegram_id"],)).fetchall()
    if not rows:
        bot.send_message(message.chat.id, "У тебе ще немає збережених рецептів. Надішли перший запит або посилання!", reply_markup=main_keyboard())
        return
    txt = "📚 <b>Твої останні рецепти:</b>\n\n" + "\n".join(f"• {html_lib.escape(r['title'])} ({r['servings']} порц.)" for r in rows)
    bot.send_message(message.chat.id, txt, reply_markup=main_keyboard())

@bot.message_handler(func=lambda m: m.text == "ℹ️ Профіль")
def handle_profile_btn(message: types.Message):
    user = ensure_user(message.from_user.id, message.from_user.first_name or "")
    prem = is_premium_user(user)
    status = "⭐ Premium активний" if prem else f"Free ({user['weekly_recipes_used']}/{FREE_WEEKLY_LIMIT} на тиждень)"
    bot.send_message(
        message.chat.id,
        f"👤 <b>Профіль ЇжLab</b>\n"
        f"ID: <code>{user['telegram_id']}</code>\n"
        f"Місто: <b>{html_lib.escape(user['city'])}</b>\n"
        f"Статус: <b>{status}</b>",
        reply_markup=main_keyboard(),
    )

@bot.message_handler(func=lambda m: m.text == "🏙 Змінити місто")
def handle_city_prompt(message: types.Message):
    ensure_user(message.from_user.id, message.from_user.first_name or "")
    with get_conn() as conn:
        conn.execute("UPDATE users SET pending_action = 'set_city' WHERE telegram_id = ?", (message.from_user.id,))
        conn.commit()
    bot.send_message(message.chat.id, "Введи назву свого міста (наприклад: <b>Запоріжжя</b>, <b>Київ</b>, <b>Львів</b>):")

@bot.message_handler(func=lambda m: m.text == "⭐ Premium")
def handle_premium_menu(message: types.Message):
    ensure_user(message.from_user.id, message.from_user.first_name or "")
    ikb = types.InlineKeyboardMarkup()
    ikb.add(types.InlineKeyboardButton(f"⭐ 30 днів — {PRICE_30_DAYS_STARS} Stars", callback_data="buy_stars_30"))
    ikb.add(types.InlineKeyboardButton(f"👑 365 днів — {PRICE_365_DAYS_STARS} Stars", callback_data="buy_stars_365"))
    bot.send_message(
        message.chat.id,
        "⭐ <b>ЇжLab Premium</b> відкриває безлімітну генерацію рецептів, розбір відео та збереження колекцій:",
        reply_markup=ikb,
    )

@bot.callback_query_handler(func=lambda c: c.data in ("buy_stars_30", "buy_stars_365"))
def handle_stars_invoice(call: types.CallbackQuery):
    days = 30 if call.data == "buy_stars_30" else 365
    stars = PRICE_30_DAYS_STARS if days == 30 else PRICE_365_DAYS_STARS
    bot.answer_callback_query(call.id)
    bot.send_invoice(
        chat_id=call.message.chat.id,
        title=f"ЇжLab Premium ({days} днів)",
        description="Безлімітні рецепти, розбір відео та колекції в ЇжLab",
        invoice_payload=f"ijlab_prem_{call.from_user.id}_{days}",
        provider_token="",
        currency="XTR",
        prices=[types.LabeledPrice(label=f"Premium {days} днів", amount=stars)],
    )

@bot.pre_checkout_query_handler(func=lambda q: True)
def handle_pre_checkout(query: types.PreCheckoutQuery):
    bot.answer_pre_checkout_query(query.id, ok=True)

@bot.message_handler(content_types=["successful_payment"])
def handle_successful_payment(message: types.Message):
    sp = message.successful_payment
    uid = message.from_user.id
    user = ensure_user(uid, message.from_user.first_name or "")
    days = 365 if sp.total_amount >= PRICE_365_DAYS_STARS else 30
    now = int(time.time())
    base_ts = max(now, int(user.get("premium_until") or 0))
    new_until = base_ts + days * 86400
    with get_conn() as conn:
        conn.execute("UPDATE users SET premium_until = ?, updated_at = ? WHERE telegram_id = ?", (new_until, now, uid))
        conn.execute(
            "INSERT OR IGNORE INTO star_payments (telegram_id, plan_days, stars_amount, telegram_payment_charge_id, created_at) VALUES (?, ?, ?, ?, ?)",
            (uid, days, sp.total_amount, sp.telegram_payment_charge_id, now),
        )
        conn.commit()
    bot.send_message(message.chat.id, f"🎉 Оплата пройшла! <b>ЇжLab Premium</b> активовано на <b>{days} днів</b>.", reply_markup=main_keyboard())

@bot.message_handler(content_types=["text"])
def handle_text_recipe(message: types.Message):
    uid = message.from_user.id
    user = ensure_user(uid, message.from_user.first_name or "")
    text = (message.text or "").strip()
    if not text:
        return

    if user.get("pending_action") == "set_city":
        with get_conn() as conn:
            conn.execute("UPDATE users SET city = ?, pending_action = NULL, updated_at = ? WHERE telegram_id = ?", (text[:60], int(time.time()), uid))
            conn.commit()
        bot.send_message(message.chat.id, f"✅ Місто змінено на <b>{html_lib.escape(text[:60])}</b>.", reply_markup=main_keyboard())
        return

    if not is_premium_user(user) and int(user.get("weekly_recipes_used") or 0) >= FREE_WEEKLY_LIMIT:
        bot.send_message(message.chat.id, f"Тижневий ліміт ({FREE_WEEKLY_LIMIT} рецептів) вичерпано. Натисни <b>⭐ Premium</b> для продовження.", reply_markup=main_keyboard())
        return

    wait_msg = bot.send_message(message.chat.id, "⏳ Готую рецепт, рахую КБЖВ та адаптую під аерогриль...")
    try:
        with get_conn() as conn:
            af_row = conn.execute("SELECT * FROM airfryers WHERE telegram_id = ? AND is_active = 1 ORDER BY id DESC LIMIT 1", (uid,)).fetchone()
        af_info = f"{af_row['model_name']}, {af_row['volume_l']} л, {af_row['power_w']} Вт" if af_row else ""
        rec = generate_recipe_with_ai(text, lang=user.get("lang") or "uk", airfryer_info=af_info)
        saved = save_recipe_for_user(uid, rec)
        ikb = types.InlineKeyboardMarkup()
        ikb.add(types.InlineKeyboardButton("🥗 Відкрити в Mini App", web_app=types.WebAppInfo(url=WEBAPP_FULL_URL)))
        bot.edit_message_text(
            format_recipe_message(saved, user["city"]),
            chat_id=message.chat.id,
            message_id=wait_msg.message_id,
            reply_markup=ikb,
        )
    except Exception as exc:
        bot.edit_message_text(f"❌ Не вдалося обробити запит: {html_lib.escape(str(exc))}", chat_id=message.chat.id, message_id=wait_msg.message_id)

# ==============================================================================
# Запуск Flask та Telegram Polling (сумісно з Railway і python bot.py)
# ==============================================================================
def run_bot_polling() -> None:
    if not BOT_TOKEN:
        print("[BOT ERROR] BOT_TOKEN is empty! Set BOT_TOKEN in Railway Variables.", flush=True)
        return
    print(f"[BOT] Starting polling for token prefix: {BOT_TOKEN[:8]}...", flush=True)
    while True:
        try:
            bot.remove_webhook()
            bot.infinity_polling(skip_pending=True, timeout=30, long_polling_timeout=25)
        except Exception as exc:
            print(f"[BOT POLLING ERROR] {exc}", flush=True)
            time.sleep(3)

init_db()
_polling_started = False
if not _polling_started:
    _polling_started = True
    threading.Thread(target=run_bot_polling, daemon=True).start()

if __name__ == "__main__":
    port = int(os.getenv("PORT", "10000"))
    print(f"[FLASK] Starting web server on 0.0.0.0:{port} (WEBAPP_URL={WEBAPP_FULL_URL})", flush=True)
    app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False, threaded=True)
