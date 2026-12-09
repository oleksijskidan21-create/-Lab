import hashlib
import hmac
import html as html_lib
import json
import os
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
ADMIN_IDS = set()
for raw_id in (os.getenv("ADMIN_ID", "") + "," + os.getenv("PREMIUM_RESTORE_IDS", "")).split(","):
    clean_id = raw_id.strip()
    if clean_id.isdigit():
        ADMIN_IDS.add(int(clean_id))

PRICE_30_DAYS_STARS = 150
PRICE_365_DAYS_STARS = 1299
FREE_WEEKLY_LIMIT = 10

DEFAULT_LANG = "uk"
DEFAULT_CITY = "Запоріжжя"

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")
app = Flask(__name__)

# Кеш останніх згенерованих рецептів у пам'яті для швидких inline-кнопок
RECIPE_CACHE: Dict[str, Dict[str, Any]] = {}

# Відомі міста та маркери України (UA / RU / EN)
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


# ==============================================================================
# База даних (SQLite + повне відновлення старих рецептів і колекцій з legacy)
# ==============================================================================
def get_conn() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _get_table_columns(conn: sqlite3.Connection, table_name: str) -> List[str]:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return [r["name"] for r in rows]


def _list_tables(conn: sqlite3.Connection) -> List[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return [r["name"] for r in rows]


def _migrate_legacy_recipes_from_table(conn: sqlite3.Connection, legacy_table: str) -> None:
    cols = _get_table_columns(conn, legacy_table)
    if not cols:
        return

    uid_col = next((c for c in ("telegram_id", "user_id", "tg_id", "owner_id", "uid") if c in cols), None)
    title_col = next((c for c in ("title", "name", "recipe_title", "dish_name") if c in cols), None)
    if not uid_col or not title_col:
        return

    rows = conn.execute(f"SELECT * FROM {legacy_table}").fetchall()
    now = int(time.time())
    for idx, r in enumerate(rows):
        rd = dict(r)
        tg_id = rd.get(uid_col)
        title = str(rd.get(title_col) or "").strip()
        if not tg_id or not title:
            continue

        try:
            tg_id_int = int(tg_id)
        except (TypeError, ValueError):
            continue

        recipe_uid = str(rd.get("recipe_uid") or f"legacy_{legacy_table}_{rd.get('id', idx)}_{tg_id_int}")
        servings = int(rd.get("servings") or rd.get("portions") or 2)
        source_url = str(rd.get("source_url") or rd.get("url") or rd.get("link") or "")

        raw_ing = rd.get("ingredients_json") or rd.get("ingredients") or "[]"
        if isinstance(raw_ing, str):
            try:
                parsed_ing = json.loads(raw_ing)
                if not isinstance(parsed_ing, list):
                    parsed_ing = [{"name": str(parsed_ing), "amount": ""}]
            except Exception:
                lines = [ln.strip("•- ") for ln in raw_ing.splitlines() if ln.strip()]
                parsed_ing = [{"name": ln, "amount": ""} for ln in lines]
        else:
            parsed_ing = []
        ingredients_json = json.dumps(parsed_ing, ensure_ascii=False)

        raw_steps = rd.get("steps_json") or rd.get("steps") or rd.get("instructions") or "[]"
        if isinstance(raw_steps, str):
            try:
                parsed_steps = json.loads(raw_steps)
                if not isinstance(parsed_steps, list):
                    parsed_steps = [str(parsed_steps)]
            except Exception:
                parsed_steps = [ln.strip() for ln in raw_steps.splitlines() if ln.strip()]
        else:
            parsed_steps = []
        steps_json = json.dumps(parsed_steps, ensure_ascii=False)

        raw_nut = rd.get("nutrition_json") or rd.get("nutrition") or rd.get("kbzhu") or "{}"
        if isinstance(raw_nut, str):
            try:
                parsed_nut = json.loads(raw_nut)
                if not isinstance(parsed_nut, dict):
                    parsed_nut = {}
            except Exception:
                parsed_nut = {}
        else:
            parsed_nut = {}
        nutrition_json = json.dumps(parsed_nut, ensure_ascii=False)

        col_name = str(
            rd.get("collection_name")
            or rd.get("collection")
            or rd.get("folder")
            or rd.get("category")
            or "Улюблені"
        ).strip() or "Улюблені"

        is_fav = rd.get("is_favorite")
        if is_fav is None:
            is_fav = 1 if (col_name and col_name != "Без колекції") else 0
        else:
            is_fav = int(bool(is_fav))

        created_at = int(rd.get("created_at") or now)

        conn.execute(
            """
            INSERT OR IGNORE INTO recipes (
                recipe_uid, telegram_id, title, servings, source_url,
                ingredients_json, steps_json, nutrition_json, is_favorite, collection_name, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                recipe_uid,
                tg_id_int,
                title,
                servings,
                source_url,
                ingredients_json,
                steps_json,
                nutrition_json,
                is_fav,
                col_name,
                created_at,
            ),
        )


def _migrate_legacy_airfryers_from_table(conn: sqlite3.Connection, legacy_table: str) -> None:
    cols = _get_table_columns(conn, legacy_table)
    if not cols:
        return
    uid_col = next((c for c in ("telegram_id", "user_id", "tg_id", "uid") if c in cols), None)
    model_col = next((c for c in ("model_name", "model", "name", "title") if c in cols), None)
    if not uid_col or not model_col:
        return

    rows = conn.execute(f"SELECT * FROM {legacy_table}").fetchall()
    for r in rows:
        rd = dict(r)
        tg_id = rd.get(uid_col)
        model = str(rd.get(model_col) or "").strip()
        if not tg_id or not model:
            continue
        try:
            tg_id_int = int(tg_id)
        except (TypeError, ValueError):
            continue
        exists = conn.execute(
            "SELECT 1 FROM airfryers WHERE telegram_id = ? AND model_name = ?",
            (tg_id_int, model),
        ).fetchone()
        if not exists:
            conn.execute(
                "INSERT INTO airfryers (telegram_id, model_name, volume_l, power_w, is_active) VALUES (?, ?, ?, ?, 1)",
                (
                    tg_id_int,
                    model,
                    float(rd.get("volume_l") or rd.get("volume") or 5.0),
                    int(rd.get("power_w") or rd.get("power") or 1700),
                ),
            )


def init_db() -> None:
    with get_conn() as conn:
        user_cols = _get_table_columns(conn, "users")
        if user_cols and "telegram_id" not in user_cols:
            legacy_name = f"users_legacy_{int(time.time())}"
            conn.execute(f"ALTER TABLE users RENAME TO {legacy_name}")
            conn.execute(
                """
                CREATE TABLE users (
                    telegram_id INTEGER PRIMARY KEY,
                    tg_first_name TEXT DEFAULT '',
                    custom_name TEXT DEFAULT '',
                    city TEXT DEFAULT 'Запоріжжя',
                    lang TEXT DEFAULT 'uk',
                    premium_until INTEGER DEFAULT 0,
                    weekly_recipes_used INTEGER DEFAULT 0,
                    week_start INTEGER DEFAULT 0,
                    pending_action TEXT DEFAULT NULL,
                    updated_at INTEGER DEFAULT 0
                )
                """
            )
            id_col = "user_id" if "user_id" in user_cols else ("id" if "id" in user_cols else None)
            if id_col:
                old_rows = conn.execute(f"SELECT * FROM {legacy_name}").fetchall()
                for r in old_rows:
                    r_dict = dict(r)
                    uid = r_dict.get(id_col)
                    if uid:
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO users (
                                telegram_id, tg_first_name, custom_name, city, lang,
                                premium_until, weekly_recipes_used, week_start, pending_action, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, 0, 0, NULL, ?)
                            """,
                            (
                                int(uid),
                                str(r_dict.get("first_name") or r_dict.get("tg_first_name") or ""),
                                str(r_dict.get("custom_name") or r_dict.get("name") or ""),
                                str(r_dict.get("city") or DEFAULT_CITY),
                                str(r_dict.get("lang") or r_dict.get("language") or DEFAULT_LANG),
                                int(r_dict.get("premium_until") or 0),
                                int(time.time()),
                            ),
                        )
        else:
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
                    pending_action TEXT DEFAULT NULL,
                    updated_at INTEGER DEFAULT 0
                )
                """
            )
            existing_u = _get_table_columns(conn, "users")
            needed_u = {
                "tg_first_name": "TEXT DEFAULT ''",
                "custom_name": "TEXT DEFAULT ''",
                "city": "TEXT DEFAULT 'Запоріжжя'",
                "lang": "TEXT DEFAULT 'uk'",
                "premium_until": "INTEGER DEFAULT 0",
                "weekly_recipes_used": "INTEGER DEFAULT 0",
                "week_start": "INTEGER DEFAULT 0",
                "pending_action": "TEXT DEFAULT NULL",
                "updated_at": "INTEGER DEFAULT 0",
            }
            for col_name, col_def in needed_u.items():
                if col_name not in existing_u:
                    conn.execute(f"ALTER TABLE users ADD COLUMN {col_name} {col_def}")

        # Скидаємо помилково виданий 10-річний преміум не-адмінам (якщо був виставлений при першій міграції)
        now = int(time.time())
        nine_years_ahead = now + 9 * 365 * 86400
        if ADMIN_IDS:
            placeholders = ",".join("?" for _ in ADMIN_IDS)
            conn.execute(
                f"UPDATE users SET premium_until = 0 WHERE premium_until > ? AND telegram_id NOT IN ({placeholders})",
                [nine_years_ahead] + list(ADMIN_IDS),
            )
        else:
            conn.execute("UPDATE users SET premium_until = 0 WHERE premium_until > ?", (nine_years_ahead,))

        rec_cols = _get_table_columns(conn, "recipes")
        if rec_cols and ("telegram_id" not in rec_cols or "recipe_uid" not in rec_cols):
            conn.execute(f"ALTER TABLE recipes RENAME TO recipes_legacy_{int(time.time())}")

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
                collection_name TEXT DEFAULT 'Улюблені',
                created_at INTEGER NOT NULL
            )
            """
        )

        # Відновлюємо всі рецепти та колекції з будь-яких recipes_legacy_* чи collections_* таблиць
        for tbl in _list_tables(conn):
            if tbl.startswith("recipes_legacy_") or tbl in ("saved_recipes", "user_recipes", "collections"):
                _migrate_legacy_recipes_from_table(conn, tbl)

        af_cols = _get_table_columns(conn, "airfryers")
        if af_cols and "telegram_id" not in af_cols:
            conn.execute(f"ALTER TABLE airfryers RENAME TO airfryers_legacy_{int(time.time())}")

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

        for tbl in _list_tables(conn):
            if tbl.startswith("airfryers_legacy_"):
                _migrate_legacy_airfryers_from_table(conn, tbl)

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

        # Синхронізуємо всі існуючі назви колекцій з recipes у user_collections
        existing_col_rows = conn.execute(
            "SELECT DISTINCT telegram_id, collection_name FROM recipes WHERE collection_name IS NOT NULL AND TRIM(collection_name) != ''"
        ).fetchall()
        now_col = int(time.time())
        for cr in existing_col_rows:
            c_name = str(cr["collection_name"]).strip()
            if c_name:
                conn.execute(
                    "INSERT OR IGNORE INTO user_collections (telegram_id, name, created_at) VALUES (?, ?, ?)",
                    (int(cr["telegram_id"]), c_name, now_col),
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


def normalize_lang(raw_lang: Optional[str]) -> str:
    if not raw_lang:
        return DEFAULT_LANG
    low = str(raw_lang).strip().lower()
    if low in ("ua", "uk", "uk-ua", "українська"):
        return "uk"
    if low in ("en", "en-us", "en-gb", "english"):
        return "en"
    if low in ("ru", "ru-ru", "русский"):
        return "ru"
    return DEFAULT_LANG


# ==============================================================================
# Розумний підбір магазинів та Google Maps під будь-яке місто світу
# ==============================================================================
def build_city_stores(city: str, product_query: str = "", lang: str = "uk") -> Dict[str, Any]:
    clean_city = (city or DEFAULT_CITY).strip()
    q_item = (product_query or "").strip()
    ua = is_ukraine_city(clean_city)

    maps_label = {
        "en": "🗺 Google Maps (stores & markets)",
        "ru": "🗺 Google Карты (магазины и рынки)",
        "uk": "🗺 Google Карти (магазини та ринки)",
    }[lang]

    if ua:
        search_term = quote(q_item if q_item else clean_city)
        maps_q = quote(f"{q_item} продуктовий магазин ринок {clean_city}".strip())
        return {
            "is_ukraine": True,
            "city": clean_city,
            "mode": "ukraine_chains_and_maps",
            "stores": [
                {"name": "Сільпо", "url": f"https://silpo.ua/search?find={search_term}"},
                {"name": "VARUS", "url": f"https://varus.ua/search?q={search_term}"},
                {"name": "АТБ", "url": f"https://www.atbmarket.com/sch?query={search_term}"},
                {"name": maps_label, "url": f"https://www.google.com/maps/search/{maps_q}"},
            ],
        }

    maps_supermarkets = quote(f"supermarket grocery store in {clean_city}")
    maps_markets = quote(f"food market farmers market in {clean_city}")
    super_lbl = {
        "en": f"🗺 Google Maps: Supermarkets ({clean_city})",
        "ru": f"🗺 Google Карты: Супермаркеты ({clean_city})",
        "uk": f"🗺 Google Карти: Супермаркети ({clean_city})",
    }[lang]
    market_lbl = {
        "en": f"🥬 Google Maps: Markets ({clean_city})",
        "ru": f"🥬 Google Карты: Рынки и лавки ({clean_city})",
        "uk": f"🥬 Google Карти: Ринки та лавки ({clean_city})",
    }[lang]

    stores = [
        {"name": super_lbl, "url": f"https://www.google.com/maps/search/{maps_supermarkets}"},
        {"name": market_lbl, "url": f"https://www.google.com/maps/search/{maps_markets}"},
    ]
    if q_item:
        maps_product = quote(f"{q_item} grocery store in {clean_city}")
        buy_lbl = {
            "en": f"🛒 Buy «{q_item}» nearby ({clean_city})",
            "ru": f"🛒 Купить «{q_item}» рядом ({clean_city})",
            "uk": f"🛒 Купити «{q_item}» поруч ({clean_city})",
        }[lang]
        stores.insert(0, {"name": buy_lbl, "url": f"https://www.google.com/maps/search/{maps_product}"})

    return {
        "is_ukraine": False,
        "city": clean_city,
        "mode": "google_maps_global",
        "stores": stores,
    }


def format_ingredient_store_links_html(ingredient_name: str, city: str, lang: str = "uk") -> str:
    clean_city = (city or DEFAULT_CITY).strip()
    clean_ing = re.sub(r"\s+", " ", ingredient_name).strip()
    if is_ukraine_city(clean_city):
        q = quote(clean_ing)
        maps_txt = {"en": "Google Maps", "ru": "Google Карты", "uk": "Google Карти"}[lang]
        return (
            f'↳ <a href="https://silpo.ua/search?find={q}">Сільпо</a> · '
            f'<a href="https://varus.ua/search?q={q}">VARUS</a> · '
            f'<a href="https://www.atbmarket.com/sch?query={q}">АТБ</a> · '
            f'<a href="https://www.google.com/maps/search/{quote(clean_ing + " " + clean_city)}">{maps_txt}</a>'
        )
    q_maps = quote(f"{clean_ing} grocery store in {clean_city}")
    q_market = quote(f"{clean_ing} market in {clean_city}")
    store_txt = {
        "en": "🗺 Google Maps (stores)",
        "ru": "🗺 Google Карты (магазины)",
        "uk": "🗺 Google Карти (магазини)",
    }[lang]
    mkt_txt = {
        "en": "🥬 Nearby markets",
        "ru": "🥬 Рынки рядом",
        "uk": "🥬 Ринки поруч",
    }[lang]
    return (
        f'↳ <a href="https://www.google.com/maps/search/{q_maps}">{store_txt}</a> · '
        f'<a href="https://www.google.com/maps/search/{q_market}">{mkt_txt}</a>'
    )


# ==============================================================================
# Робота з користувачами та преміум-статусом
# ==============================================================================
def get_or_create_user(telegram_id: int, tg_first_name: str = "", tg_lang: Optional[str] = None) -> Dict[str, Any]:
    now = int(time.time())
    norm_lang = normalize_lang(tg_lang)
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)).fetchone()
        if not row:
            conn.execute(
                """
                INSERT INTO users (
                    telegram_id, tg_first_name, custom_name, city, lang,
                    premium_until, weekly_recipes_used, week_start, pending_action, updated_at
                ) VALUES (?, ?, ?, ?, ?, 0, 0, ?, NULL, ?)
                """,
                (telegram_id, tg_first_name or "", "", DEFAULT_CITY, norm_lang, now, now),
            )
            # User adds their own airfryer model
            conn.commit()
            row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)).fetchone()
        else:
            if tg_first_name and tg_first_name != row["tg_first_name"]:
                conn.execute(
                    "UPDATE users SET tg_first_name = ?, updated_at = ? WHERE telegram_id = ?",
                    (tg_first_name, now, telegram_id),
                )
                conn.commit()
                row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)).fetchone()

        data = dict(row)
        lang = normalize_lang(data.get("lang"))
        data["lang"] = lang
        display_name = (
            (data.get("custom_name") or "").strip()
            or (data.get("tg_first_name") or "").strip()
            or f"User {telegram_id}"
        )
        is_admin = telegram_id in ADMIN_IDS
        prem_until = int(data.get("premium_until") or 0)
        is_premium = is_admin or (prem_until > now)

        forever_label = {"en": "Forever", "ru": "Навсегда", "uk": "Назавжди"}[lang]
        plan_prem_label = {"en": "Premium", "ru": "Премиум", "uk": "Преміум"}[lang]
        plan_basic_label = {"en": "Basic", "ru": "Базовый", "uk": "Базовий"}[lang]

        data["display_name"] = display_name
        data["is_admin"] = is_admin
        data["is_premium"] = is_premium
        data["plan_label"] = plan_prem_label if is_premium else plan_basic_label
        if is_admin:
            data["premium_until_iso"] = forever_label
        elif prem_until > now:
            data["premium_until_iso"] = datetime.fromtimestamp(prem_until, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        else:
            data["premium_until_iso"] = None
        return data


def update_user_fields(telegram_id: int, **fields: Any) -> Dict[str, Any]:
    allowed = {"custom_name", "city", "lang", "premium_until", "weekly_recipes_used", "week_start", "pending_action"}
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return get_or_create_user(telegram_id)
    updates["updated_at"] = int(time.time())
    set_clause = ", ".join(f"{k} = ?" for k in updates.keys())
    params = list(updates.values()) + [telegram_id]
    with get_conn() as conn:
        conn.execute(f"UPDATE users SET {set_clause} WHERE telegram_id = ?", params)
        conn.commit()
    return get_or_create_user(telegram_id)


def activate_premium(telegram_id: int, days: int, stars_amount: int, charge_id: str) -> Dict[str, Any]:
    now = int(time.time())
    user = get_or_create_user(telegram_id)
    current_until = max(int(user.get("premium_until") or 0), now)
    new_until = current_until + days * 86400
    with get_conn() as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO star_payments (telegram_id, plan_days, stars_amount, telegram_payment_charge_id, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (telegram_id, days, stars_amount, charge_id, now),
        )
        conn.commit()
    return update_user_fields(telegram_id, premium_until=new_until)

def user_has_premium(user: Dict[str, Any]) -> bool:
    if not user:
        return False
    if user.get("is_admin") or user.get("is_premium"):
        return True
    now = int(time.time())
    return int(user.get("premium_until") or 0) > now


def format_premium_required_msg(lang: str, feature_name: str = "") -> str:
    feat_uk = f" («{html_lib.escape(feature_name)}»)" if feature_name else ""
    feat_ru = f" («{html_lib.escape(feature_name)}»)" if feature_name else ""
    feat_en = f" (“{html_lib.escape(feature_name)}”)" if feature_name else ""
    return {
        "en": f"🔒 Feature{feat_en} is available only on <b>ЇжLab Premium</b>. Open <b>💎 ЇжLab Premium</b> to upgrade via Telegram Stars.",
        "ru": f"🔒 Функция{feat_ru} доступна только на тарифе <b>ЇжLab Премиум</b>. Откройте <b>💎 ЇжLab Премиум</b> для оплаты через Telegram Stars.",
        "uk": f"🔒 Функція{feat_uk} доступна лише на тарифі <b>ЇжLab Преміум</b>. Відкрийте <b>💎 ЇжLab Преміум</b> для оплати через Telegram Stars.",
    }.get(lang, "uk")



# ==============================================================================
# Витяг контенту з посилань + Генерація реальних рецептів через Gemini API
# ==============================================================================
def extract_first_url(text: str) -> str:
    match = re.search(r"https?://[^\s]+", text or "")
    return match.group(0).strip() if match else ""


def fetch_url_recipe_context(url: str) -> str:
    if not url:
        return ""
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
        ),
        "Accept-Language": "uk-UA,uk;q=0.9,ru;q=0.8,en;q=0.7",
    }
    collected: List[str] = []

    parsed_u = urlparse(url)
    host = (parsed_u.netloc or "").lower()
    if "youtube.com" in host or "youtu.be" in host:
        try:
            oe = requests.get(
                f"https://www.youtube.com/oembed?url={quote(url, safe='')}&format=json",
                timeout=8,
            )
            if oe.ok:
                j = oe.json()
                if j.get("title"):
                    collected.append(f"Video title: {j['title']}")
                if j.get("author_name"):
                    collected.append(f"Channel: {j['author_name']}")
        except Exception:
            pass
    elif "tiktok.com" in host:
        try:
            oe = requests.get(
                f"https://www.tiktok.com/oembed?url={quote(url, safe='')}",
                timeout=8,
            )
            if oe.ok:
                j = oe.json()
                if j.get("title"):
                    collected.append(f"TikTok description: {j['title']}")
        except Exception:
            pass

    try:
        resp = requests.get(url, headers=headers, timeout=12, allow_redirects=True)
        if resp.ok and resp.text:
            page_html = resp.text[:250000]

            title_m = re.search(r"<title[^>]*>(.*?)</title>", page_html, flags=re.I | re.S)
            if title_m:
                t_clean = html_lib.unescape(re.sub(r"<[^>]+>", " ", title_m.group(1))).strip()
                if t_clean:
                    collected.append(f"Page title: {t_clean}")

            for meta_pat in (
                r'<meta[^>]+(?:name|property)=["\'](?:description|og:title|og:description|twitter:description)["\'][^>]+content=["\'](.*?)["\']',
                r'<meta[^>]+content=["\'](.*?)["\'][^>]+(?:name|property)=["\'](?:description|og:title|og:description|twitter:description)["\']',
            ):
                for m in re.findall(meta_pat, page_html, flags=re.I | re.S):
                    m_clean = html_lib.unescape(m).strip()
                    if m_clean and m_clean not in collected:
                        collected.append(f"Meta: {m_clean}")

            for ld_raw in re.findall(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', page_html, flags=re.I | re.S):
                if "Recipe" in ld_raw or "recipeIngredient" in ld_raw:
                    collected.append(f"Structured Recipe JSON-LD: {ld_raw.strip()[:4500]}")
                    break

            body_txt = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", " ", page_html, flags=re.I | re.S)
            body_txt = html_lib.unescape(re.sub(r"<[^>]+>", " ", body_txt))
            body_txt = re.sub(r"\s+", " ", body_txt).strip()
            if body_txt:
                collected.append(f"Page text excerpt: {body_txt[:4000]}")
    except Exception:
        pass

    return "\n".join(collected)[:8000]


def _clean_json_text(raw: str) -> str:
    txt = (raw or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.I)
        txt = re.sub(r"\s*```$", "", txt)
    start = txt.find("{")
    end = txt.rfind("}")
    if start != -1 and end != -1 and end > start:
        txt = txt[start:end + 1]
    return txt.strip()


def get_user_airfryers(telegram_id: int) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, model_name, volume_l, power_w, is_active FROM airfryers WHERE telegram_id = ? ORDER BY is_active DESC, id ASC",
            (telegram_id,),
        ).fetchall()
    return [
        {
            "id": int(r["id"]),
            "model_name": r["model_name"],
            "volume_l": float(r["volume_l"] or 5.0),
            "power_w": int(r["power_w"] or 1700),
            "is_active": int(r["is_active"] or 0),
        }
        for r in rows
    ]


