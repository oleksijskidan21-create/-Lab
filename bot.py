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
BOT_TOKEN = (os.getenv("BOT_TOKEN") or os.getenv("TOKEN") or "YOUR_BOT_TOKEN_HERE").strip()
WEBAPP_BASE_URL = (os.getenv("WEBAPP_URL") or "https://lab-production-6e012614.up.railway.app").rstrip("/")
WEBAPP_FULL_URL = WEBAPP_BASE_URL if WEBAPP_BASE_URL.endswith("/webapp") else f"{WEBAPP_BASE_URL}/webapp"

GEMINI_API_KEY = (
    os.getenv("GEMINI_API_KEY")
    or os.getenv("GOOGLE_API_KEY")
    or os.getenv("API_KEY")
    or ""
).strip()
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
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


ADMIN_IDS = set()
for raw_id in (os.getenv("ADMIN_ID", "") + "," + os.getenv("PREMIUM_RESTORE_IDS", "")).split(","):
    parsed_uid = _extract_id_from_token(raw_id)
    if parsed_uid is not None:
        ADMIN_IDS.add(parsed_uid)

PRICE_30_DAYS_STARS = 150
PRICE_365_DAYS_STARS = 1299
FREE_WEEKLY_LIMIT = int(os.getenv("FREE_WEEKLY_LIMIT", "10"))
WEEK_SECONDS = 7 * 86400

DEFAULT_LANG = "uk"
DEFAULT_CITY = "Запоріжжя"

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")
app = Flask(__name__)

RECIPE_CACHE: Dict[str, Dict[str, Any]] = {}

UKRAINE_MARKERS = {
    "україна", "украина", "ukraine", "ua",
    "київ", "киев", "kyiv", "kiev",
    "харків", "харьков", "kharkiv", "kharkov",
    "одеса", "одесса", "odesa", "odessa",
    "дніпро", "днепр", "днепропетровск", "dnipro",
    "запоріжжя", "запорожье", "zaporizhzhia", "zaporozhye",
    "львів", "львов", "lviv", "lvov",
    "кривий ріг", "кривой рог", "kryvyi rih",
    "миколаїв", "николаев", "mykolaiv", "nikolaev",
    "вінниця", "винница", "vinnytsia",
    "херсон", "kherson",
    "полтава", "poltava",
    "чернігів", "чернигов", "chernihiv",
    "черкаси", "черкассы", "cherkasy",
    "житомир", "zhytomyr",
    "суми", "суммы", "сумы", "sumy",
    "хмельницький", "хмельницкий", "khmelnytskyi",
    "чернівці", "черновцы", "chernivtsi",
    "рівне", "ровно", "rivne",
    "івано-франківськ", "ивано-франковск", "ivano-frankivsk",
    "тернопіль", "тернополь", "ternopil",
    "луцьк", "луцк", "lutsk",
    "біла церква", "белая церковь", "bila tserkva",
    "краматорськ", "краматорск", "kramatorsk",
    "мелітополь", "мелитополь", "melitopol",
    "ужгород", "uzhhorod",
    "кропивницький", "кропивницкий", "kropyvnytskyi",
    "кременчук", "кременчуг", "kremenchuk",
    "бровари", "бровары", "brovary",
    "ірпінь", "ирпень", "irpin",
    "буча", "bucha",
    "кам'янське", "каменское", "kamianske",
    "нікополь", "никополь", "nikopol",
    "павлоград", "pavlohrad",
    "бердянськ", "бердянск", "berdiansk",
    "маріуполь", "мариуполь", "mariupol",
    "мукачево", "mukachevo",
    "коломия", "коломыя", "kolomyia",
    "умань", "uman",
    "конотоп", "konotop",
    "шостка", "shostka",
    "олександрія", "александрия", "oleksandriia",
}


def is_ukraine_city(city: str) -> bool:
    clean = (city or "").strip().lower()
    if not clean:
        return True
    parts = [p.strip() for p in clean.replace("(", ",").replace(")", ",").split(",") if p.strip()]
    for part in parts:
        if part in UKRAINE_MARKERS:
            return True
    for marker in UKRAINE_MARKERS:
        if len(marker) >= 4 and marker in clean:
            return True
    return False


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
    multipliers = {
        "h": 3600,
        "d": 86400,
        "w": 7 * 86400,
        "m": 30 * 86400,
        "y": 365 * 86400,
    }
    return val * multipliers[unit]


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
                if isinstance(dv, int):
                    out[k] = int(round(val))
                else:
                    out[k] = round(val, 1)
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

    nps = _sanitize_nutrition_dict(
        rec.get("nutrition_per_serving"),
        {"kcal": 300, "weight_g": 280, "p": 20.0, "f": 12.0, "c": 24.0},
    )
    n100 = _sanitize_nutrition_dict(
        rec.get("nutrition_per_100g"),
        {"kcal": 120, "p": 8.0, "f": 5.0, "c": 10.0},
    )

    raw_tip = rec.get("airfryer_tip") or ""
    if isinstance(raw_tip, dict):
        raw_tip = next(iter(raw_tip.values()), "")
    af_tip = str(raw_tip).strip()

    clean_src = (rec.get("source_url") or source_url or "").strip()

    return {
        **rec,
        "title": title,
        "servings": servings,
        "source_url": clean_src,
        "ingredients": ings,
        "steps": steps,
        "airfryer_steps": af_steps,
        "nutrition_per_serving": nps,
        "nutrition_per_100g": n100,
        "airfryer_tip": af_tip,
    }


def get_conn() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with get_conn() as conn:
        conn.execute(
            """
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
            """
        )
        conn.execute(
            """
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
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS airfryers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id INTEGER NOT NULL,
                model_name TEXT NOT NULL,
                volume_l REAL DEFAULT 5.0,
                power_w INTEGER DEFAULT 1700,
                is_active INTEGER DEFAULT 1
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_collections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                UNIQUE(telegram_id, name)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS star_payments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id INTEGER NOT NULL,
                plan_days INTEGER NOT NULL,
                stars_amount INTEGER NOT NULL,
                telegram_payment_charge_id TEXT UNIQUE,
                created_at INTEGER NOT NULL
            )
            """
        )
        conn.commit()


def run_flask() -> None:
    port = int(os.getenv("PORT", "8080"))
    app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False, threaded=True)


def run_bot_polling() -> None:
    while True:
        try:
            bot.infinity_polling(skip_pending=True, timeout=30, long_polling_timeout=25)
        except Exception as exc:
            print(f"[BOT POLLING ERROR] {exc}")
            time.sleep(3)


def main() -> None:
    init_db()
    flask_thread = threading.Thread(target=run_flask, daemon=True)
    flask_thread.start()
    run_bot_polling()


if __name__ == "__main__":
    main()