def get_active_airfryer(telegram_id: int) -> Optional[Dict[str, Any]]:
    items = get_user_airfryers(telegram_id)
    if not items:
        return None
    return next((x for x in items if x["is_active"] == 1), items[0])


def set_active_airfryer(telegram_id: int, af_id: int) -> bool:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id FROM airfryers WHERE id = ? AND telegram_id = ?",
            (af_id, telegram_id),
        ).fetchone()
        if not row:
            return False
        conn.execute("UPDATE airfryers SET is_active = 0 WHERE telegram_id = ?", (telegram_id,))
        conn.execute(
            "UPDATE airfryers SET is_active = 1 WHERE id = ? AND telegram_id = ?",
            (af_id, telegram_id),
        )
        conn.commit()
    return True


def add_or_update_airfryer(
    telegram_id: int,
    model_name: str,
    volume_l: float,
    power_w: int,
    af_id: Optional[int] = None,
) -> Dict[str, Any]:
    clean_name = re.sub(r"\s+", " ", (model_name or "")).strip()[:60]
    if not clean_name:
        clean_name = "Air Fryer"
    vol = max(1.0, min(30.0, round(float(volume_l or 5.0), 1)))
    pwr = max(500, min(4000, int(power_w or 1700)))
    with get_conn() as conn:
        if af_id:
            conn.execute(
                "UPDATE airfryers SET model_name = ?, volume_l = ?, power_w = ? WHERE id = ? AND telegram_id = ?",
                (clean_name, vol, pwr, af_id, telegram_id),
            )
            target_id = af_id
        else:
            conn.execute("UPDATE airfryers SET is_active = 0 WHERE telegram_id = ?", (telegram_id,))
            cur = conn.execute(
                "INSERT INTO airfryers (telegram_id, model_name, volume_l, power_w, is_active) VALUES (?, ?, ?, ?, 1)",
                (telegram_id, clean_name, vol, pwr),
            )
            target_id = int(cur.lastrowid)
        conn.commit()
    return {"id": target_id, "model_name": clean_name, "volume_l": vol, "power_w": pwr, "is_active": 1}


def delete_user_airfryer(telegram_id: int, af_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM airfryers WHERE id = ? AND telegram_id = ?",
            (af_id, telegram_id),
        )
        if cur.rowcount > 0:
            rem = conn.execute(
                "SELECT id FROM airfryers WHERE telegram_id = ? ORDER BY id ASC LIMIT 1",
                (telegram_id,),
            ).fetchone()
            if rem:
                conn.execute("UPDATE airfryers SET is_active = 1 WHERE id = ?", (rem["id"],))
        conn.commit()
        return cur.rowcount > 0


def parse_airfryer_input(raw_text: str) -> Optional[Tuple[str, float, int]]:
    txt = (raw_text or "").strip()
    if not txt:
        return None
    parts = [p.strip() for p in re.split(r"[|;/]+", txt) if p.strip()]
    if len(parts) >= 3:
        model = parts[0][:60]
        vol_m = re.search(r"(\d+(?:[.,]\d+)?)", parts[1])
        pwr_m = re.search(r"(\d{3,4})", parts[2])
        vol = float(vol_m.group(1).replace(",", ".")) if vol_m else 5.0
        pwr = int(pwr_m.group(1)) if pwr_m else 1700
        return (model, vol, pwr)
    vol_m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:l|л|литр|літр)\b", txt, flags=re.IGNORECASE)
    pwr_m = re.search(r"(\d{3,4})\s*(?:w|вт|ватт|ват)\b", txt, flags=re.IGNORECASE)
    vol = float(vol_m.group(1).replace(",", ".")) if vol_m else 5.0
    pwr = int(pwr_m.group(1)) if pwr_m else 1700
    model = re.sub(r"\(?\d+(?:[.,]\d+)?\s*(?:l|л|литр|літр)\)?", "", txt, flags=re.IGNORECASE)
    model = re.sub(r"\(?\d{3,4}\s*(?:w|вт|ватт|ват)\)?", "", model, flags=re.IGNORECASE)
    model = re.sub(r"[,\s]+", " ", model).strip(" -()")[:60]
    if not model:
        return None
    return (model, vol, pwr)


def adapt_recipe_for_airfryer(recipe: Dict[str, Any], af: Optional[Dict[str, Any]], lang: str = "uk") -> str:
    if not GEMINI_API_KEY:
        raise RuntimeError("MISSING_GEMINI_API_KEY")
    lang_name = {"uk": "Ukrainian", "ru": "Russian", "en": "English"}.get(lang, "Ukrainian")
    if af:
        af_desc = f"{af['model_name']} (basket capacity: {af['volume_l']} L, heating power: {af['power_w']} W)"
    else:
        af_desc = "standard 5.0 L / 1700 W air fryer (no specific user profile set yet)"

    ings = ", ".join(f"{i.get('name', '')} ({i.get('amount', '')})" for i in recipe.get("ingredients", []))
    steps = " | ".join(recipe.get("steps", []))
    sys_prompt = (
        f"You are an expert air-fryer culinary technologist for the ЇжLab app. "
        f"Respond strictly in {lang_name}. Output clean Telegram HTML using ONLY <b>, <i>, and • bullet points (NO Markdown ** or #). "
        f"Adapt the exact dish «{recipe.get('title', '')}» specifically for this air fryer model: {af_desc}. "
        f"Ingredients: {ings}. Original recipe steps: {steps}.\n\n"
        f"Structure the adaptation clearly into 4 concise, actionable points:\n"
        f"• <b>1. Preheating & Prep:</b> Exact preheat temperature & minutes (or state if no preheat is needed for {af['power_w'] if af else 1700} W), oil spray/brushing, parchment/foil/perforated liner placement so airflow isn't blocked.\n"
        f"• <b>2. Basket Load ({af['volume_l'] if af else 5.0} L):</b> Exact portion/layer guidance for {af['volume_l'] if af else 5.0} L capacity (whether to cook in 1 batch or split into 2 batches to prevent steaming).\n"
        f"• <b>3. Temp & Time ({af['power_w'] if af else 1700} W):</b> Calibrated °C and exact minutes (split into phases if needed, e.g., initial crisp + finish) adjusted for {af['power_w'] if af else 1700} W wattage.\n"
        f"• <b>4. Shaking / Flipping & Doneness:</b> Exact minute(s) to shake basket or flip pieces, plus visual/internal temperature doneness cue."
    )
    models_to_try = ["gemini-2.5-flash", "gemini-2.5-flash-lite"]
    last_err = "Airfryer adaptation failed"
    for model_name in models_to_try:
        try:
            endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
            resp = requests.post(
                endpoint,
                json={
                    "contents": [{"parts": [{"text": sys_prompt}]}],
                    "generationConfig": {"temperature": 0.3},
                },
                timeout=30,
            )
            if not resp.ok:
                last_err = f"HTTP {resp.status_code}"
                continue
            cands = resp.json().get("candidates") or []
            if cands:
                txt = cands[0]["content"]["parts"][0]["text"].strip()
                txt = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", txt)
                return txt
        except Exception as exc:
            last_err = str(exc)
    raise RuntimeError(last_err)


def update_recipe_airfryer_tip(recipe_uid: str, new_tip: str) -> None:
    if recipe_uid in RECIPE_CACHE:
        RECIPE_CACHE[recipe_uid]["airfryer_tip"] = new_tip
    with get_conn() as conn:
        row = conn.execute("SELECT nutrition_json FROM recipes WHERE recipe_uid = ?", (recipe_uid,)).fetchone()
        if row:
            nut = json.loads(row["nutrition_json"] or "{}")
            nut["airfryer_tip"] = new_tip
            conn.execute(
                "UPDATE recipes SET nutrition_json = ? WHERE recipe_uid = ?",
                (json.dumps(nut, ensure_ascii=False), recipe_uid),
            )
            conn.commit()


def generate_recipe_structured(
    prompt_text: str,
    lang: str = "uk",
    active_af: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    if not GEMINI_API_KEY:
        raise RuntimeError("MISSING_GEMINI_API_KEY")

    source_url = extract_first_url(prompt_text)
    url_context = fetch_url_recipe_context(source_url) if source_url else ""
    lang_name = {"uk": "Ukrainian", "ru": "Russian", "en": "English"}.get(lang, "Ukrainian")
    af_clause = (
        f"Calibrate airfryer_tip specifically for the user's air fryer: {active_af['model_name']} ({active_af['volume_l']} L capacity, {active_af['power_w']} W power), specifying preheat, exact °C, minutes, batch load for {active_af['volume_l']} L, and flip/shake timing."
        if active_af
        else "Provide detailed air fryer instructions (preheat, °C, minutes, basket load, and flip/shake timing)."
    )

    sys_prompt = (
        f"You are an expert chef and nutritionist for the ЇжLab culinary app. "
        f"Respond strictly in {lang_name}. "
        f"Generate an authentic, accurate, detailed recipe strictly for the exact dish or recipe link requested by the user "
        f"(never substitute with an unrelated dish!). "
        f"Calculate realistic calories (kcal) and macros (protein p, fat f, carbs c) per 100g and per serving based on the actual ingredients. "
        f"{af_clause} "
        f"Return ONLY valid JSON with these exact keys:\n"
        f'{{\n'
        f'  "title": "Exact dish name in {lang_name}",\n'
        f'  "servings": 2,\n'
        f'  "ingredients": [{{"name": "Ingredient name", "amount": "weight or volume"}}],\n'
        f'  "steps": ["Detailed step 1", "Detailed step 2"],\n'
        f'  "nutrition_per_serving": {{"kcal": 350, "weight_g": 280, "p": 28.0, "f": 14.0, "c": 22.0}},\n'
        f'  "nutrition_per_100g": {{"kcal": 125, "p": 10.0, "f": 5.0, "c": 7.8}},\n'
        f'  "airfryer_tip": "Exact air fryer temperature in °C, cooking time in minutes, and flipping/shaking tip in {lang_name}"\n'
        f'}}'
    )

    user_content = f"User request: {prompt_text}"
    if url_context:
        user_content += f"\n\nExtracted page/video context:\n{url_context}"

    models_to_try = ["gemini-2.5-flash", "gemini-2.5-flash-lite"]
    try:
        list_resp = requests.get(
            f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}",
            timeout=10,
        )
        if list_resp.ok:
            for item in list_resp.json().get("models", []):
                methods = item.get("supportedGenerationMethods") or []
                raw_name = (item.get("name") or "").replace("models/", "")
                if (
                    "generateContent" in methods
                    and "flash" in raw_name
                    and "2.0" not in raw_name
                    and "1.5" not in raw_name
                    and "image" not in raw_name
                    and "audio" not in raw_name
                    and "tts" not in raw_name
                    and raw_name not in models_to_try
                ):
                    models_to_try.append(raw_name)
    except Exception:
        pass

    last_error = "Gemini API request failed"

    for model_name in models_to_try:
        try:
            endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
            payload = {
                "contents": [
                    {"parts": [{"text": f"{sys_prompt}\n\n{user_content}"}]}
                ],
                "generationConfig": {
                    "responseMimeType": "application/json",
                    "temperature": 0.4,
                },
            }
            resp = requests.post(endpoint, json=payload, timeout=30)
            if not resp.ok:
                last_error = f"HTTP {resp.status_code}: {resp.text[:250]}"
                continue

            data = resp.json()
            candidates = data.get("candidates") or []
            if not candidates:
                last_error = "Empty candidates from Gemini"
                continue

            raw_text = candidates[0]["content"]["parts"][0]["text"]
            parsed = json.loads(_clean_json_text(raw_text))
            if not parsed.get("title") or not parsed.get("ingredients"):
                last_error = "Incomplete recipe JSON"
                continue

            parsed["source_url"] = source_url
            parsed["servings"] = int(parsed.get("servings") or 2)
            return parsed
        except Exception as exc:
            last_error = str(exc)

    raise RuntimeError(f"GEMINI_ERROR: {last_error}")
import random

CULINARY_FACTS = {
    "uk": [
        "Сіль у воді для пасти підвищує температуру кипіння лише на частки градуса — її додають насамперед заради смаку самих макаронів і соусу.",
        "Крохмаль із води, в якій варилася паста, працює як природний емульгатор і робить соус шовковистим, щоб він огортав кожен шматочок.",
        "Перед обсмажуванням м'ясо або рибу варто промокнути паперовим рушником: зайва волога охолоджує сковороду і заважає утворенню рум'яної скоринки.",
        "В аерогрилі гаряче повітря циркулює значно інтенсивніше, ніж у звичайній духовці, тому температуру зазвичай знижують на 10–15 °C.",
        "Цілі спеції (зіра, коріандр, перець) розкривають аромат у рази яскравіше, якщо прогріти їх 20–30 секунд на сухій сковороді.",
        "Кислота (лимонний сік, йогурт, оцет або томати) у маринаді розм'якшує м'ясні волокна і робить смак страви глибшим.",
        "Холодне вершкове масло, вмішане в гарячий соус у самому кінці приготування, надає йому ресторанного блиску та ніжної текстури.",
        "Тверді трави (розмарин, чебрець) додають на початку готування, а ніжні (базилік, кінзу, петрушку, кріп) — перед подачею.",
    ],
    "ru": [
        "Соль в воде для пасты повышает температуру кипения лишь на доли градуса — её добавляют в первую очередь ради вкуса самой пасты и соуса.",
        "Крахмал из воды, в которой варились макароны, работает как природный эмульгатор и помогает соусу равномерно обволакивать блюдо.",
        "Перед обжаркой мясо или рыбу лучше обсушить бумажным полотенцем: влага охлаждает поверхность и мешает образованию румяной корочки (реакции Майяра).",
        "В аэрогриле горячий воздух циркулирует намного интенсивнее, чем в духовке, поэтому температуру обычно снижают на 10–15 °C.",
        "Целые специи (зира, кориандр, чёрный перец) раскрывают аромат в разы ярче, если прогреть их 20–30 секунд на сухой сковороде.",
        "Кислота (лимонный сок, йогурт, уксус или томаты) в маринаде мягко размягчает волокна мяса и балансирует вкус.",
        "Холодное сливочное масло, вмешиваемое в горячий соус в самом конце, делает его глянцевым и шелковистым.",
        "Жёсткие травы (розмарин, тимьян) закладывают в начале готовки, а нежные (базилик, укроп, петрушку, кинзу) — в самом конце.",
    ],
    "en": [
        "Salting pasta water barely raises its boiling point — you salt it to season the pasta from the inside out.",
        "Starchy pasta water acts as a natural emulsifier, helping sauces cling smoothly to every strand instead of pooling at the bottom.",
        "Patting meat or fish dry before searing prevents steaming and lets the Maillard reaction build a deep golden crust.",
        "Because air fryers circulate hot air much faster than conventional ovens, lowering the oven temperature by 10–15 °C usually gives the best result.",
        "Toasting whole spices like cumin or coriander in a dry pan for 20–30 seconds unlocks essential oils and deepens flavor.",
        "Adding a splash of acid (lemon juice, vinegar, yogurt, or tomatoes) tenderizes proteins and brightens rich dishes.",
        "Swirling cold butter into a warm pan sauce off the heat creates a glossy, velvety restaurant-style finish.",
        "Woody herbs like rosemary and thyme belong early in cooking, while delicate herbs like basil and cilantro shine when added at the very end.",
    ],
}


def get_random_culinary_fact(lang: str = "uk") -> str:
    pool = CULINARY_FACTS.get(lang) or CULINARY_FACTS["uk"]
    return random.choice(pool)


def get_user_collections(telegram_id: int, lang: str = "uk") -> List[Dict[str, Any]]:
    default_col = {"en": "Favorites", "ru": "Избранное", "uk": "Улюблені"}.get(lang, "Улюблені")
    with get_conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO user_collections (telegram_id, name, created_at) VALUES (?, ?, ?)",
            (telegram_id, default_col, int(time.time())),
        )
        rec_cols = conn.execute(
            "SELECT DISTINCT collection_name FROM recipes WHERE telegram_id = ? AND collection_name IS NOT NULL AND TRIM(collection_name) != ''",
            (telegram_id,),
        ).fetchall()
        for rc in rec_cols:
            cname = str(rc["collection_name"]).strip()
            if cname:
                conn.execute(
                    "INSERT OR IGNORE INTO user_collections (telegram_id, name, created_at) VALUES (?, ?, ?)",
                    (telegram_id, cname, int(time.time())),
                )
        conn.commit()

        rows = conn.execute(
            """
            SELECT uc.id, uc.name, COUNT(r.id) as cnt
            FROM user_collections uc
            LEFT JOIN recipes r
              ON r.telegram_id = uc.telegram_id
             AND LOWER(TRIM(r.collection_name)) = LOWER(TRIM(uc.name))
            WHERE uc.telegram_id = ?
            GROUP BY uc.id, uc.name
            ORDER BY uc.id ASC
            """,
            (telegram_id,),
        ).fetchall()
    return [{"id": int(r["id"]), "name": r["name"], "count": int(r["cnt"] or 0)} for r in rows]


def create_user_collection(telegram_id: int, raw_name: str) -> str:
    clean_name = re.sub(r"\s+", " ", (raw_name or "")).strip()[:60]
    if not clean_name:
        return ""
    with get_conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO user_collections (telegram_id, name, created_at) VALUES (?, ?, ?)",
            (telegram_id, clean_name, int(time.time())),
        )
        conn.commit()
    return clean_name


def assign_recipe_to_collection(telegram_id: int, recipe_uid: str, collection_name: str) -> bool:
    clean_name = re.sub(r"\s+", " ", (collection_name or "")).strip()[:60]
    if not clean_name or not recipe_uid:
        return False
    create_user_collection(telegram_id, clean_name)
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE recipes SET collection_name = ?, is_favorite = 1 WHERE recipe_uid = ? AND telegram_id = ?",
            (clean_name, recipe_uid, telegram_id),
        )
        conn.commit()
        return cur.rowcount > 0



def rename_user_collection(telegram_id: int, col_id: int, new_name: str) -> bool:
    clean_name = re.sub(r"\s+", " ", (new_name or "")).strip()[:60]
    if not clean_name:
        return False
    with get_conn() as conn:
        row = conn.execute(
            "SELECT name FROM user_collections WHERE id = ? AND telegram_id = ?",
            (col_id, telegram_id),
        ).fetchone()
        if not row:
            return False
        old_name = row["name"]
        conn.execute(
            "UPDATE user_collections SET name = ? WHERE id = ? AND telegram_id = ?",
            (clean_name, col_id, telegram_id),
        )
        conn.execute(
            "UPDATE recipes SET collection_name = ? WHERE telegram_id = ? AND LOWER(TRIM(collection_name)) = LOWER(TRIM(?))",
            (clean_name, telegram_id, old_name),
        )
        conn.commit()
    return True


def delete_user_collection(telegram_id: int, col_id: int) -> bool:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT name FROM user_collections WHERE id = ? AND telegram_id = ?",
            (col_id, telegram_id),
        ).fetchone()
        if not row:
            return False
        old_name = row["name"]
        conn.execute(
            "DELETE FROM user_collections WHERE id = ? AND telegram_id = ?",
            (col_id, telegram_id),
        )
        conn.execute(
            "UPDATE recipes SET collection_name = '' WHERE telegram_id = ? AND LOWER(TRIM(collection_name)) = LOWER(TRIM(?))",
            (telegram_id, old_name),
        )
        conn.commit()
    return True


def remove_recipe_from_collection(telegram_id: int, recipe_uid: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE recipes SET collection_name = '' WHERE recipe_uid = ? AND telegram_id = ?",
            (recipe_uid, telegram_id),
        )
        conn.commit()
        return cur.rowcount > 0

def save_recipe_for_user(telegram_id: int, recipe: Dict[str, Any], is_favorite: int = 0) -> str:
    recipe_uid = f"r_{telegram_id}_{int(time.time() * 1000)}"
    RECIPE_CACHE[recipe_uid] = recipe
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO recipes (
                recipe_uid, telegram_id, title, servings, source_url,
                ingredients_json, steps_json, nutrition_json, is_favorite, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                recipe_uid,
                telegram_id,
                recipe.get("title", "Рецепт"),
                int(recipe.get("servings") or 2),
                recipe.get("source_url", ""),
                json.dumps(recipe.get("ingredients", []), ensure_ascii=False),
                json.dumps(recipe.get("steps", []), ensure_ascii=False),
                json.dumps(
                    {
                        "per_serving": recipe.get("nutrition_per_serving", {}),
                        "per_100g": recipe.get("nutrition_per_100g", {}),
                        "airfryer_tip": recipe.get("airfryer_tip", ""),
                    },
                    ensure_ascii=False,
                ),
                is_favorite,
                int(time.time()),
            ),
        )
        conn.commit()
    return recipe_uid


def get_recipe_by_uid(recipe_uid: str) -> Optional[Dict[str, Any]]:
    if recipe_uid in RECIPE_CACHE:
        return RECIPE_CACHE[recipe_uid]
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM recipes WHERE recipe_uid = ?", (recipe_uid,)).fetchone()
        if not row:
            return None
        nut = json.loads(row["nutrition_json"] or "{}")
        rec = {
            "recipe_uid": row["recipe_uid"],
            "title": row["title"],
            "servings": row["servings"],
            "source_url": row["source_url"],
            "ingredients": json.loads(row["ingredients_json"] or "[]"),
            "steps": json.loads(row["steps_json"] or "[]"),
            "nutrition_per_serving": nut.get("per_serving", {}),
            "nutrition_per_100g": nut.get("per_100g", {}),
            "airfryer_tip": nut.get("airfryer_tip", ""),
        }
        RECIPE_CACHE[recipe_uid] = rec
        return rec


def format_recipe_message_html(recipe: Dict[str, Any], lang: str) -> str:
    title = recipe.get("title", "Рецепт")
    servings = recipe.get("servings", 2)
    ings = recipe.get("ingredients", [])
    steps = recipe.get("steps", [])
    nps = recipe.get("nutrition_per_serving", {})
    n100 = recipe.get("nutrition_per_100g", {})

    ing_lines = "\n".join(
        f"• {i.get('name')} — {i.get('amount')}" if i.get("amount") else f"• {i.get('name')}"
        for i in ings
    )
    step_lines = "\n".join(f"{idx}. {st}" for idx, st in enumerate(steps, 1))

    if lang == "en":
        return (
            f"🍳 <b>{title}</b> ({servings} serv.)\n\n"
            f"<b>Ingredients:</b>\n{ing_lines}\n\n"
            f"<b>Instructions:</b>\n{step_lines}\n\n"
            f"🔥 <b>Nutrition per serving:</b> {nps.get('kcal', 300)} kcal (~{nps.get('weight_g', 250)} g) "
            f"(🥩 P: {nps.get('p', 20)} g, 🧈 F: {nps.get('f', 10)} g, 🌾 C: {nps.get('c', 25)} g)\n"
            f"⚖️ <b>Nutrition per 100 g:</b> {n100.get('kcal', 120)} kcal "
            f"(🥩 P: {n100.get('p', 8)} g, 🧈 F: {n100.get('f', 4)} g, 🌾 C: {n100.get('c', 10)} g)"
        )
    if lang == "ru":
        return (
            f"🍳 <b>{title}</b> ({servings} порц.)\n\n"
            f"<b>Ингредиенты:</b>\n{ing_lines}\n\n"
            f"<b>Приготовление:</b>\n{step_lines}\n\n"
            f"🔥 <b>КБЖУ на порцию:</b> {nps.get('kcal', 300)} ккал (~{nps.get('weight_g', 250)} г) "
            f"(🥩 Б: {nps.get('p', 20)} г, 🧈 Ж: {nps.get('f', 10)} г, 🌾 У: {nps.get('c', 25)} г)\n"
            f"⚖️ <b>КБЖУ на 100 г:</b> {n100.get('kcal', 120)} ккал "
            f"(🥩 Б: {n100.get('p', 8)} г, 🧈 Ж: {n100.get('f', 4)} г, 🌾 У: {n100.get('c', 10)} г)"
        )
    return (
        f"🍳 <b>{title}</b> ({servings} порц.)\n\n"
        f"<b>Інгредієнти:</b>\n{ing_lines}\n\n"
        f"<b>Приготування:</b>\n{step_lines}\n\n"
        f"🔥 <b>КБЖВ на порцію:</b> {nps.get('kcal', 300)} ккал (~{nps.get('weight_g', 250)} г) "
        f"(🥩 Б: {nps.get('p', 20)} г, 🧈 Ж: {nps.get('f', 10)} г, 🌾 В: {nps.get('c', 25)} г)\n"
        f"⚖️ <b>КБЖВ на 100 г:</b> {n100.get('kcal', 120)} ккал "
        f"(🥩 Б: {n100.get('p', 8)} г, 🧈 Ж: {n100.get('f', 4)} г, 🌾 В: {n100.get('c', 10)} г)"
    )


def format_generation_error(err: Exception, lang: str) -> str:
    msg = str(err)
    if "MISSING_GEMINI_API_KEY" in msg:
        return {
            "en": "⚠️ <b>GEMINI_API_KEY</b> is not set in Railway Variables. Add your Gemini API key in Railway → Variables and redeploy.",
            "ru": "⚠️ Не задан ключ <b>GEMINI_API_KEY</b> в переменных Railway. Добавьте GEMINI_API_KEY в Railway → Variables, чтобы бот генерировал настоящие рецепты.",
            "uk": "⚠️ Не задано ключ <b>GEMINI_API_KEY</b> у змінних Railway. Додайте GEMINI_API_KEY у Railway → Variables, щоб бот генерував справжні рецепти.",
        }[lang]
    return {
        "en": f"⚠️ Could not generate the recipe right now ({msg[:140]}). Please try again.",
        "ru": f"⚠️ Не удалось сгенерировать рецепт ({msg[:140]}). Попробуйте ещё раз.",
        "uk": f"⚠️ Не вдалося згенерувати рецепт ({msg[:140]}). Спробуйте ще раз.",
    }[lang]


def _normalize_source_url(raw_url: Optional[str]) -> str:
    u = (raw_url or "").strip()
    if not u:
        return ""
    if not u.startswith(("http://", "https://")):
        u = "https://" + u
    parsed = urlparse(u)
    if parsed.scheme in ("http", "https") and "." in (parsed.netloc or ""):
        return u
    return ""


def recipe_actions_keyboard(
    recipe_uid: str,
    source_url: str,
    lang: str,
    in_collection: bool = False,
    is_premium: bool = False,
) -> types.InlineKeyboardMarkup:
    kb = types.InlineKeyboardMarkup()
    clean_url = _normalize_source_url(source_url)
    prem_lock = "" if is_premium else " 🔒"
    if lang == "en":
        kb.row(
            types.InlineKeyboardButton("⭐ Favorite", callback_data=f"fav_{recipe_uid}"),
            types.InlineKeyboardButton(f"📁 Collection{prem_lock}", callback_data=f"colpick_{recipe_uid}"),
        )
        if in_collection and is_premium:
            kb.row(types.InlineKeyboardButton("❌ Remove from collection", callback_data=f"colrm_{recipe_uid}"))
        kb.row(types.InlineKeyboardButton(f"🛍 Shopping list{prem_lock}", callback_data=f"shop_{recipe_uid}"))
        kb.row(types.InlineKeyboardButton(f"🍟 Adapt for air fryer{prem_lock}", callback_data=f"air_{recipe_uid}"))
        if clean_url:
            kb.row(types.InlineKeyboardButton("🔗 Open source", url=clean_url))
    elif lang == "ru":
        kb.row(
            types.InlineKeyboardButton("⭐ В избранное", callback_data=f"fav_{recipe_uid}"),
            types.InlineKeyboardButton(f"📁 В коллекцию{prem_lock}", callback_data=f"colpick_{recipe_uid}"),
        )
        if in_collection and is_premium:
            kb.row(types.InlineKeyboardButton("❌ Убрать из коллекции", callback_data=f"colrm_{recipe_uid}"))
        kb.row(types.InlineKeyboardButton(f"🛍 Список покупок{prem_lock}", callback_data=f"shop_{recipe_uid}"))
        kb.row(types.InlineKeyboardButton(f"🍟 Под мой аэрогриль{prem_lock}", callback_data=f"air_{recipe_uid}"))
        if clean_url:
            kb.row(types.InlineKeyboardButton("🔗 Перейти на источник", url=clean_url))
    else:
        kb.row(
            types.InlineKeyboardButton("⭐ В улюблене", callback_data=f"fav_{recipe_uid}"),
            types.InlineKeyboardButton(f"📁 У колекцію{prem_lock}", callback_data=f"colpick_{recipe_uid}"),
        )
        if in_collection and is_premium:
            kb.row(types.InlineKeyboardButton("❌ Прибрати з колекції", callback_data=f"colrm_{recipe_uid}"))
        kb.row(types.InlineKeyboardButton(f"🛍 Список покупок{prem_lock}", callback_data=f"shop_{recipe_uid}"))
        kb.row(types.InlineKeyboardButton(f"🍟 Під мій аерогриль{prem_lock}", callback_data=f"air_{recipe_uid}"))
        if clean_url:
            kb.row(types.InlineKeyboardButton("🔗 Перейти на джерело", url=clean_url))
    return kb


# ==============================================================================
# Універсальна ідентифікація користувача Mini App
# ==============================================================================
def verify_and_parse_init_data(init_data: str, bot_token: str, max_age_seconds: int = 86400 * 7) -> Optional[Dict[str, Any]]:
    if not init_data:
        return None
    parsed = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = parsed.pop("hash", None)
    user_raw = parsed.get("user")
    if not user_raw:
        return None

    try:
        user_obj = json.loads(user_raw)
    except json.JSONDecodeError:
        try:
            user_obj = json.loads(unquote(user_raw))
        except Exception:
            return None

    if not isinstance(user_obj, dict) or "id" not in user_obj:
        return None

    if received_hash and bot_token and bot_token != "YOUR_BOT_TOKEN_HERE":
        try:
            auth_date = int(parsed.get("auth_date", "0"))
            if auth_date > 0 and (int(time.time()) - auth_date) <= max_age_seconds:
                data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
                secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
                computed_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
                if hmac.compare_digest(computed_hash, received_hash):
                    return {"user": user_obj, "verified": True}
        except Exception:
            pass

    return {"user": user_obj, "verified": False}


def _extract_user_from_hash_fragment(raw_fragment: str) -> Optional[Dict[str, Any]]:
    if not raw_fragment:
        return None
    frag = raw_fragment.lstrip("#")
    params = dict(parse_qsl(frag, keep_blank_values=True))
    tg_data = params.get("tgWebAppData")
    if tg_data:
        res = verify_and_parse_init_data(tg_data, BOT_TOKEN)
        if res:
            return res["user"]
    return None


def extract_authed_user() -> tuple[Optional[Dict[str, Any]], Optional[tuple[Response, int]]]:
    body = request.get_json(silent=True) or {} if request.is_json else {}

    init_data = (
        request.headers.get("X-Telegram-Init-Data", "").strip()
        or request.args.get("initData", "").strip()
        or request.args.get("init_data", "").strip()
        or request.args.get("tgWebAppData", "").strip()
        or str(body.get("initData") or body.get("init_data") or body.get("tgWebAppData") or "").strip()
    )

    if init_data:
        parsed_res = verify_and_parse_init_data(init_data, BOT_TOKEN)
        if parsed_res and parsed_res.get("user"):
            tg_user = parsed_res["user"]
            tg_id = int(tg_user["id"])
            first_name = str(tg_user.get("first_name") or "")
            tg_lang = tg_user.get("language_code")
            return get_or_create_user(tg_id, tg_first_name=first_name, tg_lang=tg_lang), None

    raw_hash = (
        request.headers.get("X-Telegram-Hash", "").strip()
        or str(body.get("urlHash") or "").strip()
    )
    if raw_hash:
        hash_user = _extract_user_from_hash_fragment(raw_hash)
        if hash_user and "id" in hash_user:
            return get_or_create_user(
                int(hash_user["id"]),
                tg_first_name=str(hash_user.get("first_name") or ""),
                tg_lang=hash_user.get("language_code"),
            ), None

    raw_uid = (
        request.headers.get("X-Telegram-User-Id", "").strip()
        or request.args.get("user_id")
        or request.args.get("uid")
        or body.get("user_id")
        or body.get("uid")
    )
    if raw_uid:
        try:
            uid = int(str(raw_uid).strip())
            if uid > 0:
                first_name = str(body.get("first_name") or "").strip()
                tg_lang = body.get("language_code")
                return get_or_create_user(uid, tg_first_name=first_name, tg_lang=tg_lang), None
        except (TypeError, ValueError):
            pass

    return None, (jsonify({"ok": False, "error": "Відкрийте Mini App через кнопку в чаті Telegram"}), 401)


# ==============================================================================
# Клавіатури та тексти бота (повний переклад UA / EN / RU)
# ==============================================================================
LANG_LABELS = {
    "uk": "Українська 🇺🇦",
    "en": "English 🇬🇧",
    "ru": "Русский 🇷🇺",
}


def build_user_webapp_url(telegram_id: int) -> str:
    sep = "&" if "?" in WEBAPP_FULL_URL else "?"
    return f"{WEBAPP_FULL_URL}{sep}uid={telegram_id}"


def main_menu_keyboard(lang: str, telegram_id: int = 0) -> types.ReplyKeyboardMarkup:
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    app_url = build_user_webapp_url(telegram_id) if telegram_id else WEBAPP_FULL_URL
    webapp_btn = types.KeyboardButton("📱 ЇжLab App", web_app=types.WebAppInfo(url=app_url))
    if lang == "en":
        kb.row(webapp_btn)
        kb.row("⭐ Favorite recipes", "📁 Collections")
        kb.row("🍟 My air fryers", "👤 Profile / Name / City")
        kb.row("💎 ЇжLab Premium", "🌐 Language / Мова")
        kb.row("ℹ️ Help")
    elif lang == "ru":
        kb.row(webapp_btn)
        kb.row("⭐ Избранные рецепты", "📁 Коллекции")
        kb.row("🍟 Мои аэрогрили", "👤 Профиль / Имя / Город")
        kb.row("💎 ЇжLab Премиум", "🌐 Язык / Language")
        kb.row("ℹ️ Помощь")
    else:
        kb.row(webapp_btn)
        kb.row("⭐ Улюблені рецепти", "📁 Колекції")
        kb.row("🍟 Мої аерогрилі", "👤 Профіль / Ім'я / Місто")
        kb.row("💎 ЇжLab Преміум", "🌐 Мова / Language")
        kb.row("ℹ️ Допомога")
    return kb


def profile_edit_keyboard(lang: str) -> types.InlineKeyboardMarkup:
    kb = types.InlineKeyboardMarkup()
    if lang == "en":
        kb.row(
            types.InlineKeyboardButton("✏️ Change Name", callback_data="edit_name"),
            types.InlineKeyboardButton("🏙 Change City", callback_data="edit_city"),
        )
        kb.row(types.InlineKeyboardButton("❌ Cancel", callback_data="cancel_edit"))
    elif lang == "ru":
        kb.row(
            types.InlineKeyboardButton("✏️ Изменить имя", callback_data="edit_name"),
            types.InlineKeyboardButton("🏙 Изменить город", callback_data="edit_city"),
        )
        kb.row(types.InlineKeyboardButton("❌ Отмена", callback_data="cancel_edit"))
    else:
        kb.row(
            types.InlineKeyboardButton("✏️ Змінити ім'я", callback_data="edit_name"),
            types.InlineKeyboardButton("🏙 Змінити місто", callback_data="edit_city"),
        )
        kb.row(types.InlineKeyboardButton("❌ Скасувати", callback_data="cancel_edit"))
    return kb


def premium_keyboard(lang: str) -> types.InlineKeyboardMarkup:
    kb = types.InlineKeyboardMarkup()
    if lang == "en":
        kb.row(types.InlineKeyboardButton(f"⭐ 30 days ({PRICE_30_DAYS_STARS} Stars)", callback_data="buy_prem_30"))
        kb.row(types.InlineKeyboardButton(f"👑 1 year / 365 days ({PRICE_365_DAYS_STARS} Stars)", callback_data="buy_prem_365"))
    elif lang == "ru":
        kb.row(types.InlineKeyboardButton(f"⭐ 30 дней ({PRICE_30_DAYS_STARS} Stars)", callback_data="buy_prem_30"))
        kb.row(types.InlineKeyboardButton(f"👑 1 год / 365 дней ({PRICE_365_DAYS_STARS} Stars)", callback_data="buy_prem_365"))
    else:
        kb.row(types.InlineKeyboardButton(f"⭐ 30 днів ({PRICE_30_DAYS_STARS} Stars)", callback_data="buy_prem_30"))
        kb.row(types.InlineKeyboardButton(f"👑 1 рік / 365 днів ({PRICE_365_DAYS_STARS} Stars)", callback_data="buy_prem_365"))
    return kb


def language_keyboard() -> types.InlineKeyboardMarkup:
    kb = types.InlineKeyboardMarkup()
    kb.row(
        types.InlineKeyboardButton("🇺🇦 Українська", callback_data="set_lang_uk"),
        types.InlineKeyboardButton("🇬🇧 English", callback_data="set_lang_en"),
        types.InlineKeyboardButton("🇷🇺 Русский", callback_data="set_lang_ru"),
    )
    return kb


def format_profile_text(user: Dict[str, Any]) -> str:
    lang = user.get("lang", DEFAULT_LANG)
    until = user.get("premium_until_iso")
    if lang == "en":
        prem = f"Premium ({until})" if user.get("is_premium") else "Basic"
        return (
            f"👤 <b>Profile</b>\n"
            f"ID: <code>{user['telegram_id']}</code>\n"
            f"Name: <b>{user['display_name']}</b>\n"
            f"City: <b>{user['city']}</b>\n"
            f"Language: <b>{LANG_LABELS.get(lang, 'English 🇬🇧')}</b>\n"
            f"Plan: <b>{prem}</b>\n\n"
            f"Choose what you want to change:"
        )
    if lang == "ru":
        prem = f"Премиум ({until})" if user.get("is_premium") else "Базовый"
        return (
            f"👤 <b>Профиль</b>\n"
            f"ID: <code>{user['telegram_id']}</code>\n"
            f"Имя: <b>{user['display_name']}</b>\n"
            f"Город: <b>{user['city']}</b>\n"
            f"Язык: <b>{LANG_LABELS.get(lang, 'Русский 🇷🇺')}</b>\n"
            f"Тариф: <b>{prem}</b>\n\n"
            f"Выберите, что хотите изменить:"
        )
    prem = f"Преміум ({until})" if user.get("is_premium") else "Базовий"
    return (
        f"👤 <b>Профіль</b>\n"
        f"ID: <code>{user['telegram_id']}</code>\n"
        f"Ім'я: <b>{user['display_name']}</b>\n"
        f"Місто: <b>{user['city']}</b>\n"
        f"Мова: <b>{LANG_LABELS.get(lang, 'Українська 🇺🇦')}</b>\n"
        f"Тариф: <b>{prem}</b>\n\n"
        f"Оберіть, що хочете змінити:"
    )


def format_premium_text(user: Dict[str, Any]) -> str:
    lang = user.get("lang", DEFAULT_LANG)
    if user.get("is_premium"):
        until = user.get("premium_until_iso") or ""
        status_line = {
            "en": f"✅ <b>Your status:</b> Active ({until})\n\n",
            "ru": f"✅ <b>Ваш статус:</b> Активен ({until})\n\n",
            "uk": f"✅ <b>Ваш статус:</b> Активний ({until})\n\n",
        }[lang]
    else:
        status_line = {
            "en": f"📊 <b>Current plan:</b> Basic (up to {FREE_WEEKLY_LIMIT} generations/week)\n\n",
            "ru": f"📊 <b>Текущий тариф:</b> Базовый (до {FREE_WEEKLY_LIMIT} генераций в неделю)\n\n",
            "uk": f"📊 <b>Поточний тариф:</b> Базовий (до {FREE_WEEKLY_LIMIT} генерацій на тиждень)\n\n",
        }[lang]

    if lang == "en":
        return (
            f"💎 <b>ЇжLab Premium — Full Culinary Assistant</b> 🚀\n\n"
            f"{status_line}"
            f"<b>What you get with Premium:</b>\n"
            f"• ♾️ <b>Unlimited generations:</b> extract recipes from Pinterest, TikTok, Instagram, YouTube, websites, or text prompts with zero weekly caps\n"
            f"• 🔥 <b>Detailed macros & scaling:</b> exact calories, protein, fats, and carbs per 100 g and per serving\n"
            f"• 🍟 <b>Smart Air Fryer mode:</b> custom profiles with exact temperature (°C) and cooking time for your air fryer model\n"
            f"• 📁 <b>Unlimited collections:</b> organize your recipes into custom folders synced across the bot and Mini App\n"
            f"• 🛍 <b>City-aware grocery finder:</b> instant search across local supermarkets and Google Maps stores & markets worldwide\n"
            f"• ⚡ <b>Priority AI processing:</b> faster recipe parsing and early access to new Mini App features\n\n"
            f"<b>Choose a plan (Telegram Stars):</b>\n"
            f"• ⭐ 30 days — <b>{PRICE_30_DAYS_STARS} Stars</b>\n"
            f"• 👑 1 year (365 days) — <b>{PRICE_365_DAYS_STARS} Stars</b> <i>(best value)</i>"
        )
    if lang == "ru":
        return (
            f"💎 <b>ЇжLab Премиум — максимум возможностей</b> 🚀\n\n"
            f"{status_line}"
            f"<b>Преимущества подписки:</b>\n"
            f"• ♾️ <b>Безлимитная генерация рецептов:</b> разбор ссылок из Pinterest, TikTok, Instagram, YouTube, сайтов и текстовых запросов без недельных лимитов\n"
            f"• 🔥 <b>Точный расчёт КБЖУ:</b> калории, белки, жиры и углеводы на 100 г и на порцию под ваши цели\n"
            f"• 🍟 <b>Умная адаптация под аэрогриль:</b> индивидуальные профили техники с точной температурой (°C) и временем готовки\n"
            f"• 📁 <b>Безлимитные коллекции:</b> создавайте сколько угодно папок для рецептов с полной синхронизацией в Mini App\n"
            f"• 🛍 <b>Умный список покупок по городу:</b> мгновенный поиск продуктов в Сільпо, АТБ, Varus и на Google Картах по всему миру\n"
            f"• ⚡ <b>Приоритетная скорость ИИ:</b> быстрая обработка сложных ссылок и ранний доступ к новым функциям\n\n"
            f"<b>Тарифы (оплата Telegram Stars):</b>\n"
            f"• ⭐ 30 дней — <b>{PRICE_30_DAYS_STARS} Stars</b>\n"
            f"• 👑 1 год (365 дней) — <b>{PRICE_365_DAYS_STARS} Stars</b> <i>(выгоднее на 28%)</i>"
        )
    return (
        f"💎 <b>ЇжLab Преміум — максимум можливостей</b> 🚀\n\n"
        f"{status_line}"
        f"<b>Переваги підписки:</b>\n"
        f"• ♾️ <b>Безлімітна генерація рецептів:</b> розбір посилань із Pinterest, TikTok, Instagram, YouTube, сайтів та текстових запитів без тижневих лімітів\n"
        f"• 🔥 <b>Точний розрахунок КБЖВ:</b> калорії, білки, жири та вуглеводи на 100 г і на порцію під ваші цілі\n"
        f"• 🍟 <b>Розумна адаптація під аерогриль:</b> індивідуальні профілі техніки з точною температурою (°C) та часом готування\n"
        f"• 📁 <b>Безлімітні колекції:</b> створюйте скільки завгодно папок для рецептів із повною синхронізацією в Mini App\n"
        f"• 🛍 <b>Розумний список покупок по місту:</b> миттєвий пошук продуктів у Сільпо, АТБ, Varus та на Google Картах по всьому світу\n"
        f"• ⚡ <b>Пріоритетна швидкість ШІ:</b> швидка обробка складних посилань і ранній доступ до нових функцій\n\n"
        f"<b>Тарифи (оплата Telegram Stars):</b>\n"
        f"• ⭐ 30 днів — <b>{PRICE_30_DAYS_STARS} Stars</b>\n"
        f"• 👑 1 рік (365 днів) — <b>{PRICE_365_DAYS_STARS} Stars</b> <i>(вигідніше на 28%)</i>"
    )


# ==============================================================================
# Обробники Telegram Bot
# ==============================================================================
@bot.message_handler(commands=["start"])
def handle_start(message: types.Message) -> None:
    user = get_or_create_user(
        message.from_user.id,
        tg_first_name=message.from_user.first_name or "",
        tg_lang=message.from_user.language_code,
    )
    update_user_fields(user["telegram_id"], pending_action=None)
    lang = user["lang"]
    text = {
        "en": f"Welcome to <b>ЇжLab</b>, {user['display_name']}! 🍳\nSend a dish name or paste a recipe video/page link.",
        "ru": f"Добро пожаловать в <b>ЇжLab</b>, {user['display_name']}! 🍳\nНапишите название блюда или вставьте ссылку на видео/рецепт.",
        "uk": f"Вітаємо у <b>ЇжLab</b>, {user['display_name']}! 🍳\nНапишіть назву страви або вставте посилання на відео/рецепт.",
    }[lang]
    bot.send_message(message.chat.id, text, reply_markup=main_menu_keyboard(lang, user["telegram_id"]))


@bot.message_handler(commands=["grant_prem"])
def handle_grant_prem(message: types.Message) -> None:
    if message.from_user.id not in ADMIN_IDS:
        return
    parts = (message.text or "").split()
    if len(parts) < 2 or not parts[1].isdigit():
        bot.send_message(message.chat.id, "Використання: <code>/grant_prem 123456789 365</code>")
        return
    target_id = int(parts[1])
    days = int(parts[2]) if len(parts) >= 3 and parts[2].isdigit() else 365
    updated = activate_premium(target_id, days, 0, f"admin_grant_{int(time.time())}")
    bot.send_message(
        message.chat.id,
        f"✅ Преміум на {days} дн. активовано для <code>{target_id}</code> ({updated['premium_until_iso']}).",
    )


@bot.message_handler(func=lambda m: m.text in (
    "⭐ Улюблені рецепти", "⭐ Favorite recipes", "⭐ Избранные рецепты"
))
def handle_favorites_menu(message: types.Message) -> None:
    user = get_or_create_user(message.from_user.id, message.from_user.first_name or "", message.from_user.language_code)
    lang = user["lang"]
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM recipes WHERE telegram_id = ? AND is_favorite = 1 ORDER BY id DESC LIMIT 15",
            (user["telegram_id"],),
        ).fetchall()
    if not rows:
        empty_msg = {
            "en": "⭐ No favorite recipes yet. Generate a recipe and tap «Save to favorites»!",
            "ru": "⭐ Пока нет избранных рецептов. Сгенерируйте рецепт и нажмите «Добавить в избранное»!",
            "uk": "⭐ Поки що немає улюблених рецептів. Згенеруйте рецепт та натисніть «Додати в улюблене»!",
        }[lang]
        bot.send_message(message.chat.id, empty_msg)
        return
    for r in rows:
        rec = get_recipe_by_uid(r["recipe_uid"])
        if rec:
            bot.send_message(
                message.chat.id,
                format_recipe_message_html(rec, lang),
                reply_markup=recipe_actions_keyboard(rec["recipe_uid"], rec.get("source_url", ""), lang, is_premium=user_has_premium(user)),
                disable_web_page_preview=True,
            )


def build_collections_keyboard(telegram_id: int, lang: str) -> types.InlineKeyboardMarkup:
    cols = get_user_collections(telegram_id, lang=lang)
    unit_lbl = {"en": "rec.", "ru": "рец.", "uk": "рец."}[lang]
    kb = types.InlineKeyboardMarkup()
    for c in cols:
        kb.row(
            types.InlineKeyboardButton(
                f"📂 {c['name']} ({c['count']} {unit_lbl})",
                callback_data=f"colview_{c['id']}",
            )
        )
    create_lbl = {
        "en": "➕ Create new collection",
        "ru": "➕ Создать новую коллекцию",
        "uk": "➕ Створити нову колекцію",
    }[lang]
    kb.row(types.InlineKeyboardButton(create_lbl, callback_data="col_create"))
    return kb


@bot.message_handler(func=lambda m: m.text in (
    "📁 Колекції", "📁 Collections", "📁 Коллекции"
))
def handle_collections_menu(message: types.Message) -> None:
    user = get_or_create_user(message.from_user.id, message.from_user.first_name or "", message.from_user.language_code)
    lang = user["lang"]
    if not user_has_premium(user):
        bot.send_message(message.chat.id, format_premium_required_msg(lang, "Колекції"), reply_markup=premium_keyboard(lang))
        return
    cols = get_user_collections(user["telegram_id"], lang=lang)
    unit_lbl = {"en": "rec.", "ru": "рец.", "uk": "рец."}[lang]
    header_lbl = {
        "en": "📁 <b>Your recipe collections:</b>\nTap a collection to view its recipes or create a new folder:",
        "ru": "📁 <b>Ваши коллекции рецептов:</b>\nНажмите на коллекцию, чтобы открыть рецепты, или создайте новую:",
        "uk": "📁 <b>Ваші колекції рецептів:</b>\nНатисніть на колекцію, щоб відкрити рецепти, або створіть нову:",
    }[lang]
    lines = "\n".join(f"• <b>{c['name']}</b> — {c['count']} {unit_lbl}" for c in cols)
    bot.send_message(
        message.chat.id,
        f"{header_lbl}\n\n{lines}",
        reply_markup=build_collections_keyboard(user["telegram_id"], lang),
    )


def build_airfryers_view(telegram_id: int, lang: str) -> Tuple[str, types.InlineKeyboardMarkup]:
    items = get_user_airfryers(telegram_id)
    kb = types.InlineKeyboardMarkup()
    if not items:
        txt = {
            "en": "🍟 <b>You have no air fryer configured yet.</b>\nAdd your exact model, basket volume (L), and power (W) so recipe adaptations match your device:",
            "ru": "🍟 <b>У вас пока не указан аэрогриль.</b>\nДобавьте вашу модель, объём чаши (л) и мощность (Вт), чтобы адаптация рецептов рассчитывалась точно под ваш прибор:",
            "uk": "🍟 <b>У вас поки не вказано аерогриль.</b>\nДодайте вашу модель, об'єм чаші (л) та потужність (Вт), щоб адаптація рецептів розраховувалася точно під ваш прилад:",
        }[lang]
    else:
        header = {
            "en": "🍟 <b>Your air fryers</b> (✅ — active for recipe adaptation):",
            "ru": "🍟 <b>Ваши аэрогрили</b> (✅ — активный для адаптации рецептов):",
            "uk": "🍟 <b>Ваші аерогрилі</b> (✅ — активний для адаптації рецептів):",
        }[lang]
        lines = []
        for item in items:
            mark = "✅" if item["is_active"] == 1 else "⚪"
            lines.append(
                f"{mark} <b>{html_lib.escape(item['model_name'])}</b> — {item['volume_l']} L, {item['power_w']} W"
            )
            kb.row(
                types.InlineKeyboardButton(
                    f"{mark} {item['model_name'][:24]}",
                    callback_data=f"afact_{item['id']}",
                ),
                types.InlineKeyboardButton("✏️", callback_data=f"afedit_{item['id']}"),
                types.InlineKeyboardButton("🗑", callback_data=f"afdel_{item['id']}"),
            )
        txt = f"{header}\n\n" + "\n".join(lines)

    add_lbl = {
        "en": "➕ Add / Set air fryer",
        "ru": "➕ Добавить аэрогриль",
        "uk": "➕ Додати аерогриль",
    }[lang]
    kb.row(types.InlineKeyboardButton(add_lbl, callback_data="af_add"))
    return txt, kb


@bot.message_handler(func=lambda m: m.text in (
    "🍟 Мої аерогрилі", "🍟 My air fryers", "🍟 Мои аэрогрили"
))
def handle_airfryers_menu(message: types.Message) -> None:
    user = get_or_create_user(message.from_user.id, message.from_user.first_name or "", message.from_user.language_code)
    if not user_has_premium(user):
        bot.send_message(message.chat.id, format_premium_required_msg(user["lang"], "Аерогрилі"), reply_markup=premium_keyboard(user["lang"]))
        return
    txt, kb = build_airfryers_view(user["telegram_id"], user["lang"])
    bot.send_message(message.chat.id, txt, reply_markup=kb)


@bot.message_handler(func=lambda m: m.text in (
    "👤 Профіль / Ім'я / Місто", "👤 Профіль / Місто",
    "👤 Profile / Name / City", "👤 Профиль / Имя / Город"
))
def handle_profile_menu(message: types.Message) -> None:
    user = get_or_create_user(message.from_user.id, message.from_user.first_name or "", message.from_user.language_code)
    update_user_fields(user["telegram_id"], pending_action=None)
    bot.send_message(
        message.chat.id,
        format_profile_text(user),
        reply_markup=profile_edit_keyboard(user["lang"]),
    )


@bot.message_handler(func=lambda m: m.text in (
    "💎 ЇжLab Преміум", "💎 ЇжLab Premium", "💎 ЇжLab Премиум"
))
def handle_premium_menu(message: types.Message) -> None:
    user = get_or_create_user(message.from_user.id, message.from_user.first_name or "", message.from_user.language_code)
    bot.send_message(
        message.chat.id,
        format_premium_text(user),
        reply_markup=premium_keyboard(user["lang"]),
    )


@bot.message_handler(func=lambda m: m.text in (
    "🌐 Мова / Language", "🌐 Language / Мова", "🌐 Язык / Language"
))
def handle_language_menu(message: types.Message) -> None:
    user = get_or_create_user(message.from_user.id, message.from_user.first_name or "", message.from_user.language_code)
    prompt = {
        "en": f"Current language: <b>{LANG_LABELS[user['lang']]}</b>. Choose a language (syncs with Mini App):",
        "ru": f"Текущий язык: <b>{LANG_LABELS[user['lang']]}</b>. Выберите язык (синхронизируется с Mini App):",
        "uk": f"Поточна мова: <b>{LANG_LABELS[user['lang']]}</b>. Оберіть мову (синхронізується з Mini App):",
    }[user["lang"]]
    bot.send_message(message.chat.id, prompt, reply_markup=language_keyboard())


@bot.message_handler(func=lambda m: m.text in ("ℹ️ Допомога", "ℹ️ Help", "ℹ️ Помощь"))
def handle_help_menu(message: types.Message) -> None:
    user = get_or_create_user(message.from_user.id, message.from_user.first_name or "", message.from_user.language_code)
    lang = user["lang"]
    fact = get_random_culinary_fact(lang)
    help_text = {
        "en": (
            "ℹ️ <b>ЇжLab — Complete User Guide</b>\n\n"
            "<b>1. Recipes from text or links</b>\n"
            "• Send any dish name (e.g. <i>«Creamy salmon pasta»</i>) or a list of ingredients in your fridge.\n"
            "• Paste a link from <b>Pinterest, TikTok, Instagram, YouTube, or any recipe site</b> — the bot extracts ingredients, step-by-step instructions, and calculates calories & macros per 100 g and per serving.\n\n"
            "<b>2. Air Fryer Adaptation</b>\n"
            "• Tap <b>🍟 Adapt for air fryer</b> under any recipe to get exact temperature (°C), cooking time, and flipping tips tailored to your air fryer profile.\n\n"
            "<b>3. Favorites & Custom Collections</b>\n"
            "• Save recipes to <b>⭐ Favorites</b> or organize them into custom <b>📁 Collections</b> (e.g. Breakfast, Dinner, Healthy). Everything syncs with the Mini App.\n\n"
            "<b>4. Smart City Shopping List</b>\n"
            "• Set your <b>City</b> in Profile (Ukraine or anywhere in the world).\n"
            "• In Ukraine, each ingredient links directly to <b>Сільпо, VARUS, АТБ, and Google Maps</b>.\n"
            "• Abroad (e.g. New York, Warsaw), it opens <b>Google Maps</b> with nearby supermarkets and farmers markets.\n\n"
            "<b>5. Mini App (📱 ЇжLab App)</b>\n"
            "• Open the visual app to browse recipes, manage collections, search nearby stores, and sync profile settings.\n\n"
            f"💡 <b>Culinary Tip of the Moment:</b>\n<i>{fact}</i>"
        ),
        "ru": (
            "ℹ️ <b>ЇжLab — подробная инструкция</b>\n\n"
            "<b>1. Рецепты по названию, продуктам или ссылке</b>\n"
            "• Напишите название блюда (например: <i>«Курица терияки с рисом»</i>) или перечислите продукты, которые есть дома.\n"
            "• Вставьте ссылку из <b>Pinterest, TikTok, Instagram, YouTube или кулинарного сайта</b> — бот извлечёт ингредиенты, пошаговый рецепт и рассчитает КБЖУ на 100 г и на порцию.\n\n"
            "<b>2. Адаптация под аэрогриль</b>\n"
            "• Нажмите <b>🍟 Оптимизировать для аэрогриля</b> под любым рецептом — получите точную температуру (°C), время и советы для вашей модели.\n\n"
            "<b>3. Избранное и свои коллекции</b>\n"
            "• Сохраняйте блюда в <b>⭐ Избранное</b> или раскладывайте по папкам в <b>📁 Коллекциях</b> (Завтраки, ПП, Ужин). Всё синхронизируется с Mini App.\n\n"
            "<b>4. Умный список покупок по вашему городу</b>\n"
            "• Укажите свой <b>Город</b> в Профиле (Украина или любой город мира).\n"
            "• Для Украины каждый продукт открывается в <b>Сільпо, VARUS, АТБ и на Google Картах</b>.\n"
            "• За рубежом (например, New York, Варшава) автоматически подбираются <b>Google Карты</b> с ближайшими супермаркетами и рынками.\n\n"
            "<b>5. Визуальный Mini App (📱 ЇжLab App)</b>\n"
            "• Удобный интерфейс с карточками рецептов, коллекциями, поиском магазинов рядом и настройками профиля.\n\n"
            f"💡 <b>Кулинарный факт дня:</b>\n<i>{fact}</i>"
        ),
        "uk": (
            "ℹ️ <b>ЇжLab — детальна інструкція</b>\n\n"
            "<b>1. Рецепти за назвою, продуктами або посиланням</b>\n"
            "• Напишіть назву страви (наприклад: <i>«Курка теріякі з рисом»</i>) або перелічіть продукти, які є вдома.\n"
            "• Вставте посилання з <b>Pinterest, TikTok, Instagram, YouTube або кулінарного сайту</b> — бот витягне інгредієнти, покроковий рецепт та розрахує КБЖВ на 100 г і на порцію.\n\n"
            "<b>2. Адаптація під аерогриль</b>\n"
            "• Натисніть <b>🍟 Оптимізувати для аерогрилю</b> під будь-яким рецептом — отримайте точну температуру (°C), час і поради для вашої моделі.\n\n"
            "<b>3. Улюблене та власні колекції</b>\n"
            "• Зберігайте страви в <b>⭐ Улюблене</b> або розкладайте по папках у <b>📁 Колекціях</b> (Сніданки, ПП, Вечеря). Усе синхронізується з Mini App.\n\n"
            "<b>4. Розумний список покупок по вашому місту</b>\n"
            "• Вкажіть своє <b>Місто</b> у Профілі (Україна або будь-яке місто світу).\n"
            "• Для України кожен продукт відкривається в <b>Сільпо, VARUS, АТБ та на Google Картах</b>.\n"
            "• За кордоном (наприклад, New York, Варшава) автоматично підбираються <b>Google Карти</b> з найближчими супермаркетами та ринками.\n\n"
            "<b>5. Візуальний Mini App (📱 ЇжLab App)</b>\n"
            "• Зручний інтерфейс із картками рецептів, колекціями, пошуком магазинів поруч та налаштуваннями профілю.\n\n"
            f"💡 <b>Кулінарний факт дня:</b>\n<i>{fact}</i>"
        ),
    }[lang]
    bot.send_message(message.chat.id, help_text, reply_markup=main_menu_keyboard(lang, user["telegram_id"]))


# ==============================================================================
# Callback-обробники кнопок під рецептом і в профілі
# ==============================================================================
@bot.callback_query_handler(func=lambda c: c.data == "af_add" or c.data.startswith(("afact_", "afedit_", "afdel_")))
def handle_airfryer_callbacks(call: types.CallbackQuery) -> None:
    user = get_or_create_user(call.from_user.id, call.from_user.first_name or "", call.from_user.language_code)
    lang = user["lang"]
    uid = user["telegram_id"]
    if not user_has_premium(user):
        bot.answer_callback_query(call.id, "Premium", show_alert=False)
        bot.send_message(call.message.chat.id, format_premium_required_msg(lang, "Аерогрилі"), reply_markup=premium_keyboard(lang))
        return

    if call.data == "af_add":
        update_user_fields(uid, pending_action="awaiting_airfryer_add")
        bot.answer_callback_query(call.id)
        prompt = {
            "en": "🍟 Enter your air fryer in format:\n<code>Model | Volume L | Power W</code>\nExample: <code>Cosori Dual Blaze | 6.4 | 1750</code>",
            "ru": "🍟 Введите ваш аэрогриль в формате:\n<code>Модель | Объём л | Мощность Вт</code>\nПример: <code>Cosori Dual Blaze | 6.4 | 1750</code>",
            "uk": "🍟 Введіть ваш аерогриль у форматі:\n<code>Модель | Об'єм л | Потужність Вт</code>\nПриклад: <code>Cosori Dual Blaze | 6.4 | 1750</code>",
        }[lang]
        bot.send_message(call.message.chat.id, prompt)
        return

    if call.data.startswith("afact_"):
        af_id = int(call.data.replace("afact_", "", 1))
        set_active_airfryer(uid, af_id)
        txt, kb = build_airfryers_view(uid, lang)
        bot.answer_callback_query(call.id, "✅")
        try:
            bot.edit_message_text(txt, call.message.chat.id, call.message.message_id, reply_markup=kb)
        except Exception:
            bot.send_message(call.message.chat.id, txt, reply_markup=kb)
        return

    if call.data.startswith("afedit_"):
        af_id = int(call.data.replace("afedit_", "", 1))
        update_user_fields(uid, pending_action=f"awaiting_airfryer_edit:{af_id}")
        bot.answer_callback_query(call.id)
        prompt = {
            "en": "✏️ Enter updated air fryer details:\n<code>Model | Volume L | Power W</code>\nExample: <code>Xiaomi Smart Air Fryer | 4.5 | 1500</code>",
            "ru": "✏️ Введите обновлённые параметры аэрогриля:\n<code>Модель | Объём л | Мощность Вт</code>\nПример: <code>Xiaomi Smart Air Fryer | 4.5 | 1500</code>",
            "uk": "✏️ Введіть оновлені параметри аерогрилю:\n<code>Модель | Об'єм л | Потужність Вт</code>\nПриклад: <code>Xiaomi Smart Air Fryer | 4.5 | 1500</code>",
        }[lang]
        bot.send_message(call.message.chat.id, prompt)
        return

    if call.data.startswith("afdel_"):
        af_id = int(call.data.replace("afdel_", "", 1))
        delete_user_airfryer(uid, af_id)
        txt, kb = build_airfryers_view(uid, lang)
        bot.answer_callback_query(call.id, "🗑")
        try:
            bot.edit_message_text(txt, call.message.chat.id, call.message.message_id, reply_markup=kb)
        except Exception:
            bot.send_message(call.message.chat.id, txt, reply_markup=kb)
        return


@bot.callback_query_handler(func=lambda c: c.data == "col_create" or c.data.startswith(("colview_", "colpick_", "colset_", "colren_", "coldel_", "colrm_")))
def handle_collection_callbacks(call: types.CallbackQuery) -> None:
    user = get_or_create_user(call.from_user.id, call.from_user.first_name or "", call.from_user.language_code)
    lang = user["lang"]
    uid = user["telegram_id"]
    if not user_has_premium(user):
        bot.answer_callback_query(call.id, "Premium", show_alert=False)
        bot.send_message(call.message.chat.id, format_premium_required_msg(lang, "Колекції"), reply_markup=premium_keyboard(lang))
        return

    if call.data == "col_create":
        update_user_fields(uid, pending_action="awaiting_collection_name")
        bot.answer_callback_query(call.id)
        msg = {
            "en": "📁 Enter a name for your new collection (e.g., <i>Breakfast</i>, <i>Air Fryer</i>, <i>Healthy</i>):",
            "ru": "📁 Введите название новой коллекции (например: <i>Завтраки</i>, <i>ПП</i>, <i>Для аэрогриля</i>):",
            "uk": "📁 Введіть назву нової колекції (наприклад: <i>Сніданки</i>, <i>ПП</i>, <i>Для аерогрилю</i>):",
        }[lang]
        bot.send_message(call.message.chat.id, msg)
        return

    if call.data.startswith("colren_"):
        col_id_str = call.data.replace("colren_", "", 1)
        if col_id_str.isdigit():
            update_user_fields(uid, pending_action=f"awaiting_collection_rename:{col_id_str}")
            bot.answer_callback_query(call.id)
            msg = {
                "en": "✏️ Enter the new name for this collection:",
                "ru": "✏️ Введите новое название для этой коллекции:",
                "uk": "✏️ Введіть нову назву для цієї колекції:",
            }[lang]
            bot.send_message(call.message.chat.id, msg)
        return

    if call.data.startswith("coldel_"):
        col_id_str = call.data.replace("coldel_", "", 1)
        if col_id_str.isdigit():
            delete_user_collection(uid, int(col_id_str))
        done_msg = {
            "en": "🗑 Collection deleted (recipes kept in your main history).",
            "ru": "🗑 Коллекция удалена (рецепты остались в общей истории).",
            "uk": "🗑 Колекцію видалено (рецепти залишилися в загальній історії).",
        }[lang]
        bot.answer_callback_query(call.id, "🗑")
        bot.send_message(call.message.chat.id, done_msg, reply_markup=build_collections_keyboard(uid, lang))
        return

    if call.data.startswith("colrm_"):
        recipe_uid = call.data.replace("colrm_", "", 1)
        remove_recipe_from_collection(uid, recipe_uid)
        done_msg = {
            "en": "✅ Recipe removed from collection.",
            "ru": "✅ Рецепт убран из коллекции.",
            "uk": "✅ Рецепт прибрано з колекції.",
        }[lang]
        bot.answer_callback_query(call.id, done_msg)
        try:
            bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
        except Exception:
            pass
        bot.send_message(call.message.chat.id, done_msg)
        return

    if call.data.startswith("colview_"):
        col_id_str = call.data.replace("colview_", "", 1)
        if not col_id_str.isdigit():
            bot.answer_callback_query(call.id)
            return
        col_id = int(col_id_str)
        with get_conn() as conn:
            col_row = conn.execute(
                "SELECT name FROM user_collections WHERE id = ? AND telegram_id = ?",
                (col_id, uid),
            ).fetchone()
            if not col_row:
                bot.answer_callback_query(call.id, "Not found")
                return
            col_name = col_row["name"]
            rec_rows = conn.execute(
                "SELECT recipe_uid FROM recipes WHERE telegram_id = ? AND LOWER(TRIM(collection_name)) = LOWER(TRIM(?)) ORDER BY id DESC LIMIT 15",
                (uid, col_name),
            ).fetchall()

        bot.answer_callback_query(call.id)
        manage_kb = types.InlineKeyboardMarkup()
        manage_kb.row(
            types.InlineKeyboardButton(
                {"en": "✏️ Rename", "ru": "✏️ Переименовать", "uk": "✏️ Перейменувати"}[lang],
                callback_data=f"colren_{col_id}",
            ),
            types.InlineKeyboardButton(
                {"en": "🗑 Delete folder", "ru": "🗑 Удалить папку", "uk": "🗑 Видалити папку"}[lang],
                callback_data=f"coldel_{col_id}",
            ),
        )

        if not rec_rows:
            empty_msg = {
                "en": f"📂 Collection <b>{html_lib.escape(col_name)}</b> is empty so far. Tap «📁 To collection» under any recipe to add it here!",
                "ru": f"📂 Коллекция <b>{html_lib.escape(col_name)}</b> пока пуста. Нажмите «📁 В коллекцию» под любым рецептом, чтобы добавить его сюда!",
                "uk": f"📂 Колекція <b>{html_lib.escape(col_name)}</b> поки порожня. Натисніть «📁 У колекцію» під будь-яким рецептом, щоб додати його сюди!",
            }[lang]
            bot.send_message(call.message.chat.id, empty_msg, reply_markup=manage_kb)
            return

        title_msg = {
            "en": f"📂 <b>Collection: {html_lib.escape(col_name)}</b> ({len(rec_rows)} rec.)",
            "ru": f"📂 <b>Коллекция: {html_lib.escape(col_name)}</b> ({len(rec_rows)} рец.)",
            "uk": f"📂 <b>Колекція: {html_lib.escape(col_name)}</b> ({len(rec_rows)} рец.)",
        }[lang]
        bot.send_message(call.message.chat.id, title_msg, reply_markup=manage_kb)
        for rr in rec_rows:
            rec = get_recipe_by_uid(rr["recipe_uid"])
            if rec:
                bot.send_message(
                    call.message.chat.id,
                    format_recipe_message_html(rec, lang),
                    reply_markup=recipe_actions_keyboard(
                        rec["recipe_uid"],
                        rec.get("source_url", ""),
                        lang,
                        in_collection=True,
                        is_premium=user_has_premium(user),
                    ),
                    disable_web_page_preview=True,
                )
        return

    if call.data.startswith("colpick_"):
        recipe_uid = call.data.replace("colpick_", "", 1)
        cols = get_user_collections(uid, lang=lang)
        kb = types.InlineKeyboardMarkup()
        for c in cols:
            kb.row(
                types.InlineKeyboardButton(
                    f"📁 {c['name']}",
                    callback_data=f"colset_{c['id']}_{recipe_uid}",
                )
            )
        kb.row(
            types.InlineKeyboardButton(
                {"en": "❌ Remove from collection", "ru": "❌ Убрать из коллекции", "uk": "❌ Прибрати з колекції"}[lang],
                callback_data=f"colrm_{recipe_uid}",
            )
        )
        new_btn = {
            "en": "➕ Create new collection",
            "ru": "➕ Создать новую коллекцию",
            "uk": "➕ Створити нову колекцію",
        }[lang]
        kb.row(types.InlineKeyboardButton(new_btn, callback_data="col_create"))
        bot.answer_callback_query(call.id)
        ask_txt = {
            "en": "📁 Choose a collection for this recipe:",
            "ru": "📁 Выберите коллекцию для этого рецепта:",
            "uk": "📁 Оберіть колекцію для цього рецепта:",
        }[lang]
        bot.send_message(call.message.chat.id, ask_txt, reply_markup=kb)
        return

    if call.data.startswith("colset_"):
        rest = call.data.replace("colset_", "", 1)
        parts = rest.split("_", 1)
        if len(parts) != 2 or not parts[0].isdigit():
            bot.answer_callback_query(call.id)
            return
        col_id = int(parts[0])
        recipe_uid = parts[1]
        with get_conn() as conn:
            col_row = conn.execute(
                "SELECT name FROM user_collections WHERE id = ? AND telegram_id = ?",
                (col_id, uid),
            ).fetchone()
        if not col_row:
            bot.answer_callback_query(call.id, "Collection not found")
            return
        col_name = col_row["name"]
        assign_recipe_to_collection(uid, recipe_uid, col_name)
        done_txt = {
            "en": f"✅ Added to collection «{col_name}»!",
            "ru": f"✅ Добавлено в коллекцию «{col_name}»!",
            "uk": f"✅ Додано до колекції «{col_name}»!",
        }[lang]
        bot.answer_callback_query(call.id, done_txt)
        bot.send_message(call.message.chat.id, f"📁 <b>{html_lib.escape(done_txt)}</b>")


@bot.callback_query_handler(func=lambda c: c.data.startswith(("fav_", "shop_", "air_")))
def handle_recipe_callbacks(call: types.CallbackQuery) -> None:
    user = get_or_create_user(call.from_user.id, call.from_user.first_name or "", call.from_user.language_code)
    lang = user["lang"]
    uid = user["telegram_id"]
    action, recipe_uid = call.data.split("_", 1)
    recipe = get_recipe_by_uid(recipe_uid)
    if not recipe:
        not_found = {"en": "Recipe not found", "ru": "Рецепт не найден", "uk": "Рецепт не знайдено"}[lang]
        bot.answer_callback_query(call.id, not_found)
        return

    if action == "fav":
        with get_conn() as conn:
            conn.execute("UPDATE recipes SET is_favorite = 1 WHERE recipe_uid = ?", (recipe_uid,))
            conn.commit()
        saved_lbl = {
            "en": "⭐ Saved to favorites!",
            "ru": "⭐ Добавлено в избранное!",
            "uk": "⭐ Додано в улюблене!",
        }[lang]
        bot.answer_callback_query(call.id, saved_lbl)
        return

    if action == "air":
        if not user_has_premium(user):
            bot.answer_callback_query(call.id)
            bot.send_message(call.message.chat.id, format_premium_required_msg(lang, "Аерогриль"), reply_markup=premium_keyboard(lang))
            return
        active_af = get_active_airfryer(uid)
        bot.answer_callback_query(
            call.id,
            {"en": "⏳ Calculating for your air fryer...", "ru": "⏳ Рассчитываю под ваш аэрогриль...", "uk": "⏳ Розраховую під ваш аерогриль..."}[lang],
        )
        try:
            tip = adapt_recipe_for_airfryer(recipe, active_af, lang=lang)
            update_recipe_airfryer_tip(recipe_uid, tip)
        except Exception:
            tip = recipe.get("airfryer_tip") or {
                "en": "190°C for 12–15 minutes.",
                "ru": "190°C на 12–15 минут.",
                "uk": "190°C на 12–15 хвилин.",
            }[lang]

        af_label = (
            f" ({html_lib.escape(active_af['model_name'])}, {active_af['volume_l']} L, {active_af['power_w']} W)"
            if active_af else ""
        )
        msg = {
            "en": f"🍟 <b>Air Fryer Adaptation — {html_lib.escape(recipe['title'])}</b>{af_label}:\n\n{tip}",
            "ru": f"🍟 <b>Адаптация для аэрогриля — {html_lib.escape(recipe['title'])}</b>{af_label}:\n\n{tip}",
            "uk": f"🍟 <b>Адаптація для аерогрилю — {html_lib.escape(recipe['title'])}</b>{af_label}:\n\n{tip}",
        }[lang]
        kb = types.InlineKeyboardMarkup()
        kb.row(
            types.InlineKeyboardButton(
                {"en": "⚙️ Change air fryer", "ru": "⚙️ Сменить аэрогриль", "uk": "⚙️ Змінити аерогриль"}[lang],
                callback_data="af_add",
            )
        )
        bot.send_message(call.message.chat.id, msg, reply_markup=kb)
        return

    if action == "shop":
        if not user_has_premium(user):
            bot.answer_callback_query(call.id)
            bot.send_message(call.message.chat.id, format_premium_required_msg(lang, "Список покупок"), reply_markup=premium_keyboard(lang))
            return
        city = user["city"]
        ings = recipe.get("ingredients", [])
        item_blocks = []
        for ing in ings:
            name = ing.get("name", "")
            amount = ing.get("amount", "")
            links_html = format_ingredient_store_links_html(name, city, lang=lang)
            amt_part = f" — {amount}" if amount else ""
            item_blocks.append(f"◻️ {name}{amt_part}\n{links_html}")

        city_stores_data = build_city_stores(city, lang=lang)
        general_links = " · ".join(
            f'<a href="{st["url"]}">{st["name"]}</a>' for st in city_stores_data["stores"]
        )

        if lang == "en":
            header = f"🛍 <b>Shopping List — {recipe['title']} ({recipe['servings']} serv.):</b>\n📍 City: <b>{city}</b>\n\n"
            footer = f"\n\n🔎 <b>Quick store & map search in {city}:</b>\n• {general_links}"
        elif lang == "ru":
            header = f"🛍 <b>Список покупок — {recipe['title']} ({recipe['servings']} порц.):</b>\n📍 Город: <b>{city}</b>\n\n"
            footer = f"\n\n🔎 <b>Быстрый поиск магазинов и рынков ({city}):</b>\n• {general_links}"
        else:
            header = f"🛍 <b>Список покупок — {recipe['title']} ({recipe['servings']} порц.):</b>\n📍 Місто: <b>{city}</b>\n\n"
            footer = f"\n\n🔎 <b>Швидкий пошук магазинів і ринків ({city}):</b>\n• {general_links}"

        bot.answer_callback_query(call.id)
        bot.send_message(
            call.message.chat.id,
            header + "\n".join(item_blocks) + footer,
            disable_web_page_preview=True,
        )


@bot.callback_query_handler(func=lambda c: c.data in ("edit_name", "edit_city", "cancel_edit"))
def handle_profile_callbacks(call: types.CallbackQuery) -> None:
    user = get_or_create_user(call.from_user.id, call.from_user.first_name or "", call.from_user.language_code)
    lang = user["lang"]
    if call.data == "cancel_edit":
        update_user_fields(user["telegram_id"], pending_action=None)
        bot.answer_callback_query(call.id)
        cancel_msg = {"en": "✅ Cancelled.", "ru": "✅ Отменено.", "uk": "✅ Скасовано."}[lang]
        bot.send_message(call.message.chat.id, cancel_msg)
        return

    if call.data == "edit_name":
        update_user_fields(user["telegram_id"], pending_action="awaiting_name")
        msg = {
            "en": "✍️ Send your new <b>Name</b>:",
            "ru": "✍️ Отправьте новое <b>Имя</b>:",
            "uk": "✍️ Надішліть нове <b>Ім'я</b>:",
        }[lang]
    else:
        update_user_fields(user["telegram_id"], pending_action="awaiting_city")
        msg = {
            "en": "🏙 Send your new <b>City</b> (e.g., Kyiv, New York, Warsaw):",
            "ru": "🏙 Отправьте новый <b>Город</b> (например: Киев, New York, Варшава):",
            "uk": "🏙 Надішліть нову назву <b>Міста</b> (наприклад: Київ, New York, Варшава):",
        }[lang]

    bot.answer_callback_query(call.id)
    bot.send_message(call.message.chat.id, msg)


@bot.callback_query_handler(func=lambda c: c.data.startswith("set_lang_"))
def handle_set_lang_callback(call: types.CallbackQuery) -> None:
    chosen = normalize_lang(call.data.replace("set_lang_", "", 1))
    uid = call.from_user.id
    update_user_fields(uid, lang=chosen)
    bot.answer_callback_query(call.id, text="OK")
    done_text = {
        "en": f"✅ Language updated to <b>{LANG_LABELS['en']}</b> and synced with Mini App.",
        "ru": f"✅ Язык обновлён на <b>{LANG_LABELS['ru']}</b> и синхронизирован с Mini App.",
        "uk": f"✅ Мову оновлено на <b>{LANG_LABELS['uk']}</b> та синхронізовано з Mini App.",
    }[chosen]
    bot.send_message(call.message.chat.id, done_text, reply_markup=main_menu_keyboard(chosen, uid))


def send_stars_invoice(chat_id: int, telegram_id: int, days: int, stars_price: int, lang: str) -> None:
    if lang == "en":
        title = f"ЇжLab Premium ({days} days)"
        desc = f"Unlimited recipes, air fryer profiles, city map grocery finder & Mini App sync for {days} days."
        label = f"ЇжLab Premium ({days}d)"
    elif lang == "ru":
        title = f"ЇжLab Премиум ({days} дней)"
        desc = f"Безлимитные рецепты, профили аэрогрилей, поиск магазинов и рынков на карте города и синхронизация с Mini App на {days} дней."
        label = f"ЇжLab Премиум ({days}д)"
    else:
        title = f"ЇжLab Преміум ({days} днів)"
        desc = f"Безлімітні рецепти, профілі аерогрилів, пошук магазинів і ринків на карті міста та синхронізація з Mini App на {days} днів."
        label = f"ЇжLab Преміум ({days}д)"

    payload = json.dumps({"telegram_id": telegram_id, "days": days, "stars": stars_price})
    bot.send_invoice(
        chat_id=chat_id,
        title=title,
        description=desc,
        invoice_payload=payload,
        provider_token="",
        currency="XTR",
        prices=[types.LabeledPrice(label=label, amount=stars_price)],
    )


@bot.callback_query_handler(func=lambda c: c.data in ("buy_prem_30", "buy_prem_365"))
def handle_buy_prem_callback(call: types.CallbackQuery) -> None:
    user = get_or_create_user(call.from_user.id, call.from_user.first_name or "", call.from_user.language_code)
    bot.answer_callback_query(call.id)
    if call.data == "buy_prem_365":
        send_stars_invoice(call.message.chat.id, user["telegram_id"], 365, PRICE_365_DAYS_STARS, user["lang"])
    else:
        send_stars_invoice(call.message.chat.id, user["telegram_id"], 30, PRICE_30_DAYS_STARS, user["lang"])


@bot.pre_checkout_query_handler(func=lambda query: True)
def handle_pre_checkout(pre_checkout_query: types.PreCheckoutQuery) -> None:
    bot.answer_pre_checkout_query(pre_checkout_query.id, ok=True)


@bot.message_handler(content_types=["successful_payment"])
def handle_successful_payment(message: types.Message) -> None:
    sp = message.successful_payment
    try:
        payload = json.loads(sp.invoice_payload or "{}")
    except json.JSONDecodeError:
        payload = {}

    days = int(payload.get("days") or (365 if sp.total_amount >= PRICE_365_DAYS_STARS else 30))
    user = activate_premium(
        telegram_id=message.from_user.id,
        days=days,
        stars_amount=int(sp.total_amount),
        charge_id=sp.telegram_payment_charge_id,
    )
    lang = user["lang"]
    text = {
        "en": f"🎉 <b>ЇжLab Premium activated for {days} days!</b> Active until <b>{user['premium_until_iso']}</b>.",
        "ru": f"🎉 <b>ЇжLab Премиум активирован на {days} дней!</b> Активен до <b>{user['premium_until_iso']}</b>.",
        "uk": f"🎉 <b>ЇжLab Преміум активовано на {days} днів!</b> Діє до <b>{user['premium_until_iso']}</b>.",
    }[lang]
    bot.send_message(message.chat.id, text, reply_markup=main_menu_keyboard(lang, user["telegram_id"]))


@bot.message_handler(func=lambda m: bool(m.text) and not m.text.startswith("/"))
def handle_pending_input_or_recipe(message: types.Message) -> None:
    user = get_or_create_user(message.from_user.id, message.from_user.first_name or "", message.from_user.language_code)
    pending = user.get("pending_action")
    text_val = (message.text or "").strip()
    lang = user["lang"]

    if pending == "awaiting_name":
        clean_name = text_val[:60].strip()
        if not clean_name:
            err = {"en": "❌ Name cannot be empty.", "ru": "❌ Имя не может быть пустым.", "uk": "❌ Ім'я не може бути порожнім."}[lang]
            bot.send_message(message.chat.id, err)
            return
        updated = update_user_fields(user["telegram_id"], custom_name=clean_name, pending_action=None)
        reply = {
            "en": f"✅ Name updated: <b>{updated['display_name']}</b>",
            "ru": f"✅ Имя обновлено: <b>{updated['display_name']}</b>",
            "uk": f"✅ Ім'я оновлено: <b>{updated['display_name']}</b>",
        }[lang]
        bot.send_message(message.chat.id, reply, reply_markup=main_menu_keyboard(lang, user["telegram_id"]))
        return

    if pending == "awaiting_city":
        clean_city = text_val[:80].strip()
        if not clean_city:
            err = {"en": "❌ City cannot be empty.", "ru": "❌ Город не может быть пустым.", "uk": "❌ Назва міста не може бути порожньою."}[lang]
            bot.send_message(message.chat.id, err)
            return
        updated = update_user_fields(user["telegram_id"], city=clean_city, pending_action=None)
        reply = {
            "en": f"✅ City updated: <b>{updated['city']}</b>",
            "ru": f"✅ Город обновлён: <b>{updated['city']}</b>",
            "uk": f"✅ Місто оновлено: <b>{updated['city']}</b>",
        }[lang]
        bot.send_message(message.chat.id, reply, reply_markup=main_menu_keyboard(lang, user["telegram_id"]))
        return

    if pending == "awaiting_collection_name":
        if not user_has_premium(user):
            update_user_fields(user["telegram_id"], pending_action=None)
            bot.send_message(message.chat.id, format_premium_required_msg(lang, "Колекції"), reply_markup=premium_keyboard(lang))
            return
        created_col = create_user_collection(user["telegram_id"], text_val)
        if not created_col:
            err = {
                "en": "❌ Collection name cannot be empty.",
                "ru": "❌ Название коллекции не может быть пустым.",
                "uk": "❌ Назва колекції не може бути порожньою.",
            }[lang]
            bot.send_message(message.chat.id, err)
            return
        update_user_fields(user["telegram_id"], pending_action=None)
        reply = {
            "en": f"✅ Collection <b>«{html_lib.escape(created_col)}»</b> created and synced with Mini App!",
            "ru": f"✅ Коллекция <b>«{html_lib.escape(created_col)}»</b> создана и синхронизирована с Mini App!",
            "uk": f"✅ Колекцію <b>«{html_lib.escape(created_col)}»</b> створено та синхронізовано з Mini App!",
        }[lang]
        bot.send_message(
            message.chat.id,
            reply,
            reply_markup=build_collections_keyboard(user["telegram_id"], lang),
        )
        return

    if pending and pending.startswith("awaiting_collection_rename:"):
        col_id_str = pending.split(":", 1)[1]
        if col_id_str.isdigit() and rename_user_collection(user["telegram_id"], int(col_id_str), text_val):
            update_user_fields(user["telegram_id"], pending_action=None)
            reply = {
                "en": f"✅ Collection renamed to <b>«{html_lib.escape(text_val[:60])}»</b>!",
                "ru": f"✅ Коллекция переименована в <b>«{html_lib.escape(text_val[:60])}»</b>!",
                "uk": f"✅ Колекцію перейменовано на <b>«{html_lib.escape(text_val[:60])}»</b>!",
            }[lang]
            bot.send_message(
                message.chat.id,
                reply,
                reply_markup=build_collections_keyboard(user["telegram_id"], lang),
            )
        else:
            err = {
                "en": "❌ Could not rename collection. Enter a non-empty name:",
                "ru": "❌ Не удалось переименовать. Введите непустое название:",
                "uk": "❌ Не вдалося перейменувати. Введіть непорожню назву:",
            }[lang]
            bot.send_message(message.chat.id, err)
        return

    if pending == "awaiting_airfryer_add" or (pending and pending.startswith("awaiting_airfryer_edit:")):
        if not user_has_premium(user):
            update_user_fields(user["telegram_id"], pending_action=None)
            bot.send_message(message.chat.id, format_premium_required_msg(lang, "Аерогрилі"), reply_markup=premium_keyboard(lang))
            return
        parsed_af = parse_airfryer_input(text_val)
        if not parsed_af:
            err = {
                "en": "❌ Could not recognize parameters. Use format: <code>Model | Volume L | Power W</code>",
                "ru": "❌ Не удалось распознать параметры. Формат: <code>Модель | Объём л | Мощность Вт</code>",
                "uk": "❌ Не вдалося розпізнати параметри. Формат: <code>Модель | Об'єм л | Потужність Вт</code>",
            }[lang]
            bot.send_message(message.chat.id, err)
            return
        af_id = int(pending.split(":", 1)[1]) if pending.startswith("awaiting_airfryer_edit:") else None
        add_or_update_airfryer(user["telegram_id"], parsed_af[0], parsed_af[1], parsed_af[2], af_id=af_id)
        update_user_fields(user["telegram_id"], pending_action=None)
        txt, kb = build_airfryers_view(user["telegram_id"], lang)
        bot.send_message(message.chat.id, txt, reply_markup=kb)
        return

    fact = get_random_culinary_fact(lang)
    wait_msg = {
        "en": f"⏳ Generating recipe & macros...\n\n💡 <b>Did you know?</b>\n<i>{fact}</i>",
        "ru": f"⏳ Генерирую рецепт и расчёт КБЖУ...\n\n💡 <b>Знаете ли вы?</b>\n<i>{fact}</i>",
        "uk": f"⏳ Генерую рецепт та розрахунок КБЖВ...\n\n💡 <b>Чи знали ви?</b>\n<i>{fact}</i>",
    }[lang]
    bot.send_message(message.chat.id, wait_msg, reply_markup=main_menu_keyboard(lang, user["telegram_id"]))

    try:
        recipe = generate_recipe_structured(text_val, lang=lang, active_af=get_active_airfryer(user['telegram_id']))
    except Exception as exc:
        bot.send_message(message.chat.id, format_generation_error(exc, lang))
        return

    recipe_uid = save_recipe_for_user(user["telegram_id"], recipe, is_favorite=0)
    bot.send_message(
        message.chat.id,
        format_recipe_message_html(recipe, lang),
        reply_markup=recipe_actions_keyboard(recipe_uid, recipe.get("source_url", ""), lang, is_premium=user_has_premium(user)),
        disable_web_page_preview=True,
    )


# ==============================================================================
# Вбудований Mini App HTML + API (повна локалізація UA / EN / RU)
# ==============================================================================
MINI_APP_HTML = """<!DOCTYPE html>
<html lang="uk">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no" />
  <title>ЇжLab</title>
  <script src="https://telegram.org/js/telegram-web-app.js"></script>
  <style>
    * { box-sizing: border-box; }
    body {
      margin: 0;
      padding: 14px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: #f6f2ec;
      color: #1c2026;
    }
    .top-bar {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      margin-bottom: 12px;
      flex-wrap: wrap;
    }
    .brand { font-size: 20px; font-weight: 800; }
    .lang-group { display: flex; gap: 6px; }
    .tabs {
      display: grid;
      grid-template-columns: repeat(4, 1fr);
      gap: 6px;
      margin-bottom: 12px;
    }
    .tab-btn {
      padding: 9px 6px;
      border-radius: 10px;
      border: 1px solid #dfd7cb;
      background: #fff;
      color: #1c2026;
      font-weight: 700;
      font-size: 12px;
      cursor: pointer;
    }
    .tab-btn.active {
      background: #c85a32;
      color: #fff;
      border-color: #c85a32;
    }
    .card {
      background: #ffffff;
      border-radius: 14px;
      padding: 14px;
      margin-bottom: 12px;
      border: 1px solid #e6e0d6;
    }
    .hidden { display: none; }
    .row { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 8px; }
    .col { flex: 1; min-width: 140px; }
    label { display: block; font-size: 12px; color: #5b6370; margin-bottom: 4px; font-weight: 600; }
    input {
      width: 100%;
      padding: 10px 12px;
      border-radius: 10px;
      border: 1px solid #cfd6df;
      font-size: 14px;
      background: #fff;
      color: #1c2026;
    }
    button.action, .store-link {
      padding: 10px 14px;
      border-radius: 10px;
      border: none;
      background: #c85a32;
      color: #fff;
      font-weight: 700;
      font-size: 13px;
      cursor: pointer;
      text-decoration: none;
      display: inline-block;
    }
    button.sec, .store-link.sec { background: #eceff3; color: #1c2026; }
    button.active-lang { background: #1c2026; color: #fff; }
    .info-line { margin: 5px 0; font-size: 14px; }
    .status-box { font-size: 13px; color: #2e7d32; font-weight: 600; margin-bottom: 6px; }
    .muted { font-size: 13px; color: #5b6370; line-height: 1.45; }
    .recipe-item {
      border-top: 1px solid #eee6da;
      padding: 12px 0;
    }
    .recipe-item:first-child { border-top: none; padding-top: 0; }
    .recipe-block { margin-top: 6px; font-size: 13px; line-height: 1.45; }
    .recipe-pill {
      display: inline-block;
      background: #f6efe6;
      color: #6c381f;
      padding: 4px 8px;
      border-radius: 8px;
      font-size: 12px;
      font-weight: 600;
      margin-top: 6px;
      margin-right: 6px;
    }
    .err-text { color: #c62828; font-weight: 600; }
  </style>
</head>
<body>
  <div class="top-bar">
    <div class="brand">🥙 ЇжLab</div>
    <div class="lang-group">
      <button id="btn-lang-uk" class="action sec" onclick="changeLang('uk')">🇺🇦 UA</button>
      <button id="btn-lang-en" class="action sec" onclick="changeLang('en')">🇬🇧 EN</button>
      <button id="btn-lang-ru" class="action sec" onclick="changeLang('ru')">🇷🇺 RU</button>
    </div>
  </div>

  <div class="tabs">
    <button id="tab-btn-recipes" class="tab-btn active" onclick="switchTab('recipes')">🍳 Рецепти</button>
    <button id="tab-btn-collections" class="tab-btn" onclick="switchTab('collections')">📁 Колекції</button>
    <button id="tab-btn-airfryers" class="tab-btn" onclick="switchTab('airfryers')">🍟 Аерогрилі</button>
    <button id="tab-btn-account" class="tab-btn" onclick="switchTab('account')">👤 Акаунт</button>
  </div>

  <!-- Вкладка 1: Рецепти та пошук продуктів у місті -->
  <div id="tab-recipes">
    <div class="card">
      <div id="lbl-new-recipe-title" style="font-weight:700; margin-bottom:6px;">✨ Новий рецепт або посилання</div>
      <div class="row">
        <div class="col">
          <input id="inp-recipe-prompt" type="text" placeholder="Назва страви або посилання на відео..." />
        </div>
        <button id="btn-create-recipe" class="action" onclick="createRecipeInApp()">Створити</button>
      </div>
      <div id="recipe-gen-status" class="muted" style="margin-top:6px;"></div>
    </div>

    <div class="card">
      <div style="font-weight:700; margin-bottom:4px;"><span id="lbl-where-buy">🛒 Де купити продукти</span> (<span id="stores-city-title">—</span>)</div>
      <div id="stores-hint" class="muted" style="margin-bottom:8px;">
        Знаходить продуктові магазини, супермаркети та ринки на карті вашого міста.
      </div>
      <div class="row" style="margin-bottom:8px;">
        <div class="col">
          <input id="inp-product" type="text" placeholder="Що купити? (напр. куряче філе, молоко...)" />
        </div>
        <button id="btn-find-stores" class="action sec" onclick="searchStoresForProduct()">🔍 Знайти поруч</button>
      </div>
      <div id="stores-list" class="row"></div>
    </div>

    <div class="card">
      <div id="lbl-recent-recipes" style="font-weight:700; margin-bottom:8px;">📖 Останні рецепти</div>
      <div id="recipes-feed" class="muted">Завантаження...</div>
    </div>
  </div>

  <!-- Вкладка 2: Колекції -->
  <div id="tab-collections" class="hidden">
    <div class="card">
      <div id="lbl-new-col-title" style="font-weight:700; margin-bottom:6px;">📁 Мої колекції</div>
      <div class="row" style="margin-bottom:8px;">
        <div class="col">
          <input id="inp-new-col" type="text" placeholder="Назва нової колекції (напр. Сніданки, ПП)..." />
        </div>
        <button id="btn-create-col" class="action" onclick="createCollectionInApp()">➕ Створити</button>
      </div>
      <div id="collections-chips" class="row"></div>
      <div id="selected-col-actions" class="row hidden" style="margin-top:10px; padding-top:8px; border-top:1px solid #eee6da;">
        <button id="btn-rename-col" class="action sec" onclick="renameSelectedCollectionInApp()">✏️ Перейменувати</button>
        <button id="btn-delete-col" class="action sec" onclick="deleteSelectedCollectionInApp()">🗑 Видалити колекцію</button>
      </div>
    </div>
    <div class="card">
      <div id="lbl-saved-recipes" style="font-weight:700; margin-bottom:8px;">⭐ Збережені та улюблені рецепти</div>
      <div id="collections-feed" class="muted">Завантаження...</div>
    </div>
  </div>

  <!-- Вкладка 3: Аерогрилі -->
  <div id="tab-airfryers" class="hidden">
    <div class="card">
      <div id="lbl-add-airfryer" style="font-weight:700; margin-bottom:6px;">➕ Додати або змінити аерогриль</div>
      <div class="row">
        <div class="col">
          <input id="inp-af-model" type="text" placeholder="Модель (напр. Cosori Dual Blaze)" />
        </div>
      </div>
      <div class="row">
        <div class="col">
          <input id="inp-af-vol" type="number" step="0.1" min="1" max="30" placeholder="Об'єм чаші, л (напр. 6.4)" />
        </div>
        <div class="col">
          <input id="inp-af-pwr" type="number" step="50" min="500" max="4000" placeholder="Потужність, Вт (напр. 1750)" />
        </div>
      </div>
      <div class="row">
        <button id="btn-save-af" class="action" onclick="saveAirfryerInApp()">💾 Зберегти аерогриль</button>
        <button id="btn-cancel-af" class="action sec hidden" onclick="cancelEditAirfryerInApp()">✖ Скасувати</button>
      </div>
    </div>
    <div class="card">
      <div id="lbl-my-airfryers" style="font-weight:700; margin-bottom:8px;">🍟 Мої аерогрилі</div>
      <div id="airfryers-feed" class="muted">Завантаження...</div>
    </div>
  </div>

  <!-- Вкладка 4: Акаунт (Ім'я + Місто + Мова + Преміум) -->
  <div id="tab-account" class="hidden">
    <div class="card">
      <div id="status-text" class="status-box">Завантаження даних акаунту...</div>
      <div class="info-line"><strong>ID:</strong> <span id="val-id">—</span></div>
      <div class="info-line"><strong id="lbl-acc-name">Ім'я:</strong> <span id="val-name">—</span></div>
      <div class="info-line"><strong id="lbl-acc-city">Місто:</strong> <span id="val-city">—</span></div>
      <div class="info-line"><strong id="lbl-acc-lang">Мова:</strong> <span id="val-lang">—</span></div>
      <div class="info-line"><strong id="lbl-acc-plan">Тариф:</strong> <span id="val-plan">—</span></div>
    </div>

    <div class="card">
      <div class="row">
        <div class="col">
          <label id="lbl-inp-name" for="inp-name">Змінити ім'я</label>
          <input id="inp-name" type="text" placeholder="Нове ім'я" />
        </div>
        <div class="col">
          <label id="lbl-inp-city" for="inp-city">Змінити місто</label>
          <input id="inp-city" type="text" placeholder="Київ, New York, Варшава..." />
        </div>
      </div>
      <div class="row">
        <button id="btn-save-profile" class="action" onclick="saveProfile()">💾 Зберегти Ім'я та Місто</button>
        <button id="btn-refresh-profile" class="action sec" onclick="refreshAccount()">🔄 Оновити</button>
      </div>
    </div>

    <div class="card">
      <div id="lbl-prem-title" style="font-weight:700; margin-bottom:4px;">💎 ЇжLab Преміум (Telegram Stars)</div>
      <div id="lbl-prem-desc" class="muted" style="margin-bottom:8px;">
        • Безлімітні рецепти та точний розрахунок КБЖВ<br/>
        • Профілі аерогрилів та адаптація приготування<br/>
        • Пошук продуктових магазинів, супермаркетів і ринків на карті вашого міста (включно з Google Картами за кордоном)
      </div>
      <div class="row">
        <button id="btn-prem-30" class="action sec" onclick="requestInvoice('30')">⭐ 30 днів — 150 Stars</button>
        <button id="btn-prem-365" class="action" onclick="requestInvoice('365')">👑 1 рік (365 днів) — 1299 Stars</button>
      </div>
    </div>
  </div>

  <script>
    const tg = (window.Telegram && window.Telegram.WebApp) ? window.Telegram.WebApp : null;
    if (tg) {
      tg.ready();
      tg.expand();
    }

    let currentLang = "uk";
    let lastUser = null;
    let lastStores = null;
    let lastRecipes = null;
    let lastCollections = [];
    let lastAirfryers = [];
    let editingAirfryerId = null;
    let selectedCollectionFilter = "ALL";

    const I18N = {
      uk: {
        tabRecipes: "🍳 Рецепти",
        tabCollections: "📁 Колекції",
        tabAirfryers: "🍟 Аерогрилі",
        tabAccount: "👤 Акаунт",
        newRecipeTitle: "✨ Новий рецепт або посилання",
        recipePlaceholder: "Назва страви або посилання на відео...",
        createBtn: "Створити",
        whereBuy: "🛒 Де купити продукти",
        storesHintUa: "Продуктові мережі та ринки на карті вашого міста в Україні:",
        storesHintWorld: "Місто за межами України ({city}) — підтягнуто Google Карти з найближчими супермаркетами, продуктовими магазинами та ринками:",
        productPlaceholder: "Що купити? (напр. куряче філе, молоко...)",
        findNearbyBtn: "🔍 Знайти поруч",
        recentRecipes: "📖 Останні рецепти",
        emptyRecipes: "Поки немає рецептів. Введіть назву страви вище!",
        savedRecipes: "⭐ Збережені та улюблені рецепти",
        emptySaved: "Поки немає збережених рецептів.",
        myAirfryers: "🍟 Мої аерогрилі",
        accName: "Ім'я:",
        accCity: "Місто:",
        accLang: "Мова:",
        accPlan: "Тариф:",
        planBasic: "Базовий",
        planPremium: "Преміум ({until})",
        lblInpName: "Змінити ім'я",
        phInpName: "Нове ім'я",
        lblInpCity: "Змінити місто",
        phInpCity: "Київ, New York, Варшава...",
        saveProfileBtn: "💾 Зберегти Ім'я та Місто",
        refreshBtn: "🔄 Оновити",
        premTitle: "💎 ЇжLab Преміум (Telegram Stars)",
        premDesc: "• Безлімітні рецепти та точний розрахунок КБЖВ<br/>• Профілі аерогрилів та адаптація приготування<br/>• Пошук продуктових магазинів, супермаркетів і ринків на карті вашого міста (включно з Google Картами за кордоном)",
        prem30Btn: "⭐ 30 днів — 150 Stars",
        prem365Btn: "👑 1 рік (365 днів) — 1299 Stars",
        syncedStatus: "✅ Синхронізовано з ботом",
        savedStatus: "✅ Ім'я та місто збережено",
        generatingStatus: "⏳ Генеруємо рецепт та розраховуємо КБЖВ...",
        generatedStatus: "✅ Рецепт готовий!",
        servingsUnit: "порц.",
        openSource: "🔗 Перейти на джерело",
        ingTitle: "Інгредієнти:",
        stepsTitle: "Приготування:",
        kbzhuServ: "На порцію",
        kbzhu100: "На 100 г",
        kcalUnit: "ккал",
        protUnit: "Б",
        fatUnit: "Ж",
        carbUnit: "В",
        gramUnit: "г",
        airTipLabel: "🍟 Аерогриль:",
        favBtn: "⭐ В улюблене",
        favSavedBtn: "⭐ В улюбленому",
        invoiceSent: "💳 Рахунок на {stars} Stars надіслано у чат із ботом"
      },
      en: {
        tabRecipes: "🍳 Recipes",
        tabCollections: "📁 Collections",
        tabAirfryers: "🍟 Air Fryers",
        tabAccount: "👤 Account",
        newRecipeTitle: "✨ New recipe or video link",
        recipePlaceholder: "Dish name or video/recipe URL...",
        createBtn: "Create",
        whereBuy: "🛒 Where to buy groceries",
        storesHintUa: "Grocery chains and markets on your city map in Ukraine:",
        storesHintWorld: "City outside Ukraine ({city}) — Google Maps loaded with nearby supermarkets, grocery stores, and markets:",
        productPlaceholder: "What to buy? (e.g. chicken breast, milk...)",
        findNearbyBtn: "🔍 Find nearby",
        recentRecipes: "📖 Recent recipes",
        emptyRecipes: "No recipes yet. Enter a dish name above!",
        savedRecipes: "⭐ Saved & favorite recipes",
        emptySaved: "No saved recipes yet.",
        myAirfryers: "🍟 My air fryers",
        accName: "Name:",
        accCity: "City:",
        accLang: "Language:",
        accPlan: "Plan:",
        planBasic: "Basic",
        planPremium: "Premium ({until})",
        lblInpName: "Change Name",
        phInpName: "New name",
        lblInpCity: "Change City",
        phInpCity: "Kyiv, New York, Warsaw...",
        saveProfileBtn: "💾 Save Name & City",
        refreshBtn: "🔄 Refresh",
        premTitle: "💎 ЇжLab Premium (Telegram Stars)",
        premDesc: "• Unlimited recipes & exact calorie/macro breakdown<br/>• Air fryer profiles & cooking adaptation<br/>• Grocery stores, supermarkets & markets on your city map (including Google Maps worldwide)",
        prem30Btn: "⭐ 30 days — 150 Stars",
        prem365Btn: "👑 1 year (365 days) — 1299 Stars",
        syncedStatus: "✅ Synced with bot",
        savedStatus: "✅ Name and city saved",
        generatingStatus: "⏳ Generating recipe & macros...",
        generatedStatus: "✅ Recipe ready!",
        servingsUnit: "serv.",
        openSource: "🔗 Open source",
        ingTitle: "Ingredients:",
        stepsTitle: "Instructions:",
        kbzhuServ: "Per serving",
        kbzhu100: "Per 100 g",
        kcalUnit: "kcal",
        protUnit: "P",
        fatUnit: "F",
        carbUnit: "C",
        gramUnit: "g",
        airTipLabel: "🍟 Air Fryer:",
        favBtn: "⭐ Save to favorites",
        favSavedBtn: "⭐ Favorited",
        invoiceSent: "💳 Invoice for {stars} Stars sent to your bot chat"
      },
      ru: {
        tabRecipes: "🍳 Рецепты",
        tabCollections: "📁 Коллекции",
        tabAirfryers: "🍟 Аэрогрили",
        tabAccount: "👤 Аккаунт",
        newRecipeTitle: "✨ Новый рецепт или ссылка",
        recipePlaceholder: "Название блюда или ссылка на видео...",
        createBtn: "Создать",
        whereBuy: "🛒 Где купить продукты",
        storesHintUa: "Продуктовые сети и рынки на карте вашего города в Украине:",
        storesHintWorld: "Город за пределами Украины ({city}) — подтянуты Google Карты с ближайшими супермаркетами, магазинами и рынками:",
        productPlaceholder: "Что купить? (напр. куриное филе, молоко...)",
        findNearbyBtn: "🔍 Найти рядом",
        recentRecipes: "📖 Последние рецепты",
        emptyRecipes: "Пока нет рецептов. Введите название блюда выше!",
        savedRecipes: "⭐ Сохранённые и избранные рецепты",
        emptySaved: "Пока нет сохранённых рецептов.",
        myAirfryers: "🍟 Мои аэрогрили",
        accName: "Имя:",
        accCity: "Город:",
        accLang: "Язык:",
        accPlan: "Тариф:",
        planBasic: "Базовый",
        planPremium: "Премиум ({until})",
        lblInpName: "Изменить имя",
        phInpName: "Новое имя",
        lblInpCity: "Изменить город",
        phInpCity: "Киев, New York, Варшава...",
        saveProfileBtn: "💾 Сохранить Имя и Город",
        refreshBtn: "🔄 Обновить",
        premTitle: "💎 ЇжLab Премиум (Telegram Stars)",
        premDesc: "• Безлимитные рецепты и точный расчёт КБЖУ<br/>• Профили аэрогрилей и адаптация приготовления<br/>• Поиск продуктовых магазинов, супермаркетов и рынков на карте вашего города (включая Google Карты за рубежом)",
        prem30Btn: "⭐ 30 дней — 150 Stars",
        prem365Btn: "👑 1 год (365 дней) — 1299 Stars",
        syncedStatus: "✅ Синхронизировано с ботом",
        savedStatus: "✅ Имя и город сохранены",
        generatingStatus: "⏳ Генерируем рецепт и рассчитываем КБЖУ...",
        generatedStatus: "✅ Рецепт готов!",
        servingsUnit: "порц.",
        openSource: "🔗 Перейти на источник",
        ingTitle: "Ингредиенты:",
        stepsTitle: "Приготовление:",
        kbzhuServ: "На порцию",
        kbzhu100: "На 100 г",
        kcalUnit: "ккал",
        protUnit: "Б",
        fatUnit: "Ж",
        carbUnit: "У",
        gramUnit: "г",
        airTipLabel: "🍟 Аэрогриль:",
        favBtn: "⭐ В избранное",
        favSavedBtn: "⭐ В избранном",
        invoiceSent: "💳 Счёт на {stars} Stars отправлен в чат с ботом"
      }
    };

    function t(key) {
      const dict = I18N[currentLang] || I18N.uk;
      return dict[key] || I18N.uk[key] || key;
    }

    function esc(str) {
      return String(str ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
    }

    function setTxt(id, txt) {
      const el = document.getElementById(id);
      if (el) el.textContent = String(txt ?? "");
    }

    function setHtml(id, html) {
      const el = document.getElementById(id);
      if (el) el.innerHTML = String(html ?? "");
    }

    function setPh(id, ph) {
      const el = document.getElementById(id);
      if (el) el.placeholder = String(ph ?? "");
    }

    function applyTranslations(lang) {
      currentLang = I18N[lang] ? lang : "uk";
      setTxt("tab-btn-recipes", t("tabRecipes"));
      setTxt("tab-btn-collections", t("tabCollections"));
      setTxt("tab-btn-airfryers", t("tabAirfryers"));
      setTxt("tab-btn-account", t("tabAccount"));
      setTxt("lbl-new-recipe-title", t("newRecipeTitle"));
      setPh("inp-recipe-prompt", t("recipePlaceholder"));
      setTxt("btn-create-recipe", t("createBtn"));
      setTxt("lbl-where-buy", t("whereBuy"));
      setPh("inp-product", t("productPlaceholder"));
      setTxt("btn-find-stores", t("findNearbyBtn"));
      setTxt("lbl-recent-recipes", t("recentRecipes"));
      setTxt("lbl-saved-recipes", t("savedRecipes"));
      setTxt("lbl-my-airfryers", t("myAirfryers"));
      setTxt("lbl-acc-name", t("accName"));
      setTxt("lbl-acc-city", t("accCity"));
      setTxt("lbl-acc-lang", t("accLang"));
      setTxt("lbl-acc-plan", t("accPlan"));
      setTxt("lbl-inp-name", t("lblInpName"));
      setPh("inp-name", t("phInpName"));
      setTxt("lbl-inp-city", t("lblInpCity"));
      setPh("inp-city", t("phInpCity"));
      setTxt("btn-save-profile", t("saveProfileBtn"));
      setTxt("btn-refresh-profile", t("refreshBtn"));
      setTxt("lbl-prem-title", t("premTitle"));
      setHtml("lbl-prem-desc", t("premDesc"));
      setTxt("btn-prem-30", t("prem30Btn"));
      setTxt("btn-prem-365", t("prem365Btn"));
    }

    function parseHashParams() {
      const h = (window.location.hash || "").replace(/^#/, "");
      const out = {};
      if (!h) return out;
      h.split("&").forEach(pair => {
        const idx = pair.indexOf("=");
        if (idx > 0) {
          out[decodeURIComponent(pair.slice(0, idx))] = decodeURIComponent(pair.slice(idx + 1));
        }
      });
      return out;
    }

    function getAuthContext() {
      let initData = (tg && tg.initData) ? String(tg.initData) : "";
      let uid = 0;
      let firstName = "";
      let langCode = "";

      if (tg && tg.initDataUnsafe && tg.initDataUnsafe.user && tg.initDataUnsafe.user.id) {
        uid = Number(tg.initDataUnsafe.user.id);
        firstName = String(tg.initDataUnsafe.user.first_name || "");
        langCode = String(tg.initDataUnsafe.user.language_code || "");
      }

      const hashParams = parseHashParams();
      if (!initData && hashParams.tgWebAppData) {
        initData = String(hashParams.tgWebAppData);
      }

      if (!uid && initData) {
        try {
          const sp = new URLSearchParams(initData);
          const uRaw = sp.get("user");
          if (uRaw) {
            const uObj = JSON.parse(uRaw);
            if (uObj && uObj.id) {
              uid = Number(uObj.id);
              firstName = firstName || String(uObj.first_name || "");
              langCode = langCode || String(uObj.language_code || "");
            }
          }
        } catch (e) {}
      }

      if (!uid) {
        const qp = new URLSearchParams(window.location.search);
        const qUid = qp.get("uid") || qp.get("user_id") || hashParams.uid;
        if (qUid && Number(qUid) > 0) {
          uid = Number(qUid);
        }
      }

      return { initData, uid, firstName, langCode, urlHash: window.location.hash || "" };
    }

    function switchTab(tabName) {
      ["recipes", "collections", "airfryers", "account"].forEach(t => {
        const panel = document.getElementById("tab-" + t);
        const btn = document.getElementById("tab-btn-" + t);
        if (panel) panel.classList.toggle("hidden", t !== tabName);
        if (btn) btn.classList.toggle("active", t === tabName);
      });
    }

    function markActiveLang(lang) {
      const code = (lang || "uk").toLowerCase();
      ["uk", "en", "ru"].forEach(l => {
        const b = document.getElementById("btn-lang-" + l);
        if (b) {
          b.classList.toggle("active-lang", l === code);
          b.classList.toggle("sec", l !== code);
        }
      });
    }

    function renderStores(storesPayload) {
      const box = document.getElementById("stores-list");
      const hint = document.getElementById("stores-hint");
      if (!box || !storesPayload) return;
      lastStores = storesPayload;

      setTxt("stores-city-title", storesPayload.city || "—");
      if (hint) {
        if (storesPayload.is_ukraine) {
          hint.textContent = t("storesHintUa");
        } else {
          hint.textContent = t("storesHintWorld").replace("{city}", storesPayload.city || "");
        }
      }

      box.innerHTML = "";
      (storesPayload.stores || []).forEach(st => {
        const a = document.createElement("a");
        a.className = "store-link sec";
        a.href = st.url;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.textContent = st.name;
        box.appendChild(a);
      });
    }

    function buildRecipeCardElement(r) {
      const div = document.createElement("div");
      div.className = "recipe-item";

      const srcHtml = r.source_url
        ? ` · <a href="${esc(r.source_url)}" target="_blank" rel="noopener noreferrer">${esc(t("openSource"))}</a>`
        : "";

      const ingItems = (r.ingredients || [])
        .map(i => `• ${esc(i.name)}${i.amount ? " — " + esc(i.amount) : ""}`)
        .join("<br/>");

      const stepItems = (r.steps || [])
        .map((st, idx) => `${idx + 1}. ${esc(st)}`)
        .join("<br/>");

      const nps = r.nutrition_per_serving || {};
      const n100 = r.nutrition_per_100g || {};

      const nutServHtml = nps.kcal
        ? `<span class="recipe-pill">🔥 ${esc(t("kbzhuServ"))}: ${esc(nps.kcal)} ${esc(t("kcalUnit"))} (${esc(t("protUnit"))}: ${esc(nps.p || 0)}${esc(t("gramUnit"))}, ${esc(t("fatUnit"))}: ${esc(nps.f || 0)}${esc(t("gramUnit"))}, ${esc(t("carbUnit"))}: ${esc(nps.c || 0)}${esc(t("gramUnit"))})</span>`
        : "";

      const nut100Html = n100.kcal
        ? `<span class="recipe-pill">⚖️ ${esc(t("kbzhu100"))}: ${esc(n100.kcal)} ${esc(t("kcalUnit"))} (${esc(t("protUnit"))}: ${esc(n100.p || 0)}${esc(t("gramUnit"))}, ${esc(t("fatUnit"))}: ${esc(n100.f || 0)}${esc(t("gramUnit"))}, ${esc(t("carbUnit"))}: ${esc(n100.c || 0)}${esc(t("gramUnit"))})</span>`
        : "";

      const airHtml = r.airfryer_tip
        ? `<div class="recipe-block"><strong>${esc(t("airTipLabel"))}</strong><br/>${r.airfryer_tip}</div>`
        : "";

      const favLabel = r.is_favorite ? t("favSavedBtn") : t("favBtn");
      const adaptLbl = currentLang === "en" ? "🍟 Adapt to air fryer" : (currentLang === "ru" ? "🍟 Под мой аэрогриль" : "🍟 Під мій аерогриль");
      const noColLbl = currentLang === "en" ? "— No collection —" : (currentLang === "ru" ? "— Без коллекции —" : "— Без колекції —");
      const curCol = String(r.collection_name || "").trim();
      const colOpts = [`<option value="">${esc(noColLbl)}</option>`]
        .concat((lastCollections || []).map(c => {
          const sel = curCol.toLowerCase() === String(c.name || "").trim().toLowerCase() ? "selected" : "";
          return `<option value="${esc(c.name)}" ${sel}>📁 ${esc(c.name)}</option>`;
        }))
        .join("");

      div.innerHTML = `
        <div style="font-size:15px;"><strong>🍳 ${esc(r.title)}</strong> (${esc(r.servings || 2)} ${esc(t("servingsUnit"))})${srcHtml}</div>
        ${ingItems ? `<div class="recipe-block"><strong>${esc(t("ingTitle"))}</strong><br/>${ingItems}</div>` : ""}
        ${stepItems ? `<div class="recipe-block"><strong>${esc(t("stepsTitle"))}</strong><br/>${stepItems}</div>` : ""}
        <div>${nutServHtml}${nut100Html}</div>
        ${airHtml}
        <div class="row" style="align-items:center;">
          <button class="action sec" onclick="toggleFavoriteInApp('${esc(r.recipe_uid)}')">${esc(favLabel)}</button>
          <button class="action sec" onclick="adaptRecipeAirfryerInApp('${esc(r.recipe_uid)}', this)">${esc(adaptLbl)}</button>
          <select style="padding:9px 10px; border-radius:10px; border:1px solid #cfd6df; font-size:13px; background:#fff;" onchange="changeRecipeCollectionInApp('${esc(r.recipe_uid)}', this.value)">
            ${colOpts}
          </select>
        </div>
      `;
      return div;
    }

    function renderCollectionsChips(collections) {
      const box = document.getElementById("collections-chips");
      const actionsBox = document.getElementById("selected-col-actions");
      if (!box) return;
      lastCollections = collections || [];
      box.innerHTML = "";

      const allBtn = document.createElement("button");
      allBtn.className = "action " + (selectedCollectionFilter === "ALL" ? "active-lang" : "sec");
      allBtn.textContent = currentLang === "en" ? "📚 All saved" : (currentLang === "ru" ? "📚 Все сохранённые" : "📚 Усі збережені");
      allBtn.onclick = () => {
        selectedCollectionFilter = "ALL";
        renderCollectionsChips(lastCollections);
        renderRecipesList(lastRecipes);
      };
      box.appendChild(allBtn);

      let activeColObj = null;
      lastCollections.forEach(c => {
        const b = document.createElement("button");
        const isSel = selectedCollectionFilter.toLowerCase() === String(c.name || "").toLowerCase();
        if (isSel) activeColObj = c;
        b.className = "action " + (isSel ? "active-lang" : "sec");
        b.textContent = `📁 ${c.name} (${c.count})`;
        b.onclick = () => {
          selectedCollectionFilter = c.name;
          renderCollectionsChips(lastCollections);
          renderRecipesList(lastRecipes);
        };
        box.appendChild(b);
      });

      if (actionsBox) {
        actionsBox.classList.toggle("hidden", !activeColObj);
      }
    }

    function renderAirfryersList(airfryers) {
      const feed = document.getElementById("airfryers-feed");
      if (!feed) return;
      lastAirfryers = airfryers || [];
      if (!lastAirfryers.length) {
        feed.textContent = currentLang === "en"
          ? "No air fryer added yet. Fill in your model, volume (L), and power (W) above."
          : (currentLang === "ru"
            ? "Аэрогриль пока не добавлен. Укажите вашу модель, объём (л) и мощность (Вт) выше."
            : "Аерогриль поки не додано. Вкажіть вашу модель, об'єм (л) та потужність (Вт) вище.");
        return;
      }
      feed.innerHTML = "";
      lastAirfryers.forEach(af => {
        const row = document.createElement("div");
        row.className = "recipe-item";
        const isAct = Number(af.is_active) === 1;
        const badge = isAct ? "✅" : "⚪";
        const useLbl = currentLang === "en" ? "Use" : (currentLang === "ru" ? "Выбрать" : "Обрати");
        row.innerHTML = `
          <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap;">
            <div><strong>${badge} ${esc(af.model_name)}</strong> (${esc(af.volume_l)} L, ${esc(af.power_w)} W)</div>
            <div style="display:flex; gap:6px;">
              ${!isAct ? `<button class="action sec" onclick="activateAirfryerInApp(${af.id})">${esc(useLbl)}</button>` : ""}
              <button class="action sec" onclick="startEditAirfryerInApp(${af.id})">✏️</button>
              <button class="action sec" onclick="deleteAirfryerInApp(${af.id})">🗑</button>
            </div>
          </div>
        `;
        feed.appendChild(row);
      });
    }

    function renderRecipesList(recipes) {
      const feed = document.getElementById("recipes-feed");
      const colFeed = document.getElementById("collections-feed");
      lastRecipes = recipes || [];
      if (!feed) return;
      if (!recipes || !recipes.length) {
        feed.textContent = t("emptyRecipes");
        if (colFeed) colFeed.textContent = t("emptySaved");
        return;
      }
      feed.innerHTML = "";
      if (colFeed) colFeed.innerHTML = "";
      recipes.forEach(r => {
        feed.appendChild(buildRecipeCardElement(r));
        if (colFeed) {
          if (selectedCollectionFilter === "ALL") {
            if (r.is_favorite) colFeed.appendChild(buildRecipeCardElement(r));
          } else if (String(r.collection_name || "").trim().toLowerCase() === selectedCollectionFilter.trim().toLowerCase()) {
            colFeed.appendChild(buildRecipeCardElement(r));
          }
        }
      });
      if (colFeed && !colFeed.children.length) {
        colFeed.textContent = t("emptySaved");
      }
    }

    function renderProfile(user, storesPayload, recipes, collections) {
      if (!user) return;
      lastUser = user;
      const lang = user.lang || "uk";
      applyTranslations(lang);
      markActiveLang(lang);

      const newColTitle = document.getElementById("lbl-new-col-title");
      const newColInp = document.getElementById("inp-new-col");
      const newColBtn = document.getElementById("btn-create-col");
      if (newColTitle) newColTitle.textContent = lang === "en" ? "📁 My collections" : (lang === "ru" ? "📁 Мои коллекции" : "📁 Мої колекції");
      if (newColInp) newColInp.placeholder = lang === "en" ? "New collection name (e.g. Breakfast)..." : (lang === "ru" ? "Название новой коллекции (напр. Завтраки)..." : "Назва нової колекції (напр. Сніданки)...");
      if (newColBtn) newColBtn.textContent = lang === "en" ? "➕ Create" : (lang === "ru" ? "➕ Создать" : "➕ Створити");

      setTxt("val-id", user.telegram_id ?? "—");
      setTxt("val-name", user.name ?? "—");
      setTxt("val-city", user.city ?? "—");
      setTxt("val-lang", lang.toUpperCase());
      setTxt(
        "val-plan",
        user.is_premium
          ? t("planPremium").replace("{until}", user.premium_until_iso || "")
          : t("planBasic")
      );

      const nameInp = document.getElementById("inp-name");
      const cityInp = document.getElementById("inp-city");
      if (nameInp) nameInp.value = user.custom_name || user.name || "";
      if (cityInp) cityInp.value = user.city || "";

      const isPrem = Boolean(user.is_premium);
      const colTab = document.getElementById("tab-btn-collections");
      const afTab = document.getElementById("tab-btn-airfryers");
      if (colTab) colTab.textContent = (lang === "en" ? "📁 Collections" : (lang === "ru" ? "📁 Коллекции" : "📁 Колекції")) + (isPrem ? "" : " 🔒");
      if (afTab) afTab.textContent = (lang === "en" ? "🍟 Air Fryers" : (lang === "ru" ? "🍟 Аэрогрили" : "🍟 Аерогрилі")) + (isPrem ? "" : " 🔒");
      if (collections) renderCollectionsChips(collections);
      if (storesPayload) renderStores(storesPayload);
      if (recipes) renderRecipesList(recipes);
      setTxt("status-text", t("syncedStatus"));
    }

    async function renameSelectedCollectionInApp() {
      const col = (lastCollections || []).find(c => String(c.name || "").toLowerCase() === selectedCollectionFilter.toLowerCase());
      if (!col) return;
      const promptTxt = currentLang === "en" ? "New collection name:" : (currentLang === "ru" ? "Новое название коллекции:" : "Нова назва колекції:");
      const nextName = window.prompt(promptTxt, col.name);
      if (!nextName || !nextName.trim()) return;
      const data = await callApi("/api/collections/rename", "POST", { id: col.id, name: nextName.trim() });
      if (data && data.ok) {
        selectedCollectionFilter = nextName.trim();
        refreshAccount();
      }
    }

    async function deleteSelectedCollectionInApp() {
      const col = (lastCollections || []).find(c => String(c.name || "").toLowerCase() === selectedCollectionFilter.toLowerCase());
      if (!col) return;
      const data = await callApi("/api/collections/delete", "POST", { id: col.id });
      if (data && data.ok) {
        selectedCollectionFilter = "ALL";
        refreshAccount();
      }
    }

    async function changeRecipeCollectionInApp(recipeUid, collectionName) {
      const data = await callApi("/api/recipes/collection", "POST", {
        recipe_uid: recipeUid,
        collection_name: collectionName
      });
      if (data && data.ok) {
        refreshAccount();
      }
    }

    async function adaptRecipeAirfryerInApp(recipeUid, btnEl) {
      if (btnEl) btnEl.disabled = true;
      try {
        const data = await callApi("/api/recipes/adapt_airfryer", "POST", { recipe_uid: recipeUid });
        if (data && data.ok) {
          refreshAccount();
        }
      } finally {
        if (btnEl) btnEl.disabled = false;
      }
    }

    async function saveAirfryerInApp() {
      const modelEl = document.getElementById("inp-af-model");
      const volEl = document.getElementById("inp-af-vol");
      const pwrEl = document.getElementById("inp-af-pwr");
      const model = modelEl ? modelEl.value.trim() : "";
      if (!model) return;
      const payload = {
        action: editingAirfryerId ? "update" : "add",
        id: editingAirfryerId || undefined,
        model_name: model,
        volume_l: volEl && volEl.value ? Number(volEl.value) : 5.0,
        power_w: pwrEl && pwrEl.value ? Number(pwrEl.value) : 1700
      };
      const data = await callApi("/api/airfryers", "POST", payload);
      if (data && data.ok) {
        cancelEditAirfryerInApp();
        renderAirfryersList(data.airfryers || []);
      }
    }

    function startEditAirfryerInApp(afId) {
      const af = (lastAirfryers || []).find(x => Number(x.id) === Number(afId));
      if (!af) return;
      editingAirfryerId = af.id;
      document.getElementById("inp-af-model").value = af.model_name;
      document.getElementById("inp-af-vol").value = af.volume_l;
      document.getElementById("inp-af-pwr").value = af.power_w;
      document.getElementById("btn-cancel-af").classList.remove("hidden");
    }

    function cancelEditAirfryerInApp() {
      editingAirfryerId = null;
      document.getElementById("inp-af-model").value = "";
      document.getElementById("inp-af-vol").value = "";
      document.getElementById("inp-af-pwr").value = "";
      document.getElementById("btn-cancel-af").classList.add("hidden");
    }

    async function activateAirfryerInApp(afId) {
      const data = await callApi("/api/airfryers", "POST", { action: "activate", id: afId });
      if (data && data.ok) renderAirfryersList(data.airfryers || []);
    }

    async function deleteAirfryerInApp(afId) {
      const data = await callApi("/api/airfryers", "POST", { action: "delete", id: afId });
      if (data && data.ok) renderAirfryersList(data.airfryers || []);
    }

    async function callApi(url, method, payload) {
      const ctx = getAuthContext();
      const headers = { "Content-Type": "application/json" };
      if (ctx.initData) headers["X-Telegram-Init-Data"] = ctx.initData;
      if (ctx.uid) headers["X-Telegram-User-Id"] = String(ctx.uid);
      if (ctx.urlHash) headers["X-Telegram-Hash"] = ctx.urlHash;

      let fullUrl = url;
      if (method === "GET") {
        const q = [];
        if (ctx.initData) q.push("initData=" + encodeURIComponent(ctx.initData));
        if (ctx.uid) q.push("user_id=" + encodeURIComponent(String(ctx.uid)));
        if (q.length) fullUrl += (url.includes("?") ? "&" : "?") + q.join("&");
      }

      const opts = { method, headers, cache: "no-store" };
      if (method !== "GET") {
        opts.body = JSON.stringify({
          ...(payload || {}),
          initData: ctx.initData || undefined,
          user_id: ctx.uid || undefined,
          first_name: ctx.firstName || undefined,
          language_code: ctx.langCode || undefined,
          urlHash: ctx.urlHash || undefined
        });
      }

      const resp = await fetch(fullUrl, opts);
      return await resp.json();
    }

    async function refreshAccount() {
      try {
        const data = await callApi("/api/user/profile", "GET", null);
        if (data && data.ok && data.user) {
          renderProfile(data.user, data.city_stores, data.recipes, data.collections);
          if (data.airfryers) renderAirfryersList(data.airfryers);
        } else {
          setTxt("status-text", (data && data.error) || "Error");
        }
      } catch (e) {}
    }

    async function createCollectionInApp() {
      const inp = document.getElementById("inp-new-col");
      const name = inp ? inp.value.trim() : "";
      if (!name) return;
      try {
        const data = await callApi("/api/collections", "POST", { name });
        if (data && data.ok) {
          if (inp) inp.value = "";
          if (data.collections) renderCollectionsChips(data.collections);
        }
      } catch (e) {}
    }

    async function saveProfile() {
      const nameEl = document.getElementById("inp-name");
      const cityEl = document.getElementById("inp-city");
      const payload = {};
      if (nameEl && nameEl.value.trim()) payload.name = nameEl.value.trim();
      if (cityEl && cityEl.value.trim()) payload.city = cityEl.value.trim();
      try {
        const data = await callApi("/api/user/profile", "POST", payload);
        if (data && data.ok && data.user) {
          renderProfile(data.user, data.city_stores, data.recipes);
          setTxt("status-text", t("savedStatus"));
        }
      } catch (e) {}
    }

    async function createRecipeInApp() {
      const inp = document.getElementById("inp-recipe-prompt");
      const statusEl = document.getElementById("recipe-gen-status");
      const q = inp ? inp.value.trim() : "";
      if (!q) return;
      if (statusEl) {
        statusEl.classList.remove("err-text");
        statusEl.textContent = t("generatingStatus");
      }
      try {
        const data = await callApi("/api/recipes/generate", "POST", { prompt: q });
        if (data && data.ok) {
          if (inp) inp.value = "";
          if (statusEl) statusEl.textContent = t("generatedStatus");
          refreshAccount();
        } else if (statusEl) {
          statusEl.classList.add("err-text");
          statusEl.textContent = (data && data.error) || "Error";
        }
      } catch (e) {}
    }

    async function toggleFavoriteInApp(recipeUid) {
      try {
        const data = await callApi("/api/recipes/favorite", "POST", { recipe_uid: recipeUid });
        if (data && data.ok) {
          refreshAccount();
        }
      } catch (e) {}
    }

    async function searchStoresForProduct() {
      const prodEl = document.getElementById("inp-product");
      const q = prodEl ? prodEl.value.trim() : "";
      try {
        const url = "/api/stores" + (q ? ("?q=" + encodeURIComponent(q)) : "");
        const data = await callApi(url, "GET", null);
        if (data && data.ok && data.city_stores) {
          renderStores(data.city_stores);
        }
      } catch (e) {}
    }

    async function changeLang(lang) {
      applyTranslations(lang);
      markActiveLang(lang);
      if (lastUser) {
        lastUser.lang = lang;
        renderProfile(lastUser, lastStores, lastRecipes);
      }
      try {
        const data = await callApi("/api/user/lang", "POST", { lang });
        if (data && data.ok && data.user) {
          renderProfile(data.user, data.city_stores, data.recipes);
        }
      } catch (e) {}
    }

    async function requestInvoice(planDays) {
      try {
        const data = await callApi("/api/premium/invoice", "POST", { plan: planDays });
        if (data && data.ok) {
          setTxt("status-text", t("invoiceSent").replace("{stars}", data.stars));
        }
      } catch (e) {}
    }

    refreshAccount();
    setTimeout(refreshAccount, 600);
  </script>
</body>
</html>
"""


@app.after_request
def add_no_cache_headers(resp: Response) -> Response:
    if resp.mimetype == "text/html":
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        resp.headers["Pragma"] = "no-cache"
        resp.headers["Expires"] = "0"
    return resp


@app.route("/miniapp", methods=["GET"])
@app.route("/webapp", methods=["GET"])
@app.route("/", methods=["GET"])
def serve_miniapp():
    return Response(MINI_APP_HTML, mimetype="text/html; charset=utf-8")


def get_user_recipes_list(telegram_id: int) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM recipes WHERE telegram_id = ? ORDER BY id DESC LIMIT 25",
            (telegram_id,),
        ).fetchall()
    result = []
    for r in rows:
        nut = json.loads(r["nutrition_json"] or "{}")
        result.append({
            "recipe_uid": r["recipe_uid"],
            "title": r["title"],
            "servings": r["servings"],
            "source_url": r["source_url"],
            "ingredients": json.loads(r["ingredients_json"] or "[]"),
            "steps": json.loads(r["steps_json"] or "[]"),
            "nutrition_per_serving": nut.get("per_serving", {}),
            "nutrition_per_100g": nut.get("per_100g", {}),
            "airfryer_tip": nut.get("airfryer_tip", ""),
            "is_favorite": bool(r["is_favorite"]),
            "collection_name": r["collection_name"] or "Улюблені",
        })
    return result


@app.route("/api/stores", methods=["GET"])
def api_stores():
    user, err = extract_authed_user()
    if err:
        return err
    if not user_has_premium(user):
        return jsonify({"ok": False, "error": re.sub(r"<[^>]+>", "", format_premium_required_msg(user["lang"], "Список покупок")), "premium_required": True}), 403
    product_q = request.args.get("q", "").strip()
    return jsonify({
        "ok": True,
        "city_stores": build_city_stores(user["city"], product_query=product_q, lang=user["lang"]),
    })


@app.route("/api/recipes/generate", methods=["POST"])
def api_generate_recipe():
    user, err = extract_authed_user()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        return jsonify({"ok": False, "error": "Enter a dish or URL"}), 400
    try:
        rec = generate_recipe_structured(prompt, lang=user["lang"], active_af=get_active_airfryer(user['telegram_id']))
    except Exception as exc:
        clean_err = re.sub(r"<[^>]+>", "", format_generation_error(exc, user["lang"]))
        return jsonify({"ok": False, "error": clean_err}), 502

    uid = save_recipe_for_user(user["telegram_id"], rec, is_favorite=0)
    return jsonify({"ok": True, "recipe_uid": uid, "recipe": rec})


@app.route("/api/recipes/favorite", methods=["POST"])
def api_toggle_favorite():
    user, err = extract_authed_user()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    recipe_uid = str(body.get("recipe_uid") or "").strip()
    if not recipe_uid:
        return jsonify({"ok": False, "error": "Missing recipe_uid"}), 400
    with get_conn() as conn:
        row = conn.execute(
            "SELECT is_favorite FROM recipes WHERE recipe_uid = ? AND telegram_id = ?",
            (recipe_uid, user["telegram_id"]),
        ).fetchone()
        if not row:
            return jsonify({"ok": False, "error": "Recipe not found"}), 404
        new_val = 0 if int(row["is_favorite"] or 0) == 1 else 1
        conn.execute(
            "UPDATE recipes SET is_favorite = ? WHERE recipe_uid = ? AND telegram_id = ?",
            (new_val, recipe_uid, user["telegram_id"]),
        )
        conn.commit()
    return jsonify({"ok": True, "is_favorite": bool(new_val)})


@app.route("/api/collections", methods=["GET", "POST"])
def api_collections():
    user, err = extract_authed_user()
    if err:
        return err
    if not user_has_premium(user):
        return jsonify({"ok": False, "error": re.sub(r"<[^>]+>", "", format_premium_required_msg(user["lang"], "Колекції")), "premium_required": True}), 403
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        name = str(body.get("name") or "").strip()
        if not name:
            return jsonify({"ok": False, "error": "Collection name required"}), 400
        create_user_collection(user["telegram_id"], name)
    return jsonify({
        "ok": True,
        "collections": get_user_collections(user["telegram_id"], lang=user["lang"]),
    })


@app.route("/api/collections/rename", methods=["POST"])
def api_rename_collection():
    user, err = extract_authed_user()
    if err:
        return err
    if not user_has_premium(user):
        return jsonify({"ok": False, "error": re.sub(r"<[^>]+>", "", format_premium_required_msg(user["lang"], "Колекції")), "premium_required": True}), 403
    body = request.get_json(silent=True) or {}
    col_id = int(body.get("id") or 0)
    name = str(body.get("name") or "").strip()
    if not col_id or not name:
        return jsonify({"ok": False, "error": "Invalid parameters"}), 400
    ok = rename_user_collection(user["telegram_id"], col_id, name)
    return jsonify({"ok": ok, "collections": get_user_collections(user["telegram_id"], lang=user["lang"])})


@app.route("/api/collections/delete", methods=["POST"])
def api_delete_collection():
    user, err = extract_authed_user()
    if err:
        return err
    if not user_has_premium(user):
        return jsonify({"ok": False, "error": re.sub(r"<[^>]+>", "", format_premium_required_msg(user["lang"], "Колекції")), "premium_required": True}), 403
    body = request.get_json(silent=True) or {}
    col_id = int(body.get("id") or 0)
    if not col_id:
        return jsonify({"ok": False, "error": "Invalid id"}), 400
    ok = delete_user_collection(user["telegram_id"], col_id)
    return jsonify({"ok": ok, "collections": get_user_collections(user["telegram_id"], lang=user["lang"])})


@app.route("/api/recipes/collection", methods=["POST"])
def api_set_recipe_collection():
    user, err = extract_authed_user()
    if err:
        return err
    if not user_has_premium(user):
        return jsonify({"ok": False, "error": re.sub(r"<[^>]+>", "", format_premium_required_msg(user["lang"], "Колекції")), "premium_required": True}), 403
    body = request.get_json(silent=True) or {}
    recipe_uid = str(body.get("recipe_uid") or "").strip()
    collection_name = str(body.get("collection_name") or "").strip()
    if not recipe_uid:
        return jsonify({"ok": False, "error": "Missing recipe_uid"}), 400
    if collection_name:
        assign_recipe_to_collection(user["telegram_id"], recipe_uid, collection_name)
    else:
        remove_recipe_from_collection(user["telegram_id"], recipe_uid)
    return jsonify({"ok": True})


@app.route("/api/recipes/adapt_airfryer", methods=["POST"])
def api_adapt_recipe_airfryer():
    user, err = extract_authed_user()
    if err:
        return err
    if not user_has_premium(user):
        return jsonify({"ok": False, "error": re.sub(r"<[^>]+>", "", format_premium_required_msg(user["lang"], "Аерогриль")), "premium_required": True}), 403
    body = request.get_json(silent=True) or {}
    recipe_uid = str(body.get("recipe_uid") or "").strip()
    recipe = get_recipe_by_uid(recipe_uid)
    if not recipe:
        return jsonify({"ok": False, "error": "Recipe not found"}), 404
    tip = adapt_recipe_for_airfryer(recipe, get_active_airfryer(user["telegram_id"]), lang=user["lang"])
    update_recipe_airfryer_tip(recipe_uid, tip)
    return jsonify({"ok": True, "airfryer_tip": tip})


@app.route("/api/airfryers", methods=["GET", "POST"])
def api_airfryers():
    user, err = extract_authed_user()
    if err:
        return err
    if not user_has_premium(user):
        return jsonify({"ok": False, "error": re.sub(r"<[^>]+>", "", format_premium_required_msg(user["lang"], "Аерогрилі")), "premium_required": True}), 403
    uid = user["telegram_id"]
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        action = str(body.get("action") or "add").strip()
        if action == "activate":
            set_active_airfryer(uid, int(body.get("id") or 0))
        elif action == "delete":
            delete_user_airfryer(uid, int(body.get("id") or 0))
        elif action in ("add", "update"):
            af_id = int(body.get("id") or 0) if action == "update" else None
            add_or_update_airfryer(
                uid,
                str(body.get("model_name") or "Air Fryer"),
                float(body.get("volume_l") or 5.0),
                int(body.get("power_w") or 1700),
                af_id=af_id,
            )
    return jsonify({"ok": True, "airfryers": get_user_airfryers(uid)})


@app.route("/api/bootstrap", methods=["GET"])
@app.route("/api/auth/telegram", methods=["POST"])
@app.route("/api/user/profile", methods=["GET"])
def api_get_profile():
    user, err = extract_authed_user()
    if err:
        return err
    return jsonify({
        "ok": True,
        "city_stores": build_city_stores(user["city"], lang=user["lang"]),
        "recipes": get_user_recipes_list(user["telegram_id"]),
        "collections": get_user_collections(user["telegram_id"], lang=user["lang"]),
        "airfryers": get_user_airfryers(user["telegram_id"]),
        "user": {
            "telegram_id": user["telegram_id"],
            "name": user["display_name"],
            "custom_name": user["custom_name"],
            "city": user["city"],
            "lang": user["lang"],
            "is_premium": user["is_premium"],
            "plan": user["plan_label"],
            "premium_until": user["premium_until"],
            "premium_until_iso": user["premium_until_iso"],
        },
    })


@app.route("/api/profile", methods=["POST"])
@app.route("/api/user/profile", methods=["POST", "PATCH"])
@app.route("/api/user/lang", methods=["POST"])
def api_update_profile():
    user, err = extract_authed_user()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    updates: Dict[str, Any] = {}

    if "lang" in body or "language" in body:
        updates["lang"] = normalize_lang(str(body.get("lang") or body.get("language") or ""))

    if "name" in body or "custom_name" in body:
        raw_name = str(body.get("name") if "name" in body else body.get("custom_name") or "").strip()[:60]
        if raw_name:
            updates["custom_name"] = raw_name

    if "city" in body:
        raw_city = str(body.get("city") or "").strip()[:80]
        if raw_city:
            updates["city"] = raw_city

    updated = update_user_fields(user["telegram_id"], **updates)

    if "lang" in updates:
        try:
            sync_msg = {
                "en": f"🌐 Language synced with Mini App: <b>{LANG_LABELS['en']}</b>",
                "ru": f"🌐 Язык синхронизирован с Mini App: <b>{LANG_LABELS['ru']}</b>",
                "uk": f"🌐 Мову синхронізовано з Mini App: <b>{LANG_LABELS['uk']}</b>",
            }[updated["lang"]]
            bot.send_message(
                updated["telegram_id"],
                sync_msg,
                reply_markup=main_menu_keyboard(updated["lang"], updated["telegram_id"]),
            )
        except Exception:
            pass

    return jsonify({
        "ok": True,
        "city_stores": build_city_stores(updated["city"], lang=updated["lang"]),
        "recipes": get_user_recipes_list(updated["telegram_id"]),
        "user": {
            "telegram_id": updated["telegram_id"],
            "name": updated["display_name"],
            "custom_name": updated["custom_name"],
            "city": updated["city"],
            "lang": updated["lang"],
            "is_premium": updated["is_premium"],
            "plan": updated["plan_label"],
            "premium_until": updated["premium_until"],
            "premium_until_iso": updated["premium_until_iso"],
        },
    })


@app.route("/api/premium/invoice", methods=["POST"])
def api_create_premium_invoice():
    user, err = extract_authed_user()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    plan = str(body.get("plan") or "365").strip()
    if plan in ("365", "1299", "year", "1y", "annual"):
        days, stars = 365, PRICE_365_DAYS_STARS
    else:
        days, stars = 30, PRICE_30_DAYS_STARS

    send_stars_invoice(user["telegram_id"], user["telegram_id"], days, stars, user["lang"])
    return jsonify({"ok": True, "days": days, "stars": stars, "sent_to_chat": True})


def start_bot_polling() -> None:
    if not BOT_TOKEN or BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
        return
    try:
        bot.remove_webhook()
    except Exception:
        pass
    bot.infinity_polling(timeout=30, long_polling_timeout=30, skip_pending=True)


init_db()
threading.Thread(target=start_bot_polling, daemon=True).start()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "10000")), debug=False)
