import base64
import hashlib
import hmac
import html as html_lib
import json
import shutil
import subprocess
import contextlib
import os
import random
import re
import sys
try:
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(line_buffering=True)
    if hasattr(sys.stderr, 'reconfigure'):
        sys.stderr.reconfigure(line_buffering=True)
except Exception:
    pass
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, parse_qsl, quote, unquote, urlparse

from flask import Flask, Response, jsonify, request
import requests
import telebot
from telebot import apihelper, types
apihelper.CONNECT_TIMEOUT = 5
apihelper.READ_TIMEOUT = 15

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
GROQ_API_KEY = (os.getenv("GROQ_API_KEY") or "").strip()
GROQ_MODEL = (os.getenv("GROQ_MODEL") or "llama-3.3-70b-versatile").strip()
OPENAI_API_KEY = (os.getenv("OPENAI_API_KEY") or "").strip()
OPENAI_MODEL = (os.getenv("OPENAI_MODEL") or "gpt-4o-mini").strip()
OPENROUTER_API_KEY = (os.getenv("OPENROUTER_API_KEY") or "").strip()
OPENROUTER_VISION_MODEL = (os.getenv("OPENROUTER_VISION_MODEL") or "").strip()
PROXY_URL = (os.getenv("PROXY_URL") or os.getenv("RESIDENTIAL_PROXY_URL") or "").strip()
APIFY_TOKEN = (os.getenv("APIFY_TOKEN") or "").strip()
SUPADATA_API_KEY = (os.getenv("SUPADATA_API_KEY") or "").strip()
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
DEVELOPER_USERNAME = (os.getenv("DEVELOPER_USERNAME") or "ijlab_support").lstrip("@").strip()
SUPPORT_EMAIL = (os.getenv("SUPPORT_EMAIL") or "support@ijlab.app").strip()

_HTTP_THREAD_LOCAL = threading.local()
_RECIPE_EXECUTOR = ThreadPoolExecutor(max_workers=12)


def _get_http_session() -> requests.Session:
    sess = getattr(_HTTP_THREAD_LOCAL, "session", None)
    if sess is None:
        sess = requests.Session()
        adapter = requests.adapters.HTTPAdapter(pool_connections=16, pool_maxsize=32)
        sess.mount("http://", adapter)
        sess.mount("https://", adapter)
        _HTTP_THREAD_LOCAL.session = sess
    return sess


bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML", num_threads=16)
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


def parse_premium_duration_seconds(spec: str) -> Optional[int]:
    """
    Розбирає тривалість підписки у форматах:
    - 1d, 7d, 30d, 365d (дні)
    - 1h, 24h (години)
    - 1w (тижні), 1m (місяці по 30 днів), 1y (роки по 365 днів)
    - або просто число (трактується як дні)
    """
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


# ==============================================================================
# База даних (SQLite + повне відновлення старих рецептів і колекцій з legacy)
# ==============================================================================
@contextlib.contextmanager
def get_conn():
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=10000")
        yield conn
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        try:
            conn.close()
        except Exception:
            pass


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
            or ""
        ).strip()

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


def _apply_premium_restore_ids_in_conn(conn: sqlite3.Connection, now: int) -> None:
    """
    Читає PREMIUM_RESTORE_IDS у форматі 'id:1d,id:7d,id:30d,id:365d'.
    Прив'язує підписку виключно до вказаного telegram_id у БД (/data) та зберігає
    факт видачі в premium_restore_grants, щоб при звичайному рестарті контейнера
    термін не зсувався зайвий раз, але якщо база втрачена або для цього ID немає
    активної підписки — відновлювався автоматично.
    """
    raw = (os.getenv("PREMIUM_RESTORE_IDS") or "").strip()
    if not raw:
        return

    for chunk in raw.split(","):
        item = chunk.strip()
        if not item or ":" not in item:
            continue
        uid_part, dur_part = item.split(":", 1)
        uid_str = uid_part.strip()
        dur_clean = dur_part.strip().lower()
        if not uid_str.isdigit():
            continue
        uid = int(uid_str)
        duration_sec = parse_premium_duration_seconds(dur_clean)
        if not duration_sec or duration_sec <= 0:
            continue

        grant_key = f"{uid}:{dur_clean}"
        grant_row = conn.execute(
            "SELECT granted_until FROM premium_restore_grants WHERE grant_key = ?",
            (grant_key,),
        ).fetchone()

        user_row = conn.execute(
            "SELECT premium_until FROM users WHERE telegram_id = ?",
            (uid,),
        ).fetchone()
        current_until = int(user_row["premium_until"] or 0) if user_row else 0

        if grant_row and int(grant_row["granted_until"] or 0) > now:
            target_until = int(grant_row["granted_until"])
            if current_until < target_until:
                if user_row:
                    conn.execute(
                        "UPDATE users SET premium_until = ?, updated_at = ? WHERE telegram_id = ?",
                        (target_until, now, uid),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO users (
                            telegram_id, tg_first_name, custom_name, city, lang,
                            premium_until, weekly_recipes_used, week_start, updated_at
                        ) VALUES (?, '', '', ?, ?, ?, 0, ?, ?)
                        """,
                        (uid, DEFAULT_CITY, DEFAULT_LANG, target_until, now, now),
                    )
            continue

        base_ts = max(now, current_until)
        new_until = base_ts + duration_sec
        if user_row:
            conn.execute(
                "UPDATE users SET premium_until = ?, updated_at = ? WHERE telegram_id = ?",
                (new_until, now, uid),
            )
        else:
            conn.execute(
                """
                INSERT INTO users (
                    telegram_id, tg_first_name, custom_name, city, lang,
                    premium_until, weekly_recipes_used, week_start, updated_at
                ) VALUES (?, '', '', ?, ?, ?, 0, ?, ?)
                """,
                (uid, DEFAULT_CITY, DEFAULT_LANG, new_until, now, now),
            )

        conn.execute(
            """
            INSERT INTO premium_restore_grants (grant_key, telegram_id, duration_spec, granted_until, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(grant_key) DO UPDATE SET
                granted_until = excluded.granted_until,
                updated_at = excluded.updated_at
            """,
            (grant_key, uid, dur_clean, new_until, now),
        )
        print(f"[PREMIUM_RESTORE] user_id={uid} spec={dur_clean} until={new_until}")


def init_db() -> None:
    with get_conn() as conn:
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
        except Exception:
            pass
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
        except Exception:
            pass
        user_cols = _get_table_columns(conn, "users")
        if user_cols and "telegram_id" not in user_cols:
            legacy_name = f"users_legacy_{int(time.time())}"
            conn.execute(f"ALTER TABLE users RENAME TO {legacy_name}")
            conn.execute(
                """
                CREATE TABLE users (
                    telegram_id INTEGER PRIMARY KEY,
                    tg_first_name TEXT DEFAULT '',
                    tg_username TEXT DEFAULT '',
                    custom_name TEXT DEFAULT '',
                    city TEXT DEFAULT 'Запоріжжя',
                    lang TEXT DEFAULT 'uk',
                    premium_until INTEGER DEFAULT 0,
                    weekly_recipes_used INTEGER DEFAULT 0,
                    week_start INTEGER DEFAULT 0,
                    active_recipe_uid TEXT DEFAULT '',
                    pending_action TEXT DEFAULT NULL,
                    last_active INTEGER DEFAULT 0,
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
                    active_recipe_uid TEXT DEFAULT '',
                    pending_action TEXT DEFAULT NULL,
                    last_active INTEGER DEFAULT 0,
                    updated_at INTEGER DEFAULT 0
                )
                """
            )
            existing_u = _get_table_columns(conn, "users")
            needed_u = {
                "tg_first_name": "TEXT DEFAULT ''",
                "tg_username": "TEXT DEFAULT ''",
                "custom_name": "TEXT DEFAULT ''",
                "city": "TEXT DEFAULT 'Запоріжжя'",
                "lang": "TEXT DEFAULT 'uk'",
                "premium_until": "INTEGER DEFAULT 0",
                "weekly_recipes_used": "INTEGER DEFAULT 0",
                "week_start": "INTEGER DEFAULT 0",
                "active_recipe_uid": "TEXT DEFAULT ''",
                "pending_action": "TEXT DEFAULT NULL",
                "last_active": "INTEGER DEFAULT 0",
                "updated_at": "INTEGER DEFAULT 0",
            }
            for col_name, col_def in needed_u.items():
                if col_name not in existing_u:
                    conn.execute(f"ALTER TABLE users ADD COLUMN {col_name} {col_def}")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS premium_restore_grants (
                grant_key TEXT PRIMARY KEY,
                telegram_id INTEGER NOT NULL,
                duration_spec TEXT NOT NULL,
                granted_until INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            )
            """
        )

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
                collection_name TEXT DEFAULT '',
                created_at INTEGER NOT NULL
            )
            """
        )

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

        _apply_premium_restore_ids_in_conn(conn, now)
        conn.commit()


def normalize_lang(raw_lang: Optional[str]) -> str:
    if not raw_lang:
        return DEFAULT_LANG
    low = str(raw_lang).strip().lower()
    if low in ("ua", "uk", "uk-ua", "українська"):
        return "uk"
    if low in ("en", "en-us", "en-gb", "english"):
        return "en"
    if low in ("pl", "pl-pl", "polski", "polish"):
        return "pl"

    return DEFAULT_LANG


# ==============================================================================
# 3. Тижневий лічильник генерацій (7 днів) + нагадування у боті та Mini App
# ==============================================================================
def _pick_lang(mapping: Dict[str, Any], lang: str) -> Any:
    if lang in mapping:
        return mapping[lang]
    if lang == "pl" and "en" in mapping:
        return mapping["en"]
    return mapping.get("uk") if "uk" in mapping else next(iter(mapping.values()), "")


def _format_reset_countdown(seconds_left: int, lang: str) -> str:
    sec = max(0, int(seconds_left))
    days = sec // 86400
    hours = (sec % 86400) // 3600
    mins = (sec % 3600) // 60
    if lang == "en":
        if days > 0:
            return f"{days}d {hours}h"
        if hours > 0:
            return f"{hours}h {mins}m"
        return f"{max(1, mins)}m"
    if lang == "pl":
        if days > 0:
            return f"{days} dni {hours} godz."
        if hours > 0:
            return f"{hours} godz. {mins} min."
        return f"{max(1, mins)} min."
    if days > 0:
        return f"{days} дн. {hours} год."
    if hours > 0:
        return f"{hours} год. {mins} хв."
    return f"{max(1, mins)} хв."


def get_user_weekly_quota(user: Dict[str, Any]) -> Dict[str, Any]:
    now = int(time.time())
    tg_id = int(user["telegram_id"])
    lang = normalize_lang(user.get("lang"))
    is_prem = user_has_premium(user)

    week_start = int(user.get("week_start") or 0)
    used = int(user.get("weekly_recipes_used") or 0)

    if week_start <= 0 or (now - week_start) >= WEEK_SECONDS:
        week_start = now
        used = 0
        with get_conn() as conn:
            conn.execute(
                "UPDATE users SET weekly_recipes_used = 0, week_start = ?, updated_at = ? WHERE telegram_id = ?",
                (week_start, now, tg_id),
            )
            conn.commit()
        user["week_start"] = week_start
        user["weekly_recipes_used"] = 0

    reset_at = week_start + WEEK_SECONDS
    seconds_left = max(0, reset_at - now)
    reset_in_text = _format_reset_countdown(seconds_left, lang)
    reset_date_iso = datetime.fromtimestamp(reset_at, tz=timezone.utc).strftime("%d.%m %H:%M UTC")

    if is_prem:
        unlim_lbl = {"en": "Unlimited", "pl": "Bez limitu", "uk": "Безліміт"}[lang]
        return {
            "is_premium": True,
            "limit": None,
            "used": used,
            "remaining": None,
            "remaining_text": unlim_lbl,
            "reset_at": reset_at,
            "reset_in_text": "—",
            "reset_date_iso": reset_date_iso,
        }

    remaining = max(0, FREE_WEEKLY_LIMIT - used)
    return {
        "is_premium": False,
        "limit": FREE_WEEKLY_LIMIT,
        "used": used,
        "remaining": remaining,
        "remaining_text": f"{remaining} / {FREE_WEEKLY_LIMIT}",
        "reset_at": reset_at,
        "reset_in_text": reset_in_text,
        "reset_date_iso": reset_date_iso,
    }


def consume_weekly_generation(user: Dict[str, Any]) -> Tuple[bool, Dict[str, Any]]:
    quota = get_user_weekly_quota(user)
    if quota["is_premium"]:
        return True, quota
    if int(quota["remaining"] or 0) <= 0:
        return False, quota

    now = int(time.time())
    tg_id = int(user["telegram_id"])
    new_used = int(quota["used"]) + 1
    with get_conn() as conn:
        conn.execute(
            "UPDATE users SET weekly_recipes_used = ?, updated_at = ? WHERE telegram_id = ?",
            (new_used, now, tg_id),
        )
        conn.commit()
    user["weekly_recipes_used"] = new_used
    return True, get_user_weekly_quota(user)


def format_quota_reminder_html(quota: Dict[str, Any], lang: str, exhausted: bool = False) -> str:
    if quota.get("is_premium"):
        return ""
    rem = int(quota.get("remaining") or 0)
    lim = int(quota.get("limit") or FREE_WEEKLY_LIMIT)
    reset_in = quota.get("reset_in_text") or "—"

    if exhausted or rem <= 0:
        return _pick_lang({
            "en": (
                f"⏳ <b>Weekly free limit reached ({rem}/{lim}).</b>\n"
                f"🔄 Counter resets in: <b>{reset_in}</b>.\n"
                f"💎 Upgrade to <b>ЇжLab Premium</b> for unlimited recipe generations!"
            ),
            "uk": (
                f"⏳ <b>Тижневий ліміт генерацій вичерпано ({rem}/{lim}).</b>\n"
                f"🔄 Скидання лічильника через: <b>{reset_in}</b>.\n"
                f"💎 Оформіть <b>ЇжLab Преміум</b> для безлімітної генерації рецептів!"
            ),
        }, lang)

    return _pick_lang({
        "en": f"🧮 Weekly generations left: <b>{rem} of {lim}</b> (resets in {reset_in}).",
        "uk": f"🧮 Залишилось генерацій цього тижня: <b>{rem} з {lim}</b> (оновлення через {reset_in}).",
    }, lang)


# ==============================================================================
# Розумний підбір магазинів та Google Maps під будь-яке місто світу
# ==============================================================================
def build_city_stores(city: str, product_query: str = "", lang: str = "uk") -> Dict[str, Any]:
    clean_city = (city or DEFAULT_CITY).strip()
    q_item = (product_query or "").strip()
    ua = is_ukraine_city(clean_city)

    maps_label = _pick_lang({
        "en": "🗺 Google Maps (stores & markets)",
        "uk": "🗺 Google Карти (магазини та ринки)",
    }, lang)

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
    super_lbl = _pick_lang({
        "en": f"🗺 Google Maps: Supermarkets ({clean_city})",
        "uk": f"🗺 Google Карти: Супермаркети ({clean_city})",
    }, lang)
    market_lbl = _pick_lang({
        "en": f"🥬 Google Maps: Markets ({clean_city})",
        "uk": f"🥬 Google Карти: Ринки та лавки ({clean_city})",
    }, lang)

    stores = [
        {"name": super_lbl, "url": f"https://www.google.com/maps/search/{maps_supermarkets}"},
        {"name": market_lbl, "url": f"https://www.google.com/maps/search/{maps_markets}"},
    ]
    if q_item:
        maps_product = quote(f"{q_item} grocery store in {clean_city}")
        buy_lbl = _pick_lang({
            "en": f"🛒 Buy «{q_item}» nearby ({clean_city})",
            "uk": f"🛒 Купити «{q_item}» поруч ({clean_city})",
        }, lang)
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
        maps_txt = {"en": "Google Maps", "pl": "Mapy Google", "uk": "Google Карти"}[lang]
        return (
            f'↳ <a href="https://silpo.ua/search?find={q}">Сільпо</a> · '
            f'<a href="https://varus.ua/search?q={q}">VARUS</a> · '
            f'<a href="https://www.atbmarket.com/sch?query={q}">АТБ</a> · '
            f'<a href="https://www.google.com/maps/search/{quote(clean_ing + " " + clean_city)}">{maps_txt}</a>'
        )
    q_maps = quote(f"{clean_ing} grocery store in {clean_city}")
    q_market = quote(f"{clean_ing} market in {clean_city}")
    store_txt = _pick_lang({
        "en": "🗺 Google Maps (stores)",
        "uk": "🗺 Google Карти (магазини)",
    }, lang)
    mkt_txt = _pick_lang({
        "en": "🥬 Nearby markets",
        "uk": "🥬 Ринки поруч",
    }, lang)
    return (
        f'↳ <a href="https://www.google.com/maps/search/{q_maps}">{store_txt}</a> · '
        f'<a href="https://www.google.com/maps/search/{q_market}">{mkt_txt}</a>'
    )


# ==============================================================================
# Робота з користувачами та преміум-статусом
# ==============================================================================
def get_or_create_user(
    telegram_id: int,
    tg_first_name: str = "",
    tg_lang: Optional[str] = None,
    tg_username: str = "",
) -> Dict[str, Any]:
    now = int(time.time())
    norm_lang = normalize_lang(tg_lang)
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)).fetchone()
        if not row:
            conn.execute(
                """
                INSERT INTO users (
                    telegram_id, tg_first_name, tg_username, custom_name, city, lang,
                    premium_until, weekly_recipes_used, week_start, pending_action, last_active, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 0, 0, ?, NULL, ?, ?)
                """,
                (telegram_id, tg_first_name or "", (tg_username or "").lstrip("@").strip(), "", DEFAULT_CITY, norm_lang, now, now, now),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)).fetchone()
        else:
            updates_needed = {}
            if tg_first_name and tg_first_name != row["tg_first_name"]:
                updates_needed["tg_first_name"] = tg_first_name
            clean_un = (tg_username or "").lstrip("@").strip()
            if clean_un and ("tg_username" not in row.keys() or clean_un != (row["tg_username"] or "")):
                updates_needed["tg_username"] = clean_un
            if int(row["week_start"] or 0) <= 0:
                updates_needed["week_start"] = now
            # Оновлюємо last_active не частіше ніж раз на 60 сек для продуктивності
            prev_active = int(row["last_active"] or 0) if "last_active" in row.keys() else 0
            if now - prev_active >= 60:
                updates_needed["last_active"] = now
            if updates_needed:
                if len(updates_needed) > 1 or "last_active" not in updates_needed:
                    updates_needed["updated_at"] = now
                set_q = ", ".join(f"{k} = ?" for k in updates_needed)
                conn.execute(
                    f"UPDATE users SET {set_q} WHERE telegram_id = ?",
                    list(updates_needed.values()) + [telegram_id],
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
    prem_until = int(data.get("premium_until") or 0)
    is_premium = prem_until > now

    plan_prem_label = {"en": "Premium", "pl": "Premium", "uk": "Преміум"}[lang]
    plan_basic_label = {"en": "Basic", "pl": "Podstawowy", "uk": "Базовий"}[lang]

    data["display_name"] = display_name
    data["is_admin"] = telegram_id in ADMIN_IDS
    data["is_premium"] = is_premium
    data["plan_label"] = plan_prem_label if is_premium else plan_basic_label
    if prem_until > now:
        data["premium_until_iso"] = datetime.fromtimestamp(prem_until, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    else:
        data["premium_until_iso"] = None
    return data


def update_user_fields(telegram_id: int, **fields: Any) -> Dict[str, Any]:
    allowed = {"custom_name", "city", "lang", "premium_until", "weekly_recipes_used", "week_start", "active_recipe_uid", "pending_action"}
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
    now = int(time.time())
    if int(user.get("premium_until") or 0) > now:
        return True
    return bool(user.get("is_premium"))


def format_premium_required_msg(lang: str, feature_name: str = "") -> str:
    feat_uk = f" («{html_lib.escape(feature_name)}»)" if feature_name else ""
    feat_ru = f" («{html_lib.escape(feature_name)}»)" if feature_name else ""
    feat_en = f" (“{html_lib.escape(feature_name)}”)" if feature_name else ""
    return {
        "en": f"🔒 Feature{feat_en} is available only on <b>ЇжLab Premium</b>. Open <b>💎 ЇжLab Premium</b> to upgrade via Telegram Stars.",
        "uk": f"🔒 Функція{feat_uk} доступна лише на тарифі <b>ЇжLab Преміум</b>. Відкрийте <b>💎 ЇжLab Преміум</b> для оплати через Telegram Stars.",
    }.get(lang, "uk")


# ==============================================================================
# Витяг контенту з посилань + Генерація реальних рецептів через Gemini API
# ==============================================================================
def extract_first_url(text: str) -> str:
    match = re.search(r"https?://[^\s<>\"'()]+", text or "", flags=re.I)
    if not match:
        return ""
    raw_u = match.group(0).rstrip(".,;:!?").strip()
    return re.sub(r"^https?://", lambda m: m.group(0).lower(), raw_u, flags=re.I)


_LOGIN_WALL_PHRASES = (
    "log in • instagram",
    "login • instagram",
    "log in or sign up",
    "create an account or log in",
    "log in to instagram",
    "log in • threads",
    "login • threads",
    "say more with threads",
    "accounts/login",
    "log into facebook",
    "log in to facebook",
    "facebook - log in or sign up",
    "see more on facebook",
    "you must log in to continue",
    "увійдіть у facebook",
    "войдите на facebook",
    "вхід у facebook",
    "sign in to x",
    "log in to x",
    "create an account or log in to instagram",
    "see instagram photos and videos",
    "welcome back to instagram",
    "watch reels and short videos",
    "discover recipes, home ideas, style inspiration",
)

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)
_CRAWLER_UAS = (
    "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)",
    "WhatsApp/2.24.18.78 A",
    "TelegramBot (like TwitterBot)",
    "Twitterbot/1.0",
)


def _is_login_or_block_text(txt: str) -> bool:
    low = (txt or "").strip().lower()
    if not low:
        return True
    return any(bad in low for bad in _LOGIN_WALL_PHRASES)


def _unwrap_redirect_url(url: str) -> str:
    if not url:
        return url
    try:
        parsed = urlparse(url)
        host = (parsed.netloc or "").lower()
        qs = parse_qs(parsed.query)
        if ("l.facebook.com" in host or "lm.facebook.com" in host or "l.instagram.com" in host) and qs.get("u"):
            return unquote(qs["u"][0]).strip()
        if "google." in host and parsed.path == "/url" and (qs.get("q") or qs.get("url")):
            return unquote((qs.get("q") or qs.get("url"))[0]).strip()
        if "youtube.com" in host and parsed.path == "/redirect" and qs.get("q"):
            return unquote(qs["q"][0]).strip()
    except Exception:
        pass
    return url


def _resolve_short_url(url: str) -> str:
    url = _unwrap_redirect_url(url)
    parsed = urlparse(url)
    host = (parsed.netloc or "").lower()
    short_hosts = (
        "pin.it", "fb.watch", "vm.tiktok.com", "vt.tiktok.com",
        "t.co", "bit.ly", "tinyurl.com", "cutt.ly", "goo.gl",
        "instagr.am", "youtu.be", "redd.it", "fb.me", "share.google",
    )
    if any(sh in host for sh in short_hosts):
        sess = _get_http_session()
        for ua in (_BROWSER_UA, _CRAWLER_UAS[0]):
            try:
                r = sess.get(
                    url,
                    headers={"User-Agent": ua, "Accept-Language": "uk-UA,uk;q=0.9,en;q=0.8"},
                    timeout=3.5,
                    allow_redirects=True,
                    stream=True,
                )
                final_u = r.url
                r.close()
                if final_u and final_u != url:
                    resolved = _unwrap_redirect_url(final_u)
                    if "login" not in resolved.lower():
                        return resolved
                    break
            except Exception:
                continue
    return url


def _extract_meta_tags_from_html(page_html: str) -> List[str]:
    found: List[str] = []
    title_m = re.search(r"<title[^>]{0,200}>([^<]{1,500})</title>", page_html, flags=re.I)
    if title_m:
        t_clean = html_lib.unescape(title_m.group(1)).strip()
        t_clean = re.sub(r"\s+", " ", t_clean)
        generic_titles = {
            "instagram", "facebook", "threads", "tiktok", "pinterest",
            "youtube", "kkinstagram", "ddinstagram", "vxinstagram", "x", "twitter", "tiktok - make your day", "make your day",
        }
        if t_clean and len(t_clean) > 4 and t_clean.lower() not in generic_titles and not _is_login_or_block_text(t_clean):
            found.append(f"Title: {t_clean[:400]}")

    wanted_keys = {
        "description", "og:title", "og:description", "twitter:title",
        "twitter:description", "pinterestapp:description", "article:tag", "keywords",
    }
    for tag in re.findall(r"<meta\b[^>]{1,3000}>", page_html, flags=re.I):
        k_m = re.search(r'(?:name|property)\s*=\s*(?:"([^"]{1,100})"|\'([^\']{1,100})\')', tag, flags=re.I)
        if not k_m:
            continue
        k_val = (k_m.group(1) or k_m.group(2) or "").strip().lower()
        if k_val not in wanted_keys:
            continue
        c_m = re.search(r'content\s*=\s*(?:"([^"]*)"|\'([^\']*)\')', tag, flags=re.I | re.S)
        if not c_m:
            continue
        raw_c = c_m.group(1) if c_m.group(1) is not None else (c_m.group(2) or "")
        m_clean = re.sub(r"\s+", " ", html_lib.unescape(raw_c)).strip()
        if not m_clean or len(m_clean) < 10 or _is_login_or_block_text(m_clean):
            continue
        if m_clean.lower() in ("facebook", "instagram", "threads", "tiktok", "pinterest", "youtube"):
            continue
        if m_clean not in found:
            found.append(m_clean[:2500])
    return found


def _extract_json_ld_recipes(page_html: str) -> List[str]:
    results: List[str] = []
    for ld_raw in re.findall(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', page_html, flags=re.I | re.S):
        raw_s = ld_raw.strip()
        if not raw_s:
            continue
        if any(k in raw_s for k in ("Recipe", "recipeIngredient", "recipeInstructions", "Article", "SocialMediaPosting", "VideoObject", "HowTo")):
            results.append(raw_s[:5000])
    return results


def _extract_embedded_text_snippets(raw_html: str, min_len: int = 25, limit: int = 8) -> List[str]:
    snippets: List[str] = []
    patterns = (
        r'"text"\s*:\s*"((?:\\.|[^"\\]){' + str(min_len) + r',3500})"',
        r'"caption"\s*:\s*"((?:\\.|[^"\\]){' + str(min_len) + r',3500})"',
        r'"description"\s*:\s*"((?:\\.|[^"\\]){' + str(min_len) + r',3500})"',
        r'"shortDescription"\s*:\s*"((?:\\.|[^"\\]){' + str(min_len) + r',3500})"',
        r'"title"\s*:\s*"((?:\\.|[^"\\]){15,500})"',
    )
    for pat in patterns:
        for tm in re.findall(pat, raw_html):
            try:
                decoded = json.loads(f'"{tm}"')
            except Exception:
                decoded = html_lib.unescape(tm)
            decoded = re.sub(r"\s+", " ", str(decoded)).strip()
            if (
                len(decoded) >= 18
                and not decoded.startswith(("http://", "https://", "{", "[", "//"))
                and not _is_login_or_block_text(decoded)
                and decoded not in snippets
            ):
                snippets.append(decoded)
            if len(snippets) >= limit:
                return snippets
    return snippets


def _extract_visible_text(page_html: str, max_chars: int = 4000) -> str:
    from html.parser import HTMLParser

    class _TextExtractor(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self.skip_depth = 0
            self.parts: List[str] = []
            self.total_len = 0

        def handle_starttag(self, tag: str, attrs: Any) -> None:
            if tag.lower() in ("script", "style", "noscript", "svg"):
                self.skip_depth += 1

        def handle_endtag(self, tag: str) -> None:
            if tag.lower() in ("script", "style", "noscript", "svg") and self.skip_depth > 0:
                self.skip_depth -= 1

        def handle_data(self, data: str) -> None:
            if self.skip_depth == 0 and self.total_len < max_chars * 2:
                s = data.strip()
                if s:
                    self.parts.append(s)
                    self.total_len += len(s) + 1

    try:
        parser = _TextExtractor()
        parser.feed(page_html[:150000])
        cleaned = re.sub(r"\s+", " ", " ".join(parser.parts)).strip()
        return cleaned[:max_chars]
    except Exception:
        cleaned = html_lib.unescape(re.sub(r"<[^>]{1,500}>", " ", page_html[:80000]))
        return re.sub(r"\s+", " ", cleaned).strip()[:max_chars]


def _resolve_facebook_share_url(url: str) -> str:
    """Розкриває facebook.com/share/r/... або /share/p/... через редирект або параметр next=."""
    try:
        r = _get_http_session().get(
            url,
            headers={"User-Agent": _CRAWLER_UAS[0], "Accept-Language": "uk-UA,uk;q=0.9,en;q=0.8"},
            timeout=3.5,
            allow_redirects=False,
            stream=True,
        )
        loc = r.headers.get("Location", "")
        r.close()
        if loc:
            if loc.startswith("/"):
                loc = "https://www.facebook.com" + loc
            lp = urlparse(loc)
            if "/login" in (lp.path or "").lower():
                nxt = parse_qs(lp.query).get("next")
                if nxt:
                    cand = unquote(nxt[0]).strip()
                    if cand.startswith("/"):
                        cand = "https://www.facebook.com" + cand
                    if "facebook.com" in cand and "/login" not in cand:
                        return cand.split("#", 1)[0]
            elif "facebook.com" in (lp.netloc or "").lower() and "/login" not in (lp.path or "").lower():
                return loc.split("#", 1)[0]
    except Exception:
        pass
    return url


def _fetch_via_jina_reader(target_url: str, timeout_sec: float = 5.0) -> str:
    """Публічний reader-екстрактор r.jina.ai для складних JS/соцмережевих сторінок."""
    if not target_url:
        return ""
    try:
        r = _get_http_session().get(
            f"https://r.jina.ai/{target_url}",
            headers={"User-Agent": _BROWSER_UA, "Accept": "text/plain"},
            timeout=timeout_sec,
        )
        if not r.ok or not r.text:
            return ""
        txt = re.sub(r"\s+", " ", r.text).strip()
        if len(txt) < 60 or _is_login_or_block_text(txt[:500]):
            return ""
        return txt[:4000]
    except Exception:
        return ""


def _get_proxy_dict() -> Optional[Dict[str, str]]:
    if not PROXY_URL:
        return None
    return {"http": PROXY_URL, "https": PROXY_URL}


def _fetch_via_ytdlp(target_url: str) -> List[str]:
    """Опціональний витяг метаданих і опису через yt-dlp з жорстким таймаутом без ретраїв."""
    out: List[str] = []
    try:
        import yt_dlp  # type: ignore
        ydl_opts: Dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "no_color": True,
            "skip_download": True,
            "extract_flat": False,
            "socket_timeout": 3,
            "retries": 0,
            "extractor_retries": 0,
            "fragment_retries": 0,
        }
        if PROXY_URL:
            ydl_opts["proxy"] = PROXY_URL
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(target_url, download=False)
            if isinstance(info, dict):
                if info.get("title"):
                    out.append(f"Video title: {str(info['title'])[:400]}")
                if info.get("description"):
                    out.append(f"Video description: {str(info['description'])[:3500]}")
                if info.get("uploader"):
                    out.append(f"Author: {str(info['uploader'])[:150]}")
    except Exception:
        pass
    return out


def _fetch_via_apify(target_url: str) -> List[str]:
    """Опціональний продакшн-парсинг Instagram/Facebook/TikTok через Apify (APIFY_TOKEN)."""
    out: List[str] = []
    if not APIFY_TOKEN or not target_url:
        return out
    low = target_url.lower()
    actor = ""
    payload: Dict[str, Any] = {}
    if "instagram.com" in low:
        actor = "apify~instagram-scraper"
        payload = {"directUrls": [target_url], "resultsType": "posts", "resultsLimit": 1}
    elif "facebook.com" in low or "fb.watch" in low:
        actor = "apify~facebook-posts-scraper"
        payload = {"startUrls": [{"url": target_url}], "resultsLimit": 1}
    elif "tiktok.com" in low:
        actor = "clockworks~tiktok-scraper"
        payload = {"postURLs": [target_url], "resultsPerPage": 1}
    if not actor:
        return out
    try:
        r = _get_http_session().post(
            f"https://api.apify.com/v2/acts/{actor}/run-sync-get-dataset-items?token={APIFY_TOKEN}",
            json=payload,
            timeout=(3.0, 12.0),
        )
        if r.ok:
            items = r.json()
            if isinstance(items, list) and items:
                it = items[0] if isinstance(items[0], dict) else {}
                for k in ("caption", "text", "title", "description", "postText"):
                    val = str(it.get(k) or "").strip()
                    if val and len(val) > 15:
                        out.append(f"Apify {k}: {val[:3500]}")
    except Exception:
        pass
    return out


def _fetch_via_supadata(target_url: str) -> List[str]:
    """Офіційний парсинг соцмереж/відео через Supadata (/v1/metadata + /v1/transcript) та /v1/web/scrape."""
    out: List[str] = []
    if not SUPADATA_API_KEY or not target_url:
        return out

    clean_u = _normalize_cache_url(target_url) or target_url
    host = (urlparse(clean_u).netloc or "").lower()
    is_media = any(sn in host for sn in (
        "instagram.com", "instagr.am", "facebook.com", "fb.watch", "fb.com",
        "tiktok.com", "youtube.com", "youtu.be", "x.com", "twitter.com", "pinterest.com", "pin.it",
    ))
    headers = {"x-api-key": SUPADATA_API_KEY}

    if is_media:
        # 1. Метадані (заголовок + повний опис посту/Reels/відео)
        meta_st = "err"
        tr_st = "skip"
        try:
            rm = _get_http_session().get(
                "https://api.supadata.ai/v1/metadata",
                params={"url": clean_u},
                headers=headers,
                timeout=(2.0, 4.0),
            )
            meta_st = str(rm.status_code)
            if rm.ok:
                jm = rm.json() or {}
                m_title = str(jm.get("title") or "").strip()
                m_desc = str(jm.get("description") or "").strip()
                m_author = jm.get("author") or {}
                if isinstance(m_author, dict):
                    au_name = str(m_author.get("displayName") or m_author.get("username") or "").strip()
                    if au_name:
                        out.append(f"Author: {au_name[:120]}")
                if m_title and not _is_login_or_block_text(m_title):
                    out.append(f"Supadata title: {m_title[:400]}")
                if m_desc and not _is_login_or_block_text(m_desc):
                    out.append(f"Supadata description: {m_desc[:3500]}")
        except Exception as exc_m:
            meta_st = type(exc_m).__name__

        # 2. Якщо опису немає або він короткий — дістаємо транскрипт/озвучку з самого відео
        is_text_post = any(seg in clean_u.lower() for seg in ("/share/p/", "/posts/", "/photos/", "/photo"))
        desc_len = sum(len(x) for x in out if "description:" in x or "title:" in x)
        if desc_len < 80 and not is_text_post:
            try:
                rt = _get_http_session().get(
                    "https://api.supadata.ai/v1/transcript",
                    params={"url": clean_u, "text": "true", "mode": "auto"},
                    headers=headers,
                    timeout=(2.0, 5.5),
                )
                tr_st = str(rt.status_code)
                if rt.ok:
                    jt = rt.json() or {}
                    if jt.get("jobId") and not jt.get("content"):
                        job_id = str(jt["jobId"])
                        time.sleep(1.2)
                        rj = _get_http_session().get(
                            f"https://api.supadata.ai/v1/transcript/{job_id}",
                            headers=headers,
                            timeout=(1.5, 3.0),
                        )
                        if rj.ok:
                            jj = rj.json() or {}
                            if jj.get("status") == "completed" and jj.get("content"):
                                jt = jj
                    tr_content = jt.get("content")
                    if isinstance(tr_content, list):
                        tr_text = " ".join(str(seg.get("text") or "") for seg in tr_content if isinstance(seg, dict))
                    else:
                        tr_text = str(tr_content or "")
                    tr_text = re.sub(r"\s+", " ", tr_text).strip()
                    if tr_text and len(tr_text) > 20:
                        out.append(f"Video transcript: {tr_text[:3500]}")
            except Exception as exc_t:
                tr_st = type(exc_t).__name__
        print(f"[SUPADATA] host={host} meta={meta_st} tr={tr_st} items={len(out)}")
        return out

    # Для звичайних сайтів / блогів
    try:
        r = _get_http_session().get(
            "https://api.supadata.ai/v1/web/scrape",
            params={"url": target_url},
            headers=headers,
            timeout=(2.0, 4.5),
        )
        if r.ok:
            j = r.json() or {}
            content = str(j.get("content") or j.get("description") or "").strip()
            if content and len(content) > 20 and not _is_login_or_block_text(content[:400]):
                out.append(f"Supadata text: {content[:3500]}")
    except Exception:
        pass
    return out


def _fetch_via_microlink(target_url: str, timeout_sec: Tuple[float, float] = (2.0, 3.5)) -> List[str]:
    """Зовнішній екстрактор метаданих api.microlink.io для обходу IP-блоків соцмереж."""
    out: List[str] = []
    if not target_url:
        return out
    try:
        r = _get_http_session().get(
            f"https://api.microlink.io/?url={quote(target_url, safe='')}",
            headers={"User-Agent": _BROWSER_UA, "Accept": "application/json"},
            timeout=timeout_sec,
        )
        if not r.ok:
            return out
        j = r.json()
        data = j.get("data") or {}
        if not isinstance(data, dict):
            return out
        title = str(data.get("title") or "").strip()
        desc = str(data.get("description") or "").strip()
        author = str(data.get("author") or "").strip()
        if title and not _is_login_or_block_text(title):
            out.append(f"Microlink title: {title[:400]}")
        if desc and not _is_login_or_block_text(desc):
            out.append(f"Microlink description: {desc[:3000]}")
        if author and not _is_login_or_block_text(author):
            out.append(f"Microlink author: {author[:200]}")
    except Exception:
        pass
    return out


def _fetch_facebook_context(url: str, collected: List[str]) -> bool:
    orig_fb = url.split("#", 1)[0].strip()
    clean_fb = _resolve_facebook_share_url(orig_fb)
    if clean_fb != orig_fb and f"Resolved Facebook URL: {clean_fb}" not in collected:
        collected.append(f"Resolved Facebook URL: {clean_fb}")

    parsed = urlparse(clean_fb)
    path_q = parsed.path + (f"?{parsed.query}" if parsed.query else "")
    mbasic_url = f"https://mbasic.facebook.com{path_q}"
    www_url = f"https://www.facebook.com{path_q}"

    attempts: List[Tuple[str, str, str]] = [
        ("html", orig_fb, _CRAWLER_UAS[0]),
        ("html", orig_fb, _CRAWLER_UAS[1]),
        ("html", www_url, _CRAWLER_UAS[0]),
        ("html", mbasic_url, _BROWSER_UA),
        ("html", f"https://www.facebook.com/plugins/post.php?href={quote(www_url, safe='')}", _BROWSER_UA),
        ("microlink", clean_fb, _BROWSER_UA),
    ]

    def _one_fb(kind: str, ep: str, ua: str) -> List[str]:
        found_items: List[str] = []
        if kind == "microlink":
            return _fetch_via_microlink(ep, timeout_sec=(2.0, 3.5))
        if kind == "jina":
            jt = _fetch_via_jina_reader(ep, timeout_sec=4.0)
            if jt:
                found_items.append(f"Facebook reader text: {jt}")
            return found_items
        try:
            r = _get_http_session().get(
                ep,
                headers={
                    "User-Agent": ua,
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": "uk-UA,uk;q=0.9,ru;q=0.8,en;q=0.7",
                },
                timeout=(1.5, 2.5),
                allow_redirects=True,
                proxies=_get_proxy_dict(),
            )
            if not r.ok or not r.text:
                return found_items
            raw = r.text[:250000]
            for m in _extract_meta_tags_from_html(raw):
                found_items.append(f"Facebook meta: {m}")
            snippets = _extract_embedded_text_snippets(raw, min_len=25, limit=6)
            if snippets:
                found_items.append("Facebook post text: " + " | ".join(snippets)[:3500])
            if "mbasic.facebook.com" in ep or "/plugins/" in ep:
                vis = _extract_visible_text(raw, max_chars=3500)
                if vis and len(vis) > 40 and not _is_login_or_block_text(vis[:300]):
                    found_items.append(f"Facebook page text: {vis}")
        except Exception:
            pass
        return found_items

    got_useful = False
    pool = ThreadPoolExecutor(max_workers=len(attempts))
    try:
        futures = [pool.submit(_one_fb, kind, ep, ua) for kind, ep, ua in attempts]
        try:
            for fut in as_completed(futures, timeout=4.5):
                try:
                    items = fut.result()
                except Exception:
                    continue
                for entry in items:
                    if entry not in collected:
                        collected.append(entry)
                        got_useful = True
                if got_useful and len("\n".join(collected)) > 250:
                    break
        except Exception:
            pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return got_useful


def _extract_mp4_from_html(raw_html: str) -> str:
    if not raw_html:
        return ""
    unescaped = raw_html.replace("\\/", "/").replace("&amp;", "&")
    pin_mp4s = re.findall(r'https://v\d*\.pinimg\.com/videos/[^\s"\'<>\\]+\.mp4', unescaped)
    if pin_mp4s:
        for pref in ("720p", "480p", "360p"):
            for u in pin_mp4s:
                if pref in u:
                    return u
        return pin_mp4s[0]
    for pat in (
        r'<meta[^>]+property=["\']og:video(?::url|:secure_url)?["\'][^>]+content=["\']([^"\']+\.mp4[^"\']*)["\']',
        r'"contentUrl"\s*:\s*"(https://[^"]+\.mp4[^"]*)"',
        r'"video_url"\s*:\s*"(https://[^"]+\.mp4[^"]*)"',
        r'"url"\s*:\s*"(https://[^"]{10,500}(?:fbcdn|scontent|cdninstagram)[^"]{0,300}\.mp4[^"]*)"',
    ):
        m = re.search(pat, unescaped, flags=re.I)
        if m:
            return m.group(1)
    return ""


def _download_video_bytes(video_url: str, max_bytes: int = 8 * 1024 * 1024) -> Optional[bytes]:
    if not video_url:
        return None
    try:
        r = _get_http_session().get(
            video_url,
            headers={"User-Agent": _BROWSER_UA},
            stream=True,
            timeout=(2.0, 5.0),
        )
        if not r.ok:
            return None
        cl = r.headers.get("Content-Length")
        if cl and int(cl) > max_bytes:
            return None
        buf = bytearray()
        for chunk in r.iter_content(chunk_size=131072):
            if not chunk:
                continue
            buf.extend(chunk)
            if len(buf) > max_bytes:
                return None
        return bytes(buf) if len(buf) > 4096 else None
    except Exception:
        return None


def _extract_direct_video_url_fallback(source_url: str) -> str:
    if not source_url:
        return ""
    host = (urlparse(source_url).netloc or "").lower()
    if "pinterest." in host or "pin.it" in host:
        try:
            r = _get_http_session().get(
                source_url,
                headers={"User-Agent": _BROWSER_UA, "Accept-Language": "uk-UA,uk;q=0.9,en;q=0.8"},
                timeout=(2.5, 5.0),
                allow_redirects=True,
            )
            if r.ok and r.text:
                mp4 = _extract_mp4_from_html(r.text[:350000])
                if mp4:
                    return mp4
        except Exception:
            pass
    if shutil.which("yt-dlp"):
        try:
            proc = subprocess.run(
                ["yt-dlp", "--no-warnings", "--no-playlist", "-g", "-f", "best[ext=mp4]/best", source_url],
                capture_output=True,
                text=True,
                timeout=8,
            )
            if proc.returncode == 0 and proc.stdout:
                for line in proc.stdout.splitlines():
                    line = line.strip()
                    if line.startswith("http") and ".mp4" in line.lower():
                        return line
        except Exception:
            pass
    return ""


def fetch_url_recipe_context(url: str) -> str:
    if not url:
        return ""

    resolved_url = _resolve_short_url(url)
    collected: List[str] = [f"Source URL: {resolved_url}"]
    if resolved_url != url:
        collected.append(f"Original URL: {url}")

    parsed_u = urlparse(resolved_url)
    host = (parsed_u.netloc or "").lower()

    # 1. YouTube (oEmbed + повний опис відео з ytInitialPlayerResponse / meta)
    if "youtube.com" in host or "youtu.be" in host:
        try:
            oe = requests.get(
                f"https://www.youtube.com/oembed?url={quote(resolved_url, safe='')}&format=json",
                timeout=5,
            )
            if oe.ok:
                j = oe.json()
                if j.get("title"):
                    collected.append(f"Video title: {j['title']}")
                if j.get("author_name"):
                    collected.append(f"Channel: {j['author_name']}")
        except Exception:
            pass
        try:
            yt_target = resolved_url
            if "/shorts/" in parsed_u.path:
                vid = parsed_u.path.split("/shorts/", 1)[1].split("/", 1)[0]
                if vid:
                    yt_target = f"https://www.youtube.com/watch?v={vid}"
            ry = _get_http_session().get(yt_target, headers={"User-Agent": _BROWSER_UA, "Accept-Language": "uk-UA,uk;q=0.9,en;q=0.8"}, timeout=7)
            if ry.ok and ry.text:
                raw_yt = ry.text[:350000]
                sd_m = re.search(r'"shortDescription"\s*:\s*"((?:\\.|[^"\\]){15,5000})"', raw_yt)
                if sd_m:
                    try:
                        desc_txt = json.loads(f'"{sd_m.group(1)}"')
                    except Exception:
                        desc_txt = html_lib.unescape(sd_m.group(1))
                    if desc_txt.strip():
                        collected.append(f"YouTube description: {desc_txt.strip()[:4000]}")
        except Exception:
            pass

    # 2. TikTok (спочатку швидкий Supadata якщо є ключ, далі паралельно tikwm API + oEmbed)
    elif "tiktok.com" in host:
        if SUPADATA_API_KEY:
            sup_tk = _fetch_via_supadata(resolved_url)
            if sup_tk:
                collected.extend(sup_tk)
                if sum(len(x) for x in sup_tk if not x.startswith("Author:")) >= 80:
                    return "\n".join(collected)[:9500]
        def _tk_oembed(target_u: str) -> List[str]:
            out: List[str] = []
            try:
                oe = _get_http_session().get(
                    f"https://www.tiktok.com/oembed?url={quote(target_u, safe='')}",
                    timeout=(2.0, 3.5),
                )
                if oe.ok:
                    j = oe.json()
                    if j.get("title"):
                        out.append(f"TikTok description: {j['title']}")
                    if j.get("author_name"):
                        out.append(f"TikTok author: {j['author_name']}")
            except Exception:
                pass
            return out

        def _tk_tikwm(target_u: str) -> List[str]:
            out: List[str] = []
            try:
                rw = _get_http_session().get(
                    f"https://www.tikwm.com/api/?url={quote(target_u, safe='')}",
                    headers={"User-Agent": _BROWSER_UA},
                    timeout=(2.0, 4.0),
                )
                if rw.ok:
                    d = (rw.json() or {}).get("data") or {}
                    if isinstance(d, dict):
                        if d.get("title"):
                            out.append(f"TikTok video caption: {str(d['title'])[:3500]}")
                        au = (d.get("author") or {}).get("nickname") or (d.get("author") or {}).get("unique_id")
                        if au:
                            out.append(f"TikTok author: {au}")
            except Exception:
                pass
            return out

        pool = ThreadPoolExecutor(max_workers=2)
        try:
            futs = [pool.submit(_tk_tikwm, resolved_url), pool.submit(_tk_oembed, resolved_url)]
            try:
                for fut in as_completed(futs, timeout=4.5):
                    for entry in fut.result() or []:
                        if entry not in collected:
                            collected.append(entry)
                    if any("TikTok video caption:" in c or "TikTok description:" in c for c in collected):
                        break
            except Exception:
                pass
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    # 3. Facebook (спочатку Supadata якщо є ключ, інакше паралельний mobile/crawler/plugins витяг)
    elif "facebook.com" in host or "fb.com" in host or "fb.watch" in host or "fb.me" in host:
        if SUPADATA_API_KEY:
            sup_fb = _fetch_via_supadata(resolved_url)
            if sup_fb:
                collected.extend(sup_fb)
                if sum(len(x) for x in sup_fb if not x.startswith("Author:")) >= 80:
                    return "\n".join(collected)[:9500]
        _fetch_facebook_context(resolved_url, collected)
        return "\n".join(collected)[:9500]

    # 4. Threads (Meta) — паралельний витяг через TelegramBot/crawler UA + microlink + jina + відео MP4
    elif "threads.net" in host or "threads.com" in host:
        clean_th_url = resolved_url.split("?", 1)[0].rstrip("/")
        alt_th_url = clean_th_url.replace("threads.com", "threads.net") if "threads.com" in clean_th_url else clean_th_url.replace("threads.net", "threads.com")
        th_variants = [
            ("html", clean_th_url, _CRAWLER_UAS[2]),
            ("html", clean_th_url, _CRAWLER_UAS[0]),
            ("html", f"{clean_th_url}/embed", _CRAWLER_UAS[0]),
            ("microlink", clean_th_url, _BROWSER_UA),
            ("jina", alt_th_url, _BROWSER_UA),
        ]

        def _one_th(kind: str, ep: str, ua: str) -> List[str]:
            out: List[str] = []
            if kind == "microlink":
                return _fetch_via_microlink(ep, timeout_sec=(1.8, 3.0))
            if kind == "jina":
                jt = _fetch_via_jina_reader(ep, timeout_sec=3.5)
                if jt:
                    out.append(f"Threads reader text: {jt}")
                return out
            try:
                r_th = _get_http_session().get(
                    ep,
                    headers={
                        "User-Agent": ua,
                        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                        "Accept-Language": "uk-UA,uk;q=0.9,ru;q=0.8,en;q=0.7",
                    },
                    timeout=(1.5, 2.5),
                    allow_redirects=True,
                )
                if not r_th.ok or not r_th.text:
                    return out
                raw_th = r_th.text[:120000]
                for m_clean in _extract_meta_tags_from_html(raw_th):
                    out.append(f"Threads meta: {m_clean}")
                json_texts = _extract_embedded_text_snippets(raw_th, min_len=25, limit=6)
                if json_texts:
                    out.append("Threads post text: " + " | ".join(json_texts)[:3500])
                mp4_u = _extract_mp4_from_html(r_th.text[:350000])
                if mp4_u:
                    out.append(f"Video MP4 URL: {mp4_u}")
                if "/embed" in ep:
                    th_txt = _extract_visible_text(raw_th, max_chars=3000)
                    if th_txt and len(th_txt) > 35 and not _is_login_or_block_text(th_txt[:300]):
                        out.append(f"Threads embed text: {th_txt}")
            except Exception:
                pass
            return out

        pool = ThreadPoolExecutor(max_workers=len(th_variants))
        try:
            futs = [pool.submit(_one_th, k, e, u) for k, e, u in th_variants]
            try:
                for fut in as_completed(futs, timeout=3.8):
                    for entry in fut.result() or []:
                        if entry not in collected:
                            collected.append(entry)
                    if len("\n".join(collected)) > 520:
                        break
            except Exception:
                pass
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        return "\n".join(collected)[:9500]

    # 5. Instagram (пости, Reels, каруселі) — спочатку швидкий Supadata (якщо є ключ), інакше embed/дзеркала
    elif "instagram.com" in host or "instagr.am" in host:
        if SUPADATA_API_KEY:
            sup_ig = _fetch_via_supadata(resolved_url)
            if sup_ig:
                collected.extend(sup_ig)
                ig_text_len = sum(len(x) for x in sup_ig if not x.startswith("Author:"))
                if ig_text_len >= 80:
                    return "\n".join(collected)[:9500]
        clean_ig_url = resolved_url.split("?", 1)[0].rstrip("/") + "/"
        sc_m = re.search(r"/(?:reel|reels|p|tv)/([A-Za-z0-9_-]+)", clean_ig_url)
        ig_variants: List[Tuple[str, str, str]] = [
            ("html", clean_ig_url, _CRAWLER_UAS[0]),
            ("embed", f"{clean_ig_url}embed/captioned/", _BROWSER_UA),
            ("microlink", clean_ig_url, _BROWSER_UA),
        ]
        if sc_m:
            sc = sc_m.group(1)
            ig_variants.append(("html", f"https://www.kkinstagram.com/reel/{sc}/", _CRAWLER_UAS[2]))
            ig_variants.append(("html", f"https://www.ddinstagram.com/reel/{sc}/", _CRAWLER_UAS[2]))

        def _one_ig(kind: str, ep: str, ua: str) -> List[str]:
            out: List[str] = []
            if kind == "microlink":
                return _fetch_via_microlink(ep, timeout_sec=(2.0, 3.5))
            try:
                r_ig = _get_http_session().get(
                    ep,
                    headers={"User-Agent": ua, "Accept-Language": "uk-UA,uk;q=0.9,ru;q=0.8,en;q=0.7"},
                    timeout=(1.8, 3.0),
                    allow_redirects=True,
                    proxies=_get_proxy_dict(),
                )
                if not r_ig.ok or not r_ig.text:
                    return out
                raw_ig = r_ig.text[:250000]
                if kind == "embed":
                    cap_m = re.search(r'<div[^>]*class=["\'][^"\']*Caption[^"\']*["\'][^>]*>(.*?)</div>', raw_ig, flags=re.I | re.S)
                    if cap_m:
                        cap_clean = html_lib.unescape(re.sub(r"<[^>]+>", " ", cap_m.group(1)))
                        cap_clean = re.sub(r"\s+", " ", cap_clean).strip()
                        if len(cap_clean) > 20 and not _is_login_or_block_text(cap_clean[:300]):
                            out.append(f"Instagram caption: {cap_clean[:3500]}")
                for m_clean in _extract_meta_tags_from_html(raw_ig):
                    out.append(f"Instagram meta: {m_clean}")
                emb_snips = _extract_embedded_text_snippets(raw_ig, min_len=25, limit=5)
                if emb_snips:
                    out.append("Instagram text: " + " | ".join(emb_snips)[:3000])
            except Exception:
                pass
            return out

        pool = ThreadPoolExecutor(max_workers=len(ig_variants))
        try:
            futs = [pool.submit(_one_ig, k, e, u) for k, e, u in ig_variants]
            try:
                for fut in as_completed(futs, timeout=4.2):
                    for entry in fut.result() or []:
                        if entry not in collected:
                            collected.append(entry)
                    if len("\n".join(collected)) > 180:
                        break
            except Exception:
                pass
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        return "\n".join(collected)[:9500]

    # 5b. Pinterest (oEmbed + TelegramBot UA + Microlink)
    elif "pinterest." in host or "pin.it" in host:
        def _pin_oembed(target_u: str) -> List[str]:
            out: List[str] = []
            try:
                ro = _get_http_session().get(
                    f"https://www.pinterest.com/oembed.json?url={quote(target_u, safe='')}",
                    headers={"User-Agent": _CRAWLER_UAS[2]},
                    timeout=(2.0, 3.5),
                )
                if ro.ok:
                    jo = ro.json() or {}
                    if jo.get("title"):
                        out.append(f"Pinterest title: {str(jo['title'])[:400]}")
                    if jo.get("author_name"):
                        out.append(f"Pinterest author: {str(jo['author_name'])[:120]}")
            except Exception:
                pass
            return out

        def _pin_html(target_u: str, ua: str) -> List[str]:
            out: List[str] = []
            try:
                rp = _get_http_session().get(
                    target_u,
                    headers={"User-Agent": ua, "Accept-Language": "uk-UA,uk;q=0.9,ru;q=0.8,en;q=0.7"},
                    timeout=(2.0, 3.5),
                    allow_redirects=True,
                )
                if rp.ok and rp.text:
                    raw_p = rp.text[:250000]
                    for m_clean in _extract_meta_tags_from_html(raw_p):
                        out.append(f"Pinterest meta: {m_clean}")
                    for ld_block in _extract_json_ld_recipes(raw_p):
                        out.append(f"Structured Recipe JSON-LD: {ld_block}")
                        break
                    emb_p = _extract_embedded_text_snippets(raw_p, min_len=25, limit=5)
                    if emb_p:
                        out.append("Pinterest text: " + " | ".join(emb_p)[:3000])
                    mp4_u = _extract_mp4_from_html(raw_p)
                    if mp4_u:
                        out.append(f"Video MP4 URL: {mp4_u}")
            except Exception:
                pass
            return out

        pool = ThreadPoolExecutor(max_workers=4)
        try:
            futs = [
                pool.submit(_pin_oembed, resolved_url),
                pool.submit(_pin_html, resolved_url, _CRAWLER_UAS[2]),
                pool.submit(_pin_html, resolved_url, _CRAWLER_UAS[0]),
                pool.submit(_fetch_via_microlink, resolved_url, (2.0, 3.5)),
            ]
            try:
                for fut in as_completed(futs, timeout=4.0):
                    for entry in fut.result() or []:
                        if entry not in collected:
                            collected.append(entry)
                    if len("\n".join(collected)) > 240:
                        break
            except Exception:
                pass
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        return "\n".join(collected)[:9500]

    # 6. X / Twitter
    elif "x.com" in host or "twitter.com" in host:
        try:
            fx_url = re.sub(r"https?://(?:www\.)?(?:x|twitter)\.com", "https://api.fxtwitter.com", resolved_url.split("?", 1)[0])
            rfx = _get_http_session().get(fx_url, headers={"User-Agent": _BROWSER_UA}, timeout=6)
            if rfx.ok:
                j = rfx.json()
                tw = j.get("tweet") or {}
                if tw.get("text"):
                    collected.append(f"X/Twitter post text: {tw['text'][:3500]}")
                if (tw.get("author") or {}).get("name"):
                    collected.append(f"Author: {tw['author']['name']}")
        except Exception:
            pass
        try:
            oe = requests.get(
                f"https://publish.twitter.com/oembed?url={quote(resolved_url, safe='')}",
                timeout=5,
            )
            if oe.ok:
                j = oe.json()
                if j.get("html"):
                    tw_txt = _extract_visible_text(j["html"], max_chars=2500)
                    if tw_txt:
                        collected.append(f"X/Twitter oEmbed: {tw_txt}")
        except Exception:
            pass

    # 7. Telegram (t.me)
    elif "t.me" in host or "telegram.me" in host:
        clean_tg = resolved_url.split("?", 1)[0].rstrip("/")
        try:
            rtg = _get_http_session().get(f"{clean_tg}?embed=1", headers={"User-Agent": _BROWSER_UA}, timeout=6)
            if rtg.ok and rtg.text:
                msg_m = re.search(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', rtg.text, flags=re.I | re.S)
                if msg_m:
                    tg_txt = _extract_visible_text(msg_m.group(1), max_chars=4000)
                    if tg_txt:
                        collected.append(f"Telegram post text: {tg_txt}")
        except Exception:
            pass

    # 8. Reddit
    elif "reddit.com" in host:
        clean_rd = resolved_url.split("?", 1)[0].rstrip("/")
        try:
            rrd = _get_http_session().get(f"{clean_rd}.json", headers={"User-Agent": "IjLabRecipeBot/1.0"}, timeout=6)
            if rrd.ok:
                j = rrd.json()
                if isinstance(j, list) and j:
                    post = ((j[0].get("data") or {}).get("children") or [{}])[0].get("data") or {}
                    if post.get("title"):
                        collected.append(f"Reddit title: {post['title']}")
                    if post.get("selftext"):
                        collected.append(f"Reddit post text: {post['selftext'][:4000]}")
        except Exception:
            pass

    # 9. Універсальний витяг HTML (сайти, Pinterest, блоги, медіа) + швидкий crawler fallback
    if len("\n".join(collected)) > 260:
        return "\n".join(collected)[:9500]

    def _parse_html_into_collected(page_html: str) -> None:
        for m_clean in _extract_meta_tags_from_html(page_html):
            entry = f"Meta: {m_clean}"
            if entry not in collected:
                collected.append(entry)
        for ld_block in _extract_json_ld_recipes(page_html):
            entry = f"Structured Recipe JSON-LD: {ld_block}"
            if entry not in collected:
                collected.append(entry)
                break
        emb_snippets = _extract_embedded_text_snippets(page_html, min_len=25, limit=6)
        if emb_snippets:
            entry = "Embedded page snippets: " + " | ".join(emb_snippets)[:3000]
            if entry not in collected:
                collected.append(entry)
        body_txt = _extract_visible_text(page_html, max_chars=4000)
        if body_txt and len(body_txt) > 60 and not _is_login_or_block_text(body_txt[:350]):
            entry = f"Page text excerpt: {body_txt}"
            if entry not in collected:
                collected.append(entry)

    def _fetch_html(ua: str, to_sec: float = 4.5) -> str:
        try:
            resp = _get_http_session().get(
                resolved_url,
                headers={
                    "User-Agent": ua,
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": "uk-UA,uk;q=0.9,ru;q=0.8,en;q=0.7",
                },
                timeout=to_sec,
                allow_redirects=True,
            )
            if resp.ok and resp.text:
                return resp.text[:250000]
        except Exception:
            pass
        return ""

    first_html = _fetch_html(_BROWSER_UA, to_sec=4.5)
    if first_html:
        _parse_html_into_collected(first_html)

    if len("\n".join(collected)) <= 320 and "instagram.com" not in host and "threads." not in host:
        fallback_uas = [_CRAWLER_UAS[0]] if "pinterest." in host else [_CRAWLER_UAS[0], _CRAWLER_UAS[1]]
        pool = ThreadPoolExecutor(max_workers=len(fallback_uas))
        try:
            futures = [pool.submit(_fetch_html, ua, 4.0) for ua in fallback_uas]
            try:
                for fut in as_completed(futures, timeout=4.2):
                    html_chunk = fut.result()
                    if html_chunk:
                        _parse_html_into_collected(html_chunk)
                        if len("\n".join(collected)) > 450:
                            break
            except Exception:
                pass
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    return "\n".join(collected)[:9500]


def _lookup_url_via_gemini_search(url: str) -> str:
    """Резервний пошук публічних деталей про URL через Gemini Google Search Grounding."""
    if not GEMINI_API_KEY or not url:
        return ""
    search_prompt = (
        f"Find the exact dish name, recipe ingredients, and post/video description for this URL: {url}. "
        f"Return a concise plain-text summary of what dish or recipe is shown at this link. "
        f"If nothing public is indexed for this exact link, reply strictly with NO_PUBLIC_INFO."
    )
    for model_name in ("gemini-2.5-flash",):
        try:
            endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
            resp = _get_http_session().post(
                endpoint,
                json={
                    "contents": [{"parts": [{"text": search_prompt}]}],
                    "tools": [{"google_search": {}}],
                    "generationConfig": {"temperature": 0.1, "maxOutputTokens": 600},
                },
                timeout=(2.0, 4.0),
            )
            if not resp.ok:
                continue
            cands = resp.json().get("candidates") or []
            if not cands:
                return ""
            parts = (cands[0].get("content") or {}).get("parts") or []
            txt = " ".join(str(p.get("text") or "") for p in parts).strip()
            if txt and "NO_PUBLIC_INFO" not in txt.upper():
                return f"Web search lookup for URL: {txt[:3000]}"
            return ""
        except Exception:
            continue
    return ""


def _clean_json_text(raw: str) -> str:
    txt = (raw or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.I)
        txt = re.sub(r"\s*```$", "", txt)
    start = txt.find("{")
    end = txt.rfind("}")
    if start != -1 and end != -1 and end > start:
        txt = txt[start:end + 1]
    txt = re.sub(r",\s*([}\]])", r"\1", txt)
    txt = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", txt)
    return txt.strip()


def _parse_ai_json(raw: str) -> Dict[str, Any]:
    """Robustly parse JSON from LLM responses, recovering from minor syntax/escaping glitches."""
    cleaned = _clean_json_text(raw)
    try:
        data = json.loads(cleaned)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass

    # Attempt 1: strict=False allows unescaped newlines/tabs inside JSON string literals
    try:
        data = json.loads(cleaned, strict=False)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass

    # Attempt 2: repair unescaped inner double quotes inside JSON string values
    repaired_chars: List[str] = []
    in_string = False
    escape = False
    n = len(cleaned)
    for idx, ch in enumerate(cleaned):
        if escape:
            repaired_chars.append(ch)
            escape = False
            continue
        if ch == "\\":
            repaired_chars.append(ch)
            escape = True
            continue
        if ch == '"':
            if not in_string:
                in_string = True
                repaired_chars.append(ch)
            else:
                j = idx + 1
                while j < n and cleaned[j] in " \t\r\n":
                    j += 1
                next_ch = cleaned[j] if j < n else ""
                if next_ch in (",", "}", "]", ":", ""):
                    in_string = False
                    repaired_chars.append(ch)
                else:
                    repaired_chars.append('\\"')
        else:
            if in_string and ch == "\n":
                repaired_chars.append("\\n")
            elif in_string and ch == "\r":
                continue
            else:
                repaired_chars.append(ch)

    repaired = re.sub(r",\s*([}\]])", r"\1", "".join(repaired_chars))
    data = json.loads(repaired, strict=False)
    if isinstance(data, dict):
        return data
    raise json.JSONDecodeError("Parsed AI output is not a JSON object", cleaned, 0)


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


def _call_groq_chat(
    sys_prompt: str,
    user_content: str,
    json_mode: bool = False,
    temperature: float = 0.35,
    timeout: int = 20,
) -> str:
    if not GROQ_API_KEY:
        raise RuntimeError("MISSING_GROQ_API_KEY")

    deprecated_groq = {"llama3-8b-8192", "llama3-70b-8192", "mixtral-8x7b-32768", "gemma2-9b-it"}
    models_to_try = [GROQ_MODEL] if (GROQ_MODEL and GROQ_MODEL not in deprecated_groq) else []
    for fb in ("llama-3.3-70b-versatile", "llama-3.1-8b-instant", "openai/gpt-oss-120b", "meta-llama/llama-4-scout-17b-16e-instruct"):
        if fb not in models_to_try:
            models_to_try.append(fb)

    last_err = "Groq API request failed"
    for model_name in models_to_try:
        try:
            payload: Dict[str, Any] = {
                "model": model_name,
                "messages": [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_content},
                ],
                "temperature": temperature,
                "max_tokens": 3000,
            }
            if json_mode:
                payload["response_format"] = {"type": "json_object"}

            resp = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {GROQ_API_KEY}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=timeout,
            )
            if not resp.ok:
                last_err = f"Groq HTTP {resp.status_code}: {resp.text[:220]}"
                continue
            choices = resp.json().get("choices") or []
            if not choices:
                last_err = "Empty choices from Groq"
                continue
            content = (choices[0].get("message") or {}).get("content") or ""
            if content.strip():
                return content.strip()
        except Exception as exc:
            last_err = str(exc)

    raise RuntimeError(last_err)


def _normalize_recipe_dict(parsed: Dict[str, Any], source_url: str = "") -> Optional[Dict[str, Any]]:
    if not isinstance(parsed, dict):
        return None
    if not parsed.get("title"):
        parsed["title"] = parsed.get("dish_name") or parsed.get("name") or parsed.get("recipe_name") or ""
    if not parsed.get("title") or not parsed.get("ingredients"):
        return None
    parsed["source_url"] = source_url
    try:
        parsed["servings"] = max(1, int(float(parsed.get("servings") or 2)))
    except (TypeError, ValueError):
        parsed["servings"] = 2
    if not isinstance(parsed.get("steps"), list):
        parsed["steps"] = [str(parsed.get("steps"))] if parsed.get("steps") else []
    if not isinstance(parsed.get("airfryer_steps"), list):
        parsed["airfryer_steps"] = []
    parsed["chef_tip"] = str(parsed.get("chef_tip") or "").strip()
    parsed["airfryer_tip"] = str(parsed.get("airfryer_tip") or "").strip()
    norm_ings = []
    for item in parsed.get("ingredients", []):
        if isinstance(item, dict) and item.get("name"):
            emo_val = str(item.get("emoji") or "").strip()
            if emo_val and not re.match(r"^[\U0001F300-\U0001FAFF\u2600-\u27BF]", emo_val):
                emo_val = ""
            ing_obj = {
                "name": str(item.get("name", "")).strip(),
                "amount": str(item.get("amount", "")).strip(),
            }
            if emo_val:
                ing_obj["emoji"] = emo_val[:4]
            norm_ings.append(ing_obj)
        elif isinstance(item, str) and item.strip():
            norm_ings.append({"name": item.strip(), "amount": ""})
    if not norm_ings:
        return None
    parsed["ingredients"] = norm_ings
    return parsed


def adapt_recipe_for_airfryer(recipe: Dict[str, Any], af: Optional[Dict[str, Any]], lang: str = "uk") -> str:
    if not GEMINI_API_KEY:
        raise RuntimeError("MISSING_GEMINI_API_KEY")
    lang_name = {"uk": "Ukrainian", "en": "English", "pl": "Polish"}.get(lang, "Ukrainian")
    if af:
        af_desc = f"{af['model_name']} (basket capacity: {af['volume_l']} L, heating power: {af['power_w']} W)"
    else:
        af_desc = "standard 5.0 L / 1700 W air fryer (no specific user profile set yet)"

    ings = ", ".join(f"{i.get('name', '')} ({i.get('amount', '')})" for i in recipe.get("ingredients", []))
    steps = " | ".join(recipe.get("steps", []))
    vol_val = af['volume_l'] if af else 5.0
    pwr_val = af['power_w'] if af else 1700
    if lang == "uk":
        struct_block = (
            f"Обов'язково оформи відповідь УКРАЇНСЬКОЮ МОВОЮ (включаючи всі заголовки пунктів, без англійських назв секцій) у вигляді 4 чітких пунктів:\n"
            f"• <b>1. Розігрів і підготовка:</b> Точна температура та хвилини розігріву (або вкажіть, чи не потрібен розігрів для {pwr_val} Вт), змащування олією, пергамент/фольга/перфорована вставка без блокування потоку повітря.\n"
            f"• <b>2. Завантаження чаші ({vol_val} л):</b> Точні поради щодо порцій та шарів для об'єму {vol_val} л (готувати в 1 захід чи розділити на 2, щоб уникнути пропарювання).\n"
            f"• <b>3. Температура і час ({pwr_val} Вт):</b> Температура в °C та точний час у хвилинах (за потреби з поділом на етапи), адаптовані під потужність {pwr_val} Вт.\n"
            f"• <b>4. Перемішування / перевертання та готовність:</b> На якій хвилині струсити кошик або перевернути шматочки та ознаки повної готовності страви."
        )
    else:
        struct_block = (
            f"Structure the adaptation clearly into 4 concise, actionable points in English:\n"
            f"• <b>1. Preheating & Prep:</b> Exact preheat temperature & minutes (or state if no preheat is needed for {pwr_val} W), oil spray/brushing, parchment/foil/perforated liner placement so airflow isn't blocked.\n"
            f"• <b>2. Basket Load ({vol_val} L):</b> Exact portion/layer guidance for {vol_val} L capacity (whether to cook in 1 batch or split into 2 batches to prevent steaming).\n"
            f"• <b>3. Temp & Time ({pwr_val} W):</b> Calibrated °C and exact minutes (split into phases if needed, e.g., initial crisp + finish) adjusted for {pwr_val} W wattage.\n"
            f"• <b>4. Shaking / Flipping & Doneness:</b> Exact minute(s) to shake basket or flip pieces, plus visual/internal temperature doneness cue."
        )
    sys_prompt = (
        f"You are an expert air-fryer culinary technologist for the ЇжLab app. "
        f"Respond strictly in {lang_name}. NEVER use English section titles when the user language is Ukrainian. "
        f"Output clean Telegram HTML using ONLY <b>, <i>, and • bullet points (NO Markdown ** or #). "
        f"Adapt the exact dish «{recipe.get('title', '')}» specifically for this air fryer model: {af_desc}. "
        f"Ingredients: {ings}. Original recipe steps: {steps}.\n\n{struct_block}"
    )
    env_model = (os.getenv("GEMINI_MODEL") or "").strip()
    models_to_try = [env_model] if env_model else []
    for fallback_m in ("gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-3-flash-preview", "gemini-3.1-flash-lite-preview"):
        if fallback_m not in models_to_try:
            models_to_try.append(fallback_m)
    last_err = "Airfryer adaptation failed"
    for model_name in models_to_try:
        try:
            endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
            resp = requests.post(
                endpoint,
                json={
                    "contents": [{"parts": [{"text": sys_prompt}]}],
                    "generationConfig": {
                        "temperature": 0.3,
                        **({"thinkingConfig": {"thinkingBudget": 0}} if "2.5" in model_name else {}),
                    },
                },
                timeout=20,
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
    progress_cb: Optional[Any] = None,
) -> Dict[str, Any]:
    if not GEMINI_API_KEY and not GROQ_API_KEY:
        raise RuntimeError("MISSING_GEMINI_API_KEY")

    source_url = extract_first_url(prompt_text)
    extra_user_txt_pre = re.sub(r"https?://\S+", "", prompt_text).strip()
    if source_url and not extra_user_txt_pre and not active_af:
        cached_rec = get_cached_url_recipe(source_url, lang)
        if cached_rec:
            return cached_rec

    if source_url and progress_cb:
        try:
            progress_cb("extract")
        except Exception:
            pass
    t_ext0 = time.monotonic()
    url_context = fetch_url_recipe_context(source_url) if source_url else ""
    t_ctx_done = time.monotonic()
    if source_url:
        real_chars = sum(
            len(ln) for ln in url_context.splitlines()
            if ln.strip() and not ln.startswith((
                "Source URL:", "Original URL:", "Resolved Facebook URL:",
                "Video MP4 URL:", "Pinterest author:", "Author:"
            ))
        )
        has_direct_mp4 = "Video MP4 URL:" in url_context
        if real_chars < 320 and not has_direct_mp4:
            pro_fns = []
            if SUPADATA_API_KEY:
                pro_fns.append(_fetch_via_supadata)
            elif APIFY_TOKEN:
                pro_fns.append(_fetch_via_apify)
            _src_h = (urlparse(source_url).netloc or "").lower()
            _skip_ytdlp = SUPADATA_API_KEY and any(sn in _src_h for sn in ("instagram.com", "instagr.am", "facebook.com", "fb.watch", "fb.com", "threads.", "tiktok.com"))
            if not _skip_ytdlp:
                pro_fns.append(_fetch_via_ytdlp)
            pro_pool = ThreadPoolExecutor(max_workers=len(pro_fns))
            try:
                pro_futs = [pro_pool.submit(fn, source_url) for fn in pro_fns]
                try:
                    for fut in as_completed(pro_futs, timeout=11.0):
                        try:
                            extra_items = fut.result() or []
                        except Exception:
                            extra_items = []
                        if extra_items:
                            url_context = (url_context + "\n" + "\n".join(extra_items)).strip()
                            if any(x.startswith("Video transcript:") or len(x) > 160 for x in extra_items):
                                break
                except Exception:
                    pass
            finally:
                pro_pool.shutdown(wait=False, cancel_futures=True)
        t_pro_done = time.monotonic()
        print(f"[EXTRACT] url={source_url[:70]} t_ctx={t_ctx_done - t_ext0:.2f}s t_pro={t_pro_done - t_ctx_done:.2f}s real_chars={real_chars}")
    if source_url:
        content_lines = [
            ln for ln in url_context.splitlines()
            if ln.strip() and not ln.startswith(("Source URL:", "Original URL:", "Resolved Facebook URL:"))
        ]
        src_host_chk = (urlparse(source_url).netloc or "").lower()
        is_social_host = any(sn in src_host_chk for sn in ("facebook.com", "fb.com", "fb.watch", "fb.me", "instagram.com", "instagr.am", "threads.net", "threads.com", "tiktok.com"))
        if not content_lines and not is_social_host:
            search_extra = _lookup_url_via_gemini_search(source_url)
            if search_extra:
                url_context = f"{url_context}\n{search_extra}".strip()
                content_lines.append(search_extra)
        extra_user_txt = re.sub(r"https?://\S+", "", prompt_text).strip()
        if not content_lines and len(extra_user_txt) < 4:
            src_host = (urlparse(source_url).netloc or "").lower()
            if any(sn in src_host for sn in ("facebook.com", "fb.com", "fb.watch", "fb.me", "instagram.com", "threads.net", "threads.com")):
                raise RuntimeError("PRIVATE_SOCIAL_LINK")

    lang_name = {"uk": "Ukrainian", "en": "English", "pl": "Polish"}.get(lang, "Ukrainian")
    af_clause = (
        f"Calibrate airfryer_tip and airfryer_steps specifically for the user's air fryer: {active_af['model_name']} ({active_af['volume_l']} L capacity, {active_af['power_w']} W power), specifying preheat, exact °C, minutes, batch load for {active_af['volume_l']} L, and flip/shake timing."
        if active_af
        else "Provide detailed air fryer instructions in airfryer_tip and step-by-step airfryer_steps (preheat, °C, minutes, basket load, and flip/shake timing)."
    )

    sys_prompt = (
        f"You are an expert chef and nutritionist for the ЇжLab culinary app. "
        f"Respond strictly in {lang_name}. "
        f"CRITICAL RULE: Generate a recipe STRICTLY matching the dish, caption, or video/social link provided by the user. "
        f"NEVER invent or substitute a generic or unrelated dish (like salmon & broccoli) when a link or specific dish is given! "
        f"If a URL (from Facebook, Instagram, Threads, TikTok, or any social network/website) has no public caption/text available in the extracted context, DO NOT invent a random dish like 'Хрустка картопля з пармезаном' or 'Лосось у медово-гірчичній глазурі'. Instead, set title to a neutral placeholder in {lang_name} stating that the post/video caption is private or unavailable from the link alone (e.g. 'Рецепт за посиланням (опис публікації закритий)') and briefly note in steps that the user can paste the text/ingredients or send a screenshot or photo of the recipe. "
        f"Calculate realistic calories (kcal) and macros (protein p, fat f, carbs c) per 100g and per serving based on the actual ingredients. "
        f"{af_clause} "
        f"Return ONLY valid JSON with these exact keys:\n"
        f'{{\n'
        f'  "title": "Exact dish name in {lang_name}",\n'
        f'  "servings": 2,\n'
        f'  "ingredients": [{{"name": "Ingredient name", "amount": "weight or volume", "emoji": "1 best food/drink emoji"}}],\n'
        f'  "steps": ["Detailed standard cooking step 1 with fitting culinary emojis", "Detailed standard cooking step 2"],\n'
        f'  "airfryer_steps": ["Detailed air fryer step 1 with °C, minutes & emojis", "Detailed air fryer step 2"],\n'
        f'  "nutrition_per_serving": {{"kcal": 350, "weight_g": 280, "p": 28.0, "f": 14.0, "c": 22.0}},\n'
        f'  "nutrition_per_100g": {{"kcal": 125, "p": 10.0, "f": 5.0, "c": 7.8}},\n'
        f'  "chef_tip": "Practical pro chef secret or serving/texture tip for this exact dish in {lang_name} with 2-3 fitting emojis",\n'
        f'  "airfryer_tip": "Exact air fryer temperature in °C, cooking time in minutes, and flipping/shaking tip in {lang_name} with emojis"\n'
        f'}}'
    )

    video_mp4_b64 = ""
    if source_url and GEMINI_API_KEY:
        real_text_chars = sum(
            len(ln) for ln in url_context.splitlines()
            if ln.strip() and not ln.startswith((
                "Source URL:", "Original URL:", "Resolved Facebook URL:",
                "Video MP4 URL:", "Pinterest author:", "Author:"
            ))
        )
        if real_text_chars < 320:
            mp4_match = re.search(r"^Video MP4 URL:\s*(https://\S+)", url_context, flags=re.M)
            mp4_url = mp4_match.group(1).strip() if mp4_match else _extract_direct_video_url_fallback(source_url)
            if mp4_url:
                if progress_cb:
                    try:
                        progress_cb("video")
                    except Exception:
                        pass
                v_bytes = _download_video_bytes(mp4_url, max_bytes=8 * 1024 * 1024)
                if v_bytes:
                    video_mp4_b64 = base64.b64encode(v_bytes).decode("ascii")

    clean_url_ctx = "\n".join(
        ln for ln in url_context.splitlines()
        if not ln.startswith("Video MP4 URL:")
    ).strip()

    user_content = f"User request: {prompt_text}"
    if clean_url_ctx:
        user_content += f"\n\nExtracted page/video context:\n{clean_url_ctx}"
    if video_mp4_b64:
        user_content += "\n\nIMPORTANT: Watch and listen to the attached cooking video carefully (spoken voiceover, on-screen text/captions, and visual ingredients/actions) to extract the complete, accurate recipe!"

    env_model = (os.getenv("GEMINI_MODEL") or "").strip()
    models_to_try = [env_model] if env_model else []
    for fallback_m in ("gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-3-flash-preview", "gemini-3.1-flash-lite-preview", "gemini-2.0-flash"):
        if fallback_m not in models_to_try:
            models_to_try.append(fallback_m)

    last_error = "Gemini API request failed"
    if progress_cb:
        try:
            progress_cb("ai")
        except Exception:
            pass
    print(f"[TIMING] ctx_len={len(clean_url_ctx)} video={bool(video_mp4_b64)} url={bool(source_url)}")
    ai_deadline = time.monotonic() + 26.0

    if GEMINI_API_KEY:
        for model_name in models_to_try:
            if time.monotonic() > ai_deadline:
                break
            try:
                endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
                gem_parts = [{"text": f"{sys_prompt}\n\n{user_content}"}]
                if video_mp4_b64:
                    gem_parts.append({"inline_data": {"mime_type": "video/mp4", "data": video_mp4_b64}})
                payload = {
                    "contents": [
                        {"parts": gem_parts}
                    ],
                    "generationConfig": {
                        "responseMimeType": "application/json",
                        "temperature": 0.35,
                        "maxOutputTokens": 3200,
                        **({"thinkingConfig": {"thinkingBudget": 0}} if "2.5" in model_name else {}),
                    },
                }
                resp = _get_http_session().post(endpoint, json=payload, timeout=(3.0, 20.0 if video_mp4_b64 else 15.0))
                if not resp.ok:
                    last_error = f"HTTP {resp.status_code}: {resp.text[:250]}"
                    continue

                data = resp.json()
                candidates = data.get("candidates") or []
                if not candidates:
                    last_error = "Empty candidates from Gemini"
                    continue

                raw_text = candidates[0]["content"]["parts"][0]["text"]
                parsed = _parse_ai_json(raw_text)
                norm = _normalize_recipe_dict(parsed, source_url=source_url)
                if not norm:
                    last_error = "Incomplete recipe JSON"
                    continue
                t_low = str(norm.get("title") or "").lower()
                if any(w in t_low for w in ("закрит", "недоступ", "private", "unavailable", "закрыт")):
                    raise RuntimeError("PRIVATE_SOCIAL_LINK")
                if source_url and not active_af:
                    save_cached_url_recipe(source_url, lang, norm)
                return norm
            except RuntimeError as r_exc:
                if "PRIVATE_SOCIAL_LINK" in str(r_exc):
                    raise
                last_error = str(r_exc)
            except Exception as exc:
                last_error = str(exc)
                if GROQ_API_KEY:
                    break

    if "404" in last_error:
        try:
            list_resp = requests.get(
                f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}",
                timeout=8,
            )
            if list_resp.ok:
                dyn_models = []
                for item in list_resp.json().get("models", []):
                    methods = item.get("supportedGenerationMethods") or []
                    raw_name = (item.get("name") or "").replace("models/", "")
                    if (
                        "generateContent" in methods
                        and "flash" in raw_name
                        and "image" not in raw_name
                        and "audio" not in raw_name
                        and "tts" not in raw_name
                        and raw_name not in models_to_try
                    ):
                        dyn_models.append(raw_name)
                dyn_models.sort(reverse=True)
                for model_name in dyn_models[:4]:
                    try:
                        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
                        payload = {
                            "contents": [{"parts": [{"text": f"{sys_prompt}\n\n{user_content}"}]}],
                            "generationConfig": {
                                "responseMimeType": "application/json",
                                "temperature": 0.35,
                                "maxOutputTokens": 4096,
                            },
                        }
                        resp = _get_http_session().post(endpoint, json=payload, timeout=16)
                        if not resp.ok:
                            last_error = f"HTTP {resp.status_code}: {resp.text[:250]}"
                            continue
                        candidates = resp.json().get("candidates") or []
                        if not candidates:
                            continue
                        raw_text = candidates[0]["content"]["parts"][0]["text"]
                        parsed = _parse_ai_json(raw_text)
                        norm = _normalize_recipe_dict(parsed, source_url=source_url)
                        if norm:
                            return norm
                    except Exception as exc2:
                        last_error = str(exc2)
        except Exception:
            pass

    if GROQ_API_KEY:
        try:
            raw_groq = _call_groq_chat(
                sys_prompt=sys_prompt,
                user_content=user_content,
                json_mode=True,
                temperature=0.35,
                timeout=20,
            )
            parsed_groq = _parse_ai_json(raw_groq)
            norm_groq = _normalize_recipe_dict(parsed_groq, source_url=source_url)
            if norm_groq:
                t_low_g = str(norm_groq.get("title") or "").lower()
                if any(w in t_low_g for w in ("закрит", "недоступ", "private", "unavailable", "закрыт")):
                    raise RuntimeError("PRIVATE_SOCIAL_LINK")
                if source_url and not active_af:
                    save_cached_url_recipe(source_url, lang, norm_groq)
                return norm_groq
            last_error = f"{last_error} | Groq: incomplete JSON"
        except RuntimeError as r_exc:
            if "PRIVATE_SOCIAL_LINK" in str(r_exc):
                raise
            last_error = f"{last_error} | Groq: {r_exc}"
        except Exception as g_exc:
            last_error = f"{last_error} | Groq: {g_exc}"

    if OPENAI_API_KEY:
        try:
            roai = _get_http_session().post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {OPENAI_API_KEY}", "Content-Type": "application/json"},
                json={
                    "model": OPENAI_MODEL,
                    "messages": [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": user_content},
                    ],
                    "response_format": {"type": "json_object"},
                    "temperature": 0.35,
                },
                timeout=(3.0, 20.0),
            )
            if roai.ok:
                raw_oai = roai.json()["choices"][0]["message"]["content"]
                norm_oai = _normalize_recipe_dict(_parse_ai_json(raw_oai), source_url=source_url)
                if norm_oai:
                    if source_url and not active_af:
                        save_cached_url_recipe(source_url, lang, norm_oai)
                    return norm_oai
            else:
                last_error = f"{last_error} | OpenAI HTTP {roai.status_code}"
        except Exception as oai_exc:
            last_error = f"{last_error} | OpenAI: {oai_exc}"

    raise RuntimeError(f"AI_ERROR: {last_error}")


def _detect_image_mime(image_bytes: bytes, fallback_mime: str = "image/jpeg") -> str:
    if image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if image_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(image_bytes) >= 12 and image_bytes[:4] == b"RIFF" and image_bytes[8:12] == b"WEBP":
        return "image/webp"
    if fallback_mime in ("image/jpeg", "image/png", "image/webp", "image/heic", "image/heif"):
        return fallback_mime
    return "image/jpeg"


def analyze_image_recipe_structured(
    image_bytes: bytes,
    mime_type: str = "image/jpeg",
    caption_text: str = "",
    lang: str = "uk",
    active_af: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    if not GEMINI_API_KEY and not OPENROUTER_API_KEY and not OPENAI_API_KEY:
        raise RuntimeError("MISSING_GEMINI_API_KEY")
    if not image_bytes:
        raise RuntimeError("EMPTY_IMAGE")

    lang_name = {"uk": "Ukrainian", "en": "English", "pl": "Polish"}.get(lang, "Ukrainian")
    af_clause = (
        f"Calibrate airfryer_tip and airfryer_steps specifically for the user's air fryer: {active_af['model_name']} ({active_af['volume_l']} L capacity, {active_af['power_w']} W power), specifying preheat, exact °C, minutes, batch load for {active_af['volume_l']} L, and flip/shake timing."
        if active_af
        else "Provide detailed air fryer instructions in airfryer_tip and step-by-step airfryer_steps (preheat, °C, minutes, basket load, and flip/shake timing)."
    )

    sys_prompt = (
        f"You are an expert chef, OCR specialist, and nutritionist for the ЇжLab culinary app. "
        f"Respond strictly in {lang_name}. "
        f"Look closely at the attached image. It may be:\n"
        f"1) A photo of a handwritten or printed recipe on a sheet of paper, notebook page, sticky note, or recipe card (including cursive handwriting, faded ink, Ukrainian/Russian/English notes, and abbreviations like ст.л., ч.л., скл., г, мл, шт.).\n"
        f"2) A screenshot from Facebook, Instagram, Threads, TikTok, Pinterest, or a culinary website.\n"
        f"3) A photo of a finished dish or raw ingredients on a table.\n"
        f"Carefully transcribe and preserve EVERY ingredient, quantity, and instruction written on the paper/screenshot. "
        f"If the handwritten note only lists ingredients without detailed steps, logically reconstruct clear cooking steps using those exact ingredients. "
        f"If the paper has no dish title, infer the accurate dish name from the ingredients and steps. "
        f"Do NOT invent an unrelated dish. "
        f"Calculate realistic calories (kcal) and macros (protein p, fat f, carbs c) per 100g and per serving based on the identified dish/ingredients. "
        f"{af_clause} "
        f"Return ONLY valid JSON with these exact keys:\n"
        f'{{\n'
        f'  "title": "Dish name in {lang_name}",\n'
        f'  "servings": 2,\n'
        f'  "ingredients": [{{"name": "Ingredient name", "amount": "weight or volume", "emoji": "1 best food/drink emoji"}}],\n'
        f'  "steps": ["Detailed standard cooking step 1 with fitting culinary emojis", "Detailed standard cooking step 2"],\n'
        f'  "airfryer_steps": ["Detailed air fryer step 1 with °C, minutes & emojis", "Detailed air fryer step 2"],\n'
        f'  "nutrition_per_serving": {{"kcal": 350, "weight_g": 280, "p": 28.0, "f": 14.0, "c": 22.0}},\n'
        f'  "nutrition_per_100g": {{"kcal": 125, "p": 10.0, "f": 5.0, "c": 7.8}},\n'
        f'  "chef_tip": "Practical pro chef secret or serving/texture tip for this exact dish in {lang_name} with 2-3 fitting emojis",\n'
        f'  "airfryer_tip": "Exact air fryer temperature in °C, cooking time in minutes, and flipping/shaking tip in {lang_name} with emojis"\n'
        f'}}'
    )

    extra_note = (
        f"User caption/note: {caption_text}"
        if caption_text
        else "Carefully read any handwritten/printed text, screenshot text, or dish/ingredients shown in this image."
    )
    b64_img = base64.b64encode(image_bytes).decode("ascii")
    safe_mime = _detect_image_mime(image_bytes, fallback_mime=mime_type)

    env_model = (os.getenv("GEMINI_MODEL") or "").strip()
    models_to_try = [env_model] if env_model else []
    for fallback_m in ("gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-3-flash-preview", "gemini-3.1-flash-lite-preview"):
        if fallback_m not in models_to_try:
            models_to_try.append(fallback_m)

    last_error = "Gemini vision request failed"
    if GEMINI_API_KEY:
        for model_name in models_to_try:
            for attempt in range(2):
                try:
                    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
                    payload = {
                        "contents": [
                            {
                                "parts": [
                                    {"text": f"{sys_prompt}\n\n{extra_note}"},
                                    {"inline_data": {"mime_type": safe_mime, "data": b64_img}},
                                ]
                            }
                        ],
                        "generationConfig": {
                            "responseMimeType": "application/json",
                            "temperature": 0.3,
                            "maxOutputTokens": 2400,
                            **({"thinkingConfig": {"thinkingBudget": 0}} if "2.5" in model_name else {}),
                        },
                    }
                    resp = _get_http_session().post(endpoint, json=payload, timeout=(4.0, 22.0))
                    if not resp.ok:
                        last_error = f"HTTP {resp.status_code}: {resp.text[:250]}"
                        print(f"[VISION_GEMINI_ERR] model={model_name} attempt={attempt+1} status={resp.status_code} body={resp.text[:160]}")
                        if resp.status_code in (429, 500, 502, 503, 504) and attempt == 0:
                            time.sleep(0.4)
                            continue
                        break
                    cands = resp.json().get("candidates") or []
                    if not cands:
                        last_error = "Empty candidates from Gemini vision"
                        break
                    raw_text = cands[0]["content"]["parts"][0]["text"]
                    parsed = _parse_ai_json(raw_text)
                    norm = _normalize_recipe_dict(parsed, source_url="")
                    if not norm:
                        last_error = "Incomplete recipe JSON from vision"
                        break
                    return norm
                except Exception as exc:
                    last_error = str(exc)
                    if attempt == 0:
                        time.sleep(0.6)
                        continue
                    break

    # Безкоштовне резервне розпізнавання фото через OpenRouter (:free Vision)
    if OPENROUTER_API_KEY:
        data_url = f"data:{safe_mime};base64,{b64_img}"
        or_models = [OPENROUTER_VISION_MODEL] if OPENROUTER_VISION_MODEL else []
        for fallback_or in (
            "google/gemma-4-31b-it:free",
            "google/gemma-4-26b-a4b-it:free",
            "nvidia/nemotron-3.5-super-vl:free",
            "openrouter/free",
        ):
            if fallback_or not in or_models:
                or_models.append(fallback_or)
        or_headers = {
            "Authorization": f"Bearer {OPENROUTER_API_KEY}",
            "Content-Type": "application/json",
            "HTTP-Referer": WEBAPP_URL or "https://t.me/XARCHI_BOT",
            "X-Title": "YizhLab Bot",
        }
        for or_model in or_models:
            try:
                ror = _get_http_session().post(
                    "https://openrouter.ai/api/v1/chat/completions",
                    headers=or_headers,
                    json={
                        "model": or_model,
                        "messages": [
                            {"role": "system", "content": sys_prompt},
                            {
                                "role": "user",
                                "content": [
                                    {"type": "text", "text": extra_note},
                                    {"type": "image_url", "image_url": {"url": data_url}},
                                ],
                            },
                        ],
                        "temperature": 0.3,
                        "max_tokens": 2200,
                    },
                    timeout=(4.0, 28.0),
                )
                if not ror.ok:
                    print(f"[VISION_OPENROUTER_ERR] model={or_model} status={ror.status_code} body={ror.text[:200]}")
                    last_error = f"{last_error} | OpenRouter ({or_model}) HTTP {ror.status_code}"
                    continue
                raw_or = ror.json()["choices"][0]["message"]["content"]
                if isinstance(raw_or, list):
                    raw_or = "\n".join(str(p.get("text", "")) for p in raw_or if isinstance(p, dict))
                norm_or = _normalize_recipe_dict(_parse_ai_json(str(raw_or)), source_url="")
                if norm_or:
                    print(f"[VISION_OPENROUTER_OK] model={or_model}")
                    return norm_or
                last_error = f"{last_error} | OpenRouter ({or_model}) incomplete JSON"
            except Exception as or_exc:
                print(f"[VISION_OPENROUTER_EXC] model={or_model} err={or_exc}")
                last_error = f"{last_error} | OpenRouter ({or_model}): {or_exc}"

    # Резервне розпізнавання фото через OpenAI Vision, якщо Gemini і OpenRouter недоступні
    if OPENAI_API_KEY:
        try:
            data_url = f"data:{safe_mime};base64,{b64_img}"
            roai = _get_http_session().post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {OPENAI_API_KEY}", "Content-Type": "application/json"},
                json={
                    "model": OPENAI_MODEL,
                    "messages": [
                        {"role": "system", "content": sys_prompt},
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": extra_note},
                                {"type": "image_url", "image_url": {"url": data_url, "detail": "high"}},
                            ],
                        },
                    ],
                    "response_format": {"type": "json_object"},
                    "temperature": 0.3,
                },
                timeout=(4.0, 28.0),
            )
            if roai.ok:
                raw_oai = roai.json()["choices"][0]["message"]["content"]
                norm_oai = _normalize_recipe_dict(_parse_ai_json(raw_oai), source_url="")
                if norm_oai:
                    return norm_oai
                last_error = f"{last_error} | OpenAI Vision incomplete JSON"
            else:
                print(f"[VISION_OPENAI_ERR] model={OPENAI_MODEL} status={roai.status_code} body={roai.text[:220]}")
                last_error = f"{last_error} | OpenAI Vision HTTP {roai.status_code}: {roai.text[:160]}"
        except Exception as oai_exc:
            print(f"[VISION_OPENAI_EXC] {oai_exc}")
            last_error = f"{last_error} | OpenAI Vision: {oai_exc}"

    print(f"[VISION_ALL_FAILED] {last_error[:400]}")
    raise RuntimeError(f"VISION_ERROR: {last_error}")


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
        "Мед не псується роками: за правильного зберігання у герметичній тарі він залишається придатним дуже довго.",
        "Устриці колись були їжею бідняків: у XIX столітті в Європі та Америці вони коштували дешево, але через надмірний вилов стали делікатесом.",
        "Перший кетчуп був зовсім не томатним: у Китаї схожий соус робили з риби та спецій, а згодом з'явилися й грибні варіанти.",
        "Шоколад спершу пили, а не їли: у давніх культурах какао готували як гіркуватий напій зі спеціями.",
        "Фісташки — це не горіхи: з ботанічного погляду це насіння всередині кісточки плоду.",
        "Арахіс з ботанічного погляду — це бобова культура, а не горіх, як волоський чи ліщина.",
        "Полуниця насправді не є ягодою з ботанічного погляду, а от банан, кавун і помідор — ягоди.",
        "Карамелізація починається приблизно за 160–170 °C, коли цукри розкладаються та утворюють нові ароматичні сполуки з горіховими й карамельними нотами.",
        "Холодне тісто для пісочного або листкового тіста не дає маслу розтопитися завчасно — завдяки цьому випічка виходить шаруватою й розсипчастою.",
        "Кава вбирає сторонні запахи наче губка, тому зерна й мелену каву краще тримати в щільно закритій банці подалі від спецій та цибулі.",
        "Дрібка солі в какао або гарячому шоколаді підсилює солодкість і глибину смаку, не роблячи напій солоним.",
        "Помідори краще зберігати за кімнатної температури, а не в холодильнику: низька температура погіршує їхній аромат і текстуру.",
        "Лимон стає соковитішим, якщо перед вичавлюванням покатати його по столу, злегка притискаючи долонею.",
        "Коли в рецепті вказано «масло кімнатної температури», воно має бути м'яким, але не розтопленим — інакше не втримає повітря при збиванні.",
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
        "Honey does not spoil easily: stored properly in a sealed jar, it stays good for years.",
        "Oysters were once everyday food for working-class people in the 19th century before overharvesting turned them into a delicacy.",
        "Early ketchup was not tomato-based: similar sauces originated in Asia with fish, spices, and later mushrooms.",
        "Chocolate was originally drunk rather than eaten, prepared as a bitter spiced beverage in ancient cultures.",
        "Botanically, pistachios are seeds inside a drupe fruit rather than true nuts.",
        "Peanuts are botanically legumes rather than tree nuts.",
        "Botanically, bananas and tomatoes are berries, while strawberries are not.",
        "Caramelization typically starts around 160–170 °C, developing rich toasty, nutty, and buttery flavor compounds.",
        "Keeping pastry dough chilled prevents fat from melting prematurely, yielding flakier layers and crisper texture.",
        "Coffee absorbs surrounding odors easily, so airtight storage away from strong spices helps preserve its aroma.",
        "A tiny pinch of salt in cocoa or chocolate desserts sharpens sweetness and adds depth.",
        "Store tomatoes at room temperature rather than in the fridge to protect their aroma and texture.",
        "Rolling a lemon firmly on the counter before juicing helps release more juice.",
        "Softened butter for baking should yield gently to a finger press without looking melted or greasy.",
    ],
    "pl": [
        "Sól w wodzie do makaronu podnosi temperaturę wrzenia tylko o ułamek stopnia — dodaje się ją przede wszystkim dla smaku samego makaronu i sosu.",
        "Skrobia z wody po gotowaniu makaronu działa jak naturalny emulgator i sprawia, że sos staje się jedwabisty oraz idealnie otula każdy kawałek.",
        "Przed smażeniem mięso lub rybę warto osuszyć ręcznikiem papierowym: nadmiar wilgoci chłodzi patelnię i utrudnia uzyskanie chrupiącej skórki.",
        "W frytkownicy beztłuszczowej gorące powietrze krąży znacznie szybciej niż w tradycyjnym piekarniku, dlatego temperaturę zwykle obniża się o 10–15 °C.",
        "Całe przyprawy (kmin rzymski, kolendra, pieprz) uwalniają znacznie intensywniejszy aromat, jeśli podpraży się je przez 20–30 sekund na suchej patelni.",
        "Kwas (sok z cytryny, jogurt, ocet lub pomidory) w marynacie zmiękcza włókna mięsa i pogłębia smak potrawy.",
        "Zimne masło wmieszane do gorącego sosu pod koniec gotowania nadaje mu restauracyjny połysk i aksamitną konsystencję.",
        "Twarde zioła (rozmaryn, tymianek) dodaje się na początku gotowania, a delikatne (bazylię, kolendrę, pietruszkę, koperek) — tuż przed podaniem.",
        "Miód nie psuje się łatwo: przechowywany w szczelnie zamkniętym słoiku pozostaje świeży przez bardzo długi czas.",
        "Ostrygi były kiedyś codziennym jedzeniem ubogich — w XIX wieku w Europie i Ameryce były tanie, a dopiero przełowienie uczyniło z nich luksus.",
        "Pierwszy keczup wcale nie był pomidorowy: w Azji podobny sos robiono z ryb i przypraw, a później pojawiły się też wersje grzybowe.",
        "Czekoladę początkowo pito, a nie jedzono — w dawnych kulturach kakao przygotowywano jako gorzkawy napój z przyprawami.",
        "Z botanicznego punktu widzenia pistacje to nie orzechy, lecz nasiona ukryte wewnątrz pestki owocu.",
        "Orzeszki ziemne z botanicznego punktu widzenia należą do roślin strączkowych, a nie do orzechów.",
        "Z botanicznego punktu widzenia banany i pomidory są jagodami, natomiast truskawka — nie.",
        "Karmelizacja zaczyna się zwykle w temperaturze 160–170 °C, gdy cukry rozkładają się, tworząc orzechowe i karmelowe nuty aromatyczne.",
        "Schłodzone ciasto kruche lub francuskie zapobiega przedwczesnemu roztopieniu masła, dzięki czemu wypiek jest bardziej kruchy i listkujący.",
        "Kawa chłonie zapachy jak gąbka, dlatego najlepiej przechowywać ją w szczelnym pojemniku z dala od intensywnych przypraw i cebuli.",
        "Szczypta soli w kakao lub gorącej czekoladzie podkreśla słodycz i głębię smaku, nie czyniąc napoju słonym.",
        "Pomidory lepiej przechowywać w temperaturze pokojowej niż w lodówce — niska temperatura osłabia ich aromat i psuje konsystencję.",
        "Cytryna odda więcej soku, jeśli przed wyciśnięciem poturlasz ją po blacie, lekko dociskając dłonią.",
        "Masło w temperaturze pokojowej do wypieków powinno być miękkie, ale nie roztopione — wtedy dobrze napowietrzy się podczas ucierania.",
    ],
}

CULINARY_MYTHS = {
    "uk": [
        "<b>Міф:</b> Олія у воді не дає макаронам злипатися. <b>Факт:</b> Олія плаває на поверхні й майже не контактує з пастою під час варіння, а після зливання створює плівку, через яку гірше тримається соус. Краще взяти простору каструлю, більше води й перемішати в перші хвилини.",
        "<b>Міф:</b> Під час готування алкоголь повністю випаровується. <b>Факт:</b> Навіть після тривалого тушкування або запікання частина алкоголю залишається у страві.",
        "<b>Міф:</b> Обсмажування м'яса «запечатує» сік усередині. <b>Факт:</b> Рум'яна скоринка виникає через реакцію Майяра й додає смаку та аромату, але повністю не «запечатує» вологу.",
        "<b>Міф:</b> Промивати готові макарони холодною водою потрібно завжди. <b>Факт:</b> Це змиває крохмаль, який допомагає соусу з'єднатися з пастою; мити варто лише для холодних салатів або локшини в азійських стравах.",
        "<b>Міф:</b> Коричневі яйця завжди корисніші за білі. <b>Факт:</b> Колір шкаралупи залежить від породи курей, а поживна цінність залежить насамперед від раціону птиці.",
        "<b>Міф:</b> Часник втрачає всі властивості під час термічної обробки. <b>Факт:</b> За короткого прогрівання він стає м'якшим і солодшим на смак, зберігаючи частину корисних сполук.",
        "<b>Міф:</b> Дерев'яна дошка завжди менш гігієнічна за пластикову. <b>Факт:</b> На обох дошках з часом з'являються борозенки від ножа, тому головне — регулярне миття та своєчасна заміна зношеної дошки.",
        "<b>Міф:</b> М'ясо після смаження чи запікання можна різати одразу. <b>Факт:</b> Якщо дати м'ясу кілька хвилин «відпочити», соки рівномірніше розподіляться по волокнах і не витечуть на дошку.",
    ],
    "en": [
        "<b>Myth:</b> Oil in boiling water stops pasta from sticking. <b>Fact:</b> Oil floats on top and barely touches the pasta while boiling, while coating it afterward can keep sauce from clinging. Use plenty of water, a large pot, and stir early.",
        "<b>Myth:</b> Cooking burns off 100% of alcohol. <b>Fact:</b> Even after simmering or baking, measurable amounts of alcohol can remain.",
        "<b>Myth:</b> Searing meat 'seals in' juices. <b>Fact:</b> Browning builds rich flavor via the Maillard reaction, though it does not lock moisture inside like a seal.",
        "<b>Myth:</b> You should always rinse cooked pasta with cold water. <b>Fact:</b> Rinsing washes away starch that helps sauce bind to the pasta unless you are making a cold salad.",
        "<b>Myth:</b> Brown eggs are always more nutritious than white ones. <b>Fact:</b> Shell color comes from the hen breed, while nutrition largely reflects diet.",
        "<b>Myth:</b> Garlic loses all benefits when cooked. <b>Fact:</b> Gentle cooking mellows and sweetens it while retaining beneficial compounds.",
        "<b>Myth:</b> Wooden cutting boards are inherently less hygienic than plastic ones. <b>Fact:</b> Knife grooves form on both over time, so thorough cleaning and replacing worn boards matter most.",
        "<b>Myth:</b> Meat should be sliced immediately after cooking. <b>Fact:</b> Resting meat briefly helps moisture redistribute so less juice runs out onto the board.",
    ],
    "pl": [
        "<b>Mit:</b> Olej w wodzie zapobiega sklejaniu się makaronu. <b>Fakt:</b> Olej pływa po powierzchni i prawie nie dotyka makaronu podczas gotowania, a po odcedzeniu tworzy film, przez który sos gorzej się trzyma. Lepiej użyć dużego garnka, więcej wody i zamieszać na początku.",
        "<b>Mit:</b> Podczas gotowania alkohol całkowicie odparowuje. <b>Fakt:</b> Nawet po długim duszeniu lub pieczeniu w potrawie pozostaje część alkoholu.",
        "<b>Mit:</b> Obsmażanie mięsa «zamyka» soki w środku. <b>Fakt:</b> Zrumieniona skórka powstaje dzięki reakcji Maillarda i dodaje smaku oraz aromatu, ale nie działa jak szczelna blokada dla wilgoci.",
        "<b>Mit:</b> Ugotowany makaron zawsze trzeba przepłukiwać zimną wodą. <b>Fakt:</b> Płukanie zmywa skrobię, która pomaga sosowi połączyć się z makaronem — warto to robić tylko do sałatek na zimno.",
        "<b>Mit:</b> Brązowe jajka są zawsze zdrowsze od białych. <b>Fakt:</b> Kolor skorupki zależy od rasy kury, a wartość odżywcza przede wszystkim od jej diety.",
        "<b>Mit:</b> Czosnek traci wszystkie właściwości podczas obróbki cieplnej. <b>Fakt:</b> Krótkie podgrzanie łagodzi jego smak i nadaje słodyczy, zachowując część cennych związków.",
        "<b>Mit:</b> Drewniana deska jest zawsze mniej higieniczna niż plastikowa. <b>Fakt:</b> Na obu z czasem pojawiają się nacięcia od noża, więc najważniejsze jest dokładne mycie i wymiana zużytej deski.",
        "<b>Mit:</b> Mięso po smażeniu lub pieczeniu należy kroić od razu. <b>Fakt:</b> Kilka minut odpoczynku pozwala sokom równomiernie się rozprowadzić i mniej z nich wypływa na deskę.",
    ],
}

_RECENT_TIPS_HISTORY: Dict[str, List[str]] = {}


def get_random_culinary_fact(lang: str = "uk", scope_key: str = "global") -> str:
    clean_lang = lang if lang in CULINARY_FACTS else "uk"
    facts_pool = CULINARY_FACTS[clean_lang]
    myths_pool = CULINARY_MYTHS.get(clean_lang) or CULINARY_MYTHS["uk"]

    # Чергуємо факти та міфи, щоб вони не повторювались поспіль
    hist_key = f"{scope_key}:{clean_lang}"
    recent = _RECENT_TIPS_HISTORY.setdefault(hist_key, [])

    use_myth = (len(recent) % 2 == 1) and bool(myths_pool)
    candidates = myths_pool if use_myth else facts_pool

    fresh_candidates = [item for item in candidates if item not in recent[-6:]]
    if not fresh_candidates:
        recent.clear()
        fresh_candidates = list(candidates)

    chosen = random.choice(fresh_candidates)
    recent.append(chosen)
    if len(recent) > 12:
        del recent[:-12]
    return chosen


def get_user_collections(telegram_id: int, lang: str = "uk") -> List[Dict[str, Any]]:
    default_col = {"en": "Favorites", "pl": "Ulubione", "uk": "Улюблені"}.get(lang, "Улюблені")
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
                AND TRIM(COALESCE(r.collection_name, '')) != ''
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
    recipe["_owner_telegram_id"] = int(telegram_id)
    if len(RECIPE_CACHE) > 500:
        for old_k in list(RECIPE_CACHE.keys())[:100]:
            RECIPE_CACHE.pop(old_k, None)
    if len(RECIPE_CACHE) > 200:
        RECIPE_CACHE.clear()
    RECIPE_CACHE[recipe_uid] = recipe
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO recipes (
                recipe_uid, telegram_id, title, servings, source_url,
                ingredients_json, steps_json, nutrition_json, is_favorite, collection_name, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                        "chef_tip": recipe.get("chef_tip", ""),
                        "airfryer_tip": recipe.get("airfryer_tip", ""),
                        "airfryer_steps": recipe.get("airfryer_steps", []),
                    },
                    ensure_ascii=False,
                ),
                is_favorite,
                "",
                int(time.time()),
            ),
        )
        conn.commit()
    return recipe_uid


def get_recipe_by_uid(recipe_uid: str, telegram_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        if telegram_id is not None:
            row = conn.execute(
                "SELECT * FROM recipes WHERE recipe_uid = ? AND telegram_id = ?",
                (recipe_uid, int(telegram_id)),
            ).fetchone()
        else:
            row = conn.execute("SELECT * FROM recipes WHERE recipe_uid = ?", (recipe_uid,)).fetchone()
    if not row:
        return None
    owner_id = int(row["telegram_id"])
    cached = RECIPE_CACHE.get(recipe_uid)
    if cached and int(cached.get("_owner_telegram_id", owner_id)) == owner_id:
        return cached
    nut = json.loads(row["nutrition_json"] or "{}")
    rec = {
        "_owner_telegram_id": owner_id,
        "recipe_uid": row["recipe_uid"],
        "title": row["title"],
        "servings": row["servings"],
        "source_url": row["source_url"],
        "ingredients": json.loads(row["ingredients_json"] or "[]"),
        "steps": json.loads(row["steps_json"] or "[]"),
        "nutrition_per_serving": nut.get("per_serving", {}),
        "nutrition_per_100g": nut.get("per_100g", {}),
        "chef_tip": nut.get("chef_tip", ""),
        "airfryer_tip": nut.get("airfryer_tip", ""),
        "airfryer_steps": nut.get("airfryer_steps", []),
        "is_favorite": bool(row["is_favorite"]),
        "collection_name": row["collection_name"] or "",
    }
    RECIPE_CACHE[recipe_uid] = rec
    return rec


def update_recipe_airfryer_steps(recipe_uid: str, af_steps: List[str], af_tip: str = "") -> None:
    if recipe_uid in RECIPE_CACHE:
        RECIPE_CACHE[recipe_uid]["airfryer_steps"] = af_steps
        if af_tip:
            RECIPE_CACHE[recipe_uid]["airfryer_tip"] = af_tip
    with get_conn() as conn:
        row = conn.execute("SELECT nutrition_json FROM recipes WHERE recipe_uid = ?", (recipe_uid,)).fetchone()
        if row:
            nut = json.loads(row["nutrition_json"] or "{}")
            nut["airfryer_steps"] = af_steps
            if af_tip:
                nut["airfryer_tip"] = af_tip
            conn.execute(
                "UPDATE recipes SET nutrition_json = ? WHERE recipe_uid = ?",
                (json.dumps(nut, ensure_ascii=False), recipe_uid),
            )
            conn.commit()


def decorate_ingredient_with_emoji(name: str, ai_emoji: str = "") -> str:
    clean = str(name or "").strip()
    if not clean:
        return clean
    if re.match(r"^[\U0001F300-\U0001FAFF\u2600-\u27BF]", clean):
        return clean
    low = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", clean.lower()).strip() or clean.lower()
    rules = [
        # Eggs first (before "яйця курячі" hits chicken)
        (r"яйц|яєц|яїц|жовт|желт|яєчн.*біл|яичн.*бел|egg", "🥚"),
        # Poultry, Meat & Offal
        (r"куриц|курк|куряч|курин|грудк|стегн|бедр|крил|крыл|гомілк|голен|перепіл|перепел|голуб|фазан|цесарк|гуск|гусь|птиц|chicken|turkey|quail|pheasant|goose|індич|индейк|качк|утк|duck", "🍗"),
        (r"бекон|сало|грудинк|подчерев|bacon|pancetta", "🥓"),
        (r"реберц|ребра|рульк|шашлик|ribs", "🍖"),
        (r"яловичин|говядин|телятин|свинин|баранин|кролик|м'яс|мяс|фарш|серц|печінк|печен|шлуноч|желудоч|язик|язык|ковбас|колбас|сосиск|шинка|ветчин|салямі|салями|стейк|beef|pork|lamb|veal|meat|steak|ham|sausage", "🥩"),
        # Seafood
        (r"кревет|раки|лангуст|shrimp|prawn", "🍤"),
        (r"кальмар|восьминіг|осьминог|squid|octopus", "🦑"),
        (r"міді|миди|устриц|гребінц|гребеш|mussel|oyster|scallop", "🦪"),
        (r"краб|crab", "🦀"),
        (r"лосос|сьомг|семг|риб|рыб|тунец|тунц|форел|скумбр|оселед|сельд|хек|тріск|треск|дорадо|сібас|сибас|судак|філе риб|fish|salmon|tuna|cod|trout", "🐟"),
        # Eggs & Dairy
        (r"масло вершк|вершков.*масл|сливочн.*масл|топлене масл|гхі|butter|ghee", "🧈"),
        (r"\bсир(?!оп)|\bсыр(?!оп)|пармезан|моцарел|чеддер|фета|бринз|сулугуні|сулугуни|рікот|рикот|маскарпоне|крем-сир|філадельф|творог|cheese|parmesan|mozzarella|feta|ricotta|cottage", "🧀"),
        (r"морозив|морожен|ice cream", "🍨"),
        (r"молок|вершк|сливк|сметан|йогурт|кефір|кефир|ряжанк|простокваш|milk|cream|yogurt|kefir", "🥛"),
        # Oils & Fats
        (r"олив|маслин|olive", "🫒"),
        (r"олія|подсолнеч|соняшник|растительн|кукурудзян.*олі|кокосов.*олі|кунжутн.*олі|oil", "🌻"),
        # Vegetables, Herbs & Mushrooms
        (r"часник|чеснок|garlic", "🧄"),
        (r"цибул|лук|шалот|порей|onion|shallot|leek", "🧅"),
        (r"помідор|томат|черрі|черри|tomato", "🍅"),
        (r"картопл|картошк|potato", "🥔"),
        (r"батат|sweet potato", "🍠"),
        (r"моркв|морков|carrot", "🥕"),
        (r"болгар.*перец|перец.*болгар|солодк.*перец|сладк.*перец|паприка свіж|bell pepper", "🫑"),
        (r"чилі|чили|перец.*чилі|гостр.*перец|остр.*перец|халапень|chili|jalapeno|cayenne", "🌶️"),
        (r"огір|огур|кабачок|кабачк|цукіні|цуккини|cucumber|zucchini", "🥒"),
        (r"баклажан|eggplant|aubergine", "🍆"),
        (r"брокол|броккол|цвітн.*капуст|цветн.*капуст|broccoli|cauliflower", "🥦"),
        (r"капуст|шпинат|рукол|айсберг|листя салат|листья салат|пекінськ|салатн|латук|щавель|cabbage|spinach|lettuce|arugula|kale", "🥬"),
        (r"базилік|базилик|лавровий|лавров|bay leaf|basil", "🍃"),
        (r"зелен|петрушк|кріп|укроп|кінз|кинз|м'ят|мят|розмарин|тим'ян|чебрец|тархун|естрагон|herb|parsley|dill|cilantro|mint|thyme|rosemary", "🌿"),
        (r"гриб|шампіньйон|шампиньон|печериц|глив|вешенк|білі гриб|лисичк|mushroom", "🍄"),
        (r"кукурудз|кукуруз|corn", "🌽"),
        (r"авокадо|avocado", "🥑"),
        (r"квасол|фасол|нут|сочевиц|чечевиц|боб|bean|chickpea|lentil", "🫘"),
        (r"горох|горош|стручков|pea|edamame", "🫛"),
        (r"імбир|имбирь|ginger", "🫚"),
        (r"буряк|свекл|редис|редьк|ріп|реп|beet|radish", "🥗"),
        # Fruits & Berries
        (r"лимон|лайм|цедр|lemon|lime", "🍋"),
        (r"апельсин|мандарин|грейпфрут|orange|mandarin|tangerine", "🍊"),
        (r"яблук|яблок|apple", "🍎"),
        (r"груш|pear", "🍐"),
        (r"персик|абрикос|нектарин|слив|peach|apricot|plum", "🍑"),
        (r"вишн|черешн|cherry", "🍒"),
        (r"полуниц|клубник|малин|strawberr|raspberr", "🍓"),
        (r"чорниц|черник|лохин|голубик|ожин|ежевик|смородин|журавлин|клюкв|blueberr|blackberr|cranberr", "🫐"),
        (r"виноград|родзинк|изюм|grape|raisin", "🍇"),
        (r"банан|banana", "🍌"),
        (r"ананас|pineapple", "🍍"),
        (r"манго|mango", "🥭"),
        (r"кокос|coconut", "🥥"),
        (r"ківі|киви|kiwi", "🥝"),
        (r"кавун|арбуз|watermelon", "🍉"),
        (r"дин|melon", "🍈"),
        # Grains, Pasta & Bakery
        (r"рис|гречк|вівсян|овсян|пластівц|хлопь|кіноа|киноа|булгур|кускус|пшон|манк|круп|rice|oat|quinoa|buckwheat|bulgur|couscous", "🍚"),
        (r"паста|макарон|спагет|локшин|лапш|фетучін|пенне|тальятел|удон|рамен|pasta|spaghetti|noodle|macaroni", "🍝"),
        (r"лаваш|піта|пита|тортиль|тако|корж|flatbread|pita|tortilla", "🫓"),
        (r"круасан|листков.*тіст|слоен.*тест|croissant|puff pastry", "🥐"),
        (r"млинц|блин|олад|pancake", "🥞"),
        (r"хліб|хлеб|батон|багет|тост|булк|чіабат|bread|toast|baguette|bun", "🍞"),
        (r"борошн|мука|крохмал|крахмал|розпушувач|разрыхлител|дріждж|дрожж|сухар|тіст|тест|flour|starch|yeast|baking powder", "🌾"),
        # Sweets, Nuts & Seeds
        (r"мед|мёд|сироп|кленов|honey|syrup", "🍯"),
        (r"цукор|сахар|пудр|ваніл|ванил|маршмел|sugar|vanilla", "🍬"),
        (r"шоколад|какао|нутел|chocolate|cocoa", "🍫"),
        (r"горіх|орех|мигдал|миндал|волоськ|грецк|арахіс|арахис|фундук|кеш'ю|кешью|фісташ|пекан|кунжут|насін|семеч|льон|чіа|чиа|\bмак\b|\bмаку\b|nut|almond|walnut|peanut|cashew|sesame|chia|poppy", "🥜"),
        # Sauces, Condiments & Spices
        (r"соус|кетчуп|майонез|гірчиц|горчиц|оцет|уксус|томатн.*паст|песто|соєв|соев|ворчестер|аджик|хрін|хрен|sauce|ketchup|mayo|mustard|vinegar|pesto|soy", "🥫"),
        (r"сіль|соль|перець|перец|спец|приправ|паприк|карі|карри|куркум|коріандр|зіра|кумин|мускат|кориц|гвоздик|лавровий|орігано|орегано|прованськ|хмелі|salt|pepper|spice|paprika|curry|turmeric|cinnamon|oregano", "🧂"),
        # Liquids & Drinks
        (r"бульйон|бульон|broth|stock", "🥣"),
        (r"газован.*вод|содова|sparkling water|soda water|club soda", "🫧"),
        (r"лід|лед|льоду|\bice\b", "🧊"),
        (r"вод|water", "💧"),
        (r"шампанськ|ігрист|игрист|просекко|champagne|prosecco|sparkling", "🥂"),
        (r"горілк|водк|віскі|виски|текіл|текил|джин|бренді|бренди|вермут|апероль|лікер|ликер|самогон|бурбон|vodka|whiskey|whisky|tequila|gin|vermouth|bourbon|liqueur", "🥃"),
        (r"вино|коньяк|ром|портвейн|мадера|херес|wine|rum|brandy", "🍷"),
        (r"пиво|сидр|\bель\b|beer|cider|\bale\b", "🍺"),
        (r"кава|кофе|еспресо|coffee|espresso", "☕"),
        (r"чай|матча|tea|matcha", "🍵"),
        (r"сік|сок|фреш|juice", "🧃"),
    ]
    for pat, emo in rules:
        if re.search(pat, low):
            return f"{emo} {clean}"
    ai_em = str(ai_emoji or "").strip()
    if ai_em and re.match(r"^[\U0001F300-\U0001FAFF\u2600-\u27BF]", ai_em):
        return f"{ai_em} {clean}"
    return f"🍽️ {clean}"


def categorize_ingredient(name: str, lang: str = "uk") -> Tuple[str, str]:
    low = str(name or "").lower().strip()
    cat_titles = {
        "veg": {"uk": "🥬 Овочі, зелень та гриби", "en": "🥬 Vegetables, Herbs & Mushrooms", "pl": "🥬 Warzywa, zioła i grzyby"},
        "fruit": {"uk": "🍎 Фрукти, ягоди та горіхи", "en": "🍎 Fruits, Berries & Nuts", "pl": "🍎 Owoce, jagody i orzechy"},
        "meat": {"uk": "🥩 М'ясо, птиця та риба", "en": "🥩 Meat, Poultry & Fish", "pl": "🥩 Mięso, drób i ryby"},
        "dairy": {"uk": "🥛 Молочні продукти та яйця", "en": "🥛 Dairy & Eggs", "pl": "🥛 Nabiał i jajka"},
        "pantry": {"uk": "🌾 Бакалія, крупи та випічка", "en": "🌾 Pantry, Grains & Bakery", "pl": "🌾 Produkty suche, kasze i pieczywo"},
        "spices": {"uk": "🧂 Соуси, олії та спеції", "en": "🧂 Sauces, Oils & Spices", "pl": "🧂 Sosy, oleje i przyprawy"},
        "other": {"uk": "🧃 Напої та інше", "en": "🧃 Drinks & Other", "pl": "🧃 Napoje i inne"},
    }
    if re.search(r"болгар.*перец|перец.*болгар|солодк.*перец|сладк.*перец|перец.*чилі|чили|гостр.*перец|остр.*перец|огір|огур|помідор|томат|черрі|черри|картопл|картошк|батат|моркв|морков|цибул|лук|часник|чеснок|капуст|брокол|броккол|баклажан|кабачок|кабачк|цукіні|цуккини|буряк|свекл|редис|зелен|петрушк|кріп|укроп|базилік|базилик|кінз|кинз|шпинат|рукол|салат|гриб|шампіньйон|шампиньон|печериц|глив|кукурудз|кукуруз|авокадо|імбир|имбирь|горох|квасол|фасол|tomato|potato|carrot|onion|garlic|cucumber|pepper|broccoli|cabbage|mushroom|spinach|herb|parsley|dill|avocado|corn|ginger|eggplant|zucchini|beet", low):
        if not re.search(r"томатн.*паст|кетчуп|соус|олі|масл|сушен|мелен|молотий|молотый|горошком|паприк", low):
            key = "veg"
            return key, cat_titles[key].get(lang, cat_titles[key]["uk"])
    if re.search(r"яйц|яєц|яїц|жовт|желт|молок|вершк|сливк|сметан|йогурт|кефір|кефир|ряжанк|сир|сыр|пармезан|моцарел|чеддер|фета|бринз|сулугуні|рікот|маскарпоне|творог|масло вершк|вершков.*масл|сливочн.*масл|морозив|egg|milk|cream|yogurt|kefir|cheese|butter|ricotta|feta|mozzarella", low):
        if not re.search(r"кокосов.*молок|соєв.*молок|мигдал.*молок", low):
            key = "dairy"
            return key, cat_titles[key].get(lang, cat_titles[key]["uk"])
    if re.search(r"куриц|курк|куряч|курин|грудк|стегн|бедр|крил|крыл|гомілк|перепіл|перепел|голуб|фазан|цесарк|гуск|гусь|яловичин|говядин|телятин|свинин|баранин|кролик|індич|индейк|качк|утк|м'яс|мяс|фарш|серц|печінк|печен|шлуноч|бекон|сало|ковбас|колбас|сосиск|шинка|ветчин|реберц|ребра|риб|рыб|лосос|сьомг|семг|тунец|тунц|форел|скумбр|оселед|хек|кревет|кальмар|міді|миди|устриц|краб|chicken|beef|pork|turkey|duck|meat|bacon|fish|salmon|tuna|shrimp|squid|ham|sausage", low):
        key = "meat"
        return key, cat_titles[key].get(lang, cat_titles[key]["uk"])
    if re.search(r"яблук|яблок|груш|банан|апельсин|мандарин|лимон|лайм|персик|абрикос|слив|вишн|черешн|полуниц|клубник|малин|чорниц|черник|лохин|ожин|виноград|родзинк|изюм|ананас|манго|кокос|ківі|кавун|дин|горіх|орех|мигдал|миндал|волоськ|грецк|арахіс|фундук|кеш'ю|фісташ|кунжут|насін|семеч|apple|pear|banana|orange|lemon|lime|berry|grape|pineapple|mango|coconut|kiwi|nut|almond|walnut|sesame", low):
        if not re.search(r"олі|масл|оцет|уксус|сік|сок", low):
            key = "fruit"
            return key, cat_titles[key].get(lang, cat_titles[key]["uk"])
    if re.search(r"олія|оливков|олив|подсолнеч|соняшник|масл|соус|кетчуп|майонез|гірчиц|горчиц|оцет|уксус|томатн.*паст|песто|соєв|соев|сіль|соль|перець|перец|спец|приправ|паприк|карі|карри|куркум|коріандр|зіра|кумин|кориц|орігано|орегано|розмарин|тим'ян|лавровий|oil|olive|sauce|ketchup|mayo|mustard|vinegar|salt|pepper|spice|paprika|curry|oregano|cinnamon", low):
        key = "spices"
        return key, cat_titles[key].get(lang, cat_titles[key]["uk"])
    if re.search(r"борошн|мука|крохмал|крахмал|розпушувач|разрыхлител|дріждж|дрожж|цукор|сахар|пудр|мед|мёд|сироп|ваніл|шоколад|какао|рис|гречк|вівсян|овсян|кіноа|булгур|кускус|пшон|манк|круп|паста|макарон|спагет|локшин|лапш|хліб|хлеб|батон|багет|тост|лаваш|піта|тортиль|булк|сухар|тіст|тест|нут|сочевиц|flour|sugar|honey|chocolate|cocoa|rice|oat|pasta|spaghetti|noodle|bread|pita|tortilla|yeast", low):
        key = "pantry"
        return key, cat_titles[key].get(lang, cat_titles[key]["uk"])
    key = "other"
    return key, cat_titles[key].get(lang, cat_titles[key]["uk"])

def decorate_step_with_emoji_and_bold(step_text: str, for_html: bool = True) -> str:
    clean = str(step_text or "").strip()
    if not clean:
        return clean
    low = clean.lower()
    step_rules = [
        (r"наріж|нареж|подрібн|измельч|нашинк|поріж|пореж|очист|почист|slice|chop|dice|cut|peel", "🔪"),
        (r"зміш|смеш|переміш|перемеш|збий|взбей|з'єдна|соедин|замарин|марин|mix|stir|whisk|marinate|combine", "🥣"),
        (r"розігрій|разогрей|нагрій|нагрей|сковород|обсмаж|обжар|підсмаж|поджар|тушку|туш|fry|sear|saute|pan|skillet", "🍳"),
        (r"варіть|варит|відвар|отвар|закип|кип'ят|кипят|каструл|кастрюл|boil|simmer|pot", "🍲"),
        (r"духовк|запік|запек|випік|выпек|oven|bake|roast", "♨️"),
        (r"аерогрил|аэрогрил|кошик|корзин|air\s*fryer|basket|прех|прогр", "🍟"),
        (r"подав|подай|прикрас|украс|виклад|вылож|посип|посып|охолод|охлад|serve|garnish|plate", "🍽️"),
    ]
    chosen_emo = "👨‍🍳"
    for pat, emo in step_rules:
        if re.search(pat, low):
            chosen_emo = emo
            break

    has_leading_emoji = bool(re.match(r"^[\U0001F300-\U0001FAFF\u2600-\u27BF]", clean))
    prefix_emo = "" if has_leading_emoji else f"{chosen_emo} "

    m = re.match(r"^([^,:;.!?—–-]{3,42}?)([,:;.!?—–-]\s*|\s+)(.+)$", clean)
    if m:
        lead = m.group(1).strip()
        sep = m.group(2)
        rest = m.group(3)
        if for_html:
            return f"{prefix_emo}<b>{html_lib.escape(lead)}</b>{html_lib.escape(sep + rest)}"
        return f"{prefix_emo}{lead}{sep}{rest}"
    if for_html:
        return f"{prefix_emo}<b>{html_lib.escape(clean)}</b>"
    return f"{prefix_emo}{clean}"


def format_recipe_message_html(recipe: Dict[str, Any], lang: str) -> str:
    title = html_lib.escape(str(recipe.get("title", "Рецепт")))
    servings = recipe.get("servings", 2)
    ings = recipe.get("ingredients", [])
    steps = recipe.get("steps", [])
    nps = recipe.get("nutrition_per_serving", {})
    n100 = recipe.get("nutrition_per_100g", {})

    ing_lines = "\n".join(
        f"• {html_lib.escape(decorate_ingredient_with_emoji(i.get('name', ''), i.get('emoji', '')))} — {html_lib.escape(str(i.get('amount', '')))}"
        if i.get("amount")
        else f"• {html_lib.escape(decorate_ingredient_with_emoji(i.get('name', ''), i.get('emoji', '')))}"
        for i in ings
    )
    step_lines = "\n".join(
        f"{idx}. {decorate_step_with_emoji_and_bold(st, for_html=True)}"
        for idx, st in enumerate(steps, 1)
    )
    chef_tip = str(recipe.get("chef_tip") or "").strip()
    chef_en = f"\n\n👨‍🍳 <b>Chef's Tip:</b> <i>{html_lib.escape(chef_tip)}</i>" if chef_tip else ""
    chef_pl = f"\n\n👨‍🍳 <b>Wskazówka szefa:</b> <i>{html_lib.escape(chef_tip)}</i>" if chef_tip else ""
    chef_uk = f"\n\n👨‍🍳 <b>Порада від шефа:</b> <i>{html_lib.escape(chef_tip)}</i>" if chef_tip else ""

    if lang == "en":
        return (
            f"🍳 <b>{title}</b> ({servings} serv.)\n\n"
            f"<b>Ingredients:</b>\n{ing_lines}\n\n"
            f"<b>Instructions:</b>\n{step_lines}{chef_en}\n\n"
            f"🔥 <b>Nutrition per serving:</b> {nps.get('kcal', 300)} kcal (~{nps.get('weight_g', 250)} g) "
            f"(🥩 P: {nps.get('p', 20)} g, 🧈 F: {nps.get('f', 10)} g, 🌾 C: {nps.get('c', 25)} g)\n"
            f"⚖️ <b>Nutrition per 100 g:</b> {n100.get('kcal', 120)} kcal "
            f"(🥩 P: {n100.get('p', 8)} g, 🧈 F: {n100.get('f', 4)} g, 🌾 C: {n100.get('c', 10)} g)"
        )
    if lang == "pl":
        return (
            f"🍳 <b>{title}</b> ({servings} porcj.)\n\n"
            f"<b>Składniki:</b>\n{ing_lines}\n\n"
            f"<b>Przygotowanie:</b>\n{step_lines}{chef_pl}\n\n"
            f"🔥 <b>Makro na porcję:</b> {nps.get('kcal', 300)} kcal (~{nps.get('weight_g', 250)} g) "
            f"(🥩 B: {nps.get('p', 20)} g, 🧈 T: {nps.get('f', 10)} g, 🌾 W: {nps.get('c', 25)} g)\n"
            f"⚖️ <b>Makro na 100 g:</b> {n100.get('kcal', 120)} kcal "
            f"(🥩 B: {n100.get('p', 8)} g, 🧈 T: {n100.get('f', 4)} g, 🌾 W: {n100.get('c', 10)} g)"
        )
    return (
        f"🍳 <b>{title}</b> ({servings} порц.)\n\n"
        f"<b>Інгредієнти:</b>\n{ing_lines}\n\n"
        f"<b>Приготування:</b>\n{step_lines}{chef_uk}\n\n"
        f"🔥 <b>КБЖВ на порцію:</b> {nps.get('kcal', 300)} ккал (~{nps.get('weight_g', 250)} г) "
        f"(🥩 Б: {nps.get('p', 20)} г, 🧈 Ж: {nps.get('f', 10)} г, 🌾 В: {nps.get('c', 25)} г)\n"
        f"⚖️ <b>КБЖВ на 100 г:</b> {n100.get('kcal', 120)} ккал "
        f"(🥩 Б: {n100.get('p', 8)} г, 🧈 Ж: {n100.get('f', 4)} г, 🌾 В: {n100.get('c', 10)} г)"
    )


def format_generation_error(err: Exception, lang: str) -> str:
    msg = str(err)
    if "PRIVATE_SOCIAL_LINK" in msg:
        return _pick_lang({
            "en": (
                "🔒 <b>This post/video is private or requires login.</b>\n"
                "Facebook/Instagram blocked automated reading of the caption.\n\n"
                "📸 Send a <b>screenshot or photo</b> of the recipe, or paste the dish name / ingredients in chat — and I'll generate the full recipe & macros right away!"
            ),
            "pl": (
                "🔒 <b>Ten post/wideo jest prywatny lub wymaga logowania.</b>\n"
                "Sieć społecznościowa zablokowała automatyczny odczyt opisu bez logowania.\n\n"
                "📸 Wyślij <b>zrzut ekranu lub zdjęcie</b> przepisu albo wklej tutaj tekst/nazwę dania — a od razu przygotuję przepis i makro!"
            ),
            "uk": (
                "🔒 <b>Публікація закрита або потребує входу в акаунт.</b>\n"
                "Соцмережа обмежила автоматичне читання опису без авторизації.\n\n"
                "📸 Надішліть <b>скріншот або фото</b> рецепту, або просто скопіюйте сюди текст/назву страви — і я миттєво сформую рецепт і КБЖВ!"
            ),
        }, lang)
    if "MISSING_GEMINI_API_KEY" in msg:
        return _pick_lang({
            "en": "⚠️ Neither <b>GEMINI_API_KEY</b> nor <b>GROQ_API_KEY</b> is set in Railway Variables. Add at least one key in Railway → Variables and redeploy.",
            "pl": "⚠️ Nie ustawiono klucza <b>GEMINI_API_KEY</b> ani <b>GROQ_API_KEY</b> w zmiennych Railway. Dodaj co najmniej jeden klucz w Railway → Variables.",
            "uk": "⚠️ Не задано ключ <b>GEMINI_API_KEY</b> або <b>GROQ_API_KEY</b> у змінних Railway. Додайте хоча б один ключ у Railway → Variables.",
        }, lang)
    if "insufficient_quota" in msg.lower() or "billing" in msg.lower():
        return _pick_lang({
            "en": "⚠️ <b>OpenAI backup quota exceeded</b> (and Gemini is currently overloaded). Check your OpenAI API balance or try again shortly.",
            "pl": "⚠️ <b>Brak środków na koncie OpenAI</b> (a Gemini jest chwilowo przeciążone). Sprawdź saldo OpenAI lub spróbuj ponownie za chwilę.",
            "uk": "⚠️ <b>На резервному OpenAI закінчився баланс/квота</b> (а Gemini зараз перевантажений). Перевірте баланс OpenAI або спробуйте трохи пізніше.",
        }, lang)
    if any(tok in msg.lower() for tok in ("http 503", "high demand", "overloaded", "unavailable", "http 429", "rate limit")) and "openai vision http 401" not in msg.lower():
        return _pick_lang({
            "en": "⏳ <b>AI servers are temporarily overloaded.</b> Please try sending the photo or link again in a few seconds.",
            "pl": "⏳ <b>Serwery AI są chwilowo przeciążone.</b> Spróbuj wysłać zdjęcie lub link ponownie za kilka sekund.",
            "uk": "⏳ <b>Сервери ШІ тимчасово перевантажені.</b> Спробуйте надіслати фото або посилання ще раз за кілька секунд.",
        }, lang)
    return _pick_lang({
        "en": f"⚠️ Could not generate the recipe right now ({msg[:140]}). Please try again.",
        "pl": f"⚠️ Nie udało się wygenerować przepisu ({msg[:140]}). Spróbuj ponownie.",
        "uk": f"⚠️ Не вдалося згенерувати рецепт ({msg[:140]}). Спробуйте ще раз.",
    }, lang)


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
    is_favorite: bool = False,
) -> types.InlineKeyboardMarkup:
    kb = types.InlineKeyboardMarkup()
    clean_url = _normalize_source_url(source_url)
    prem_lock = "" if is_premium else " 🔒"
    if lang == "en":
        fav_lbl = "💔 Remove favorite" if is_favorite else "⭐ Favorite"
        kb.row(
            types.InlineKeyboardButton(fav_lbl, callback_data=f"fav_{recipe_uid}"),
            types.InlineKeyboardButton(f"📁 Collection{prem_lock}", callback_data=f"colpick_{recipe_uid}"),
        )
        if in_collection and is_premium:
            kb.row(types.InlineKeyboardButton("❌ Remove from collection", callback_data=f"colrm_{recipe_uid}"))
        kb.row(types.InlineKeyboardButton(f"🛍 Shopping list{prem_lock}", callback_data=f"shop_{recipe_uid}"))
        kb.row(types.InlineKeyboardButton(f"🍟 Adapt for air fryer{prem_lock}", callback_data=f"air_{recipe_uid}"))
        if clean_url:
            kb.row(types.InlineKeyboardButton("🔗 Open source", url=clean_url))
    elif lang == "pl":
        fav_lbl = "💔 Usuń z ulubionych" if is_favorite else "⭐ Do ulubionych"
        kb.row(
            types.InlineKeyboardButton(fav_lbl, callback_data=f"fav_{recipe_uid}"),
            types.InlineKeyboardButton(f"📁 Do kolekcji{prem_lock}", callback_data=f"colpick_{recipe_uid}"),
        )
        if in_collection and is_premium:
            kb.row(types.InlineKeyboardButton("❌ Usuń z kolekcji", callback_data=f"colrm_{recipe_uid}"))
        kb.row(types.InlineKeyboardButton(f"🛍 Lista zakupów{prem_lock}", callback_data=f"shop_{recipe_uid}"))
        kb.row(types.InlineKeyboardButton(f"🍟 Do frytkownicy{prem_lock}", callback_data=f"air_{recipe_uid}"))
        if clean_url:
            kb.row(types.InlineKeyboardButton("🔗 Otwórz źródło", url=clean_url))
    else:
        fav_lbl = "💔 Прибрати з улюбленого" if is_favorite else "⭐ В улюблене"
        kb.row(
            types.InlineKeyboardButton(fav_lbl, callback_data=f"fav_{recipe_uid}"),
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
def verify_and_parse_init_data(init_data: str, bot_token: str, max_age_seconds: int = 86400) -> Optional[Dict[str, Any]]:
    if not init_data or not bot_token or bot_token == "YOUR_BOT_TOKEN_HERE":
        return None
    parsed = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = parsed.pop("hash", None)
    user_raw = parsed.get("user")
    if not received_hash or not user_raw:
        return None

    try:
        auth_date = int(parsed.get("auth_date", "0"))
    except (TypeError, ValueError):
        return None

    now_ts = int(time.time())
    if auth_date <= 0 or (now_ts - auth_date) > max_age_seconds or (auth_date - now_ts) > 300:
        return None

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    computed_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(computed_hash, received_hash):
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

    return {"user": user_obj, "verified": True}


def _extract_user_from_hash_fragment(raw_fragment: str) -> Optional[Dict[str, Any]]:
    if not raw_fragment:
        return None
    frag = raw_fragment.lstrip("#")
    params = dict(parse_qsl(frag, keep_blank_values=True))
    tg_data = params.get("tgWebAppData")
    if tg_data:
        res = verify_and_parse_init_data(tg_data, BOT_TOKEN)
        if res and res.get("verified"):
            return res["user"]
    return None


def make_signed_user_token(telegram_id: int) -> str:
    secret = hashlib.sha256(f"ijlab_link:{BOT_TOKEN}".encode("utf-8")).digest()
    sig = hmac.new(secret, str(int(telegram_id)).encode("utf-8"), hashlib.sha256).hexdigest()[:24]
    return f"{int(telegram_id)}.{sig}"


def verify_signed_user_token(token: str) -> Optional[int]:
    raw = (token or "").strip()
    if "." not in raw:
        return None
    uid_part, sig_part = raw.split(".", 1)
    if not uid_part.isdigit() or not sig_part:
        return None
    uid = int(uid_part)
    expected = make_signed_user_token(uid)
    if hmac.compare_digest(raw, expected):
        return uid
    return None


def verify_telegram_login_widget(auth_data: Dict[str, Any], bot_token: str) -> Optional[Dict[str, Any]]:
    if not isinstance(auth_data, dict) or not bot_token or bot_token == "YOUR_BOT_TOKEN_HERE":
        return None
    received_hash = str(auth_data.get("hash") or "").strip()
    uid_raw = auth_data.get("id")
    if not received_hash or not uid_raw:
        return None
    try:
        auth_date = int(auth_data.get("auth_date") or 0)
    except (TypeError, ValueError):
        return None
    now_ts = int(time.time())
    if auth_date <= 0 or (now_ts - auth_date) > 86400 * 7:
        return None

    check_items = []
    for k in sorted(auth_data.keys()):
        if k == "hash":
            continue
        v = auth_data.get(k)
        if v is not None and str(v) != "":
            check_items.append(f"{k}={v}")
    data_check_string = "\n".join(check_items)
    secret_key = hashlib.sha256(bot_token.encode("utf-8")).digest()
    computed_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(computed_hash, received_hash):
        return None
    return auth_data


def extract_authed_user() -> tuple[Optional[Dict[str, Any]], Optional[tuple[Response, int]]]:
    body = request.get_json(silent=True) or {} if request.is_json else {}

    init_data = (
        request.headers.get("X-Telegram-Init-Data", "").strip()
        or request.args.get("initData", "").strip()
        or request.args.get("init_data", "").strip()
        or request.args.get("tgWebAppData", "").strip()
        or str(body.get("initData") or body.get("init_data") or body.get("tgWebAppData") or "").strip()
    )

    if not init_data:
        raw_hash = (
            request.headers.get("X-Telegram-Hash", "").strip()
            or str(body.get("urlHash") or "").strip()
        )
        if raw_hash:
            frag_params = dict(parse_qsl(raw_hash.lstrip("#"), keep_blank_values=True))
            init_data = (frag_params.get("tgWebAppData") or "").strip()

    if init_data:
        parsed_res = verify_and_parse_init_data(init_data, BOT_TOKEN, max_age_seconds=86400 * 7)
        if parsed_res and parsed_res.get("verified") and parsed_res.get("user"):
            tg_user = parsed_res["user"]
            tg_id = int(tg_user["id"])
            first_name = str(tg_user.get("first_name") or "")
            tg_lang = tg_user.get("language_code")
            return get_or_create_user(tg_id, tg_first_name=first_name, tg_lang=tg_lang), None

    # 2. Signed personal link token (?t=<uid>.<sig> or header X-User-Token)
    link_token = (
        request.headers.get("X-User-Token", "").strip()
        or request.args.get("t", "").strip()
        or str(body.get("userToken") or "").strip()
    )
    if link_token:
        verified_uid = verify_signed_user_token(link_token)
        if verified_uid:
            return get_or_create_user(verified_uid), None

    # 3. Direct Telegram ID or Browser Guest ID (so direct links / miniapp links always work immediately!)
    raw_uid = (
        request.headers.get("X-Telegram-User-Id", "").strip()
        or request.args.get("uid", "").strip()
        or str(body.get("uid") or "").strip()
    )
    if raw_uid and raw_uid.isdigit() and int(raw_uid) > 0:
        uid_int = int(raw_uid)
        first_name = str(body.get("first_name") or request.args.get("first_name") or "").strip()
        tg_lang = str(body.get("language_code") or request.args.get("lang") or "").strip() or None
        return get_or_create_user(uid_int, tg_first_name=first_name, tg_lang=tg_lang), None

    guest_id = (
        request.headers.get("X-Guest-Id", "").strip()
        or request.args.get("gid", "").strip()
        or str(body.get("gid") or "").strip()
    )
    if guest_id:
        digest = hashlib.sha256(guest_id.encode("utf-8")).hexdigest()[:12]
        guest_uid = 9_000_000_000_000 + (int(digest, 16) % 900_000_000_000)
        return get_or_create_user(guest_uid, tg_first_name="Гість", tg_lang=DEFAULT_LANG), None

    return None, (jsonify({"ok": False, "error": "Відкрийте Mini App через кнопку в чаті Telegram"}), 401)


# ==============================================================================
# Клавіатури та тексти бота (повний переклад UA / EN / RU)
# ==============================================================================
LANG_LABELS = {
    "uk": "Українська 🇺🇦",
    "en": "English 🇬🇧",
    "pl": "Polski 🇵🇱",
}


def build_user_webapp_url(telegram_id: int = 0) -> str:
    if telegram_id and int(telegram_id) > 0:
        tok = make_signed_user_token(int(telegram_id))
        sep = "&" if "?" in WEBAPP_FULL_URL else "?"
        return f"{WEBAPP_FULL_URL}{sep}t={quote(tok)}"
    return WEBAPP_FULL_URL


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
    elif lang == "pl":
        kb.row(webapp_btn)
        kb.row("⭐ Ulubione przepisy", "📁 Kolekcje")
        kb.row("🍟 Moje frytkownice", "👤 Profil / Imię / Miasto")
        kb.row("💎 ЇжLab Premium", "🌐 Język / Language")
        kb.row("ℹ️ Pomoc")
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
    elif lang == "pl":
        kb.row(
            types.InlineKeyboardButton("✏️ Zmień imię", callback_data="edit_name"),
            types.InlineKeyboardButton("🏙 Zmień miasto", callback_data="edit_city"),
        )
        kb.row(types.InlineKeyboardButton("❌ Anuluj", callback_data="cancel_edit"))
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
    elif lang == "pl":
        kb.row(types.InlineKeyboardButton(f"⭐ 30 dni ({PRICE_30_DAYS_STARS} Stars)", callback_data="buy_prem_30"))
        kb.row(types.InlineKeyboardButton(f"👑 1 rok / 365 dni ({PRICE_365_DAYS_STARS} Stars)", callback_data="buy_prem_365"))
    else:
        kb.row(types.InlineKeyboardButton(f"⭐ 30 днів ({PRICE_30_DAYS_STARS} Stars)", callback_data="buy_prem_30"))
        kb.row(types.InlineKeyboardButton(f"👑 1 рік / 365 днів ({PRICE_365_DAYS_STARS} Stars)", callback_data="buy_prem_365"))
    return kb


def language_keyboard() -> types.InlineKeyboardMarkup:
    kb = types.InlineKeyboardMarkup()
    kb.row(
        types.InlineKeyboardButton("🇺🇦 Українська", callback_data="set_lang_uk"),
        types.InlineKeyboardButton("🇬🇧 English", callback_data="set_lang_en"),
        types.InlineKeyboardButton("🇵🇱 Polski", callback_data="set_lang_pl"),
    )
    return kb


def format_profile_text(user: Dict[str, Any]) -> str:
    lang = user.get("lang", DEFAULT_LANG)
    until = user.get("premium_until_iso")
    quota = get_user_weekly_quota(user)
    if lang == "en":
        prem = f"Premium ({until})" if user.get("is_premium") else "Basic"
        quota_lines = (
            ""
            if user.get("is_premium")
            else f"Generations left (7d): <b>{quota['remaining_text']}</b>\nReset in: <b>{quota['reset_in_text']}</b>\n"
        )
        return (
            f"👤 <b>Profile</b>\n"
            f"ID: <code>{user['telegram_id']}</code>\n"
            f"Name: <b>{user['display_name']}</b>\n"
            f"City: <b>{user['city']}</b>\n"
            f"Language: <b>{LANG_LABELS.get(lang, 'English 🇬🇧')}</b>\n"
            f"Plan: <b>{prem}</b>\n"
            f"{quota_lines}\n"
            f"Choose what you want to change:"
        )
    prem = f"Преміум ({until})" if user.get("is_premium") else "Базовий"
    quota_lines = (
        ""
        if user.get("is_premium")
        else f"Залишилось генерацій (7д): <b>{quota['remaining_text']}</b>\nДо скидання лічильника: <b>{quota['reset_in_text']}</b>\n"
    )
    return (
        f"👤 <b>Профіль</b>\n"
        f"ID: <code>{user['telegram_id']}</code>\n"
        f"Ім'я: <b>{user['display_name']}</b>\n"
        f"Місто: <b>{user['city']}</b>\n"
        f"Мова: <b>{LANG_LABELS.get(lang, 'Українська 🇺🇦')}</b>\n"
        f"Тариф: <b>{prem}</b>\n"
        f"{quota_lines}\n"
        f"Оберіть, що хочете змінити:"
    )


def format_premium_text(user: Dict[str, Any]) -> str:
    lang = user.get("lang", DEFAULT_LANG)
    if user.get("is_premium"):
        until = user.get("premium_until_iso") or ""
        status_line = _pick_lang({
            "en": f"✅ <b>Your status:</b> Active ({until})\n\n",
            "uk": f"✅ <b>Ваш статус:</b> Активний ({until})\n\n",
        }, lang)
    else:
        quota = get_user_weekly_quota(user)
        status_line = _pick_lang({
            "en": f"📊 <b>Current plan:</b> Basic ({quota['remaining_text']} generations left, resets in {quota['reset_in_text']})\n\n",
            "uk": f"📊 <b>Поточний тариф:</b> Базовий (залишилось {quota['remaining_text']} генерацій, скидання через {quota['reset_in_text']})\n\n",
        }, lang)

    if lang == "en":
        return (
            f"💎 <b>ЇжLab Premium — Full Culinary Assistant</b> 🚀\n\n"
            f"{status_line}"
            f"<b>What you get with Premium:</b>\n"
            f"• ♾️ <b>Unlimited generations:</b> extract recipes from Facebook, Instagram, Threads, Pinterest, TikTok, YouTube, websites, or text prompts with zero weekly caps\n"
            f"• 📸 <b>Photo-to-Recipe (Premium):</b> scan photos of dishes, social media screenshots, and handwritten or printed paper recipe notes\n"
            f"• 🔥 <b>Detailed macros & scaling:</b> exact calories, protein, fats, and carbs per 100 g and per serving\n"
            f"• 🍟 <b>Smart Air Fryer mode:</b> custom profiles with exact temperature (°C) and cooking time for your air fryer model\n"
            f"• 📁 <b>Unlimited collections:</b> organize your recipes into custom folders synced across the bot and Mini App\n"
            f"• 🛍 <b>City-aware grocery finder:</b> instant search across local supermarkets and Google Maps stores & markets worldwide\n"
            f"• ⚡ <b>Priority AI processing:</b> faster recipe parsing and early access to new Mini App features\n\n"
            f"<b>Choose a plan (Telegram Stars):</b>\n"
            f"• ⭐ 30 days — <b>{PRICE_30_DAYS_STARS} Stars</b>\n"
            f"• 👑 1 year (365 days) — <b>{PRICE_365_DAYS_STARS} Stars</b> <i>(best value)</i>"
        )
    return (
        f"💎 <b>ЇжLab Преміум — максимум можливостей</b> 🚀\n\n"
        f"{status_line}"
        f"<b>Переваги підписки:</b>\n"
        f"• ♾️ <b>Безлімітна генерація рецептів:</b> розбір посилань із Facebook, Instagram, Threads, Pinterest, TikTok, YouTube, будь-яких сайтів та текстових запитів без тижневих лімітів\n"
        f"• 📸 <b>Рецепт по фото (Преміум):</b> розпізнавання фото страв, скріншотів із соцмереж та рукописних/друкованих рецептів з аркуша паперу\n"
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
# 2. Улюблені рецепти в боті (список з пагінацією + відкриття картки)
# ==============================================================================
FAV_PER_PAGE = 6


def _render_favorites_list_message(telegram_id: int, lang: str, page: int = 0) -> Tuple[str, Optional[types.InlineKeyboardMarkup]]:
    with get_conn() as conn:
        total_row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM recipes WHERE telegram_id = ? AND is_favorite = 1",
            (telegram_id,),
        ).fetchone()
        total = int(total_row["cnt"]) if total_row else 0

        if total == 0:
            empty_msg = _pick_lang({
                "en": "⭐ No favorite recipes yet. Generate a recipe and tap «⭐ Favorite» (or save in ЇжLab App)!",
                "uk": "⭐ Поки що немає улюблених рецептів. Згенеруйте рецепт та натисніть «⭐ В улюблене» (або збережіть у ЇжLab App)!",
            }, lang)
            return empty_msg, None

        total_pages = max(1, (total + FAV_PER_PAGE - 1) // FAV_PER_PAGE)
        safe_page = max(0, min(page, total_pages - 1))
        offset = safe_page * FAV_PER_PAGE

        rows = conn.execute(
            """
            SELECT recipe_uid, title, servings, nutrition_json
            FROM recipes
            WHERE telegram_id = ? AND is_favorite = 1
            ORDER BY id DESC
            LIMIT ? OFFSET ?
            """,
            (telegram_id, FAV_PER_PAGE, offset),
        ).fetchall()

    header = _pick_lang({
        "en": f"⭐ <b>Your favorite recipes</b> ({total}) — page {safe_page + 1}/{total_pages}:\n",
        "uk": f"⭐ <b>Ваші улюблені рецепти</b> ({total}) — стор. {safe_page + 1}/{total_pages}:\n",
    }, lang)

    lines = [header]
    kb = types.InlineKeyboardMarkup(row_width=2)

    for idx, r in enumerate(rows, start=offset + 1):
        nut = json.loads(r["nutrition_json"] or "{}")
        nps = nut.get("per_serving") or {}
        kcal = nps.get("kcal")
        kcal_str = f" — {kcal} ккал" if kcal else ""
        title_clean = html_lib.escape(str(r["title"]))
        lines.append(f"{idx}. <b>{title_clean}</b>{kcal_str}")
        btn_title = str(r["title"])[:30]
        kb.add(
            types.InlineKeyboardButton(
                f"📖 {btn_title}",
                callback_data=f"favopen_{safe_page}_{r['recipe_uid']}",
            )
        )

    nav_btns = []
    if safe_page > 0:
        nav_btns.append(
            types.InlineKeyboardButton(
                {"en": "◀️ Prev", "pl": "◀️ Wstecz", "uk": "◀️ Назад"}[lang],
                callback_data=f"favpage_{safe_page - 1}",
            )
        )
    if (safe_page + 1) < total_pages:
        nav_btns.append(
            types.InlineKeyboardButton(
                {"en": "Next ▶️", "pl": "Dalej ▶️", "uk": "Вперед ▶️"}[lang],
                callback_data=f"favpage_{safe_page + 1}",
            )
        )
    if nav_btns:
        kb.row(*nav_btns)

    hint = _pick_lang({
        "en": "\nTap any recipe below to open it:",
        "pl": "\nKliknij dowolny przepis poniżej, aby go otworzyć:",
        "uk": "\nНатисніть на рецепт нижче, щоб відкрити його:",
    }, lang)
    lines.append(hint)
    return "\n".join(lines), kb


# ==============================================================================
# Обробники Telegram Bot
# ==============================================================================

@bot.message_handler(commands=["timer"])
def handle_timer_command(message: types.Message) -> None:
    user = get_or_create_user(message.from_user.id, message.from_user.first_name or "", message.from_user.language_code, getattr(message.from_user, "username", "") or "")
    lang = user["lang"]
    parts = (message.text or "").split(maxsplit=1)
    mins = 10
    if len(parts) > 1:
        m = re.search(r"(\d{1,3})", parts[1])
        if m:
            mins = max(1, min(240, int(m.group(1))))
    kb = types.InlineKeyboardMarkup()
    app_url = build_user_webapp_url(user["telegram_id"])
    kb.row(types.InlineKeyboardButton(_pick_lang({"en": f"⏱ Open Timer ({mins} min)", "pl": f"⏱ Otwórz timer ({mins} min)", "uk": f"⏱ Відкрити таймер ({mins} хв)"}, lang), web_app=types.WebAppInfo(url=app_url)))
    msg = _pick_lang({
        "en": f"⏱ <b>Timer ready for {mins} min!</b> Open <b>ЇжLab App</b> to run the live ring timer with sound & vibration, or set any minutes via <code>/timer 15</code>.",
        "pl": f"⏱ <b>Timer na {mins} min gotowy!</b> Otwórz <b>ЇжLab App</b>, aby uruchomić timer z dźwiękiem i wibracją, lub ustaw dowolny czas przez <code>/timer 15</code>.",
        "uk": f"⏱ <b>Таймер на {mins} хв готовий!</b> Відкрийте <b>ЇжLab App</b> для живого таймера з кільцем прогресу та звуковим сигналом або вкажіть хвилини через <code>/timer 15</code>.",
    }, lang)
    bot.send_message(message.chat.id, msg, reply_markup=kb)


@bot.message_handler(commands=["start"])
def handle_start(message: types.Message) -> None:
    user = get_or_create_user(
        message.from_user.id,
        tg_first_name=message.from_user.first_name or "",
        tg_lang=message.from_user.language_code,
    )
    update_user_fields(user["telegram_id"], pending_action=None)
    lang = user["lang"]
    text = _pick_lang({
        "en": f"Welcome to <b>ЇжLab</b>, {user['display_name']}! 🍳\nSend a dish name, paste a recipe link (Facebook, Instagram, TikTok, YouTube, any website), or send a photo (even a handwritten note).",
        "pl": f"Witamy w <b>ЇжLab</b>, {user['display_name']}! 🍳\nWpisz nazwę dania, wklej link do przepisu (Facebook, Instagram, TikTok, YouTube, dowolna strona) lub wyślij zdjęcie (nawet odręcznej notatki).",
        "uk": f"Вітаємо у <b>ЇжLab</b>, {user['display_name']}! 🍳\nНапишіть назву страви, вставте посилання (Facebook, Instagram, TikTok, YouTube, будь-який сайт) або надішліть фото (навіть аркуша паперу з рецептом).",
    }, lang)
    inline_kb = types.InlineKeyboardMarkup()
    inline_kb.row(
        types.InlineKeyboardButton(
            _pick_lang({"en": "📱 Open ЇжLab App", "pl": "📱 Otwórz ЇжLab App", "uk": "📱 Відкрити ЇжLab App"}, lang),
            web_app=types.WebAppInfo(url=build_user_webapp_url(user["telegram_id"])),
        )
    )
    bot.send_message(message.chat.id, text, reply_markup=inline_kb)
    try:
        bot.set_chat_menu_button(
            chat_id=message.chat.id,
            menu_button=types.MenuButtonWebApp(
                type="web_app",
                text="📱 ЇжLab",
                web_app=types.WebAppInfo(url=build_user_webapp_url(user["telegram_id"])),
            ),
        )
    except Exception:
        pass
    bot.send_message(
        message.chat.id,
        _pick_lang({"en": "👇 Quick menu:", "pl": "👇 Szybkie menu:", "uk": "👇 Меню швидкого доступу:"}, lang),
        reply_markup=main_menu_keyboard(lang, user["telegram_id"]),
    )


@bot.message_handler(commands=["menu"])
def handle_menu_command(message: types.Message) -> None:
    user = get_or_create_user(message.from_user.id, message.from_user.first_name or "", message.from_user.language_code, getattr(message.from_user, "username", "") or "")
    lang = user["lang"]
    txt = _pick_lang({
        "en": "📋 Main menu restored below:",
        "pl": "📋 Menu główne poniżej:",
        "uk": "📋 Головне меню повернуто нижче:",
    }, lang)
    bot.send_message(message.chat.id, txt, reply_markup=main_menu_keyboard(lang, user["telegram_id"]))


@bot.message_handler(commands=["favorites"])
def handle_favorites_command(message: types.Message) -> None:
    handle_favorites_menu(message)


@bot.message_handler(commands=["collections"])
def handle_collections_command(message: types.Message) -> None:
    handle_collections_menu(message)


@bot.message_handler(commands=["premium"])
def handle_premium_command(message: types.Message) -> None:
    handle_premium_menu(message)


@bot.message_handler(commands=["help"])
def handle_help_command(message: types.Message) -> None:
    handle_help_menu(message)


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


@bot.message_handler(commands=["prem_status"])
def handle_prem_status(message: types.Message) -> None:
    if message.from_user.id not in ADMIN_IDS:
        return
    parts = (message.text or "").split()
    target_id = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else message.from_user.id
    target_user = get_or_create_user(target_id)
    bot.send_message(
        message.chat.id,
        f"🔎 ID <code>{target_id}</code>: тариф <b>{target_user['plan_label']}</b>, активно: <b>{target_user['is_premium']}</b>, до: <b>{target_user['premium_until_iso'] or '—'}</b>",
    )


@bot.message_handler(commands=["stats"])
def handle_stats_command(message: types.Message) -> None:
    if message.from_user.id not in ADMIN_IDS:
        return
    now_ts = int(time.time())
    day_ago = now_ts - 86400
    week_ago = now_ts - 7 * 86400
    with get_conn() as conn:
        total_users = int((conn.execute("SELECT COUNT(*) AS c FROM users").fetchone() or {"c": 0})["c"] or 0)
        active_24h = int((conn.execute("SELECT COUNT(*) AS c FROM users WHERE MAX(COALESCE(last_active, 0), COALESCE(updated_at, 0)) >= ?", (day_ago,)).fetchone() or {"c": 0})["c"] or 0)
        active_7d = int((conn.execute("SELECT COUNT(*) AS c FROM users WHERE MAX(COALESCE(last_active, 0), COALESCE(updated_at, 0)) >= ?", (week_ago,)).fetchone() or {"c": 0})["c"] or 0)
        prem_users = int((conn.execute("SELECT COUNT(*) AS c FROM users WHERE COALESCE(premium_until, 0) > ?", (now_ts,)).fetchone() or {"c": 0})["c"] or 0)
        total_recipes = int((conn.execute("SELECT COUNT(*) AS c FROM recipes").fetchone() or {"c": 0})["c"] or 0)
        user_rows = conn.execute(
            """
            SELECT u.telegram_id, u.tg_first_name, u.tg_username, u.custom_name,
                   u.premium_until, u.last_active, u.updated_at,
                   COUNT(r.id) AS rec_cnt
            FROM users u
            LEFT JOIN recipes r ON r.telegram_id = u.telegram_id
            GROUP BY u.telegram_id
            ORDER BY MAX(COALESCE(u.last_active, 0), COALESCE(u.updated_at, 0)) DESC, u.telegram_id DESC
            LIMIT 40
            """
        ).fetchall()

        # Підтягуємо актуальні @username / ім'я з Telegram для тих, у кого ще не збережено в БД
        enriched_users = []
        for ur in user_rows:
            uid = int(ur["telegram_id"])
            uname = (ur["tg_username"] or "").strip() if "tg_username" in ur.keys() else ""
            fname = (ur["custom_name"] or ur["tg_first_name"] or "").strip()
            if not uname or not fname:
                try:
                    ch = bot.get_chat(uid)
                    ch_un = (getattr(ch, "username", "") or "").strip()
                    ch_fn = (getattr(ch, "first_name", "") or "").strip()
                    if ch_un and ch_un != uname:
                        uname = ch_un
                        conn.execute("UPDATE users SET tg_username = ? WHERE telegram_id = ?", (uname, uid))
                    if ch_fn and not ur["tg_first_name"]:
                        if not fname:
                            fname = ch_fn
                        conn.execute("UPDATE users SET tg_first_name = ? WHERE telegram_id = ?", (ch_fn, uid))
                except Exception:
                    pass
            enriched_users.append({
                "uid": uid,
                "uname": uname,
                "fname": fname or f"User {uid}",
                "is_prem": int(ur["premium_until"] or 0) > now_ts or uid in ADMIN_IDS,
                "rec_cnt": int(ur["rec_cnt"] or 0),
                "last_ts": max(int(ur["last_active"] or 0), int(ur["updated_at"] or 0)),
            })
        conn.commit()

    lines_list = []
    for idx, uinfo in enumerate(enriched_users, 1):
        safe_name = html_lib.escape(uinfo["fname"])
        mention = f'<a href="tg://user?id={uinfo["uid"]}">{safe_name}</a>'
        un_part = f" (@{html_lib.escape(uinfo['uname'])})" if uinfo["uname"] else ""
        badge = "💎" if uinfo["is_prem"] else "🆓"
        dt_str = datetime.fromtimestamp(uinfo["last_ts"], tz=timezone.utc).strftime("%d.%m %H:%M") if uinfo["last_ts"] > 0 else "—"
        lines_list.append(
            f"{idx}. {badge} {mention}{un_part} · <code>{uinfo['uid']}</code> · 🍳 {uinfo['rec_cnt']} · 🕒 {dt_str} UTC"
        )

    header = (
        "📊 <b>Статистика ЇжLab</b>\n\n"
        f"👥 Усього користувачів: <b>{total_users}</b>\n"
        f"🟢 Активні за 24 год: <b>{active_24h}</b>\n"
        f"📅 Активні за 7 днів: <b>{active_7d}</b>\n"
        f"💎 Активний Преміум: <b>{prem_users}</b>\n"
        f"🍳 Збережено рецептів: <b>{total_recipes}</b>\n\n"
        f"👤 <b>Підписники ({len(enriched_users)}):</b>\n"
    )
    msg_out = header + ("\n".join(lines_list) if lines_list else "Поки немає користувачів.")
    if len(msg_out) <= 4000:
        bot.send_message(message.chat.id, msg_out, disable_web_page_preview=True)
    else:
        bot.send_message(message.chat.id, header.rstrip(), disable_web_page_preview=True)
        chunk = ""
        for ln in lines_list:
            if len(chunk) + len(ln) + 2 > 3900:
                bot.send_message(message.chat.id, chunk, disable_web_page_preview=True)
                chunk = ln
            else:
                chunk = f"{chunk}\n{ln}" if chunk else ln
        if chunk:
            bot.send_message(message.chat.id, chunk, disable_web_page_preview=True)


@bot.message_handler(commands=["del_user"])
def handle_del_user_command(message: types.Message) -> None:
    if message.from_user.id not in ADMIN_IDS:
        return
    parts = (message.text or "").split()
    if len(parts) < 2 or not parts[1].isdigit():
        bot.send_message(message.chat.id, "Використання: <code>/del_user 9344499226602</code>")
        return
    target_uid = int(parts[1])
    with get_conn() as conn:
        conn.execute("DELETE FROM users WHERE telegram_id = ?", (target_uid,))
        conn.commit()
    bot.send_message(message.chat.id, f"🗑 Користувача <code>{target_uid}</code> видалено з бази.")


@bot.message_handler(commands=["clean_test_users"])
def handle_clean_test_users_command(message: types.Message) -> None:
    if message.from_user.id not in ADMIN_IDS:
        return
    with get_conn() as conn:
        cur = conn.execute(
            """
            DELETE FROM users
            WHERE telegram_id >= 9000000000000
              AND telegram_id NOT IN (SELECT DISTINCT telegram_id FROM recipes)
            """
        )
        deleted = cur.rowcount
        conn.commit()
    bot.send_message(message.chat.id, f"🧹 Видалено тестових веб-профілів без рецептів: <b>{deleted}</b>.")


@bot.message_handler(func=lambda m: m.text in (
    "⭐ Улюблені рецепти", "⭐ Favorite recipes", "⭐ Ulubione przepisy", "⭐ Избранные рецепты"
))
def handle_favorites_menu(message: types.Message) -> None:
    user = get_or_create_user(message.from_user.id, message.from_user.first_name or "", message.from_user.language_code, getattr(message.from_user, "username", "") or "")
    lang = user["lang"]
    txt, kb = _render_favorites_list_message(user["telegram_id"], lang, page=0)
    bot.send_message(message.chat.id, txt, reply_markup=kb)


@bot.callback_query_handler(func=lambda c: c.data and c.data.startswith(("favpage_", "favopen_")))
def handle_favorites_navigation_callbacks(call: types.CallbackQuery) -> None:
    user = get_or_create_user(call.from_user.id, call.from_user.first_name or "", call.from_user.language_code)
    lang = user["lang"]
    uid = user["telegram_id"]

    if call.data.startswith("favpage_"):
        page = int(call.data.replace("favpage_", "", 1) or 0)
        txt, kb = _render_favorites_list_message(uid, lang, page=page)
        bot.answer_callback_query(call.id)
        try:
            bot.edit_message_text(txt, call.message.chat.id, call.message.message_id, reply_markup=kb)
        except Exception:
            bot.send_message(call.message.chat.id, txt, reply_markup=kb)
        return

    if call.data.startswith("favopen_"):
        rest = call.data.replace("favopen_", "", 1)
        page_str, recipe_uid = rest.split("_", 1)
        page = int(page_str or 0)
        rec = get_recipe_by_uid(recipe_uid, telegram_id=uid)
        if not rec:
            not_found = {"en": "Recipe not found", "pl": "Nie znaleziono przepisu", "uk": "Рецепт не знайдено"}[lang]
            bot.answer_callback_query(call.id, not_found)
            return

        kb = recipe_actions_keyboard(
            rec["recipe_uid"],
            rec.get("source_url", ""),
            lang,
            in_collection=bool(rec.get("collection_name")),
            is_premium=user_has_premium(user),
            is_favorite=bool(rec.get("is_favorite", True)),
        )
        back_lbl = {"en": "⬅️ Back to favorites", "pl": "⬅️ Powrót do ulubionych", "uk": "⬅️ Назад до улюблених"}[lang]
        kb.row(types.InlineKeyboardButton(back_lbl, callback_data=f"favpage_{page}"))
        bot.answer_callback_query(call.id)
        try:
            bot.edit_message_text(
                format_recipe_message_html(rec, lang),
                call.message.chat.id,
                call.message.message_id,
                reply_markup=kb,
                disable_web_page_preview=True,
            )
        except Exception:
            bot.send_message(
                call.message.chat.id,
                format_recipe_message_html(rec, lang),
                reply_markup=kb,
                disable_web_page_preview=True,
            )


def build_collections_keyboard(telegram_id: int, lang: str) -> types.InlineKeyboardMarkup:
    cols = get_user_collections(telegram_id, lang=lang)
    unit_lbl = {"en": "rec.", "pl": "przep.", "uk": "рец."}[lang]
    kb = types.InlineKeyboardMarkup()
    for c in cols:
        kb.row(
            types.InlineKeyboardButton(
                f"📂 {c['name']} ({c['count']} {unit_lbl})",
                callback_data=f"colview_{c['id']}",
            )
        )
    create_lbl = _pick_lang({
        "en": "➕ Create new collection",
        "pl": "➕ Utwórz nową kolekcję",
        "uk": "➕ Створити нову колекцію",
    }, lang)
    kb.row(types.InlineKeyboardButton(create_lbl, callback_data="col_create"))
    return kb


@bot.message_handler(func=lambda m: m.text in (
    "📁 Колекції", "📁 Collections", "📁 Kolekcje", "📁 Коллекции"
))
def handle_collections_menu(message: types.Message) -> None:
    user = get_or_create_user(message.from_user.id, message.from_user.first_name or "", message.from_user.language_code, getattr(message.from_user, "username", "") or "")
    lang = user["lang"]
    if not user_has_premium(user):
        bot.send_message(message.chat.id, format_premium_required_msg(lang, "Колекції"), reply_markup=premium_keyboard(lang))
        return
    cols = get_user_collections(user["telegram_id"], lang=lang)
    unit_lbl = {"en": "rec.", "pl": "przep.", "uk": "рец."}[lang]
    header_lbl = _pick_lang({
        "en": "📁 <b>Your recipe collections:</b>\nTap a collection to view its recipes or create a new folder:",
        "pl": "📁 <b>Twoje kolekcje przepisów:</b>\nKliknij kolekcję, aby otworzyć przepisy lub utwórz nową:",
        "uk": "📁 <b>Ваші колекції рецептів:</b>\nНатисніть на колекцію, щоб відкрити рецепти, або створіть нову:",
    }, lang)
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
        txt = _pick_lang({
            "en": "🍟 <b>You have no air fryer configured yet.</b>\nAdd your exact model, basket volume (L), and power (W) so recipe adaptations match your device:",
            "uk": "🍟 <b>У вас поки не вказано аерогриль.</b>\nДодайте вашу модель, об'єм чаші (л) та потужність (Вт), щоб адаптація рецептів розраховувалася точно під ваш прилад:",
        }, lang)
    else:
        header = _pick_lang({
            "en": "🍟 <b>Your air fryers</b> (✅ — active for recipe adaptation):",
        "pl": "🍟 <b>Twoje frytkownice</b> (✅ — aktywna do dopasowania przepisów):",
            "uk": "🍟 <b>Ваші аерогрилі</b> (✅ — активний для адаптації рецептів):",
        }, lang)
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

    add_lbl = _pick_lang({
        "en": "➕ Add / Set air fryer",
        "pl": "➕ Dodaj frytkownicę",
        "uk": "➕ Додати аерогриль",
    }, lang)
    kb.row(types.InlineKeyboardButton(add_lbl, callback_data="af_add"))
    return txt, kb


@bot.message_handler(func=lambda m: m.text in (
    "🍟 Мої аерогрилі", "🍟 My air fryers", "🍟 Moje frytkownice", "🍟 Мои аэрогрили"
))
def handle_airfryers_menu(message: types.Message) -> None:
    user = get_or_create_user(message.from_user.id, message.from_user.first_name or "", message.from_user.language_code, getattr(message.from_user, "username", "") or "")
    if not user_has_premium(user):
        bot.send_message(message.chat.id, format_premium_required_msg(user["lang"], "Аерогрилі"), reply_markup=premium_keyboard(user["lang"]))
        return
    txt, kb = build_airfryers_view(user["telegram_id"], user["lang"])
    bot.send_message(message.chat.id, txt, reply_markup=kb)


@bot.message_handler(func=lambda m: m.text in (
    "👤 Профіль / Ім'я / Місто", "👤 Профіль / Місто",
    "👤 Profile / Name / City", "👤 Profil / Imię / Miasto", "👤 Профиль / Имя / Город"
))
def handle_profile_menu(message: types.Message) -> None:
    user = get_or_create_user(message.from_user.id, message.from_user.first_name or "", message.from_user.language_code, getattr(message.from_user, "username", "") or "")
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
    user = get_or_create_user(message.from_user.id, message.from_user.first_name or "", message.from_user.language_code, getattr(message.from_user, "username", "") or "")
    bot.send_message(
        message.chat.id,
        format_premium_text(user),
        reply_markup=premium_keyboard(user["lang"]),
    )


@bot.message_handler(func=lambda m: m.text in (
    "🌐 Мова / Language", "🌐 Language / Мова", "🌐 Język / Language", "🌐 Язык / Language"
))
def handle_language_menu(message: types.Message) -> None:
    user = get_or_create_user(message.from_user.id, message.from_user.first_name or "", message.from_user.language_code, getattr(message.from_user, "username", "") or "")
    prompt = _pick_lang({
        "en": f"Current language: <b>{LANG_LABELS[user['lang']]}</b>. Choose a language (syncs with Mini App):",
        "pl": f"Aktualny język: <b>{LANG_LABELS[user['lang']]}</b>. Wybierz język (synchronizuje się z Mini App):",
        "uk": f"Поточна мова: <b>{LANG_LABELS[user['lang']]}</b>. Оберіть мову (синхронізується з Mini App):",
    }, user["lang"])
    bot.send_message(message.chat.id, prompt, reply_markup=language_keyboard())


@bot.message_handler(func=lambda m: m.text in ("ℹ️ Допомога", "ℹ️ Help", "ℹ️ Pomoc", "ℹ️ Помощь"))
def handle_help_menu(message: types.Message) -> None:
    user = get_or_create_user(message.from_user.id, message.from_user.first_name or "", message.from_user.language_code, getattr(message.from_user, "username", "") or "")
    lang = user["lang"]
    fact = get_random_culinary_fact(lang, scope_key=f"u_{user['telegram_id']}")
    help_text = _pick_lang({
        "en": (
            "ℹ️ <b>ЇжLab — Complete User Guide</b>\n\n"
            "<b>1. Recipes from text, links, or photos</b>\n"
            "• Send any dish name (e.g. <i>«Creamy salmon pasta»</i>) or a list of ingredients in your fridge.\n"
            "• Paste a link from <b>Facebook, Instagram, Threads, Pinterest, TikTok, YouTube, X, Telegram, or any recipe site</b> — the bot extracts ingredients, step-by-step instructions, and calculates calories & macros per 100 g and per serving.\n"
            "• Send a <b>photo or file</b> of a finished dish, social screenshot, or even a <b>handwritten paper recipe note</b> — AI will read and digitize it!\n\n"
            "<b>2. Air Fryer Adaptation</b>\n"
            "• Tap <b>🍟 Adapt for air fryer</b> under any recipe (or switch to <b>🍟 Air Fryer</b> mode inside the Mini App) to get exact temperature (°C), cooking time, and flipping tips tailored to your air fryer profile.\n\n"
            "<b>3. Favorites & Custom Collections</b>\n"
            "• Save recipes to <b>⭐ Favorites</b> or organize them into custom <b>📁 Collections</b> (e.g. Breakfast, Dinner, Healthy). Everything syncs with the Mini App.\n\n"
            "<b>4. Smart City Shopping List</b>\n"
            "• Set your <b>City</b> in Profile (Ukraine or anywhere in the world).\n"
            "• In Ukraine, each ingredient links directly to <b>Сільпо, VARUS, АТБ, and Google Maps</b>.\n"
            "• Abroad (e.g. New York, Warsaw), it opens <b>Google Maps</b> with nearby supermarkets and farmers markets.\n\n"
            "<b>5. Mini App (📱 ЇжLab App)</b>\n"
            "• Open the visual app to browse recipes, switch standard/air-fryer cooking modes, manage collections, search nearby stores, and sync profile settings.\n\n"
            f"💡 <b>Culinary Tip of the Moment:</b>\n<i>{fact}</i>"
        ),
        "pl": (
            "ℹ️ <b>ЇжLab — pełna instrukcja obsługi</b>\n\n"
            "<b>1. Przepisy z nazwy, składników, linku lub zdjęcia</b>\n"
            "• Wpisz nazwę dania (np. <i>«Kurczak teriyaki z ryżem»</i>) lub wymień składniki, które masz w lodówce.\n"
            "• Wklej link z <b>Facebooka, Instagrama, Threads, Pinteresta, TikToka, YouTube, X, Telegrama lub dowolnej strony</b> — bot wyodrębni składniki, instrukcję krok po kroku oraz policzy kalorie i makro na 100 g i na porcję.\n"
            "• Wyślij <b>zdjęcie lub plik</b> gotowego dania, zrzut ekranu z sieci społecznościowych, a nawet <b>zdjęcie odręcznej notatki z przepisem</b> — AI odczyta i zapisze przepis!\n\n"
            "<b>2. Adaptacja do frytkownicy beztłuszczowej</b>\n"
            "• Kliknij <b>🍟 Do frytkownicy</b> pod dowolnym przepisem (lub przełącz tryb <b>🍟 Frytkownica</b> w Mini App), aby otrzymać dokładną temperaturę (°C), czas i wskazówki dopasowane do Twojego urządzenia.\n\n"
            "<b>3. Ulubione i własne kolekcje</b>\n"
            "• Zapisuj dania w <b>⭐ Ulubionych</b> lub porządkuj je w własnych <b>📁 Kolekcjach</b> (np. Śniadania, Obiad, Fit). Wszystko synchronizuje się z Mini App.\n\n"
            "<b>4. Inteligentna lista zakupów dla Twojego miasta</b>\n"
            "• Ustaw swoje <b>Miasto</b> w Profilu (Ukraina lub dowolne miejsce na świecie).\n"
            "• W Ukrainie każdy składnik prowadzi bezpośrednio do <b>Silpo, VARUS, ATB i Map Google</b>.\n"
            "• Za granicą (np. Warszawa, Nowy Jork) otwierają się <b>Mapy Google</b> z pobliskimi supermarketami i targami.\n\n"
            "<b>5. Wizualna aplikacja Mini App (📱 ЇжLab App)</b>\n"
            "• Wygodny interfejs z kartami przepisów, przełącznikiem trybu frytkownicy, kolekcjami, wyszukiwaniem sklepów w pobliżu oraz ustawieniami profilu.\n\n"
            f"💡 <b>Ciekawostka kulinarna dnia:</b>\n<i>{fact}</i>"
        ),
        "uk": (
            "ℹ️ <b>ЇжLab — детальна інструкція</b>\n\n"
            "<b>1. Рецепти за назвою, продуктами, посиланням або фото</b>\n"
            "• Напишіть назву страви (наприклад: <i>«Курка теріякі з рисом»</i>) або перелічіть продукти, які є вдома.\n"
            "• Вставте посилання з <b>Facebook, Instagram, Threads, Pinterest, TikTok, YouTube, X, Telegram або будь-якого сайту</b> — бот витягне інгредієнти, покроковий рецепт та розрахує КБЖВ на 100 г і на порцію.\n"
            "• Надішліть <b>фото або файл</b> готової страви, скріншот із соцмереж чи навіть <b>фото аркуша паперу з рукописним рецептом</b> — ШІ розпізнає запис і сформує рецепт!\n\n"
            "<b>2. Адаптація під аерогриль</b>\n"
            "• Натисніть <b>🍟 Під мій аерогриль</b> під будь-яким рецептом (або увімкніть перемикач <b>🍟 Аерогриль</b> у Mini App) — отримайте точну температуру (°C), час і поради для вашої моделі.\n\n"
            "<b>3. Улюблене та власні колекції</b>\n"
            "• Зберігайте страви в <b>⭐ Улюблене</b> або розкладайте по папках у <b>📁 Колекціях</b> (Сніданки, ПП, Вечеря). Усе синхронізується з Mini App.\n\n"
            "<b>4. Розумний список покупок по вашому місту</b>\n"
            "• Вкажіть своє <b>Місто</b> у Профілі (Україна або будь-яке місто світу).\n"
            "• Для України кожен продукт відкривається в <b>Сільпо, VARUS, АТБ та на Google Картах</b>.\n"
            "• За кордоном (наприклад, New York, Варшава) автоматично підбираються <b>Google Карти</b> з найближчими супермаркетами та ринками.\n\n"
            "<b>5. Візуальний Mini App (📱 ЇжLab App)</b>\n"
            "• Зручний інтерфейс із картками рецептів, перемикачем режиму аерогриля, колекціями, пошуком магазинів поруч та налаштуваннями профілю.\n\n"
            f"💡 <b>Кулінарний факт дня:</b>\n<i>{fact}</i>"
        ),
    }, lang)
    dev_u = (DEVELOPER_USERNAME or "ijlab_support").lstrip("@")
    help_kb = types.InlineKeyboardMarkup(row_width=1)
    if lang == "en":
        idea_q = quote("Hi ЇжLab! I have an idea / suggestion: ")
        bug_q = quote("Hi ЇжLab! I found a technical issue: ")
        ask_q = quote("Hi ЇжLab! I have a question: ")
        extra_sec = (
            "\n\n<b>6. Ideas, Suggestions & Technical Issues</b>\n"
            "• <b>💡 Ideas & Suggestions:</b> share new dish ideas, air fryer presets, or Mini App improvements.\n"
            "• <b>🐞 Technical Issues:</b> report bugs, link parsing errors, or sync problems.\n"
            "• <b>💬 Questions:</b> ask anything about bot features or Premium.\n"
            "Tap a button below — the chat will open with a ready-made message template:"
        )
        help_kb.add(types.InlineKeyboardButton("💡 Send Idea / Suggestion", url=f"https://t.me/{dev_u}?text={idea_q}"))
        help_kb.add(types.InlineKeyboardButton("🐞 Report Technical Issue", url=f"https://t.me/{dev_u}?text={bug_q}"))
        help_kb.add(types.InlineKeyboardButton("💬 Ask a Question", url=f"https://t.me/{dev_u}?text={ask_q}"))
    elif lang == "pl":
        idea_q = quote("Cześć, ЇжLab! Mam pomysł / sugestię: ")
        bug_q = quote("Cześć, ЇжLab! Znalazłem problem techniczny: ")
        ask_q = quote("Cześć, ЇжLab! Mam pytanie: ")
        extra_sec = (
            "\n\n<b>6. Pomysły, sugestie i problemy techniczne</b>\n"
            "• <b>💡 Pomysły i sugestie:</b> podziel się pomysłami na nowe dania, ustawienia frytkownicy lub ulepszenia Mini App.\n"
            "• <b>🐞 Problemy techniczne:</b> zgłaszaj błędy, problemy z linkami lub synchronizacją.\n"
            "• <b>💬 Pytania:</b> zapytaj o funkcje bota lub subskrypcję Premium.\n"
            "Kliknij przycisk poniżej — otworzy się czat z gotowym początkiem wiadomości:"
        )
        help_kb.add(types.InlineKeyboardButton("💡 Wyślij pomysł / sugestię", url=f"https://t.me/{dev_u}?text={idea_q}"))
        help_kb.add(types.InlineKeyboardButton("🐞 Zgłoś problem techniczny", url=f"https://t.me/{dev_u}?text={bug_q}"))
        help_kb.add(types.InlineKeyboardButton("💬 Zadaj pytanie", url=f"https://t.me/{dev_u}?text={ask_q}"))
    else:
        idea_q = quote("Привіт, ЇжLab! Маю ідею / пропозицію: ")
        bug_q = quote("Привіт, ЇжLab! Виникла технічна проблема: ")
        ask_q = quote("Привіт, ЇжLab! Маю запитання: ")
        extra_sec = (
            "\n\n<b>6. Ідеї, пропозиції та технічні проблеми</b>\n"
            "• <b>💡 Ідеї та пропозиції:</b> діліться пропозиціями щодо нових страв, аерогрилю чи функцій бота й Mini App.\n"
            "• <b>🐞 Технічні проблеми:</b> повідомляйте про збої, проблеми з посиланнями або синхронізацією.\n"
            "• <b>💬 Запитання:</b> ставте будь-які питання щодо роботи бота чи Преміум-підписки.\n"
            "Натисніть кнопку нижче — відкриється чат із уже підставленим початком повідомлення:"
        )
        help_kb.add(types.InlineKeyboardButton("💡 Надіслати ідею / пропозицію", url=f"https://t.me/{dev_u}?text={idea_q}"))
        help_kb.add(types.InlineKeyboardButton("🐞 Повідомити про технічну проблему", url=f"https://t.me/{dev_u}?text={bug_q}"))
        help_kb.add(types.InlineKeyboardButton("💬 Поставити запитання", url=f"https://t.me/{dev_u}?text={ask_q}"))

    bot.send_message(message.chat.id, help_text + extra_sec, reply_markup=help_kb, disable_web_page_preview=True)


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
        prompt = _pick_lang({
            "en": "🍟 Enter your air fryer in format:\n<code>Model | Volume L | Power W</code>\nExample: <code>Cosori Dual Blaze | 6.4 | 1750</code>",
            "uk": "🍟 Введіть ваш аерогриль у форматі:\n<code>Модель | Об'єм л | Потужність Вт</code>\nПриклад: <code>Cosori Dual Blaze | 6.4 | 1750</code>",
        }, lang)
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
        prompt = _pick_lang({
            "en": "✏️ Enter updated air fryer details:\n<code>Model | Volume L | Power W</code>\nExample: <code>Xiaomi Smart Air Fryer | 4.5 | 1500</code>",
            "uk": "✏️ Введіть оновлені параметри аерогрилю:\n<code>Модель | Об'єм л | Потужність Вт</code>\nПриклад: <code>Xiaomi Smart Air Fryer | 4.5 | 1500</code>",
        }, lang)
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


@bot.callback_query_handler(func=lambda c: c.data in ("col_create", "colback_") or c.data.startswith(("colview_", "colrec_", "colpick_", "colset_", "colren_", "coldel_", "colrm_")))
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
        msg = _pick_lang({
            "en": "📁 Enter a name for your new collection (e.g., <i>Breakfast</i>, <i>Air Fryer</i>, <i>Healthy</i>):",
            "uk": "📁 Введіть назву нової колекції (наприклад: <i>Сніданки</i>, <i>ПП</i>, <i>Для аерогрилю</i>):",
        }, lang)
        bot.send_message(call.message.chat.id, msg)
        return

    if call.data.startswith("colren_"):
        col_id_str = call.data.replace("colren_", "", 1)
        if col_id_str.isdigit():
            update_user_fields(uid, pending_action=f"awaiting_collection_rename:{col_id_str}")
            bot.answer_callback_query(call.id)
            msg = _pick_lang({
                "en": "✏️ Enter the new name for this collection:",
                "uk": "✏️ Введіть нову назву для цієї колекції:",
            }, lang)
            bot.send_message(call.message.chat.id, msg)
        return

    if call.data.startswith("coldel_"):
        col_id_str = call.data.replace("coldel_", "", 1)
        if col_id_str.isdigit():
            delete_user_collection(uid, int(col_id_str))
            done_msg = _pick_lang({
                "en": "🗑 Collection deleted (recipes kept in your main history).",
                "uk": "🗑 Колекцію видалено (рецепти залишилися в заганій історії).",
            }, lang)
            bot.answer_callback_query(call.id, "🗑")
            bot.send_message(call.message.chat.id, done_msg, reply_markup=build_collections_keyboard(uid, lang))
        return

    if call.data.startswith("colrm_"):
        recipe_uid = call.data.replace("colrm_", "", 1)
        remove_recipe_from_collection(uid, recipe_uid)
        done_msg = _pick_lang({
            "en": "✅ Recipe removed from collection.",
            "uk": "✅ Рецепт прибрано з колекції.",
        }, lang)
        bot.answer_callback_query(call.id, done_msg)
        try:
            bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
        except Exception:
            pass
        bot.send_message(call.message.chat.id, done_msg)
        return

    if call.data.startswith("colrec_"):
        recipe_uid = call.data.replace("colrec_", "", 1)
        rec = get_recipe_by_uid(recipe_uid, telegram_id=uid)
        if not rec:
            not_found = {"en": "Recipe not found", "pl": "Nie znaleziono przepisu", "uk": "Рецепт не знайдено"}[lang]
            bot.answer_callback_query(call.id, not_found)
            return
        bot.answer_callback_query(call.id)
        rk = recipe_actions_keyboard(
            rec["recipe_uid"],
            rec.get("source_url", ""),
            lang,
            in_collection=bool(rec.get("collection_name")),
            is_premium=user_has_premium(user),
            is_favorite=bool(rec.get("is_favorite")),
        )
        move_btn_lbl = _pick_lang({
            "en": "🔀 Move to another collection",
            "uk": "🔀 Перемістити в іншу колекцію",
        }, lang)
        rk.row(types.InlineKeyboardButton(move_btn_lbl, callback_data=f"colpick_{rec['recipe_uid']}"))
        bot.send_message(
            call.message.chat.id,
            format_recipe_message_html(rec, lang),
            reply_markup=rk,
            disable_web_page_preview=True,
        )
        return

    if call.data == "colback_":
        bot.answer_callback_query(call.id)
        cols = get_user_collections(uid, lang=lang)
        unit_lbl = {"en": "rec.", "pl": "przep.", "uk": "рец."}[lang]
        header_lbl = _pick_lang({
            "en": "📁 <b>Your recipe collections:</b>\nTap a collection to view its recipes or create a new folder:",
        "pl": "📁 <b>Twoje kolekcje przepisów:</b>\nKliknij kolekcję, aby otworzyć przepisy lub utwórz nową:",
            "uk": "📁 <b>Ваші колекції рецептів:</b>\nНатисніть на колекцію, щоб відкрити рецепти, або створіть нову:",
        }, lang)
        lines = "\n".join(f"• <b>{c['name']}</b> — {c['count']} {unit_lbl}" for c in cols)
        try:
            bot.edit_message_text(
                f"{header_lbl}\n\n{lines}",
                call.message.chat.id,
                call.message.message_id,
                reply_markup=build_collections_keyboard(uid, lang),
            )
        except Exception:
            bot.send_message(call.message.chat.id, f"{header_lbl}\n\n{lines}", reply_markup=build_collections_keyboard(uid, lang))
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
            col_name = str(col_row["name"]).strip()
            rec_rows = conn.execute(
                """
                SELECT recipe_uid, title, nutrition_json
                FROM recipes
                WHERE telegram_id = ?
                  AND TRIM(COALESCE(collection_name, '')) != ''
                  AND LOWER(TRIM(collection_name)) = LOWER(TRIM(?))
                ORDER BY id DESC LIMIT 20
                """,
                (uid, col_name),
            ).fetchall()

        bot.answer_callback_query(call.id)
        list_kb = types.InlineKeyboardMarkup(row_width=1)

        if not rec_rows:
            empty_msg = _pick_lang({
                "en": f"📂 Collection <b>{html_lib.escape(col_name)}</b> is empty so far. Tap «📁 To collection» under any recipe to add it here!",
                "uk": f"📂 Колекція <b>{html_lib.escape(col_name)}</b> поки порожня. Натисніть «📁 У колекцію» під будь-яким рецептом, щоб додати його сюди!",
            }, lang)
            list_kb.row(
                types.InlineKeyboardButton(
                    {"en": "✏️ Rename", "pl": "✏️ Zmień nazwę", "uk": "✏️ Перейменувати"}[lang],
                    callback_data=f"colren_{col_id}",
                ),
                types.InlineKeyboardButton(
                    {"en": "🗑 Delete folder", "pl": "🗑 Usuń folder", "uk": "🗑 Видалити папку"}[lang],
                    callback_data=f"coldel_{col_id}",
                ),
            )
            list_kb.row(
                types.InlineKeyboardButton(
                    {"en": "⬅️ Back to collections", "pl": "⬅️ Powrót do kolekcji", "uk": "⬅️ Назад до колекцій"}[lang],
                    callback_data="colback_",
                )
            )
            try:
                bot.edit_message_text(empty_msg, call.message.chat.id, call.message.message_id, reply_markup=list_kb)
            except Exception:
                bot.send_message(call.message.chat.id, empty_msg, reply_markup=list_kb)
            return

        pick_hint = _pick_lang({
            "en": f"📂 <b>{html_lib.escape(col_name)}</b> ({len(rec_rows)} rec.) — choose a recipe to open in chat:",
            "uk": f"📂 <b>{html_lib.escape(col_name)}</b> ({len(rec_rows)} рец.) — оберіть рецепт, щоб він з'явився в чаті:",
        }, lang)
        lines = [pick_hint, ""]
        for idx, rr in enumerate(rec_rows, start=1):
            nut = json.loads(rr["nutrition_json"] or "{}")
            kcal = (nut.get("per_serving") or {}).get("kcal")
            kcal_suffix = f" ({kcal} ккал)" if kcal else ""
            lines.append(f"{idx}. <b>{html_lib.escape(str(rr['title']))}</b>{kcal_suffix}")
            btn_lbl = f"🍽 {str(rr['title'])[:32]}{kcal_suffix}"[:60]
            list_kb.add(types.InlineKeyboardButton(btn_lbl, callback_data=f"colrec_{rr['recipe_uid']}"))

        list_kb.row(
            types.InlineKeyboardButton(
                {"en": "✏️ Rename", "pl": "✏️ Zmień nazwę", "uk": "✏️ Перейменувати"}[lang],
                callback_data=f"colren_{col_id}",
            ),
            types.InlineKeyboardButton(
                {"en": "🗑 Delete folder", "pl": "🗑 Usuń folder", "uk": "🗑 Видалити папку"}[lang],
                callback_data=f"coldel_{col_id}",
            ),
        )
        list_kb.row(
            types.InlineKeyboardButton(
                {"en": "⬅️ Back to collections", "pl": "⬅️ Powrót do kolekcji", "uk": "⬅️ Назад до колекцій"}[lang],
                callback_data="colback_",
            )
        )
        try:
            bot.edit_message_text("\n".join(lines), call.message.chat.id, call.message.message_id, reply_markup=list_kb)
        except Exception:
            bot.send_message(call.message.chat.id, "\n".join(lines), reply_markup=list_kb)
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
                {"en": "❌ Remove from collection", "pl": "❌ Usuń z kolekcji", "uk": "❌ Прибрати з колекції"}[lang],
                callback_data=f"colrm_{recipe_uid}",
            )
        )
        new_btn = _pick_lang({
            "en": "➕ Create new collection",
        "pl": "➕ Utwórz nową kolekcję",
            "uk": "➕ Створити нову колекцію",
        }, lang)
        kb.row(types.InlineKeyboardButton(new_btn, callback_data="col_create"))
        bot.answer_callback_query(call.id)
        ask_txt = _pick_lang({
            "en": "📁 Choose a collection for this recipe:",
            "uk": "📁 Оберіть колекцію для цього рецепта:",
        }, lang)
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
        done_txt = _pick_lang({
            "en": f"✅ Added to collection «{col_name}»!",
            "uk": f"✅ Додано до колекції «{col_name}»!",
        }, lang)
        bot.answer_callback_query(call.id, done_txt)
        bot.send_message(call.message.chat.id, f"📁 <b>{html_lib.escape(done_txt)}</b>")


@bot.callback_query_handler(func=lambda c: c.data and c.data.startswith(("fav_", "shop_", "air_")) and not c.data.startswith(("favpage_", "favopen_")))
def handle_recipe_callbacks(call: types.CallbackQuery) -> None:
    user = get_or_create_user(call.from_user.id, call.from_user.first_name or "", call.from_user.language_code)
    lang = user["lang"]
    uid = user["telegram_id"]
    action, recipe_uid = call.data.split("_", 1)
    recipe = get_recipe_by_uid(recipe_uid, telegram_id=int(user["telegram_id"]))
    if not recipe:
        not_found = {"en": "Recipe not found", "pl": "Nie znaleziono przepisu", "uk": "Рецепт не знайдено"}[lang]
        bot.answer_callback_query(call.id, not_found)
        return

    if action == "fav":
        with get_conn() as conn:
            row = conn.execute(
                "SELECT is_favorite FROM recipes WHERE recipe_uid = ? AND telegram_id = ?",
                (recipe_uid, uid),
            ).fetchone()
            cur_val = int(row["is_favorite"] or 0) if row else 0
            new_val = 0 if cur_val == 1 else 1
            conn.execute(
                "UPDATE recipes SET is_favorite = ? WHERE recipe_uid = ? AND telegram_id = ?",
                (new_val, recipe_uid, uid),
            )
            conn.commit()
        if recipe_uid in RECIPE_CACHE:
            RECIPE_CACHE[recipe_uid]["is_favorite"] = bool(new_val)
        saved_lbl = (
            _pick_lang({
                "en": "⭐ Saved to favorites!",
                "uk": "⭐ Додано в улюблене!",
            }, lang)
            if new_val == 1
            else _pick_lang({
                "en": "💔 Removed from favorites",
                "uk": "💔 Прибрано з улюбленого",
            }, lang)
        )
        bot.answer_callback_query(call.id, saved_lbl)
        try:
            bot.edit_message_reply_markup(
                call.message.chat.id,
                call.message.message_id,
                reply_markup=recipe_actions_keyboard(
                    recipe_uid,
                    recipe.get("source_url", ""),
                    lang,
                    in_collection=bool(recipe.get("collection_name")),
                    is_premium=user_has_premium(user),
                    is_favorite=bool(new_val),
                ),
            )
        except Exception:
            pass
        return

    if action == "air":
        if not user_has_premium(user):
            bot.answer_callback_query(call.id)
            bot.send_message(call.message.chat.id, format_premium_required_msg(lang, "Аерогриль"), reply_markup=premium_keyboard(lang))
            return
        active_af = get_active_airfryer(uid)
        bot.answer_callback_query(
            call.id,
            {"en": "⏳ Calculating for your air fryer...", "pl": "⏳ Dopasowuję do Twojej frytkownicy...", "uk": "⏳ Розраховую під ваш аерогриль..."}[lang],
        )
        try:
            tip = adapt_recipe_for_airfryer(recipe, active_af, lang=lang)
            update_recipe_airfryer_tip(recipe_uid, tip)
        except Exception:
            tip = recipe.get("airfryer_tip") or _pick_lang({
                "en": "190°C for 12–15 minutes.",
                "uk": "190°C на 12–15 хвилин.",
            }, lang)

        af_label = (
            f" ({html_lib.escape(active_af['model_name'])}, {active_af['volume_l']} L, {active_af['power_w']} W)"
            if active_af else ""
        )
        msg = _pick_lang({
            "en": f"🍟 <b>Air Fryer Adaptation — {html_lib.escape(recipe['title'])}</b>{af_label}:\n\n{tip}",
            "uk": f"🍟 <b>Адаптація для аерогрилю — {html_lib.escape(recipe['title'])}</b>{af_label}:\n\n{tip}",
        }, lang)
        kb = types.InlineKeyboardMarkup()
        timer_mins = []
        for m1, m2 in re.findall(r"(\d+)(?:\s*[–-]\s*(\d+))?\s*(?:хв|мин|min)", re.sub(r"<[^>]+>", " ", tip), flags=re.I):
            val = int(m2 or m1)
            if 1 <= val <= 180 and val not in timer_mins:
                timer_mins.append(val)
        for tm in timer_mins[:3]:
            t_lbl = _pick_lang({"en": f"⏱ Timer {tm} min", "uk": f"⏱ Таймер {tm} хв"}, lang)
            kb.row(types.InlineKeyboardButton(t_lbl, callback_data=f"af_timer_{tm}"))
        kb.row(
            types.InlineKeyboardButton(
                {"en": "⚙️ Change air fryer", "pl": "⚙️ Zmień frytkownicę", "uk": "⚙️ Змінити аерогриль"}[lang],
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
        cat_order = ["veg", "fruit", "meat", "dairy", "pantry", "spices", "other"]
        grouped: Dict[str, Tuple[str, List[str]]] = {}
        for ing in ings:
            name = ing.get("name", "")
            disp_name = decorate_ingredient_with_emoji(name, ing.get("emoji", ""))
            amount = ing.get("amount", "")
            amt_part = f" — {amount}" if amount else ""
            cat_key, cat_title = categorize_ingredient(name, lang=lang)
            if cat_key not in grouped:
                grouped[cat_key] = (cat_title, [])
            grouped[cat_key][1].append(f"◻️ {html_lib.escape(disp_name)}{html_lib.escape(amt_part)}")

        section_blocks = []
        for ck in cat_order:
            if ck in grouped and grouped[ck][1]:
                cat_title, lines_list = grouped[ck]
                section_blocks.append(f"<b>{html_lib.escape(cat_title)}:</b>\n" + "\n".join(lines_list))

        city_stores_data = build_city_stores(city, lang=lang)
        general_links = " · ".join(
            f'<a href="{st["url"]}">{st["name"]}</a>' for st in city_stores_data["stores"]
        )

        if lang == "en":
            header = f"🛍 <b>Shopping List — {html_lib.escape(recipe['title'])} ({recipe['servings']} serv.):</b>\n📍 City: <b>{html_lib.escape(city)}</b>\n\n"
            footer = f"\n\n🔎 <b>Where to buy in {html_lib.escape(city)}:</b>\n• {general_links}"
        else:
            header = f"🛍 <b>Список покупок — {html_lib.escape(recipe['title'])} ({recipe['servings']} порц.):</b>\n📍 Місто: <b>{html_lib.escape(city)}</b>\n\n"
            footer = f"\n\n🔎 <b>Де купити у м. {html_lib.escape(city)}:</b>\n• {general_links}"

        kb_shop = types.InlineKeyboardMarkup()
        open_txt = {"en": "📱 Interactive Checklist in App", "pl": "📱 Interaktywna lista w aplikacji", "uk": "📱 Інтерактивний чек-лист"}[lang]
        kb_shop.row(types.InlineKeyboardButton(open_txt, web_app=types.WebAppInfo(url=build_user_webapp_url(user["telegram_id"]))))

        bot.answer_callback_query(call.id)
        bot.send_message(
            call.message.chat.id,
            header + "\n\n".join(section_blocks) + footer,
            disable_web_page_preview=True,
            reply_markup=kb_shop,
        )

@bot.callback_query_handler(func=lambda c: c.data in ("edit_name", "edit_city", "cancel_edit"))
def handle_profile_callbacks(call: types.CallbackQuery) -> None:
    user = get_or_create_user(call.from_user.id, call.from_user.first_name or "", call.from_user.language_code)
    lang = user["lang"]
    if call.data == "cancel_edit":
        update_user_fields(user["telegram_id"], pending_action=None)
        bot.answer_callback_query(call.id)
        cancel_msg = {"en": "✅ Cancelled.", "pl": "✅ Anulowano.", "uk": "✅ Скасовано."}[lang]
        bot.send_message(call.message.chat.id, cancel_msg)
        return

    if call.data == "edit_name":
        update_user_fields(user["telegram_id"], pending_action="awaiting_name")
        msg = _pick_lang({
            "en": "✍️ Send your new <b>Name</b>:",
            "uk": "✍️ Надішліть нове <b>Ім'я</b>:",
        }, lang)
    else:
        update_user_fields(user["telegram_id"], pending_action="awaiting_city")
        msg = _pick_lang({
            "en": "🏙 Send your new <b>City</b> (e.g., Kyiv, New York, Warsaw):",
            "uk": "🏙 Надішліть нову назву <b>Міста</b> (наприклад: Київ, New York, Варшава):",
        }, lang)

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
        "pl": f"✅ Język zmieniony na <b>{LANG_LABELS['pl']}</b> i zsynchronizowany z Mini App.",
        "uk": f"✅ Мову оновлено на <b>{LANG_LABELS['uk']}</b> та синхронізовано з Mini App.",
    }[chosen]
    bot.send_message(call.message.chat.id, done_text, reply_markup=main_menu_keyboard(chosen, uid))


def send_stars_invoice(chat_id: int, telegram_id: int, days: int, stars_price: int, lang: str) -> None:
    if lang == "en":
        title = f"ЇжLab Premium ({days} days)"
        desc = f"Unlimited recipes, air fryer profiles, city map grocery finder & Mini App sync for {days} days."
        label = f"ЇжLab Premium ({days}d)"
    elif lang == "pl":
        title = f"ЇжLab Premium ({days} dni)"
        desc = f"Nielimitowane przepisy, profile frytkownic, wyszukiwanie sklepów na mapie miasta i synchronizacja z Mini App na {days} dni."
        label = f"ЇжLab Premium ({days}d)"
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
    text = _pick_lang({
        "en": f"🎉 <b>ЇжLab Premium activated for {days} days!</b> Active until <b>{user['premium_until_iso']}</b>.",
        "pl": f"🎉 <b>ЇжLab Premium aktywowano na {days} dni!</b> Ważne do <b>{user['premium_until_iso']}</b>.",
        "uk": f"🎉 <b>ЇжLab Преміум активовано на {days} днів!</b> Діє до <b>{user['premium_until_iso']}</b>.",
    }, lang)
    bot.send_message(message.chat.id, text, reply_markup=main_menu_keyboard(lang, user["telegram_id"]))


def _process_image_bytes_for_recipe(
    chat_id: int,
    user: Dict[str, Any],
    img_bytes: bytes,
    mime_type: str,
    caption_text: str,
) -> None:
    lang = user["lang"]
    if not user_has_premium(user):
        feat = {"uk": "Рецепт по фото", "en": "Photo-to-Recipe", "pl": "Przepis ze zdjęcia"}[lang]
        bot.send_message(
            chat_id,
            format_premium_required_msg(lang, feat),
            reply_markup=premium_keyboard(lang),
        )
        return

    allowed, quota_info = consume_weekly_generation(user)
    if not allowed:
        bot.send_message(
            chat_id,
            format_quota_reminder_html(quota_info, lang, exhausted=True),
            reply_markup=premium_keyboard(lang),
        )
        return

    fact = get_random_culinary_fact(lang, scope_key=f"u_{user['telegram_id']}")
    wait_msg = _pick_lang({
        "en": f"⏳ Reading recipe from photo/note & calculating macros...\n\n💡 <b>Did you know?</b>\n<i>{fact}</i>",
        "pl": f"⏳ Odczytuję przepis ze zdjęcia/notatki i liczę makro...\n\n💡 <b>Czy wiesz, że?</b>\n<i>{fact}</i>",
        "uk": f"⏳ Читаю рецепт з фото/аркуша та рахую КБЖВ...\n\n💡 <b>Чи знали ви?</b>\n<i>{fact}</i>",
    }, lang)
    wait_sent = bot.send_message(chat_id, wait_msg)

    try:
        recipe = analyze_image_recipe_structured(
            image_bytes=img_bytes,
            mime_type=mime_type,
            caption_text=caption_text,
            lang=lang,
            active_af=get_active_airfryer(user["telegram_id"]),
        )
        recipe_uid = save_recipe_for_user(user["telegram_id"], recipe, is_favorite=0)
        set_active_recipe_for_user(user["telegram_id"], recipe_uid)

        msg_body = format_recipe_message_html(recipe, lang)
        quota_note = format_quota_reminder_html(quota_info, lang, exhausted=False)
        if quota_note:
            msg_body += f"\n\n{quota_note}"
        if len(msg_body) > 4000:
            msg_body = msg_body[:3990] + "..."

        try:
            bot.delete_message(chat_id, wait_sent.message_id)
        except Exception:
            pass

        kb = recipe_actions_keyboard(
            recipe_uid,
            recipe.get("source_url", ""),
            lang,
            is_premium=True,
            is_favorite=False,
        )
        try:
            bot.send_message(chat_id, msg_body, reply_markup=kb, disable_web_page_preview=True)
        except Exception:
            plain_body = re.sub(r"<[^>]+>", "", msg_body)
            bot.send_message(chat_id, plain_body[:4000], reply_markup=kb, parse_mode=None, disable_web_page_preview=True)
    except Exception as exc:
        try:
            bot.delete_message(chat_id, wait_sent.message_id)
        except Exception:
            pass
        if not quota_info.get("is_premium"):
            update_user_fields(user["telegram_id"], weekly_recipes_used=max(0, int(quota_info["used"]) - 1))
        bot.send_message(chat_id, format_generation_error(exc, lang))
        return


@bot.message_handler(content_types=["photo"])
def handle_photo_recipe_request(message: types.Message) -> None:
    user = get_or_create_user(message.from_user.id, message.from_user.first_name or "", message.from_user.language_code, getattr(message.from_user, "username", "") or "")
    caption_text = (message.caption or "").strip()
    largest_photo = message.photo[-1]
    file_info = bot.get_file(largest_photo.file_id)
    img_bytes = bot.download_file(file_info.file_path)
    _process_image_bytes_for_recipe(message.chat.id, user, img_bytes, "image/jpeg", caption_text)


@bot.message_handler(content_types=["document"])
def handle_document_image_recipe_request(message: types.Message) -> None:
    doc = message.document
    if not doc:
        return
    mime = (doc.mime_type or "").lower()
    fname = (doc.file_name or "").lower()
    is_img = mime.startswith("image/") or fname.endswith((".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"))
    if not is_img:
        return
    user = get_or_create_user(message.from_user.id, message.from_user.first_name or "", message.from_user.language_code, getattr(message.from_user, "username", "") or "")
    caption_text = (message.caption or "").strip()
    file_info = bot.get_file(doc.file_id)
    img_bytes = bot.download_file(file_info.file_path)
    _process_image_bytes_for_recipe(message.chat.id, user, img_bytes, mime or "image/jpeg", caption_text)


@bot.message_handler(func=lambda m: bool(m.text) and not m.text.startswith("/"))
def handle_pending_input_or_recipe(message: types.Message) -> None:
    print(f"[TG_MSG] uid={getattr(message.from_user, 'id', 0)} text={(message.text or '')[:60]!r}")
    user = get_or_create_user(message.from_user.id, message.from_user.first_name or "", message.from_user.language_code, getattr(message.from_user, "username", "") or "")
    pending = user.get("pending_action")
    text_val = (message.text or "").strip()
    lang = user["lang"]

    if pending == "awaiting_name":
        clean_name = text_val[:60].strip()
        if not clean_name:
            err = {"en": "❌ Name cannot be empty.", "pl": "❌ Imię nie może być puste.", "uk": "❌ Ім'я не може бути порожнім."}[lang]
            bot.send_message(message.chat.id, err)
            return
        updated = update_user_fields(user["telegram_id"], custom_name=clean_name, pending_action=None)
        reply = _pick_lang({
            "en": f"✅ Name updated: <b>{updated['display_name']}</b>",
            "uk": f"✅ Ім'я оновлено: <b>{updated['display_name']}</b>",
        }, lang)
        bot.send_message(message.chat.id, reply, reply_markup=main_menu_keyboard(lang, user["telegram_id"]))
        return

    if pending == "awaiting_city":
        clean_city = text_val[:80].strip()
        if not clean_city:
            err = {"en": "❌ City cannot be empty.", "pl": "❌ Nazwa miasta nie może być pusta.", "uk": "❌ Назва міста не може бути порожньою."}[lang]
            bot.send_message(message.chat.id, err)
            return
        updated = update_user_fields(user["telegram_id"], city=clean_city, pending_action=None)
        reply = _pick_lang({
            "en": f"✅ City updated: <b>{updated['city']}</b>",
            "uk": f"✅ Місто оновлено: <b>{updated['city']}</b>",
        }, lang)
        bot.send_message(message.chat.id, reply, reply_markup=main_menu_keyboard(lang, user["telegram_id"]))
        return

    if pending == "awaiting_collection_name":
        if not user_has_premium(user):
            update_user_fields(user["telegram_id"], pending_action=None)
            bot.send_message(message.chat.id, format_premium_required_msg(lang, "Колекції"), reply_markup=premium_keyboard(lang))
            return
        created_col = create_user_collection(user["telegram_id"], text_val)
        if not created_col:
            err = _pick_lang({
                "en": "❌ Collection name cannot be empty.",
                "uk": "❌ Назва колекції не може бути порожньою.",
            }, lang)
            bot.send_message(message.chat.id, err)
            return
        update_user_fields(user["telegram_id"], pending_action=None)
        reply = _pick_lang({
            "en": f"✅ Collection <b>«{html_lib.escape(created_col)}»</b> created and synced with Mini App!",
            "uk": f"✅ Колекцію <b>«{html_lib.escape(created_col)}»</b> створено та синхронізовано з Mini App!",
        }, lang)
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
            reply = _pick_lang({
                "en": f"✅ Collection renamed to <b>«{html_lib.escape(text_val[:60])}»</b>!",
                "uk": f"✅ Колекцію перейменовано на <b>«{html_lib.escape(text_val[:60])}»</b>!",
            }, lang)
            bot.send_message(
                message.chat.id,
                reply,
                reply_markup=build_collections_keyboard(user["telegram_id"], lang),
            )
        else:
            err = _pick_lang({
                "en": "❌ Could not rename collection. Enter a non-empty name:",
                "uk": "❌ Не вдалося перейменувати. Введіть непорожню назву:",
            }, lang)
            bot.send_message(message.chat.id, err)
        return

    if pending == "awaiting_airfryer_add" or (pending and pending.startswith("awaiting_airfryer_edit:")):
        if not user_has_premium(user):
            update_user_fields(user["telegram_id"], pending_action=None)
            bot.send_message(message.chat.id, format_premium_required_msg(lang, "Аерогрилі"), reply_markup=premium_keyboard(lang))
            return
        parsed_af = parse_airfryer_input(text_val)
        if not parsed_af:
            err = _pick_lang({
                "en": "❌ Could not recognize parameters. Use format: <code>Model | Volume L | Power W</code>",
                "uk": "❌ Не вдалося розпізнати параметри. Формат: <code>Модель | Об'єм л | Потужність Вт</code>",
            }, lang)
            bot.send_message(message.chat.id, err)
            return
        af_id = int(pending.split(":", 1)[1]) if pending.startswith("awaiting_airfryer_edit:") else None
        add_or_update_airfryer(user["telegram_id"], parsed_af[0], parsed_af[1], parsed_af[2], af_id=af_id)
        update_user_fields(user["telegram_id"], pending_action=None)
        txt, kb = build_airfryers_view(user["telegram_id"], lang)
        bot.send_message(message.chat.id, txt, reply_markup=kb)
        return

    allowed, quota_info = consume_weekly_generation(user)
    if not allowed:
        bot.send_message(
            message.chat.id,
            format_quota_reminder_html(quota_info, lang, exhausted=True),
            reply_markup=premium_keyboard(lang),
        )
        return

    fact = get_random_culinary_fact(lang, scope_key=f"u_{user['telegram_id']}")
    fact_block = _pick_lang({
        "en": f"\n\n💡 <b>Did you know?</b>\n<i>{fact}</i>",
        "pl": f"\n\n💡 <b>Czy wiesz, że?</b>\n<i>{fact}</i>",
        "uk": f"\n\n💡 <b>Чи знали ви?</b>\n<i>{fact}</i>",
    }, lang)
    stage_texts = {
        "init": {
            "en": "⏳ Opening link & reading recipe...",
            "pl": "⏳ Otwieram link i czytam przepis...",
            "uk": "⏳ Відкриваю посилання та читаю рецепт...",
        }[lang],
        "extract": {
            "en": "🔍 Extracting post text & video transcript...",
            "pl": "🔍 Pobieram tekst i transkrypcję wideo...",
            "uk": "🔍 Дістаю текст та озвучку з відео...",
        }[lang],
        "video": {
            "en": "🎬 Watching video to extract ingredients...",
            "pl": "🎬 Oglądam wideo, aby odczytać składniki...",
            "uk": "🎬 Переглядаю відео, щоб зчитати інгредієнти...",
        }[lang],
        "ai": {
            "en": "🤖 Building recipe & calculating macros...",
            "pl": "🤖 Tworzę przepis i liczę makro...",
            "uk": "🤖 Формую рецепт та рахую КБЖВ...",
        }[lang],
    }
    wait_sent = bot.send_message(
        message.chat.id,
        stage_texts["init"] + fact_block,
    )
    print(f"[TG_WAIT_SENT] uid={user['telegram_id']} msg_id={wait_sent.message_id}")

    def _run_recipe_job() -> None:
        t_gen_start = time.monotonic()
        last_edit_ts = [t_gen_start]
        last_stage = ["init"]

        progress_done = [False]

        def _on_progress(stage_key: str) -> None:
            if progress_done[0] or stage_key == last_stage[0] or stage_key not in stage_texts:
                return
            now_m = time.monotonic()
            if (now_m - last_edit_ts[0]) < 0.25:
                return
            last_stage[0] = stage_key
            last_edit_ts[0] = now_m
            txt_stage = stage_texts[stage_key] + fact_block

            def _do_edit() -> None:
                if progress_done[0]:
                    return
                try:
                    bot.edit_message_text(
                        txt_stage,
                        chat_id=message.chat.id,
                        message_id=wait_sent.message_id,
                    )
                except Exception:
                    pass

            threading.Thread(target=_do_edit, daemon=True).start()

        try:
            recipe = generate_recipe_structured(
                text_val,
                lang=lang,
                active_af=get_active_airfryer(user["telegram_id"]),
                progress_cb=_on_progress,
            )
            recipe_uid = save_recipe_for_user(user["telegram_id"], recipe, is_favorite=0)
            set_active_recipe_for_user(user["telegram_id"], recipe_uid)

            msg_body = format_recipe_message_html(recipe, lang)
            quota_note = format_quota_reminder_html(quota_info, lang, exhausted=False)
            if quota_note:
                msg_body += f"\n\n{quota_note}"
            if len(msg_body) > 4000:
                msg_body = msg_body[:3990] + "..."

            kb = recipe_actions_keyboard(
                recipe_uid,
                recipe.get("source_url", ""),
                lang,
                is_premium=user_has_premium(user),
                is_favorite=False,
            )
            progress_done[0] = True
            try:
                bot.delete_message(message.chat.id, wait_sent.message_id)
            except Exception:
                pass
            print(f"[RECIPE] Generated in {time.monotonic() - t_gen_start:.2f}s for uid={user['telegram_id']}")
            try:
                bot.send_message(
                    message.chat.id,
                    msg_body,
                    reply_markup=kb,
                    disable_web_page_preview=True,
                )
            except Exception:
                plain_body = re.sub(r"<[^>]+>", "", msg_body)
                bot.send_message(
                    message.chat.id,
                    plain_body[:4000],
                    reply_markup=kb,
                    parse_mode=None,
                    disable_web_page_preview=True,
                )
        except Exception as exc:
            progress_done[0] = True
            try:
                bot.delete_message(message.chat.id, wait_sent.message_id)
            except Exception:
                pass
            print(f"[RECIPE_ERR] {time.monotonic() - t_gen_start:.2f}s uid={user['telegram_id']} err={exc}")
            if not quota_info.get("is_premium"):
                update_user_fields(user["telegram_id"], weekly_recipes_used=max(0, int(quota_info["used"]) - 1))
            try:
                bot.send_message(
                    message.chat.id,
                    format_generation_error(exc, lang),
                )
            except Exception:
                pass

    _RECIPE_EXECUTOR.submit(_run_recipe_job)
    return


# ==============================================================================
# Вбудований Mini App HTML + API (повна локалізація UA / EN / RU + перемикач аерогриля)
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
      background: #fbf8f3;
      color: #1c2026;
    }
    body.anim-theme-active {
      background: linear-gradient(135deg, #fbf8f3 0%, #f7efe2 50%, #fbf6ee 100%);
      background-size: 240% 240%;
      animation: ijlabAmbientShift 14s ease-in-out infinite;
    }
    @keyframes ijlabAmbientShift {
      0% { background-position: 0% 50%; }
      50% { background-position: 100% 50%; }
      100% { background-position: 0% 50%; }
    }
    .anim-float-layer {
      position: fixed;
      inset: 0;
      pointer-events: none;
      overflow: hidden;
      z-index: 0;
      opacity: 0.22;
    }
    .anim-glyph {
      position: absolute;
      font-size: 20px;
      animation: ijlabGlyphFloat 12s ease-in-out infinite;
      will-change: transform, opacity;
    }
    @keyframes ijlabGlyphFloat {
      0% { transform: translateY(18px) rotate(-6deg); opacity: 0.35; }
      50% { transform: translateY(-14px) rotate(6deg); opacity: 0.75; }
      100% { transform: translateY(18px) rotate(-6deg); opacity: 0.35; }
    }
    .top-bar, .tabs, .card {
      position: relative;
      z-index: 1;
    }
    .seasonal-bar-wrap {
      margin-bottom: 10px;
    }
    .seasonal-bar-title {
      font-size: 12px;
      font-weight: 700;
      color: #6b6359;
      margin-bottom: 6px;
      display: flex;
      align-items: center;
      justify-content: space-between;
    }
    .seasonal-strip {
      display: flex;
      gap: 8px;
      overflow-x: auto;
      padding: 2px 2px 6px;
      scrollbar-width: none;
    }
    .seasonal-strip::-webkit-scrollbar {
      display: none;
    }
    .season-chip {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 7px 12px;
      border-radius: 999px;
      border: 1px solid #e6dac8;
      background: #fffdf9;
      color: #1f1b16;
      font-size: 13px;
      font-weight: 600;
      white-space: nowrap;
      cursor: pointer;
      box-shadow: 0 2px 6px rgba(28, 32, 38, 0.04);
      transition: transform 0.18s ease, box-shadow 0.18s ease, border-color 0.18s ease, background 0.18s ease;
    }
    .season-chip:hover {
      transform: translateY(-1px);
      border-color: #d96b27;
      box-shadow: 0 4px 12px rgba(217, 107, 39, 0.12);
    }
    .season-chip.active {
      background: linear-gradient(135deg, #fff3e4 0%, #ffe7cc 100%);
      border-color: #d96b27;
      color: #8f3b08;
      box-shadow: 0 4px 12px rgba(217, 107, 39, 0.16);
    }
    .s-ico {
      display: inline-block;
      font-size: 15px;
      line-height: 1;
    }
    .s-anim-tree {
      animation: ijlabTreeGlow 2.4s ease-in-out infinite;
    }
    .s-anim-bauble {
      transform-origin: top center;
      animation: ijlabBaubleSwing 2.2s ease-in-out infinite;
    }
    .s-anim-snow {
      animation: ijlabSnowSpin 5.5s linear infinite;
    }
    .s-anim-bloom {
      animation: ijlabBloomPulse 2.6s ease-in-out infinite;
    }
    .s-anim-sun {
      animation: ijlabSunPulse 3.2s ease-in-out infinite;
    }
    .s-anim-leaf {
      animation: ijlabLeafSway 2.8s ease-in-out infinite;
    }
    .s-anim-heart {
      animation: ijlabHeartBeat 1.8s ease-in-out infinite;
    }
    @keyframes ijlabTreeGlow {
      0%, 100% { transform: scale(1); filter: drop-shadow(0 0 0 rgba(255, 195, 55, 0)); }
      50% { transform: scale(1.12); filter: drop-shadow(0 0 6px rgba(255, 190, 45, 0.85)); }
    }
    @keyframes ijlabBaubleSwing {
      0%, 100% { transform: rotate(-12deg); }
      50% { transform: rotate(12deg); }
    }
    @keyframes ijlabSnowSpin {
      0% { transform: rotate(0deg) scale(1); }
      50% { transform: rotate(180deg) scale(1.1); }
      100% { transform: rotate(360deg) scale(1); }
    }
    @keyframes ijlabBloomPulse {
      0%, 100% { transform: scale(1) rotate(-4deg); }
      50% { transform: scale(1.14) rotate(6deg); }
    }
    @keyframes ijlabSunPulse {
      0%, 100% { transform: scale(1) rotate(0deg); filter: drop-shadow(0 0 0 rgba(255, 175, 30, 0)); }
      50% { transform: scale(1.12) rotate(12deg); filter: drop-shadow(0 0 6px rgba(255, 175, 30, 0.7)); }
    }
    @keyframes ijlabLeafSway {
      0%, 100% { transform: translateY(0) rotate(-8deg); }
      50% { transform: translateY(-2px) rotate(10deg); }
    }
    @keyframes ijlabHeartBeat {
      0%, 100% { transform: scale(1); }
      35% { transform: scale(1.18); }
      65% { transform: scale(0.96); }
    }
    @media (prefers-reduced-motion: reduce) {
      body.anim-theme-active, .anim-glyph,
      .s-anim-tree, .s-anim-bauble, .s-anim-snow,
      .s-anim-bloom, .s-anim-sun, .s-anim-leaf, .s-anim-heart {
        animation: none !important;
      }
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
    .err-text { color: #c62828; font-weight: 600; }
    .recipe-pill {
      display: inline-block;
      background: #f6efe6;
      color: #6c381f;
      padding: 6px 10px;
      border-radius: 10px;
      font-size: 12px;
      font-weight: 600;
      margin-top: 4px;
      margin-bottom: 10px;
      line-height: 1.45;
    }

    .mode-switch-pill {
      display: inline-flex;
      background: #efeae1;
      border-radius: 11px;
      padding: 3px;
      gap: 3px;
    }
    .mode-switch-btn {
      border: none;
      border-radius: 8px;
      padding: 5px 10px;
      font-size: 12px;
      font-weight: 700;
      cursor: pointer;
      background: transparent;
      color: #3a404a;
    }
    .mode-switch-btn.active {
      background: #c85a32;
      color: #fff;
    }

    .recipe-hero-title {
      font-size: 18px;
      font-weight: 800;
      color: #1c2026;
      margin-bottom: 4px;
    }
    .portion-bar {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin: 10px 0 12px;
    }
    .portion-label {
      font-size: 16px;
      font-weight: 700;
      color: #1c2026;
    }
    .portion-stepper {
      display: inline-flex;
      align-items: center;
      gap: 14px;
      font-size: 16px;
      font-weight: 700;
    }
    .step-circle-btn {
      width: 28px;
      height: 28px;
      border-radius: 50%;
      border: 1px solid #d5cfc5;
      background: #fff;
      color: #1c2026;
      font-weight: 700;
      font-size: 16px;
      line-height: 1;
      cursor: pointer;
    }
    .primary-cta-btn {
      width: 100%;
      padding: 13px 16px;
      border-radius: 12px;
      border: none;
      background: #c85a32;
      color: #fff;
      font-size: 15px;
      font-weight: 700;
      cursor: pointer;
      margin-bottom: 14px;
    }
    .section-head-row {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
      margin: 14px 0 8px;
    }
    .section-head-title {
      font-size: 16px;
      font-weight: 800;
      color: #1c2026;
    }
    .section-count-badge {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      min-width: 22px;
      height: 22px;
      padding: 0 6px;
      border-radius: 999px;
      background: #f2ece2;
      color: #4b525d;
      font-size: 12px;
      font-weight: 700;
      margin-left: 6px;
    }
    .outline-shop-btn {
      width: 100%;
      padding: 11px 14px;
      border-radius: 12px;
      border: 1px solid #d6c5b5;
      background: #fffaf4;
      color: #c85a32;
      font-size: 14px;
      font-weight: 700;
      cursor: pointer;
      margin-top: 8px;
    }
    .ing-table-box {
      border: 1px solid #eee7dc;
      border-radius: 12px;
      background: #fff;
      overflow: hidden;
    }
    .ing-row-item {
      display: flex;
      justify-content: space-between;
      align-items: center;
      padding: 11px 12px;
      border-bottom: 1px solid #f2ede4;
      font-size: 14px;
      gap: 10px;
    }
    .ing-row-item:last-child { border-bottom: none; }
    .ing-amt-val { font-weight: 600; color: #2b3038; white-space: nowrap; }

    .nut-summary-box {
      border: 1px solid #eee7dc;
      border-radius: 12px;
      padding: 12px;
      background: #fff;
    }
    .nut-top-kcal {
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      margin-bottom: 8px;
    }
    .nut-kcal-big { font-size: 20px; font-weight: 800; }
    .nut-kcal-sub { font-size: 13px; font-weight: 700; color: #5b6370; }
    .macro-bar-track {
      display: flex;
      height: 7px;
      border-radius: 999px;
      overflow: hidden;
      background: #ece6dc;
      margin-bottom: 10px;
    }
    .macro-bar-p { background: #16a34a; }
    .macro-bar-f { background: #eab308; }
    .macro-bar-c { background: #ea580c; }
    .macro-legend-row {
      display: flex;
      justify-content: space-between;
      gap: 8px;
      font-size: 12px;
      font-weight: 700;
      margin-bottom: 10px;
      flex-wrap: wrap;
    }
    .nut-grid-table {
      width: 100%;
      border-collapse: collapse;
      font-size: 13px;
    }
    .nut-grid-table th {
      font-size: 12px;
      color: #6b7280;
      font-weight: 700;
      padding: 6px 4px;
      border-bottom: 1px solid #efe9df;
    }
    .nut-grid-table td {
      padding: 8px 4px;
      border-bottom: 1px solid #f5f0e8;
    }
    .nut-grid-table tr:last-child td { border-bottom: none; }
    .nut-sub-row td:first-child { padding-left: 16px; color: #6b7280; font-size: 12px; }
    .nut-num-col { text-align: right; font-weight: 700; white-space: nowrap; }
    .nut-100-col { text-align: right; color: #5b6370; white-space: nowrap; }

    .start-cook-banner {
      display: flex;
      justify-content: space-between;
      align-items: center;
      background: #f8ece3;
      border-radius: 14px;
      padding: 12px 14px;
      margin-bottom: 10px;
      cursor: pointer;
    }
    .start-cook-arrow {
      width: 32px;
      height: 32px;
      border-radius: 50%;
      background: #c85a32;
      color: #fff;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      font-weight: 700;
    }
    .step-card-box {
      display: flex;
      gap: 10px;
      align-items: flex-start;
      padding: 10px 12px;
      border: 1px solid #eee7dc;
      border-radius: 12px;
      background: #fff;
      margin-bottom: 8px;
      font-size: 13px;
      line-height: 1.45;
    }
    .step-num-badge {
      min-width: 22px;
      height: 22px;
      border-radius: 50%;
      background: #f6ece4;
      color: #c85a32;
      font-weight: 800;
      font-size: 12px;
      display: inline-flex;
      align-items: center;
      justify-content: center;
    }
    .col-item-row {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      padding: 10px 0;
      border-top: 1px solid #eee6da;
      flex-wrap: wrap;
    }
    .col-item-row:first-child { border-top: none; padding-top: 0; }

    .fb-trigger-btn {
      width: 100%;
      display: flex;
      justify-content: space-between;
      align-items: center;
      padding: 13px 15px;
      border-radius: 12px;
      border: 1px solid #e6d8c7;
      background: linear-gradient(135deg, #fffdf9 0%, #fff4e6 100%);
      color: #1c2026;
      font-size: 14px;
      font-weight: 700;
      cursor: pointer;
      transition: transform 0.14s ease, border-color 0.15s ease;
    }
    .fb-trigger-btn:active { transform: scale(0.985); }
    .fb-trigger-arrow {
      font-size: 18px;
      font-weight: 800;
      color: #c85a32;
    }
    .fb-modal-backdrop {
      display: none;
      position: fixed;
      inset: 0;
      background: rgba(20, 23, 28, 0.55);
      z-index: 9999;
      align-items: flex-end;
      justify-content: center;
      padding: 12px;
    }
    .fb-modal-backdrop.open {
      display: flex;
    }
    .fb-modal-sheet {
      width: 100%;
      max-width: 500px;
      background: #ffffff;
      color: #1c2026;
      border-radius: 20px;
      padding: 18px 16px 22px;
      border: 1px solid #e6e0d6;
      box-shadow: 0 18px 40px rgba(0, 0, 0, 0.22);
      animation: fbSlideUp 0.2s ease-out;
    }
    @keyframes fbSlideUp {
      from { transform: translateY(28px); opacity: 0.6; }
      to { transform: translateY(0); opacity: 1; }
    }
    .fb-modal-head {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 12px;
    }
    .fb-modal-title {
      font-size: 17px;
      font-weight: 800;
      color: #1c2026;
    }
    .fb-modal-close {
      width: 30px;
      height: 30px;
      border-radius: 50%;
      border: 1px solid #e6e0d6;
      background: #fbf8f3;
      color: #5b6370;
      font-size: 15px;
      font-weight: 700;
      cursor: pointer;
    }
    .fb-cat-row {
      display: flex;
      gap: 6px;
      margin-bottom: 10px;
    }
    .fb-cat-btn {
      flex: 1;
      padding: 8px 6px;
      border-radius: 10px;
      border: 1px solid #dfd7cb;
      background: #fbf8f3;
      color: #2b3038;
      font-size: 12px;
      font-weight: 700;
      cursor: pointer;
    }
    .fb-cat-btn.active {
      background: #fff1e6;
      border-color: #c85a32;
      color: #a8431f;
    }
    .ing-emo-img {
      width: 24px;
      height: 24px;
      object-fit: contain;
      vertical-align: -6px;
      margin-right: 7px;
      display: inline-block;
    }
    .shop-head-bar {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      margin-bottom: 10px;
      flex-wrap: wrap;
    }
    .shop-progress-pill {
      font-size: 12px;
      font-weight: 700;
      padding: 4px 10px;
      border-radius: 999px;
      background: #eef7f0;
      color: #166534;
      border: 1px solid #cce7d3;
    }
    .shop-tools-row {
      display: flex;
      gap: 6px;
    }
    .shop-mini-btn {
      border: 1px solid #dfd7cb;
      background: #fbf8f3;
      color: #2b3038;
      border-radius: 10px;
      padding: 6px 10px;
      font-size: 12px;
      font-weight: 700;
      cursor: pointer;
    }
    .shop-cat-group {
      margin-bottom: 12px;
    }
    .shop-cat-title {
      font-size: 13px;
      font-weight: 800;
      color: #7c4a2d;
      margin-bottom: 6px;
      padding-left: 2px;
    }
    .shop-check-item {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      padding: 9px 11px;
      border-radius: 12px;
      border: 1px solid #ece4d8;
      background: #fffdfa;
      margin-bottom: 6px;
      cursor: pointer;
      transition: background 0.14s ease, opacity 0.14s ease;
      user-select: none;
    }
    .shop-check-item.done {
      background: #f3f7f4;
      border-color: #d6e7da;
      opacity: 0.65;
    }
    .shop-check-left {
      display: flex;
      align-items: center;
      gap: 8px;
      font-size: 14px;
      font-weight: 600;
      color: #1c2026;
    }
    .shop-check-item.done .shop-check-name {
      text-decoration: line-through;
      color: #5b6370;
    }
    .shop-check-amt {
      font-size: 13px;
      font-weight: 700;
      color: #5b6370;
      white-space: nowrap;
    }
    .fb-textarea {
      width: 100%;
      padding: 11px 12px;
      border-radius: 12px;
      border: 1px solid #cfd6df;
      font-size: 14px;
      font-family: inherit;
      background: #fff;
      color: #1c2026;
      resize: none;
      margin-bottom: 10px;
    }
    .fb-textarea:focus {
      outline: none;
      border-color: #c85a32;
    }
    .fb-direct-box {
      margin-top: 14px;
      padding-top: 12px;
      border-top: 1px solid #efe9df;
      text-align: center;
    }
    .fb-direct-links {
      display: flex;
      gap: 8px;
      justify-content: center;
      flex-wrap: wrap;
      margin-top: 8px;
    }

    /* === Dramatic Seasonal Themes & Logo Badge === */
    #ijlab-garland-bar {
      display: none;
      position: fixed;
      top: 0;
      left: 0;
      right: 0;
      height: 22px;
      z-index: 40;
      pointer-events: none;
      justify-content: space-around;
      align-items: flex-start;
      padding: 0 4px;
      background: linear-gradient(180deg, rgba(16, 48, 32, 0.24) 0%, transparent 100%);
    }
    body.theme-christmas #ijlab-garland-bar { display: flex; }
    .g-bulb {
      width: 9px;
      height: 12px;
      border-radius: 50% 50% 60% 60%;
      margin-top: 4px;
      position: relative;
      animation: ijlabBulbTwinkle 1.6s ease-in-out infinite alternate;
    }
    .g-bulb::before {
      content: "";
      position: absolute;
      top: -3px;
      left: 2px;
      width: 5px;
      height: 4px;
      background: #2f3b32;
      border-radius: 2px;
    }
    .g-bulb.r { background: #ff4d4d; box-shadow: 0 0 8px 2px rgba(255,77,77,0.85); animation-delay: 0s; }
    .g-bulb.g { background: #ffd54f; box-shadow: 0 0 8px 2px rgba(255,213,79,0.85); animation-delay: 0.4s; }
    .g-bulb.gr { background: #2ecc71; box-shadow: 0 0 8px 2px rgba(46,204,113,0.85); animation-delay: 0.8s; }
    .g-bulb.b { background: #4fc3f7; box-shadow: 0 0 8px 2px rgba(79,195,247,0.85); animation-delay: 1.2s; }
    @keyframes ijlabBulbTwinkle {
      0% { opacity: 0.55; transform: scale(0.92); }
      100% { opacity: 1; transform: scale(1.12); }
    }

    #ijlab-snow-layer {
      display: none;
      position: fixed;
      inset: 0;
      z-index: 35;
      pointer-events: none;
      overflow: hidden;
    }
    body.theme-christmas #ijlab-snow-layer,
    body.theme-winter #ijlab-snow-layer { display: block; }
    .ijlab-flake {
      position: absolute;
      top: -24px;
      color: #ffffff;
      text-shadow: 0 0 6px rgba(180, 220, 255, 0.9);
      user-select: none;
      animation: ijlabSnowFall linear infinite;
      will-change: transform, opacity;
    }
    @keyframes ijlabSnowFall {
      0% { transform: translate3d(0, -10px, 0) rotate(0deg); opacity: 0; }
      12% { opacity: 0.92; }
      88% { opacity: 0.85; }
      100% { transform: translate3d(28px, 105vh, 0) rotate(360deg); opacity: 0; }
    }

    .brand-logo-wrap {
      display: flex;
      align-items: center;
      gap: 9px;
    }
    #ijlab-logo-badge {
      position: relative;
      width: 38px;
      height: 38px;
      border-radius: 50%;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      background: linear-gradient(135deg, #2d2018 0%, #5a3825 100%);
      box-shadow: 0 3px 10px rgba(70, 40, 20, 0.25);
      border: 2px solid #fff3e0;
      font-size: 20px;
      flex-shrink: 0;
      transition: transform 0.35s ease, box-shadow 0.35s ease, background 0.35s ease;
    }
    #ijlab-logo-deco {
      position: absolute;
      top: -13px;
      left: -6px;
      width: 34px;
      height: 24px;
      pointer-events: none;
      z-index: 2;
      transition: transform 0.35s ease, opacity 0.3s ease;
    }
    .brand-text-col {
      display: flex;
      flex-direction: column;
      line-height: 1.08;
    }
    .brand-sub-tag {
      font-size: 10px;
      font-weight: 600;
      opacity: 0.72;
      letter-spacing: 0.2px;
    }

    /* Theme overrides: drastic mood shifts */
    body.theme-christmas {
      background: linear-gradient(160deg, #103c2b 0%, #1d5c42 42%, #8e1e2c 100%) fixed !important;
      padding-top: 22px;
    }
    body.theme-christmas .brand { color: #fff8e7; text-shadow: 0 2px 8px rgba(0,0,0,0.35); }
    body.theme-christmas #ijlab-logo-badge {
      background: linear-gradient(135deg, #9b1c2c 0%, #145a32 100%);
      border-color: #ffe082;
      box-shadow: 0 0 16px rgba(255, 224, 130, 0.65);
    }
    body.theme-christmas .card {
      background: rgba(255, 252, 246, 0.94);
      border-top: 4px solid #ffffff;
      border-left: 1px solid rgba(255,255,255,0.8);
      border-right: 1px solid rgba(255,255,255,0.8);
      border-bottom: 1px solid rgba(220, 232, 226, 0.95);
      box-shadow: 0 8px 24px rgba(10, 38, 25, 0.28), inset 0 2px 8px rgba(220, 240, 255, 0.45);
    }
    body.theme-christmas .tab-btn.active {
      background: linear-gradient(135deg, #b71c1c, #d32f2f);
      color: #fff8e7;
      box-shadow: 0 4px 12px rgba(183,28,28,0.45);
    }
    body.theme-christmas .tabs {
      background: rgba(255, 255, 255, 0.88);
      border: 1px solid rgba(255, 224, 130, 0.6);
    }

    body.theme-winter {
      background: linear-gradient(160deg, #1b3b5c 0%, #3a6fa0 48%, #d7ecfa 100%) fixed !important;
    }
    body.theme-winter .brand { color: #f4fbff; text-shadow: 0 2px 8px rgba(10,30,60,0.35); }
    body.theme-winter #ijlab-logo-badge {
      background: linear-gradient(135deg, #1e5799 0%, #7db9e8 100%);
      border-color: #e3f5ff;
      box-shadow: 0 0 14px rgba(160, 220, 255, 0.75);
    }
    body.theme-winter .card {
      background: rgba(246, 251, 255, 0.94);
      border-top: 4px solid #e6f4ff;
      box-shadow: 0 8px 22px rgba(15, 45, 78, 0.2);
    }
    body.theme-winter .tab-btn.active {
      background: linear-gradient(135deg, #1565c0, #42a5f5);
      color: #fff;
    }

    body.theme-easter {
      background: linear-gradient(155deg, #fff3c4 0%, #e6f7d9 52%, #ffe0f0 100%) fixed !important;
    }
    body.theme-easter #ijlab-logo-badge {
      background: linear-gradient(135deg, #f9a825 0%, #8bc34a 100%);
      border-color: #fff9c4;
    }
    body.theme-easter .card {
      border-top: 3px solid #ffe082;
      box-shadow: 0 6px 18px rgba(120, 140, 60, 0.14);
    }

    body.theme-spring {
      background: linear-gradient(155deg, #d8f5e0 0%, #f8fff9 50%, #ffdce8 100%) fixed !important;
    }
    body.theme-spring #ijlab-logo-badge {
      background: linear-gradient(135deg, #2e7d32 0%, #ec407a 100%);
      border-color: #ffe4ec;
    }
    body.theme-spring .tab-btn.active {
      background: linear-gradient(135deg, #d81b60, #f06292);
      color: #fff;
    }

    body.theme-summer {
      background: linear-gradient(155deg, #ffe082 0%, #fff8dc 48%, #b2ebf2 100%) fixed !important;
    }
    body.theme-summer #ijlab-logo-badge {
      background: linear-gradient(135deg, #ef6c00 0%, #fbc02d 100%);
      border-color: #fffde7;
      box-shadow: 0 0 14px rgba(255, 193, 7, 0.65);
    }

    body.theme-autumn {
      background: linear-gradient(155deg, #6d2e18 0%, #c66927 52%, #f5d8b5 100%) fixed !important;
    }
    body.theme-autumn .brand { color: #fff6e8; text-shadow: 0 2px 6px rgba(50,20,0,0.35); }
    body.theme-autumn #ijlab-logo-badge {
      background: linear-gradient(135deg, #8d2b0b 0%, #ef6c00 100%);
      border-color: #ffe0b2;
    }
    body.theme-autumn .card {
      background: rgba(255, 250, 242, 0.94);
      border-top: 3px solid #ef8a2c;
    }

    body.theme-romantic {
      background: linear-gradient(155deg, #6b1d3f 0%, #c24b75 50%, #fde2ec 100%) fixed !important;
    }
    body.theme-romantic .brand { color: #fff2f7; text-shadow: 0 2px 6px rgba(60,0,25,0.35); }
    body.theme-romantic #ijlab-logo-badge {
      background: linear-gradient(135deg, #ad1457 0%, #f06292 100%);
      border-color: #fce4ec;
      box-shadow: 0 0 14px rgba(244, 143, 177, 0.7);
    }
    body.theme-romantic .tab-btn.active {
      background: linear-gradient(135deg, #ad1457, #ec407a);
      color: #fff;
    }

    .season-chip.reset-chip {
      opacity: 0.78;
      border-style: dashed;
    }
  </style>
</head>
<body>
  <div id="ijlab-garland-bar" aria-hidden="true">
    <span class="g-bulb r"></span><span class="g-bulb g"></span><span class="g-bulb gr"></span><span class="g-bulb b"></span>
    <span class="g-bulb r"></span><span class="g-bulb g"></span><span class="g-bulb gr"></span><span class="g-bulb b"></span>
    <span class="g-bulb r"></span><span class="g-bulb g"></span><span class="g-bulb gr"></span><span class="g-bulb b"></span>
  </div>
  <div id="ijlab-snow-layer" aria-hidden="true">
    <span class="ijlab-flake" style="left:4%;font-size:13px;animation-duration:8s;animation-delay:0s;">❄</span>
    <span class="ijlab-flake" style="left:11%;font-size:10px;animation-duration:11s;animation-delay:1.2s;">❅</span>
    <span class="ijlab-flake" style="left:19%;font-size:16px;animation-duration:9s;animation-delay:2.4s;">❄</span>
    <span class="ijlab-flake" style="left:27%;font-size:9px;animation-duration:13s;animation-delay:0.5s;">•</span>
    <span class="ijlab-flake" style="left:35%;font-size:14px;animation-duration:10s;animation-delay:3.1s;">❄</span>
    <span class="ijlab-flake" style="left:44%;font-size:11px;animation-duration:12s;animation-delay:1.8s;">❅</span>
    <span class="ijlab-flake" style="left:52%;font-size:17px;animation-duration:8.5s;animation-delay:0.2s;">❄</span>
    <span class="ijlab-flake" style="left:60%;font-size:10px;animation-duration:11.5s;animation-delay:2.7s;">•</span>
    <span class="ijlab-flake" style="left:68%;font-size:14px;animation-duration:9.5s;animation-delay:1.4s;">❄</span>
    <span class="ijlab-flake" style="left:76%;font-size:11px;animation-duration:12.5s;animation-delay:3.6s;">❅</span>
    <span class="ijlab-flake" style="left:84%;font-size:15px;animation-duration:8.8s;animation-delay:0.9s;">❄</span>
    <span class="ijlab-flake" style="left:92%;font-size:10px;animation-duration:10.8s;animation-delay:2.1s;">•</span>
  </div>
  <div id="ijlab-anim-layer" class="anim-float-layer" aria-hidden="true">
    <span class="anim-glyph" style="top:9%; left:6%; animation-delay:0s;">🍳</span>
    <span class="anim-glyph" style="top:22%; right:8%; animation-delay:2.2s;">🌿</span>
    <span class="anim-glyph" style="top:54%; left:5%; animation-delay:4.4s;">🍅</span>
    <span class="anim-glyph" style="top:76%; right:7%; animation-delay:6.6s;">✨</span>
  </div>
  <div class="top-bar">
    <div class="brand brand-logo-wrap">
      <div id="ijlab-logo-badge" style="background:#000;padding:0;overflow:visible;">
        <span id="ijlab-logo-deco" aria-hidden="true"></span>
        <img src="data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAUEBAQEAwUEBAQGBQUGCA0ICAcHCBALDAkNExAUExIQEhIUFx0ZFBYcFhISGiMaHB4fISEhFBkkJyQgJh0gISD/2wBDAQUGBggHCA8ICA8gFRIVICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICD/wAARCACAAIADASIAAhEBAxEB/8QAHQAAAgIDAQEBAAAAAAAAAAAAAAEFBwQGCAMCCf/EADoQAAEDAwMBBgMHAgUFAAAAAAECAwQABREGITESBxNBUWFxFCJSCDJCgZGhsSNyFRZiwdEXJDXC8P/EABwBAAICAwEBAAAAAAAAAAAAAAAFAgYDBAcBCP/EADARAAEDAgUCAgoDAQAAAAAAAAEAAgMEEQUSITFBUWEGMhMUInGBkaGx0fBCweHx/9oADAMBAAIRAxEAPwDjKnSpjihCdKnSqSEU6VOiyEqnNL2mPer+1ClOKQz0qWrpOCrHgKhm21vOpabQpa1HCUpGST5CpuRp3UdmYTcXoMiKhBBDqSMo98HIrZpwA8Pc3M0bjssrInvBcGkgb24Uzr7S9r085bnrW8voloUVMuK6igpI3B8jn9jWk1sVhhO6q1Eli5znl/0ypS1K6lqA/CCeOa9daacjacukdiJIU42+z3oS4QVI3IwccjbatypgMrXVkLMsd7WvssTY3NYCdR1WsUUUqVoRToorxCRpUzxSqKEUxxSpihCdFFFSQiiiivULYNHTIcDVcKTOKUMglPWrhBIICv1q4L5dLZEsMpyU+0ppxlSUoCgS7kYAHnVAJCiQEgkngCpK62O82Nxpu721+Ct1PWgPI6eoVv01e6maYwBqrDQYtJS0kkDY8wOt+l9NVgsPPRnkvMOqadRulaDgg+hpyZUiY+p+W+4+6rlbiion8zVnWNvRx0IVThD6iyrvisjvu8wePHOcYxVVnmsc0JiY32rhwvYcJdV0ZpmxkvDs4vodveiiilWol6dFFFCEjSpmlUEIpilTFCE6KKKmhFZMGBNuc1qFb4rsqS6cIaZQVKV7AVi1Y3ZRe4Fnvs5EtaGXZccNMurOAD1AlOfDO36Vhme6OMuaLkLdoaZtVUsgc7KHG1+igxojWMCYhZsr7TzSgtOSjIIOQeam9VDXmq3WHbnZO77rJAaAAJPJ3UfLirOlvB+WpwEKG243qEutufnSYL7U96MmK51rQ3w56H/7xrapIBUBrnD2uy6xL4NjpqR3oZXuzWu0Fovr3HG6rh/SFwVaIqYtjmi4hSviFKWjoI/D071ho0NqtxZSiyvE+XUn/mrAOpmW9WosJhrKlEJ70HgkZ48vWtsZCUrSvYAHfO1WimwmlqCQHnTTjf5KjYphUDWPfRPzFmhFum/A1XPNwts61zXIVxiOxZLf3m3UlKh5ViVaHa7eLZcrnbI0N1t6TEaWh9xs5AyoFKMjy3Ppmqwqu1cLYJ3RNdcA7qk0sr5oWySNyk8IooorVW0kaVM0qghFMUqYr0IToooqSEUwd/SlzW46U7PNQapSJUdpMS35wZkjIQrzCBys+23mRWOSRkbczzYLPDBJO8RxNJJ4CsLSyQnRdpV5sf8AsqoS/W7U8nU8WTbZKkQ09PDnSlsj73UPHNbmLGbDb4dsTIMlqO0EJdKenqOSTtk43NefSa3aJ0ckQcDv0X0EMN9bw2CmmcW5Q3Y2NwNl4lqOiQJKmmwsDBcKRkD35rCvklL2mLslOyBEcx67UXF7KxHQeN1f8VjmGq4QJMHqKBIbU2VgZ6cjmr1TXkhdcakG3yVH8UEyl1PTfG3JVKHmlW0X7RF5sjSpRQJcJO5fZBIR/eOU+/HrWr1QZYnxOySCxXMZI3RuLHixCKKKKxKCRpUzSqJQimKVMUBCdAoqb0rYXdS6ogWZolPxDmFrA+4gbqV+QBrx72xtL3HQaqccbpHhjBcnRbv2Y6Ai3lwX6/gG2tKwzHVt8SoeJ/0Dx8ztxmr2deaDaUNFtKEAJSlGAEgcAAbAelZELT6T8PCiJEK2xktsrkKQVNRUnISV44GRzU9ddCfEW55dnjuN3i2NpFxtild4pafCQwr8aFDfA48PKqVnkxJ3pj5eB+8/vC7HhkFBhDWwud7bvMe/c8D7XF9xfQ5jPxLSkZyeR71rcnLDa8Jy5wEnzqbdAbR1fpUDOBTJ68/f3qzYQXMOW9wr3YhhAKim4eVFbp6lE5NSTLfTgAYHlXh14O2K925DewPyn14rpME4dvoq9JRMjByhZfxHdOIQD4ZIxsR6+dVxrzQ7MaIvUNjZ6IwOZUZI2Zz+NI+jPI8D6HbdHX0GYfnH0gZ3PtU3GS8lsNSIT3dPAt9LzSkpcBGCNxuCDTqpooq2nEb9HcHoVwzxCBDVPqAdL6+4LmSitg1jp9WmdVTLUCVMpIWys/ibVun9OPcVr9cxkY6NxY7cJdFI2VgkYbgi4+KR4pUzSrEVkRTFKmKAhOrw+zvZ2ZV+vN2fSSmKw2wkjkdasqx64R+9UfXRf2bCHLfqZlCepxK46yBzjCx/NIfEUrosNlc3t9SAm+DgGtjv3+xXTirazbkQ1W9xgNSUluFMcSAzOSr70SWOAo8JV51EuPiII0mPKdtKID3cxJcgdTtifPMWV9UZfCVcDNK1X9q0rct93j/F2Oae7lsKGejPDifUen8gVMTtPXY3eMzBWi4uyI5RCuTye8j3OLjKoczAO/T9xz/etHA6iOpia9mltCOn+dPrqLq0zsdTvLZzodQeo5+PUdDsWkhanqzSrWrIdwvllg/4ZqS2/wDmbHkc4z3zX1JUPmBGyh680fMPeM5G/Tvmu49O6YtunILaUdTq2Wy0h+QQ440x1dQZ7zAJbT4Z8BXEF0fYXdpy42PhVyHC1j6Cs9P7Yq5wRAvu1Wnwnij6pstMdWMtlJ4Bvp7tNL3IGlzZRJVmt07Ouzy59oN9VFYWYtvj4VLmFOQ2DwlI8VnBwPzNaIVLKylIxvzXa3YnaItp7IbMphI7ychUx5fitalHn2ASPyp1USmGO7dyvPEOKvoabNF5nGwPTupvSnZ3pDRsVLdlszCHx9+W8kOPuHzKzuPYYHpWyTYUS5QnYM9hEmO8OlbbgyCDWRWl9pms42idCzbgp1InPpMeE3ndbyhsfZIyo+3rSVgknlABJcTouMyOMpJk1vvdcCdt0SMZlvnRnA6G1vQyseISrKf5NU9VodpbwVZLa2pWVl5avf5Rv+9VfTTGoxHWvaO32CW4dB6vTNh6X+V0jSpmlSQpgimKVMUBCdXJ9nXUCLT2mKtT7nQzeI6o4zx3qT1o/XCh+dU3XvCmSbfPjzobymZEdxLrTieUKScgj8xWpX0jaymkpnfyBH4+qzQSmGRsg4K/QK8sofius9IJKTv5VCae7QtSaOi/BwFszIAJKY0oEhHielQII9uKw9E60ha60ixeGFJTLSA3MYB3adxv+R5B8j6Goe4NBp95KtghR39K5JgzqignfAbtc02K7Lh0dPXQZJWh7DY6/ui3hn7QN4Zv0b/G7TDbtCj0Ptx0qU6AfxJJO+PLG4qD7Uey2O1A/wA86GKZlhko791hj5gwk794jzb8xyn24rKd/wBy6pWPl8BV0fZ8napE2Zam4xkaZGVOuOqwmO6Rwjz6vxJ48dvHsdDO8MDnb8qGJ4ezB2ev4fZmXRzSdHD4/wAuiqLQWgbzru/fB25HdRWiDJmLSS2wk/yo+CfH23ro93tH0F2Vm36CS5NlIgM9DrzKQ73Cic4XuPmJJOB93apTtBF00R2ZTP8Ap7YmY5C1LeMZABjIVkreSj8Sv4G/Ari9+Yta1urKnHFkqUtZyVE7kk+JPnT+JprDd3lHCTxAeIc01S7LE3ZoOt+p/r9v1lePtHaGhQ1qtTFwusrHyNBgspz/AKlL4HsDXN2sNaX7XmoDd706kBAKI8ZvIajo+lIPj5k7n9BWpd86o7dI9hXhcroi1WxyY+vJTshH1q8BVipKOCivMNxyUodQUdK1zgCfetL1/PEi8MwUnKYjeFf3K3P7YrT69ZMh2VKdkvqK3XFFSifEmvKqbV1BqZ3THk/8VHNrnLsl4UqZpVpLxFMUqszR3YxqjXPZlftc2KRDcYsri0Ow3FKS86ENhxRRt0nCTwSCcH0yIVa0Vc1m+zhr299ki+0WI7b0xPh1y2YK3VCQ8yjJKxt0jIBIBOSB6iqZqQQtk0drK8aLvibnanAUqHQ/HWf6b6PpUP4PINX9E11ZNaoCra98PJWkF2I+oBxJ8k/WPUfoK5dr6QtTawtCilSTkEHBBpZVYZDUSCe1njn89U/wfG5sMku0Zm9D/XRds6D7NLjrO5d46VRLMwrD8kD5ln6G88q8zwPfarI7Su0S09mOnm9HaOaZauwb6UpQOpMJJ/GrzcPIB9z4Z410l9ontX0bbUWy3aj+KgNoKGmJzCXw1/aojqH649KgZHaXcpsl2XcIaJMl5ZcceU6rqWo8kk5yaZUsbI7B6dPxqDFKv0uJOyxN8rACQT3t+8bLqTsf7ZHrDcRp7Vs5b1oluEtTH1FSorqjk9RPKFE7/STngmpLtn7GPh0v6w0bG64h/qzIDIz3fiXWwOU+JSOORtsOQHNeyFJwi2MpPqsmp9Xb92qp0qxpmFqqRb7awktoEZKUOhHgnvcdeBwACMDamjp44niSA68jgrWrcSpYar1rDnb+YWIBWVPvEC0Nlctz5yMpaTupX5eHuari83qVeZffPHpbTs20Dsgf7n1qOcdcecU46tS1qOSpRyT+dfFFViEtQMh0b0/KT4hislabWyt6flFFFFLUnSPFKmaVQQv/2Q==" alt="ЇжLab" style="width:100%;height:100%;border-radius:50%;object-fit:cover;display:block;" />
      </div>
      <div class="brand-text-col">
        <span>ЇжLab</span>
        <span id="ijlab-brand-sub" class="brand-sub-tag">AI Chef</span>
      </div>
    </div>
    <div class="lang-group">
      <button id="btn-lang-uk" class="action sec" onclick="changeLang('uk')">🇺🇦 UA</button>
      <button id="btn-lang-en" class="action sec" onclick="changeLang('en')">🇬🇧 EN</button>
      <button id="btn-lang-pl" class="action sec" onclick="changeLang('pl')">🇵🇱 PL</button>
    </div>
  </div>

  <div class="tabs">
    <button id="tab-btn-recipes" class="tab-btn active" onclick="switchTab('recipes')">🍳 Рецепти</button>
    <button id="tab-btn-collections" class="tab-btn" onclick="switchTab('collections')">📁 Колекції</button>
    <button id="tab-btn-airfryers" class="tab-btn" onclick="switchTab('airfryers')">🍟 Аерогрилі</button>
    <button id="tab-btn-account" class="tab-btn" onclick="switchTab('account')">👤 Акаунт</button>
  </div>

  <div id="tab-recipes">
    <div class="card">
      <div id="lbl-new-recipe-title" style="font-weight:700; margin-bottom:6px;">✨ Новий рецепт, посилання або фото</div>
      <div class="row">
        <div class="col">
          <input id="inp-recipe-prompt" type="text" placeholder="Назва страви або посилання (Facebook, Instagram, TikTok...)" />
        </div>
        <input id="inp-recipe-photo" type="file" accept="image/*" class="hidden" onchange="uploadRecipePhotoInApp(this)" />
        <button id="btn-photo-recipe" class="action sec" title="Фото рецепта або аркуша паперу" onclick="document.getElementById('inp-recipe-photo').click()">📷</button>
        <button id="btn-create-recipe" class="action" onclick="createRecipeInApp()">Створити</button>
      </div>
      <div id="recipe-gen-status" class="muted" style="margin-top:6px;"></div>
    </div>

    <div class="card" id="active-recipe-card">
      <div id="active-recipe-container" class="muted">Завантаження...</div>
    </div>

    <div class="card hidden" id="active-recipe-shopping-box">
      <div class="shop-head-bar">
        <div style="font-weight:800; font-size:16px;" id="lbl-shop-checklist-title">🛍 Список покупок</div>
        <div class="shop-tools-row">
          <span class="shop-progress-pill" id="shop-progress-pill">0 / 0</span>
          <button class="shop-mini-btn" onclick="copyShoppingList()" id="btn-shop-copy">📋 Копіювати</button>
          <button class="shop-mini-btn" onclick="resetShoppingChecks()" id="btn-shop-reset">🔄 Скинути</button>
        </div>
      </div>
      <div id="shop-checklist-container" style="margin-bottom:14px;"></div>
      <div style="border-top:1px solid #eee6da; padding-top:10px;">
        <div style="font-weight:700; margin-bottom:6px;"><span id="lbl-where-buy">🛒 Де купити продукти</span> (<span id="stores-city-title">—</span>)</div>
        <div id="stores-hint" class="muted" style="margin-bottom:8px;"></div>
        <div id="stores-list" class="row"></div>
      </div>
    </div>
  </div>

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
      <div id="lbl-saved-recipes" style="font-weight:700; margin-bottom:8px;">⭐ Рецепти в колекції</div>
      <div id="collections-feed" class="muted">Завантаження...</div>
    </div>
  </div>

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

  <div id="tab-account" class="hidden">
    <div class="card">
      <div id="status-text" class="status-box">Завантаження даних акаунту...</div>
      <div class="info-line"><strong>ID:</strong> <span id="val-id">—</span></div>
      <div class="info-line"><strong id="lbl-acc-name">Ім'я:</strong> <span id="val-name">—</span></div>
      <div class="info-line"><strong id="lbl-acc-city">Місто:</strong> <span id="val-city">—</span></div>
      <div class="info-line"><strong id="lbl-acc-lang">Мова:</strong> <span id="val-lang">—</span></div>
      <div class="info-line"><strong id="lbl-acc-plan">Тариф:</strong> <span id="val-plan">—</span></div>
      <div class="info-line" id="row-acc-quota"><strong id="lbl-acc-quota">Залишилось генерацій (7д):</strong> <span id="val-quota">—</span></div>
      <div class="info-line" id="row-acc-reset"><strong id="lbl-acc-reset">До скидання лічильника:</strong> <span id="val-reset">—</span></div>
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
      <div class="seasonal-bar-wrap" style="margin-bottom:0;">
        <div class="seasonal-bar-title">
          <span id="lbl-seasonal-themes">🎄 Сезонні та святкові теми</span>
        </div>
        <div id="seasonal-themes-strip" class="seasonal-strip"></div>
      </div>
    </div>

    <div class="card">
      <div id="lbl-prem-title" style="font-weight:700; margin-bottom:4px;">💎 ЇжLab Преміум (Telegram Stars)</div>
      <div id="lbl-prem-desc" class="muted" style="margin-bottom:8px;"></div>
      <div class="row">
        <button id="btn-prem-30" class="action sec" onclick="requestInvoice('30')">⭐ 30 днів — 150 Stars</button>
        <button id="btn-prem-365" class="action" onclick="requestInvoice('365')">👑 1 рік (365 днів) — 1299 Stars</button>
      </div>
    </div>

    <div class="card">
      <button type="button" id="fbTrigger" class="fb-trigger-btn" aria-label="Підтримка" title="Підтримка" onclick="openFeedbackModal()">
        <span id="lbl-fb-trigger">Підтримка</span>
        <span class="fb-trigger-arrow">›</span>
      </button>
    </div>
  </div>

  <div id="fb-modal" class="fb-modal-backdrop" onclick="closeFeedbackBackdrop(event)">
    <div class="fb-modal-sheet">
      <div class="fb-modal-head">
        <div id="lbl-fb-modal-title" class="fb-modal-title">💡 Ідеї та зв'язок з розробником</div>
        <button type="button" class="fb-modal-close" onclick="closeFeedbackModal()">✕</button>
      </div>
      <div class="fb-cat-row">
        <button type="button" id="fb-cat-idea" class="fb-cat-btn active" data-cat="idea" onclick="selectFbCategory(this)">💡 Ідея</button>
        <button type="button" id="fb-cat-bug" class="fb-cat-btn" data-cat="bug" onclick="selectFbCategory(this)">🐞 Помилка</button>
        <button type="button" id="fb-cat-other" class="fb-cat-btn" data-cat="other" onclick="selectFbCategory(this)">💬 Питання</button>
      </div>
      <textarea id="fb-message-input" class="fb-textarea" rows="4" maxlength="1200" placeholder="Опишіть пропозицію щодо рецептів, аерогрилю чи роботи ЇжLab..."></textarea>
      <div id="fb-status-msg" class="muted" style="margin-bottom:8px;"></div>
      <button type="button" id="btn-fb-submit" class="primary-cta-btn" style="margin-bottom:0;" onclick="submitFeedbackInApp()">📩 Надіслати розробнику</button>
      <div class="fb-direct-box">
        <div id="lbl-fb-direct" class="muted" style="font-size:12px;">Або зв'яжіться напряму:</div>
        <div class="fb-direct-links">
          <button type="button" id="btn-fb-tg" class="action sec" onclick="openDevTelegram()">✈️ Telegram</button>
          <button type="button" id="btn-fb-email" class="action sec" onclick="copyDevEmail()">📧 Скопіювати Email</button>
        </div>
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
    let lastRecipes = [];
    let lastCollections = [];
    let lastAirfryers = [];
    let activeRecipe = null;
    let displayServings = 2;
    let cookingMode = "standard";
    let editingAirfryerId = null;
    let selectedCollectionFilter = "ALL";

    const I18N = {
      uk: {
        tabRecipes: "🍳 Рецепти",
        tabCollections: "📁 Колекції",
        tabAirfryers: "🍟 Аерогрилі",
        tabAccount: "👤 Акаунт",
        newRecipeTitle: "✨ Новий рецепт, посилання або фото",
        recipePlaceholder: "Назва страви або посилання (Facebook, Instagram, TikTok...)",
        createBtn: "Створити",
        emptyActiveRecipe: "Згенеруйте новий рецепт вище або оберіть рецепт із розділу «Колекції».",
        portionsTitle: "Порції",
        addWeekMenu: "📅 Додати в улюблені",
        addedWeekMenu: "⭐ В улюблених",
        ingredientsTitle: "Інгредієнти",
        addToShopping: "🛒 Додати до списку покупок",
        nutritionTitle: "Харчова цінність",
        perServingKcal: "ккал на порцію",
        proteinsLbl: "Білки",
        fatsLbl: "Жири",
        carbsLbl: "Вуглеводи",
        per100Col: "На 100 г",
        perServCol: "Порція",
        energyRow: "Енергія",
        fatRow: "Жири",
        satFatRow: "з них насичені",
        carbRow: "Вуглеводи",
        sugarsRow: "з них цукри",
        fiberRow: "Клітковина",
        protRow: "Білки",
        sodiumRow: "Натрій",
        prepTitle: "Приготування",
        chefTipTitle: "👨‍🍳 Порада від шефа",
        modeStandard: "🍳 Звичайний",
        modeAirfryer: "🍟 Аерогриль",
        adaptingAirfryer: "⏳ Адаптуємо кроки під ваш аерогриль...",
        airfryerPremAlert: "🔒 Адаптація під аерогриль доступна на тарифі ЇжLab Преміум!",
        startCooking: "Почати готувати",
        portionsCountLbl: "порцій",
        openSource: "🔗 Джерело",
        shopTitle: "🛍 Список покупок",
        shopBought: "Куплено: {done} / {total}",
        shopCopy: "📋 Копіювати",
        shopCopied: "✅ Скопійовано!",
        shopReset: "🔄 Скинути",
        whereBuy: "🛒 Де купити продукти",
        storesHintUa: "Продуктові мережі та ринки на карті вашого міста в Україні:",
        storesHintWorld: "Місто за межами України ({city}) — Google Карти з найближчими супермаркетами та ринками:",
        savedRecipes: "⭐ Рецепти в колекції",
        emptySaved: "У цій колекції поки немає рецептів.",
        openRecipeBtn: "🍳 Відкрити рецепт",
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
        premDesc: "• Безлімітні рецепти та детальний розрахунок КБЖВ<br/>• Профілі аерогрилів та адаптація приготування<br/>• Пошук продуктових магазинів, супермаркетів і ринків на карті вашого міста",
        prem30Btn: "⭐ 30 днів — 150 Stars",
        prem365Btn: "👑 1 рік (365 днів) — 1299 Stars",
        syncedStatus: "✅ Синхронізовано з ботом",
        savedStatus: "✅ Ім'я та місто збережено",
        generatingStatus: "⏳ Генеруємо рецепт та розраховуємо КБЖВ...",
        photoAnalyzingStatus: "⏳ Читаємо рецепт з фото/аркуша та рахуємо КБЖВ...",
        generatedStatus: "✅ Рецепт готовий!",
        kcalUnit: "ккал",
        mgUnit: "мг",
        gramUnit: "г",
        invoiceSent: "💳 Рахунок на {stars} Stars надіслано у чат із ботом",
        fbTrigger: "Підтримка",
        fbTitle: "Підтримка"
      },
      en: {
        tabRecipes: "🍳 Recipes",
        tabCollections: "📁 Collections",
        tabAirfryers: "🍟 Air Fryers",
        tabAccount: "👤 Account",
        newRecipeTitle: "✨ New recipe, link, or photo",
        recipePlaceholder: "Dish name or URL (Facebook, Instagram, TikTok...)",
        createBtn: "Create",
        emptyActiveRecipe: "Generate a new recipe above or pick a recipe from Collections.",
        portionsTitle: "Servings",
        addWeekMenu: "📅 Save to favorites",
        addedWeekMenu: "⭐ In favorites",
        ingredientsTitle: "Ingredients",
        addToShopping: "🛒 Add to shopping list",
        nutritionTitle: "Nutrition facts",
        perServingKcal: "kcal per serving",
        proteinsLbl: "Protein",
        fatsLbl: "Fat",
        carbsLbl: "Carbs",
        per100Col: "Per 100 g",
        perServCol: "Serving",
        energyRow: "Energy",
        fatRow: "Fat",
        satFatRow: "of which saturates",
        carbRow: "Carbohydrate",
        sugarsRow: "of which sugars",
        fiberRow: "Fiber",
        protRow: "Protein",
        sodiumRow: "Sodium",
        prepTitle: "Preparation",
        chefTipTitle: "👨‍🍳 Chef's Tip",
        modeStandard: "🍳 Standard",
        modeAirfryer: "🍟 Air Fryer",
        adaptingAirfryer: "⏳ Adapting steps for your air fryer...",
        airfryerPremAlert: "🔒 Air fryer adaptation is available on ЇжLab Premium!",
        startCooking: "Start cooking",
        portionsCountLbl: "servings",
        openSource: "🔗 Source",
        shopTitle: "🛍 Shopping List",
        shopBought: "Bought: {done} / {total}",
        shopCopy: "📋 Copy",
        shopCopied: "✅ Copied!",
        shopReset: "🔄 Reset",
        whereBuy: "🛒 Where to buy groceries",
        storesHintUa: "Grocery chains and markets on your city map in Ukraine:",
        storesHintWorld: "City outside Ukraine ({city}) — Google Maps with nearby supermarkets and markets:",
        savedRecipes: "⭐ Recipes in collection",
        emptySaved: "No recipes in this collection yet.",
        openRecipeBtn: "🍳 Open recipe",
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
        premDesc: "• Unlimited recipes & detailed macro/nutrition breakdown<br/>• Air fryer profiles & cooking adaptation<br/>• Grocery stores, supermarkets & markets on your city map",
        prem30Btn: "⭐ 30 days — 150 Stars",
        prem365Btn: "👑 1 year (365 days) — 1299 Stars",
        syncedStatus: "✅ Synced with bot",
        savedStatus: "✅ Name and city saved",
        generatingStatus: "⏳ Generating recipe & macros...",
        photoAnalyzingStatus: "⏳ Reading recipe from photo/note & calculating macros...",
        generatedStatus: "✅ Recipe ready!",
        kcalUnit: "kcal",
        mgUnit: "mg",
        gramUnit: "g",
        invoiceSent: "💳 Invoice for {stars} Stars sent to your bot chat",
        fbTrigger: "Support",
        fbTitle: "Support"
      },
      pl: {
        tabRecipes: "🍳 Przepisy",
        tabCollections: "📁 Kolekcje",
        tabAirfryers: "🍟 Frytkownice",
        tabAccount: "👤 Konto",
        newRecipeTitle: "✨ Nowy przepis, link lub zdjęcie",
        recipePlaceholder: "Nazwa dania lub link (Facebook, Instagram, TikTok...)",
        createBtn: "Utwórz",
        emptyActiveRecipe: "Wygeneruj nowy przepis powyżej lub wybierz przepis z zakładki «Kolekcje».",
        portionsTitle: "Porcje",
        addWeekMenu: "📅 Do ulubionych",
        addedWeekMenu: "⭐ W ulubionych",
        ingredientsTitle: "Składniki",
        addToShopping: "🛒 Dodaj do listy zakupów",
        nutritionTitle: "Wartość odżywcza",
        perServingKcal: "kcal na porcję",
        proteinsLbl: "Białko",
        fatsLbl: "Tłuszcze",
        carbsLbl: "Węglowodany",
        per100Col: "Na 100 g",
        perServCol: "Porcja",
        energyRow: "Energia",
        fatRow: "Tłuszcze",
        satFatRow: "w tym nasycone",
        carbRow: "Węglowodany",
        sugarsRow: "w tym cukry",
        fiberRow: "Błonnik",
        protRow: "Białko",
        sodiumRow: "Sód",
        prepTitle: "Przygotowanie",
        chefTipTitle: "👨‍🍳 Wskazówka szefa",
        modeStandard: "🍳 Standard",
        modeAirfryer: "🍟 Frytkownica",
        adaptingAirfryer: "⏳ Dopasowujemy kroki do Twojej frytkownicy...",
        airfryerPremAlert: "🔒 Dopasowanie do frytkownicy jest dostępne w ЇжLab Premium!",
        startCooking: "Zacznij gotować",
        portionsCountLbl: "porcji",
        openSource: "🔗 Źródło",
        shopTitle: "🛍 Lista zakupów",
        shopBought: "Kupiono: {done} / {total}",
        shopCopy: "📋 Kopiuj",
        shopCopied: "✅ Skopiowano!",
        shopReset: "🔄 Resetuj",
        whereBuy: "🛒 Gdzie kupić produkty",
        storesHintUa: "Sieci spożywcze i targi na mapie Twojego miasta:",
        storesHintWorld: "Miasto poza Ukrainą ({city}) — Mapy Google z najbliższymi sklepami i targami:",
        savedRecipes: "⭐ Przepisy w kolekcji",
        emptySaved: "W tej kolekcji nie ma jeszcze przepisów.",
        openRecipeBtn: "🍳 Otwórz przepis",
        myAirfryers: "🍟 Moje frytkownice",
        accName: "Imię:",
        accCity: "Miasto:",
        accLang: "Język:",
        accPlan: "Plan:",
        planBasic: "Podstawowy",
        planPremium: "Premium ({until})",
        lblInpName: "Zmień imię",
        phInpName: "Nowe imię",
        lblInpCity: "Zmień miasto",
        phInpCity: "Warszawa, Kraków, Gdańsk...",
        saveProfileBtn: "💾 Zapisz Imię i Miasto",
        refreshBtn: "🔄 Odśwież",
        premTitle: "💎 ЇжLab Premium (Telegram Stars)",
        premDesc: "• Nielimitowane przepisy i szczegółowe makro<br/>• Profile frytkownic i dopasowanie kroków<br/>• Sklepy spożywcze i targi na mapie miasta",
        prem30Btn: "⭐ 30 dni — 150 Stars",
        prem365Btn: "👑 1 rok (365 dni) — 1299 Stars",
        syncedStatus: "✅ Zsynchronizowano z botem",
        savedStatus: "✅ Imię i miasto zapisane",
        generatingStatus: "⏳ Generujemy przepis i liczymy makro...",
        photoAnalyzingStatus: "⏳ Odczytujemy przepis ze zdjęcia i liczymy makro...",
        generatedStatus: "✅ Przepis gotowy!",
        kcalUnit: "kcal",
        mgUnit: "mg",
        gramUnit: "g",
        invoiceSent: "💳 Rachunek na {stars} Stars wysłano na czat z botem",
        fbTrigger: "Wsparcie",
        fbTitle: "Wsparcie"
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
      setTxt("lbl-seasonal-themes", currentLang === "en" ? "🎄 Seasonal & Holiday Themes" : (currentLang === "pl" ? "🎄 Motywy sezonowe i świąteczne" : "🎄 Сезонні та святкові теми"));
      if (typeof renderSeasonalThemesBar === "function") renderSeasonalThemesBar();
      setTxt("lbl-new-recipe-title", t("newRecipeTitle"));
      setPh("inp-recipe-prompt", t("recipePlaceholder"));
      setTxt("btn-create-recipe", t("createBtn"));
      setTxt("lbl-where-buy", t("whereBuy"));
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
      setTxt("lbl-fb-trigger", t("fbTrigger"));
      const fbBtnEl = document.getElementById("fbTrigger");
      if (fbBtnEl) {
        fbBtnEl.setAttribute("aria-label", t("fbTitle"));
        fbBtnEl.setAttribute("title", t("fbTitle"));
      }
      setTxt("lbl-fb-modal-title", t("fbTitle"));
      setTxt("fb-cat-idea", t("fbCatIdea"));
      setTxt("fb-cat-bug", t("fbCatBug"));
      setTxt("fb-cat-other", t("fbCatOther"));
      setPh("fb-message-input", t("fbPlaceholder"));
      setTxt("btn-fb-submit", t("fbSubmitBtn"));
      setTxt("lbl-fb-direct", t("fbDirectLbl"));
      setTxt("btn-fb-email", t("fbCopyEmailBtn"));
    }

    let fbSelectedCategory = "idea";
    let devTelegramUsername = "__DEV_USERNAME__";
    let devSupportEmail = "__DEV_EMAIL__";

    function openFeedbackModal() {
      const modal = document.getElementById("fb-modal");
      const statusEl = document.getElementById("fb-status-msg");
      if (statusEl) {
        statusEl.classList.remove("err-text");
        statusEl.textContent = "";
      }
      if (modal) modal.classList.add("open");
      try {
        if (tg && tg.HapticFeedback && tg.HapticFeedback.impactOccurred) {
          tg.HapticFeedback.impactOccurred("light");
        }
      } catch (e) {}
    }

    function closeFeedbackModal() {
      const modal = document.getElementById("fb-modal");
      if (modal) modal.classList.remove("open");
    }

    function closeFeedbackBackdrop(e) {
      if (e && e.target && e.target.id === "fb-modal") {
        closeFeedbackModal();
      }
    }

    function selectFbCategory(btn) {
      document.querySelectorAll(".fb-cat-btn").forEach(b => b.classList.remove("active"));
      if (btn) {
        btn.classList.add("active");
        fbSelectedCategory = btn.getAttribute("data-cat") || "idea";
      }
    }

    function openDevTelegram() {
      const uname = (devTelegramUsername || "ijlab_support").replace(/^@/, "");
      const prefill = encodeURIComponent("ЇжLab: ");
      const url = `https://t.me/${uname}?text=${prefill}`;
      if (tg && tg.openTelegramLink) {
        tg.openTelegramLink(url);
      } else {
        window.open(url, "_blank", "noopener,noreferrer");
      }
    }

    function copyDevEmail() {
      const email = devSupportEmail || "support@ijlab.app";
      const doneMsg = t("fbEmailCopied").replace("{email}", email);
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(email).then(() => {
          if (tg && tg.showAlert) tg.showAlert(doneMsg);
          else alert(doneMsg);
        }).catch(() => {
          if (tg && tg.showAlert) tg.showAlert(email);
          else alert(email);
        });
      } else {
        if (tg && tg.showAlert) tg.showAlert(email);
        else alert(email);
      }
    }

    async function submitFeedbackInApp() {
      const inp = document.getElementById("fb-message-input");
      const btn = document.getElementById("btn-fb-submit");
      const statusEl = document.getElementById("fb-status-msg");
      const text = inp ? inp.value.trim() : "";

      if (text.length < 3) {
        if (statusEl) {
          statusEl.classList.add("err-text");
          statusEl.textContent = t("fbShortErr");
        }
        return;
      }

      if (btn) {
        btn.disabled = true;
        btn.textContent = t("fbSendingBtn");
      }
      if (statusEl) {
        statusEl.classList.remove("err-text");
        statusEl.textContent = "";
      }

      try {
        const data = await callApi("/api/feedback", "POST", {
          category: fbSelectedCategory,
          message: text
        });
        if (data && data.ok) {
          if (inp) inp.value = "";
          closeFeedbackModal();
          try {
            if (tg && tg.HapticFeedback && tg.HapticFeedback.notificationOccurred) {
              tg.HapticFeedback.notificationOccurred("success");
            }
          } catch (e) {}
          if (tg && tg.showAlert) tg.showAlert(t("fbSentOk"));
          else alert(t("fbSentOk"));
        } else {
          if (statusEl) {
            statusEl.classList.add("err-text");
            statusEl.textContent = (data && data.error) || t("fbSendErr");
          }
        }
      } catch (e) {
        if (statusEl) {
          statusEl.classList.add("err-text");
          statusEl.textContent = t("fbSendErr");
        }
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.textContent = t("fbSubmitBtn");
        }
      }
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

    let currentSessionUid = 0;
    let currentInitDataRaw = "";

    function resetSessionState() {
      lastUser = null;
      lastStores = null;
      lastRecipes = [];
      lastCollections = [];
      lastAirfryers = [];
      activeRecipe = null;
      displayServings = 2;
      cookingMode = "standard";
      editingAirfryerId = null;
      selectedCollectionFilter = "ALL";
      selectedSeasonalThemeId = "";
      try {
        Object.keys(_stepTimersState).forEach((k) => {
          if (_stepTimersState[k] && _stepTimersState[k].interval) {
            clearInterval(_stepTimersState[k].interval);
          }
          delete _stepTimersState[k];
        });
        if (_cookSessionTimer && _cookSessionTimer.interval) {
          clearInterval(_cookSessionTimer.interval);
        }
        _cookSessionTimer = { seconds: 0, remaining: 0, running: false, interval: null };
      } catch (e) {}
      setTxt("val-id", "—");
      setTxt("val-name", "—");
      setTxt("val-city", "—");
      setTxt("val-lang", "—");
      setTxt("val-plan", "—");
      setTxt("val-quota", "—");
      setTxt("val-reset", "—");
      const nameInp = document.getElementById("inp-name");
      const cityInp = document.getElementById("inp-city");
      if (nameInp) nameInp.value = "";
      if (cityInp) cityInp.value = "";
      renderSingleActiveRecipe(null);
      renderCollectionsChips([]);
      renderCollectionRecipesList([]);
      renderAirfryersList([]);
    }

    function getOrCreateGuestId() {
      try {
        let gid = localStorage.getItem("ijlab_guest_id");
        if (!gid) {
          gid = "g_" + Math.random().toString(36).slice(2) + "_" + Date.now().toString(36);
          localStorage.setItem("ijlab_guest_id", gid);
        }
        return gid;
      } catch (e) {
        return "g_fallback_session";
      }
    }

    function _extractUidFromInitDataStr(rawInit) {
      if (!rawInit) return 0;
      try {
        const sp = new URLSearchParams(rawInit);
        const uRaw = sp.get("user");
        if (uRaw) {
          const uObj = JSON.parse(uRaw);
          if (uObj && uObj.id && Number(uObj.id) > 0) return Number(uObj.id);
        }
      } catch (e) {}
      return 0;
    }

    function _extractUidFromTokenStr(tok) {
      if (!tok || !tok.includes(".")) return 0;
      const part = tok.split(".")[0];
      return /^\\d+$/.test(part) ? Number(part) : 0;
    }

    function _savePersistentAuth(uid, userToken, initData) {
      try {
        if (uid && uid > 0) localStorage.setItem("ijlab_tg_uid", String(uid));
        if (userToken && userToken.includes(".")) localStorage.setItem("ijlab_user_token", String(userToken));
        if (initData) sessionStorage.setItem("ijlab_init_data", String(initData));
      } catch (e) {}
    }

    function getAuthContext() {
      const liveTg = (window.Telegram && window.Telegram.WebApp) ? window.Telegram.WebApp : tg;
      let initData = (liveTg && liveTg.initData) ? String(liveTg.initData) : "";
      let tgUid = 0;
      let firstName = "";
      let langCode = "";

      if (liveTg && liveTg.initDataUnsafe && liveTg.initDataUnsafe.user && liveTg.initDataUnsafe.user.id) {
        tgUid = Number(liveTg.initDataUnsafe.user.id);
        firstName = String(liveTg.initDataUnsafe.user.first_name || "");
        langCode = String(liveTg.initDataUnsafe.user.language_code || "");
      }

      const hashParams = parseHashParams();
      if (!initData && hashParams.tgWebAppData) {
        initData = String(hashParams.tgWebAppData);
      }
      if (!initData) {
        try {
          const cachedInit = sessionStorage.getItem("ijlab_init_data") || "";
          if (cachedInit) initData = cachedInit;
        } catch (e) {}
      }

      if (!tgUid && initData) {
        tgUid = _extractUidFromInitDataStr(initData);
        try {
          const sp = new URLSearchParams(initData);
          const uRaw = sp.get("user");
          if (uRaw) {
            const uObj = JSON.parse(uRaw);
            if (uObj) {
              firstName = firstName || String(uObj.first_name || "");
              langCode = langCode || String(uObj.language_code || "");
            }
          }
        } catch (e) {}
      }

      const urlSearch = new URLSearchParams(window.location.search || "");
      let userToken = (urlSearch.get("t") || hashParams.t || "").trim();
      const queryUid = (urlSearch.get("uid") || hashParams.uid || "").trim();
      const startParam = (
        (liveTg && liveTg.initDataUnsafe && liveTg.initDataUnsafe.start_param)
        || urlSearch.get("tgWebAppStartParam")
        || hashParams.tgWebAppStartParam
        || ""
      ).trim();

      if (!userToken && startParam && startParam.startsWith("u_")) {
        const rawTok = startParam.slice(2).replace("_", ".");
        if (_extractUidFromTokenStr(rawTok) > 0) {
          userToken = rawTok;
        }
      }

      let storedToken = "";
      let storedUid = 0;
      try {
        storedToken = (localStorage.getItem("ijlab_user_token") || "").trim();
        const rawStoredUid = (localStorage.getItem("ijlab_tg_uid") || "").trim();
        if (/^\\d+$/.test(rawStoredUid)) storedUid = Number(rawStoredUid);
      } catch (e) {}

      let uid = 0;
      if (tgUid > 0) {
        uid = tgUid;
        if (userToken && _extractUidFromTokenStr(userToken) !== tgUid) {
          userToken = "";
        }
        if (storedToken && _extractUidFromTokenStr(storedToken) !== tgUid) {
          storedToken = "";
          try { localStorage.removeItem("ijlab_user_token"); } catch (e) {}
        }
      } else if (userToken && _extractUidFromTokenStr(userToken) > 0) {
        uid = _extractUidFromTokenStr(userToken);
      } else if (queryUid && /^\\d+$/.test(queryUid) && Number(queryUid) > 0) {
        uid = Number(queryUid);
      } else if (storedToken && _extractUidFromTokenStr(storedToken) > 0) {
        userToken = storedToken;
        uid = _extractUidFromTokenStr(storedToken);
      } else if (storedUid > 0) {
        uid = storedUid;
      }

      if (!userToken && storedToken && (!uid || _extractUidFromTokenStr(storedToken) === uid)) {
        userToken = storedToken;
      }

      if ((uid && currentSessionUid && uid !== currentSessionUid) || (initData && currentInitDataRaw && initData !== currentInitDataRaw)) {
        resetSessionState();
      }
      if (uid > 0) {
        currentSessionUid = uid;
      }
      if (initData) {
        currentInitDataRaw = initData;
      }

      _savePersistentAuth(uid, userToken, initData);

      const gid = (!initData && !userToken && !uid) ? getOrCreateGuestId() : "";
      return {
        initData,
        userToken,
        uid,
        gid,
        firstName,
        langCode,
        urlHash: window.location.hash || ""
      };
    }

    function switchTab(tabName) {
      ["recipes", "collections", "airfryers", "account"].forEach(tName => {
        const panel = document.getElementById("tab-" + tName);
        const btn = document.getElementById("tab-btn-" + tName);
        if (panel) panel.classList.toggle("hidden", tName !== tabName);
        if (btn) btn.classList.toggle("active", tName === tabName);
      });
    }

    function markActiveLang(lang) {
      const rawC = String(lang || "uk").toLowerCase(); const code = (rawC === "en" || rawC === "pl") ? rawC : "uk";
      ["uk", "en", "pl"].forEach(l => {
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

    function fmtNum(val, decimals = 1) {
      const n = Number(val);
      if (Number.isNaN(n)) return "0";
      if (decimals === 0) return String(Math.round(n));
      const fixed = n.toFixed(decimals);
      return fixed.replace(/\\.0$/, "");
    }

    function scaleAmountString(rawAmt, ratio) {
      const s = String(rawAmt || "").trim();
      if (!s || ratio === 1) return s;
      return s.replace(/(\\d+(?:[.,]\\d+)?)/g, (m) => {
        const num = parseFloat(m.replace(",", "."));
        if (Number.isNaN(num)) return m;
        const scaled = num * ratio;
        const formatted = Math.abs(scaled - Math.round(scaled)) < 0.05
          ? String(Math.round(scaled))
          : scaled.toFixed(1).replace(/\\.0$/, "");
        return m.includes(",") ? formatted.replace(".", ",") : formatted;
      });
    }

    function adjustPortions(delta) {
      const nextVal = Math.max(1, Math.min(20, (displayServings || 2) + delta));
      if (nextVal !== displayServings) {
        displayServings = nextVal;
        renderSingleActiveRecipe(activeRecipe);
      const _sc = document.getElementById('active-recipe-shopping-box');
      if (_sc && !_sc.classList.contains('hidden')) renderShoppingChecklist();
      }
    }

    function addActiveRecipeToWeekMenu() {
      if (!activeRecipe || !activeRecipe.recipe_uid) return;
      toggleFavoriteInApp(activeRecipe.recipe_uid);
      const btn = document.getElementById("btn-add-week-menu");
      if (btn) btn.textContent = t("addedWeekMenu");
    }

    function getShopCheckedMap(recipeUid) {
      try {
        return JSON.parse(localStorage.getItem("yizhlab_shop_" + recipeUid) || "{}") || {};
      } catch (e) {
        return {};
      }
    }

    function saveShopCheckedMap(recipeUid, mapObj) {
      try {
        localStorage.setItem("yizhlab_shop_" + recipeUid, JSON.stringify(mapObj));
      } catch (e) {}
    }

    function categorizeIngJs(rawName) {
      const low = String(rawName || "").toLowerCase().trim();
      const titles = {
        veg: { uk: "🥬 Овочі, зелень та гриби", en: "🥬 Vegetables, Herbs & Mushrooms", pl: "🥬 Warzywa, zioła i grzyby" },
        fruit: { uk: "🍎 Фрукти, ягоди та горіхи", en: "🍎 Fruits, Berries & Nuts", pl: "🍎 Owoce, jagody i orzechy" },
        meat: { uk: "🥩 М'ясо, птиця та риба", en: "🥩 Meat, Poultry & Fish", pl: "🥩 Mięso, drób i ryby" },
        dairy: { uk: "🥛 Молочні продукти та яйця", en: "🥛 Dairy & Eggs", pl: "🥛 Nabiał i jajka" },
        pantry: { uk: "🌾 Бакалія, крупи та випічка", en: "🌾 Pantry, Grains & Bakery", pl: "🌾 Produkty suche, kasze i pieczywo" },
        spices: { uk: "🧂 Соуси, олії та спеції", en: "🧂 Sauces, Oils & Spices", pl: "🧂 Sosy, oleje i przyprawy" },
        other: { uk: "🧃 Напої та інше", en: "🧃 Drinks & Other", pl: "🧃 Napoje i inne" }
      };
      const pick = (k) => [k, (titles[k] && titles[k][currentLang]) || titles[k].uk];
      if (/болгар.*перец|перец.*болгар|солодк.*перец|сладк.*перец|перец.*чилі|чили|гостр.*перец|остр.*перец|огір|огур|помідор|томат|черрі|черри|картопл|картошк|батат|моркв|морков|цибул|лук|часник|чеснок|капуст|брокол|броккол|баклажан|кабачок|кабачк|цукіні|цуккини|буряк|свекл|редис|зелен|петрушк|кріп|укроп|базилік|базилик|кінз|кинз|шпинат|рукол|салат|гриб|шампіньйон|шампиньон|печериц|глив|кукурудз|кукуруз|авокадо|імбир|имбирь|горох|квасол|фасол|tomato|potato|carrot|onion|garlic|cucumber|pepper|broccoli|cabbage|mushroom|spinach|herb|parsley|dill|avocado|corn|ginger|eggplant|zucchini|beet/.test(low)
          && !/томатн.*паст|кетчуп|соус|олі|масл|сушен|мелен|молотий|молотый|горошком|паприк/.test(low)) {
        return pick("veg");
      }
      if (/яйц|яєц|яїц|жовт|желт|молок|вершк|сливк|сметан|йогурт|кефір|кефир|ряжанк|сир|сыр|пармезан|моцарел|чеддер|фета|бринз|сулугуні|рікот|маскарпоне|творог|масло вершк|вершков.*масл|сливочн.*масл|морозив|egg|milk|cream|yogurt|kefir|cheese|butter|ricotta|feta|mozzarella/.test(low)
          && !/кокосов.*молок|соєв.*молок|мигдал.*молок/.test(low)) {
        return pick("dairy");
      }
      if (/куриц|курк|куряч|курин|грудк|стегн|бедр|крил|крыл|гомілк|перепіл|перепел|голуб|фазан|цесарк|гуск|гусь|яловичин|говядин|телятин|свинин|баранин|кролик|індич|индейк|качк|утк|м'яс|мяс|фарш|серц|печінк|печен|шлуноч|бекон|сало|ковбас|колбас|сосиск|шинка|ветчин|реберц|ребра|риб|рыб|лосос|сьомг|семг|тунец|тунц|форел|скумбр|оселед|хек|кревет|кальмар|міді|миди|устриц|краб|chicken|beef|pork|turkey|duck|meat|bacon|fish|salmon|tuna|shrimp|squid|ham|sausage/.test(low)) {
        return pick("meat");
      }
      if (/яблук|яблок|груш|банан|апельсин|мандарин|лимон|лайм|персик|абрикос|слив|вишн|черешн|полуниц|клубник|малин|чорниц|черник|лохин|ожин|виноград|родзинк|изюм|ананас|манго|кокос|ківі|кавун|дин|горіх|орех|мигдал|миндал|волоськ|грецк|арахіс|фундук|кеш'ю|фісташ|кунжут|насін|семеч|apple|pear|banana|orange|lemon|lime|berry|grape|pineapple|mango|coconut|kiwi|nut|almond|walnut|sesame/.test(low)
          && !/олі|масл|оцет|уксус|сік|сок/.test(low)) {
        return pick("fruit");
      }
      if (/олія|оливков|олив|подсолнеч|соняшник|масл|соус|кетчуп|майонез|гірчиц|горчиц|оцет|уксус|томатн.*паст|песто|соєв|соев|сіль|соль|перець|перец|спец|приправ|паприк|карі|карри|куркум|коріандр|зіра|кумин|кориц|орігано|орегано|розмарин|тим'ян|лавровий|oil|olive|sauce|ketchup|mayo|mustard|vinegar|salt|pepper|spice|paprika|curry|oregano|cinnamon/.test(low)) {
        return pick("spices");
      }
      if (/борошн|мука|крохмал|крахмал|розпушувач|разрыхлител|дріждж|дрожж|цукор|сахар|пудр|мед|мёд|сироп|ваніл|шоколад|какао|рис|гречк|вівсян|овсян|кіноа|булгур|кускус|пшон|манк|круп|паста|макарон|спагет|локшин|лапш|хліб|хлеб|батон|багет|тост|лаваш|піта|тортиль|булк|сухар|тіст|тест|нут|сочевиц|flour|sugar|honey|chocolate|cocoa|rice|oat|pasta|spaghetti|noodle|bread|pita|tortilla|yeast/.test(low)) {
        return pick("pantry");
      }
      return pick("other");
    }

    let CUSTOM_EMOJI_MAP = {};

    function emojiToHexKeyJs(emo) {
      const clean = String(emo || "").replace(/\uFE0F/g, "").trim();
      if (!clean) return "";
      return Array.from(clean).map(ch => ch.codePointAt(0).toString(16)).join("-");
    }

    const FLUENT_3D_BASE = "https://cdn.jsdelivr.net/gh/microsoft/fluentui-emoji@main/assets/";
    const FLUENT_3D_MAP = {
      "🥚": "Egg/3D/egg_3d.png",
      "🍗": "Poultry%20leg/3D/poultry_leg_3d.png",
      "🥓": "Bacon/3D/bacon_3d.png",
      "🍖": "Meat%20on%20bone/3D/meat_on_bone_3d.png",
      "🥩": "Cut%20of%20meat/3D/cut_of_meat_3d.png",
      "🍤": "Fried%20shrimp/3D/fried_shrimp_3d.png",
      "🦑": "Squid/3D/squid_3d.png",
      "🦪": "Oyster/3D/oyster_3d.png",
      "🦀": "Crab/3D/crab_3d.png",
      "🐟": "Fish/3D/fish_3d.png",
      "🧈": "Butter/3D/butter_3d.png",
      "🧀": "Cheese%20wedge/3D/cheese_wedge_3d.png",
      "🍨": "Ice%20cream/3D/ice_cream_3d.png",
      "🥛": "Glass%20of%20milk/3D/glass_of_milk_3d.png",
      "🫒": "Olive/3D/olive_3d.png",
      "🌻": "Sunflower/3D/sunflower_3d.png",
      "🧄": "Garlic/3D/garlic_3d.png",
      "🧅": "Onion/3D/onion_3d.png",
      "🍅": "Tomato/3D/tomato_3d.png",
      "🥔": "Potato/3D/potato_3d.png",
      "🍠": "Roasted%20sweet%20potato/3D/roasted_sweet_potato_3d.png",
      "🥕": "Carrot/3D/carrot_3d.png",
      "🫑": "Bell%20pepper/3D/bell_pepper_3d.png",
      "🌶": "Hot%20pepper/3D/hot_pepper_3d.png",
      "🥒": "Cucumber/3D/cucumber_3d.png",
      "🍆": "Eggplant/3D/eggplant_3d.png",
      "🥦": "Broccoli/3D/broccoli_3d.png",
      "🥬": "Leafy%20green/3D/leafy_green_3d.png",
      "🍃": "Leaf%20fluttering%20in%20wind/3D/leaf_fluttering_in_wind_3d.png",
      "🌿": "Herb/3D/herb_3d.png",
      "🍄": "Mushroom/3D/mushroom_3d.png",
      "🌽": "Ear%20of%20corn/3D/ear_of_corn_3d.png",
      "🥑": "Avocado/3D/avocado_3d.png",
      "🫘": "Beans/3D/beans_3d.png",
      "🫛": "Pea%20pod/3D/pea_pod_3d.png",
      "🫚": "Ginger%20root/3D/ginger_root_3d.png",
      "🥗": "Green%20salad/3D/green_salad_3d.png",
      "🍋": "Lemon/3D/lemon_3d.png",
      "🍊": "Tangerine/3D/tangerine_3d.png",
      "🍎": "Red%20apple/3D/red_apple_3d.png",
      "🍐": "Pear/3D/pear_3d.png",
      "🍑": "Peach/3D/peach_3d.png",
      "🍒": "Cherries/3D/cherries_3d.png",
      "🍓": "Strawberry/3D/strawberry_3d.png",
      "🫐": "Blueberries/3D/blueberries_3d.png",
      "🍇": "Grapes/3D/grapes_3d.png",
      "🍌": "Banana/3D/banana_3d.png",
      "🍍": "Pineapple/3D/pineapple_3d.png",
      "🥭": "Mango/3D/mango_3d.png",
      "🥥": "Coconut/3D/coconut_3d.png",
      "🥝": "Kiwi%20fruit/3D/kiwi_fruit_3d.png",
      "🍉": "Watermelon/3D/watermelon_3d.png",
      "🍈": "Melon/3D/melon_3d.png",
      "🍚": "Cooked%20rice/3D/cooked_rice_3d.png",
      "🍝": "Spaghetti/3D/spaghetti_3d.png",
      "🫓": "Flatbread/3D/flatbread_3d.png",
      "🥐": "Croissant/3D/croissant_3d.png",
      "🥞": "Pancakes/3D/pancakes_3d.png",
      "🍞": "Bread/3D/bread_3d.png",
      "🌾": "Sheaf%20of%20rice/3D/sheaf_of_rice_3d.png",
      "🍯": "Honey%20pot/3D/honey_pot_3d.png",
      "🍬": "Candy/3D/candy_3d.png",
      "🍫": "Chocolate%20bar/3D/chocolate_bar_3d.png",
      "🥜": "Peanuts/3D/peanuts_3d.png",
      "🥫": "Canned%20food/3D/canned_food_3d.png",
      "🧂": "Salt/3D/salt_3d.png",
      "🥣": "Bowl%20with%20spoon/3D/bowl_with_spoon_3d.png",
      "🫧": "Bubbles/3D/bubbles_3d.png",
      "🧊": "Ice/3D/ice_3d.png",
      "💧": "Droplet/3D/droplet_3d.png",
      "🥂": "Clinking%20glasses/3D/clinking_glasses_3d.png",
      "🥃": "Tumbler%20glass/3D/tumbler_glass_3d.png",
      "🍷": "Wine%20glass/3D/wine_glass_3d.png",
      "🍺": "Beer%20mug/3D/beer_mug_3d.png",
      "☕": "Hot%20beverage/3D/hot_beverage_3d.png",
      "🍵": "Teacup%20without%20handle/3D/teacup_without_handle_3d.png",
      "🧃": "Beverage%20box/3D/beverage_box_3d.png",
      "🍽": "Fork%20and%20knife%20with%20plate/3D/fork_and_knife_with_plate_3d.png"
    };

    function renderIngHtmlJs(rawName, aiEmoji = "") {
      const decorated = decorateIngJs(rawName, aiEmoji);
      const sp = decorated.indexOf(" ");
      if (sp <= 0) return esc(decorated);
      const emo = decorated.slice(0, sp).trim();
      const rest = decorated.slice(sp + 1);
      const emoKey = emo.replace(/\uFE0F/g, "");
      const relPath = FLUENT_3D_MAP[emoKey];
      if (relPath) {
        const iconUrl = FLUENT_3D_BASE + relPath;
        return `<img class="ing-emo-img" src="${esc(iconUrl)}" alt="${esc(emo)}" loading="lazy" decoding="async" onerror="this.replaceWith(document.createTextNode(this.alt + ' '))" />${esc(rest)}`;
      }
      return esc(decorated);
    }

    async function loadCustomEmojiPack() {
      try {
        const res = await fetch("/api/emoji_pack");
        const data = await res.json();
        if (data && data.ok && data.map) {
          CUSTOM_EMOJI_MAP = data.map;
          if (activeRecipe) {
            renderSingleActiveRecipe(activeRecipe);
            const sc = document.getElementById("active-recipe-shopping-box");
            if (sc && !sc.classList.contains("hidden")) renderShoppingChecklist();
          }
        }
      } catch (e) {}
    }

    function renderShoppingChecklist() {
      const container = document.getElementById("shop-checklist-container");
      const pill = document.getElementById("shop-progress-pill");
      if (!container || !activeRecipe) return;
      setTxt("lbl-shop-checklist-title", t("shopTitle"));
      setTxt("btn-shop-copy", t("shopCopy"));
      setTxt("btn-shop-reset", t("shopReset"));

      const ings = activeRecipe.ingredients || [];
      const baseServings = Math.max(1, Number(activeRecipe.servings || 2));
      const servCount = Math.max(1, Number(displayServings || baseServings));
      const ratio = servCount / baseServings;
      const checkedMap = getShopCheckedMap(activeRecipe.recipe_uid);

      const catOrder = ["veg", "fruit", "meat", "dairy", "pantry", "spices", "other"];
      const groups = {};
      let doneCount = 0;

      ings.forEach((ing, idx) => {
        const keyId = String(idx);
        const isDone = Boolean(checkedMap[keyId]);
        if (isDone) doneCount += 1;
        const [catKey, catTitle] = categorizeIngJs(ing.name || "");
        if (!groups[catKey]) groups[catKey] = { title: catTitle, items: [] };
        groups[catKey].items.push({
          idx: keyId,
          done: isDone,
          dispHtml: renderIngHtmlJs(ing.name || "", ing.emoji || ""),
          amt: scaleAmountString(ing.amount || "", ratio)
        });
      });

      if (pill) {
        pill.textContent = t("shopBought").replace("{done}", String(doneCount)).replace("{total}", String(ings.length));
      }

      container.innerHTML = catOrder
        .filter(ck => groups[ck] && groups[ck].items.length)
        .map(ck => {
          const g = groups[ck];
          const rows = g.items.map(it => `
            <div class="shop-check-item ${it.done ? "done" : ""}" onclick="toggleShopCheck('${it.idx}')">
              <div class="shop-check-left">
                <span>${it.done ? "✅" : "◻️"}</span>
                <span class="shop-check-name">${it.dispHtml}</span>
              </div>
              <span class="shop-check-amt">${esc(it.amt)}</span>
            </div>
          `).join("");
          return `<div class="shop-cat-group"><div class="shop-cat-title">${esc(g.title)}</div>${rows}</div>`;
        }).join("");
    }

    function toggleShopCheck(idxKey) {
      if (!activeRecipe) return;
      const m = getShopCheckedMap(activeRecipe.recipe_uid);
      m[idxKey] = !m[idxKey];
      saveShopCheckedMap(activeRecipe.recipe_uid, m);
      renderShoppingChecklist();
    }

    function resetShoppingChecks() {
      if (!activeRecipe) return;
      saveShopCheckedMap(activeRecipe.recipe_uid, {});
      renderShoppingChecklist();
    }

    async function copyShoppingList() {
      if (!activeRecipe) return;
      const ings = activeRecipe.ingredients || [];
      const baseServings = Math.max(1, Number(activeRecipe.servings || 2));
      const servCount = Math.max(1, Number(displayServings || baseServings));
      const ratio = servCount / baseServings;
      const catOrder = ["veg", "fruit", "meat", "dairy", "pantry", "spices", "other"];
      const groups = {};
      ings.forEach(ing => {
        const [ck, ct] = categorizeIngJs(ing.name || "");
        if (!groups[ck]) groups[ck] = { title: ct, lines: [] };
        const amt = scaleAmountString(ing.amount || "", ratio);
        groups[ck].lines.push(`◻️ ${decorateIngJs(ing.name || "", ing.emoji || "")}${amt ? " — " + amt : ""}`);
      });
      const nl = String.fromCharCode(10);
      const text = `🛍 ${activeRecipe.title} (${servCount} ${t("portionsCountLbl")})` + nl + nl +
        catOrder.filter(ck => groups[ck]).map(ck => `${groups[ck].title}:` + nl + groups[ck].lines.join(nl)).join(nl + nl);
      try {
        await navigator.clipboard.writeText(text);
        const btn = document.getElementById("btn-shop-copy");
        if (btn) {
          btn.textContent = t("shopCopied");
          setTimeout(() => { btn.textContent = t("shopCopy"); }, 1600);
        }
      } catch (e) {}
    }

    function openShoppingForActiveRecipe() {
      const shopCard = document.getElementById("active-recipe-shopping-box");
      if (!shopCard) return;
      renderShoppingChecklist();
      shopCard.classList.remove("hidden");
      if (lastStores) renderStores(lastStores);
      shopCard.scrollIntoView({ behavior: "smooth", block: "start" });
    }

    function scrollToStepsSection() {
      const el = document.getElementById("recipe-steps-anchor");
      if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
    }

    async function setCookingMode(mode) {
      if (!activeRecipe) return;
      if (mode === "standard") {
        cookingMode = "standard";
        renderSingleActiveRecipe(activeRecipe);
        return;
      }

      const isPrem = Boolean(lastUser && lastUser.is_premium);
      if (!isPrem) {
        if (tg && tg.showAlert) {
          tg.showAlert(t("airfryerPremAlert"));
        } else {
          alert(t("airfryerPremAlert"));
        }
        switchTab("account");
        return;
      }

      cookingMode = "airfryer";
      renderSingleActiveRecipe(activeRecipe);

      if (!activeRecipe.airfryer_steps || !activeRecipe.airfryer_steps.length) {
        const stepsContainer = document.getElementById("recipe-steps-list-container");
        if (stepsContainer) {
          stepsContainer.innerHTML = `<div class="muted" style="padding:8px 0;">${esc(t("adaptingAirfryer"))}</div>`;
        }
        try {
          const data = await callApi("/api/recipes/cooking_mode", "POST", {
            recipe_uid: activeRecipe.recipe_uid,
            mode: "airfryer"
          });
          if (data && data.ok) {
            activeRecipe.airfryer_steps = data.steps || [];
            if (data.airfryer_tip) activeRecipe.airfryer_tip = data.airfryer_tip;
            renderSingleActiveRecipe(activeRecipe);
          }
        } catch (e) {}
      }
    }

    function decorateIngJs(rawName, aiEmoji = "") {
      const clean = String(rawName || "").trim();
      if (!clean) return "";
      if (/^[\\u{1F300}-\\u{1FAFF}\\u2600-\\u27BF]/u.test(clean)) return clean;
      const low = clean.toLowerCase().replace(/\\([^)]*\\)|\\[[^\\]]*\\]/g, " ").trim() || clean.toLowerCase();
      const rules = [
        [/яйц|яєц|яїц|жовт|желт|яєчн.*біл|яичн.*бел|egg/, "🥚"],
        [/куриц|курк|куряч|курин|грудк|стегн|бедр|крил|крыл|гомілк|голен|перепіл|перепел|голуб|фазан|цесарк|гуск|гусь|птиц|chicken|turkey|quail|pheasant|goose|індич|индейк|качк|утк|duck/, "🍗"],
        [/бекон|сало|грудинк|подчерев|bacon|pancetta/, "🥓"],
        [/реберц|ребра|рульк|шашлик|ribs/, "🍖"],
        [/яловичин|говядин|телятин|свинин|баранин|кролик|м'яс|мяс|фарш|серц|печінк|печен|шлуноч|желудоч|язик|язык|ковбас|колбас|сосиск|шинка|ветчин|салямі|салями|стейк|beef|pork|lamb|veal|meat|steak|ham|sausage/, "🥩"],
        [/кревет|раки|лангуст|shrimp|prawn/, "🍤"],
        [/кальмар|восьминіг|осьминог|squid|octopus/, "🦑"],
        [/міді|миди|устриц|гребінц|гребеш|mussel|oyster|scallop/, "🦪"],
        [/краб|crab/, "🦀"],
        [/лосос|сьомг|семг|риб|рыб|тунец|тунц|форел|скумбр|оселед|сельд|хек|тріск|треск|дорадо|сібас|сибас|судак|філе риб|fish|salmon|tuna|cod|trout/, "🐟"],
        [/масло вершк|вершков.*масл|сливочн.*масл|топлене масл|гхі|butter|ghee/, "🧈"],
        [/(?:^|[^\\p{L}])сир(?!оп)|(?:^|[^\\p{L}])сыр(?!оп)|пармезан|моцарел|чеддер|фета|бринз|сулугуні|сулугуни|рікот|рикот|маскарпоне|крем-сир|філадельф|творог|cheese|parmesan|mozzarella|feta|ricotta|cottage/u, "🧀"],
        [/морозив|морожен|ice cream/, "🍨"],
        [/молок|вершк|сливк|сметан|йогурт|кефір|кефир|ряжанк|простокваш|milk|cream|yogurt|kefir/, "🥛"],
        [/олив|маслин|olive/, "🫒"],
        [/олія|подсолнеч|соняшник|растительн|кукурудзян.*олі|кокосов.*олі|кунжутн.*олі|oil/, "🌻"],
        [/часник|чеснок|garlic/, "🧄"],
        [/цибул|лук|шалот|порей|onion|shallot|leek/, "🧅"],
        [/помідор|томат|черрі|черри|tomato/, "🍅"],
        [/картопл|картошк|potato/, "🥔"],
        [/батат|sweet potato/, "🍠"],
        [/моркв|морков|carrot/, "🥕"],
        [/болгар.*перец|перец.*болгар|солодк.*перец|сладк.*перец|паприка свіж|bell pepper/, "🫑"],
        [/чилі|чили|перец.*чилі|гостр.*перец|остр.*перец|халапень|chili|jalapeno|cayenne/, "🌶️"],
        [/огір|огур|кабачок|кабачк|цукіні|цуккини|cucumber|zucchini/, "🥒"],
        [/баклажан|eggplant|aubergine/, "🍆"],
        [/брокол|броккол|цвітн.*капуст|цветн.*капуст|broccoli|cauliflower/, "🥦"],
        [/капуст|шпинат|рукол|айсберг|листя салат|листья салат|пекінськ|салатн|латук|щавель|cabbage|spinach|lettuce|arugula|kale/, "🥬"],
        [/базилік|базилик|лавровий|лавров|bay leaf|basil/, "🍃"],
        [/зелен|петрушк|кріп|укроп|кінз|кинз|м'ят|мят|розмарин|тим'ян|чебрец|тархун|естрагон|herb|parsley|dill|cilantro|mint|thyme|rosemary/, "🌿"],
        [/гриб|шампіньйон|шампиньон|печериц|глив|вешенк|білі гриб|лисичк|mushroom/, "🍄"],
        [/кукурудз|кукуруз|corn/, "🌽"],
        [/авокадо|avocado/, "🥑"],
        [/квасол|фасол|нут|сочевиц|чечевиц|боб|bean|chickpea|lentil/, "🫘"],
        [/горох|горош|стручков|pea|edamame/, "🫛"],
        [/імбир|имбирь|ginger/, "🫚"],
        [/буряк|свекл|редис|редьк|ріп|реп|beet|radish/, "🥗"],
        [/лимон|лайм|цедр|lemon|lime/, "🍋"],
        [/апельсин|мандарин|грейпфрут|orange|mandarin|tangerine/, "🍊"],
        [/яблук|яблок|apple/, "🍎"],
        [/груш|pear/, "🍐"],
        [/персик|абрикос|нектарин|слив|peach|apricot|plum/, "🍑"],
        [/вишн|черешн|cherry/, "🍒"],
        [/полуниц|клубник|малин|strawberr|raspberr/, "🍓"],
        [/чорниц|черник|лохин|голубик|ожин|ежевик|смородин|журавлин|клюкв|blueberr|blackberr|cranberr/, "🫐"],
        [/виноград|родзинк|изюм|grape|raisin/, "🍇"],
        [/банан|banana/, "🍌"],
        [/ананас|pineapple/, "🍍"],
        [/манго|mango/, "🥭"],
        [/кокос|coconut/, "🥥"],
        [/ківі|киви|kiwi/, "🥝"],
        [/кавун|арбуз|watermelon/, "🍉"],
        [/дин|melon/, "🍈"],
        [/рис|гречк|вівсян|овсян|пластівц|хлопь|кіноа|киноа|булгур|кускус|пшон|манк|круп|rice|oat|quinoa|buckwheat|bulgur|couscous/, "🍚"],
        [/паста|макарон|спагет|локшин|лапш|фетучін|пенне|тальятел|удон|рамен|pasta|spaghetti|noodle|macaroni/, "🍝"],
        [/лаваш|піта|пита|тортиль|тако|корж|flatbread|pita|tortilla/, "🫓"],
        [/круасан|листков.*тіст|слоен.*тест|croissant|puff pastry/, "🥐"],
        [/млинц|блин|олад|pancake/, "🥞"],
        [/хліб|хлеб|батон|багет|тост|булк|чіабат|bread|toast|baguette|bun/, "🍞"],
        [/борошн|мука|крохмал|крахмал|розпушувач|разрыхлител|дріждж|дрожж|сухар|тіст|тест|flour|starch|yeast|baking powder/, "🌾"],
        [/мед|мёд|сироп|кленов|honey|syrup/, "🍯"],
        [/цукор|сахар|пудр|ваніл|ванил|маршмел|sugar|vanilla/, "🍬"],
        [/шоколад|какао|нутел|chocolate|cocoa/, "🍫"],
        [/горіх|орех|мигдал|миндал|волоськ|грецк|арахіс|арахис|фундук|кеш'ю|кешью|фісташ|пекан|кунжут|насін|семеч|льон|чіа|чиа|(?:^|[^\\p{L}])мак(?:$|[^\\p{L}])|маку|nut|almond|walnut|peanut|cashew|sesame|chia|poppy/u, "🥜"],
        [/соус|кетчуп|майонез|гірчиц|горчиц|оцет|уксус|томатн.*паст|песто|соєв|соев|ворчестер|аджик|хрін|хрен|sauce|ketchup|mayo|mustard|vinegar|pesto|soy/, "🥫"],
        [/сіль|соль|перець|перец|спец|приправ|паприк|карі|карри|куркум|коріандр|зіра|кумин|мускат|кориц|гвоздик|лавровий|орігано|орегано|прованськ|хмелі|salt|pepper|spice|paprika|curry|turmeric|cinnamon|oregano/, "🧂"],
        [/бульйон|бульон|broth|stock/, "🥣"],
        [/газован.*вод|содова|sparkling water|soda water|club soda/, "🫧"],
        [/лід|лед|льоду|\\bice\\b/, "🧊"],
        [/вод|water/, "💧"],
        [/шампанськ|ігрист|игрист|просекко|champagne|prosecco|sparkling/, "🥂"],
        [/горілк|водк|віскі|виски|текіл|текил|джин|бренді|бренди|вермут|апероль|лікер|ликер|самогон|бурбон|vodka|whiskey|whisky|tequila|gin|vermouth|bourbon|liqueur/, "🥃"],
        [/вино|коньяк|ром|портвейн|мадера|херес|wine|rum|brandy/, "🍷"],
        [/пиво|сидр|\bель\b|beer|cider|\bale\b/, "🍺"],
        [/кава|кофе|еспресо|coffee|espresso/, "☕"],
        [/чай|матча|tea|matcha/, "🍵"],
        [/сік|сок|фреш|juice/, "🧃"]
      ];
      for (const [pat, emo] of rules) {
        if (pat.test(low)) return `${emo} ${clean}`;
      }
      const aiEm = String(aiEmoji || "").trim();
      if (aiEm && /^[\\u{1F300}-\\u{1FAFF}\\u2600-\\u27BF]/u.test(aiEm)) return `${aiEm} ${clean}`;
      return `🍽️ ${clean}`;
    }

    function formatStepHtmlJs(rawStep) {
      const clean = String(rawStep || "").trim();
      if (!clean) return "";
      const low = clean.toLowerCase();
      const rules = [
        [/наріж|нареж|подрібн|измельч|нашинк|поріж|пореж|очист|почист|slice|chop|dice|cut|peel/, "🔪"],
        [/зміш|смеш|переміш|перемеш|збий|взбей|з'єдна|соедин|замарин|марин|mix|stir|whisk|marinate|combine/, "🥣"],
        [/розігрій|разогрей|нагрій|нагрей|сковород|обсмаж|обжар|підсмаж|поджар|тушку|туш|fry|sear|saute|pan|skillet/, "🍳"],
        [/варіть|варит|відвар|отвар|закип|кип'ят|кипят|каструл|кастрюл|boil|simmer|pot/, "🍲"],
        [/духовк|запік|запек|випік|выпек|oven|bake|roast/, "♨️"],
        [/аерогрил|аэрогрил|кошик|корзин|air\\s*fryer|basket|прех|прогр/, "🍟"],
        [/подав|подай|прикрас|украс|виклад|вылож|посип|посып|охолод|охлад|serve|garnish|plate/, "🍽️"]
      ];
      let emo = "👨‍🍳";
      for (const [pat, icon] of rules) {
        if (pat.test(low)) {
          emo = icon;
          break;
        }
      }
      const hasLeadEmo = /^[\\u{1F300}-\\u{1FAFF}\\u2600-\\u27BF]/u.test(clean);
      const prefix = hasLeadEmo ? "" : `${emo} `;
      const m = clean.match(/^([^,:;.!?—–-]{3,42}?)([,:;.!?—–-]\\s*|\\s+)(.+)$/);
      if (m) {
        return `${prefix}<strong>${esc(m[1].trim())}</strong>${esc(m[2] + m[3])}`;
      }
      return `${prefix}<strong>${esc(clean)}</strong>`;
    }

    function renderSingleActiveRecipe(rec) {
      const container = document.getElementById("active-recipe-container");
      if (!container) return;
      activeRecipe = rec || null;
      if (!rec) {
        cookingMode = "standard";
        container.innerHTML = `<div class="muted">${esc(t("emptyActiveRecipe"))}</div>`;
        return;
      }

      const baseServ = Math.max(1, Number(rec.servings || 2));
      if (!displayServings || displayServings < 1) displayServings = baseServ;
      const ratio = displayServings / baseServ;

      const nps = rec.nutrition_per_serving || {};
      const n100 = rec.nutrition_per_100g || {};

      const baseKcalServ = Number(nps.kcal || 300);
      const baseWeightServ = Number(nps.weight_g || 280);
      const pServ = Number(nps.p || 20) * ratio;
      const fServ = Number(nps.f || 12) * ratio;
      const cServ = Number(nps.c || 24) * ratio;
      const kcalServ = baseKcalServ * ratio;
      const weightServ = Math.round(baseWeightServ * ratio);

      const kcal100 = Number(n100.kcal || (baseWeightServ > 0 ? (baseKcalServ * 100) / baseWeightServ : 120));
      const p100 = Number(n100.p || (baseWeightServ > 0 ? (Number(nps.p || 20) * 100) / baseWeightServ : 8));
      const f100 = Number(n100.f || (baseWeightServ > 0 ? (Number(nps.f || 12) * 100) / baseWeightServ : 5));
      const c100 = Number(n100.c || (baseWeightServ > 0 ? (Number(nps.c || 24) * 100) / baseWeightServ : 10));

      const satFatServ = fServ * 0.32;
      const satFat100 = f100 * 0.32;
      const sugarsServ = cServ * 0.16;
      const sugars100 = c100 * 0.16;
      const fiberServ = Math.max(1.5, cServ * 0.14);
      const fiber100 = Math.max(0.8, c100 * 0.14);
      const sodiumServ = Math.round(140 + pServ * 12);
      const sodium100 = Math.round(baseWeightServ > 0 ? (sodiumServ * 100) / baseWeightServ : 150);

      const macroTotal = Math.max(1, pServ + fServ + cServ);
      const pPct = Math.round((pServ / macroTotal) * 100);
      const fPct = Math.round((fServ / macroTotal) * 100);
      const cPct = Math.max(0, 100 - pPct - fPct);

      const ings = rec.ingredients || [];
      const ingRowsHtml = ings.map(i => `
        <div class="ing-row-item">
          <span>${renderIngHtmlJs(i.name, i.emoji || "")}</span>
          <span class="ing-amt-val">${esc(scaleAmountString(i.amount || "", ratio))}</span>
        </div>
      `).join("");

      const isPrem = Boolean(lastUser && lastUser.is_premium);
      const afBadge = isPrem ? "" : " 🔒";
      const activeSteps = (cookingMode === "airfryer" && rec.airfryer_steps && rec.airfryer_steps.length)
        ? rec.airfryer_steps
        : (rec.steps || []);

      function cleanAirfryerTextJs(raw) {
        return String(raw || "")
          .replace(/<br\\s*\\/?>/gi, " ")
          .replace(/<\\/?(b|strong|i|em|u|span|p|div)[^>]*>/gi, "")
          .replace(/&lt;\\/?(b|strong|i|em|u|span|p|div)[^&]*&gt;/gi, "")
          .replace(/\\s{2,}/g, " ")
          .trim();
      }

      const stepsHtml = activeSteps.map((st, idx) => {
        const cleanStep = cookingMode === "airfryer" ? cleanAirfryerTextJs(st) : st;
        return `
          <div class="step-card-box">
            <span class="step-num-badge">${idx + 1}</span>
            <div>${formatStepHtmlJs(cleanStep)}</div>
          </div>
        `;
      }).join("");

      const srcLinkHtml = rec.source_url
        ? `<div style="margin-bottom:8px;"><a href="${esc(rec.source_url)}" target="_blank" rel="noopener noreferrer">${esc(t("openSource"))}</a></div>`
        : "";

      const chefTipHtml = rec.chef_tip
        ? `<div class="recipe-pill" style="background:#fff8eb;border:1px solid #f3dfb9;color:#5c3d0c;margin-top:10px;"><strong>${esc(t("chefTipTitle"))}:</strong> ${esc(rec.chef_tip)}</div>`
        : "";

      const airTipHtml = (cookingMode === "airfryer" && rec.airfryer_tip)
        ? `<div class="recipe-pill">🍟 ${esc(cleanAirfryerTextJs(rec.airfryer_tip))}</div>`
        : "";

      container.innerHTML = `
        <div class="recipe-hero-title">${esc(rec.title)}</div>
        ${srcLinkHtml}
        <div class="portion-bar">
          <span class="portion-label">${esc(t("portionsTitle"))}</span>
          <div class="portion-stepper">
            <button class="step-circle-btn" onclick="adjustPortions(-1)">−</button>
            <span>${displayServings}</span>
            <button class="step-circle-btn" onclick="adjustPortions(1)">+</button>
          </div>
        </div>

        <button id="btn-add-week-menu" class="primary-cta-btn" onclick="addActiveRecipeToWeekMenu()">
          ${esc(rec.is_favorite ? t("addedWeekMenu") : t("addWeekMenu"))}
        </button>

        <div class="section-head-row">
          <div>
            <span class="section-head-title">${esc(t("ingredientsTitle"))}</span>
            <span class="section-count-badge">${ings.length}</span>
          </div>
        </div>
        <div class="ing-table-box">${ingRowsHtml}</div>
        <button class="outline-shop-btn" onclick="openShoppingForActiveRecipe()">${esc(t("addToShopping"))}</button>

        <div class="section-head-row">
          <span class="section-head-title">${esc(t("nutritionTitle"))}</span>
        </div>
        <div class="nut-summary-box">
          <div class="nut-top-kcal">
            <div><span class="nut-kcal-big">${fmtNum(kcalServ, 0)}</span> <span>${esc(t("perServingKcal"))}</span></div>
            <div class="nut-kcal-sub">~${weightServ}${esc(t("gramUnit"))}</div>
          </div>
          <div class="macro-bar-track">
            <div class="macro-bar-p" style="width:${pPct}%"></div>
            <div class="macro-bar-f" style="width:${fPct}%"></div>
            <div class="macro-bar-c" style="width:${cPct}%"></div>
          </div>
          <div class="macro-legend-row">
            <span style="color:#15803d;">● ${esc(t("proteinsLbl"))} ${fmtNum(pServ, 0)} ${esc(t("gramUnit"))}</span>
            <span style="color:#ca8a04;">● ${esc(t("fatsLbl"))} ${fmtNum(fServ, 0)} ${esc(t("gramUnit"))}</span>
            <span style="color:#ea580c;">● ${esc(t("carbsLbl"))} ${fmtNum(cServ, 0)} ${esc(t("gramUnit"))}</span>
          </div>
          <table class="nut-grid-table">
            <thead>
              <tr>
                <th></th>
                <th class="nut-100-col">${esc(t("per100Col"))}</th>
                <th class="nut-num-col">${esc(t("perServCol"))}</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td><strong>${esc(t("energyRow"))}</strong></td>
                <td class="nut-100-col">${fmtNum(kcal100, 0)} ${esc(t("kcalUnit"))}</td>
                <td class="nut-num-col"><strong>${fmtNum(kcalServ, 0)} ${esc(t("kcalUnit"))}</strong></td>
              </tr>
              <tr>
                <td><strong>${esc(t("fatRow"))}</strong></td>
                <td class="nut-100-col">${fmtNum(f100, 1)} ${esc(t("gramUnit"))}</td>
                <td class="nut-num-col">${fmtNum(fServ, 0)} ${esc(t("gramUnit"))}</td>
              </tr>
              <tr class="nut-sub-row">
                <td>${esc(t("satFatRow"))}</td>
                <td class="nut-100-col">${fmtNum(satFat100, 1)} ${esc(t("gramUnit"))}</td>
                <td class="nut-num-col">${fmtNum(satFatServ, 0)} ${esc(t("gramUnit"))}</td>
              </tr>
              <tr>
                <td><strong>${esc(t("carbRow"))}</strong></td>
                <td class="nut-100-col">${fmtNum(c100, 1)} ${esc(t("gramUnit"))}</td>
                <td class="nut-num-col">${fmtNum(cServ, 0)} ${esc(t("gramUnit"))}</td>
              </tr>
              <tr class="nut-sub-row">
                <td>${esc(t("sugarsRow"))}</td>
                <td class="nut-100-col">${fmtNum(sugars100, 0)} ${esc(t("gramUnit"))}</td>
                <td class="nut-num-col">${fmtNum(sugarsServ, 0)} ${esc(t("gramUnit"))}</td>
              </tr>
              <tr>
                <td><strong>${esc(t("fiberRow"))}</strong></td>
                <td class="nut-100-col">${fmtNum(fiber100, 0)} ${esc(t("gramUnit"))}</td>
                <td class="nut-num-col">${fmtNum(fiberServ, 0)} ${esc(t("gramUnit"))}</td>
              </tr>
              <tr>
                <td><strong>${esc(t("protRow"))}</strong></td>
                <td class="nut-100-col">${fmtNum(p100, 1)} ${esc(t("gramUnit"))}</td>
                <td class="nut-num-col">${fmtNum(pServ, 0)} ${esc(t("gramUnit"))}</td>
              </tr>
              <tr>
                <td><strong>${esc(t("sodiumRow"))}</strong></td>
                <td class="nut-100-col">${sodium100} ${esc(t("mgUnit"))}</td>
                <td class="nut-num-col">${sodiumServ} ${esc(t("mgUnit"))}</td>
              </tr>
            </tbody>
          </table>
        </div>

        <div id="recipe-steps-anchor" class="section-head-row">
          <div>
            <span class="section-head-title">${esc(t("prepTitle"))}</span>
            <span class="section-count-badge">${activeSteps.length}</span>
          </div>
          <div class="mode-switch-pill">
            <button
              type="button"
              class="mode-switch-btn ${cookingMode === 'standard' ? 'active' : ''}"
              onclick="setCookingMode('standard')"
            >${esc(t("modeStandard"))}</button>
            <button
              type="button"
              class="mode-switch-btn ${cookingMode === 'airfryer' ? 'active' : ''}"
              onclick="setCookingMode('airfryer')"
            >${esc(t("modeAirfryer"))}${afBadge}</button>
          </div>
        </div>
        ${airTipHtml}
        <div class="start-cook-banner" onclick="scrollToStepsSection()">
          <div>
            <div style="font-weight:800; font-size:15px;">${esc(t("startCooking"))}</div>
            <div class="muted">${displayServings} ${esc(t("portionsCountLbl"))}</div>
          </div>
          <span class="start-cook-arrow">→</span>
        </div>
        <div id="ijlab-cook-session-timer"></div>
        <div id="recipe-steps-list-container">${stepsHtml}
        ${chefTipHtml}</div>
      `;
      updateWowTimerDom();
    }

    function renderCollectionsChips(collections) {
      const box = document.getElementById("collections-chips");
      const actionsBox = document.getElementById("selected-col-actions");
      if (!box) return;
      lastCollections = collections || [];
      box.innerHTML = "";

      const allBtn = document.createElement("button");
      allBtn.className = "action " + (selectedCollectionFilter === "ALL" ? "active-lang" : "sec");
      allBtn.textContent = currentLang === "en" ? "📚 All saved" : "📚 Усі збережені";
      allBtn.onclick = () => {
        selectedCollectionFilter = "ALL";
        renderCollectionsChips(lastCollections);
        renderCollectionRecipesList(lastRecipes);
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
          renderCollectionRecipesList(lastRecipes);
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
          : ("Аерогриль поки не додано. Вкажіть вашу модель, об'єм (л) та потужність (Вт) вище.");
        return;
      }
      feed.innerHTML = "";
      lastAirfryers.forEach(af => {
        const row = document.createElement("div");
        row.className = "col-item-row";
        const isAct = Number(af.is_active) === 1;
        const badge = isAct ? "✅" : "⚪";
        const useLbl = currentLang === "en" ? "Use" : "Обрати";
        row.innerHTML = `
          <div><strong>${badge} ${esc(af.model_name)}</strong> (${esc(af.volume_l)} L, ${esc(af.power_w)} W)</div>
          <div style="display:flex; gap:6px;">
            ${!isAct ? `<button class="action sec" onclick="activateAirfryerInApp(${af.id})">${esc(useLbl)}</button>` : ""}
            <button class="action sec" onclick="startEditAirfryerInApp(${af.id})">✏️</button>
            <button class="action sec" onclick="deleteAirfryerInApp(${af.id})">🗑</button>
          </div>
        `;
        feed.appendChild(row);
      });
    }

    async function selectRecipeFromCollection(recipeUid) {
      switchTab("recipes");
      const data = await callApi("/api/recipes/select_active", "POST", { recipe_uid: recipeUid });
      if (data && data.ok && data.active_recipe) {
        cookingMode = "standard";
        displayServings = Number(data.active_recipe.servings || 2);
        renderSingleActiveRecipe(data.active_recipe);
        switchTab("recipes");
      }
    }

    async function moveRecipeToCollectionInApp(recipeUid, targetColName) {
      const data = await callApi("/api/recipes/collection", "POST", {
        recipe_uid: recipeUid,
        collection_name: targetColName || ""
      });
      if (data && data.ok) {
        if (data.collections) renderCollectionsChips(data.collections);
        if (data.recipes) renderCollectionRecipesList(data.recipes);
        if (activeRecipe && activeRecipe.recipe_uid === recipeUid) {
          activeRecipe.collection_name = targetColName || "";
        }
      }
    }

    function renderCollectionRecipesList(recipes) {
      const colFeed = document.getElementById("collections-feed");
      lastRecipes = recipes || [];
      if (!colFeed) return;
      const filtered = (recipes || []).filter(r => {
        if (selectedCollectionFilter === "ALL") return Boolean(r.is_favorite) || Boolean(r.collection_name);
        return String(r.collection_name || "").trim().toLowerCase() === selectedCollectionFilter.trim().toLowerCase();
      });

      if (!filtered.length) {
        colFeed.textContent = t("emptySaved");
        return;
      }

      const noColLabel = currentLang === "en" ? "— No collection —" : "— Без колекції —";
      const moveLabel = currentLang === "en" ? "📁 Folder:" : ("📁 Папка:");

      colFeed.innerHTML = "";
      filtered.forEach(r => {
        const kcalVal = (r.nutrition_per_serving && r.nutrition_per_serving.kcal) ? `${r.nutrition_per_serving.kcal} ${t("kcalUnit")}` : "";
        const curCol = String(r.collection_name || "").trim();
        const optsHtml = [
          `<option value="" ${!curCol ? "selected" : ""}>${esc(noColLabel)}</option>`,
          ...(lastCollections || []).map(c => {
            const cName = String(c.name || "").trim();
            const isSel = curCol.toLowerCase() === cName.toLowerCase();
            return `<option value="${esc(cName)}" ${isSel ? "selected" : ""}>📁 ${esc(cName)}</option>`;
          })
        ].join("");

        const row = document.createElement("div");
        row.className = "col-item-row";
        row.innerHTML = `
          <div style="flex:1; min-width:170px;">
            <div><strong>🍳 ${esc(r.title)}</strong></div>
            <div class="muted">${esc(r.servings || 2)} ${esc(t("portionsCountLbl"))}${kcalVal ? " · " + esc(kcalVal) : ""}</div>
            <div style="margin-top:6px; display:flex; align-items:center; gap:6px; flex-wrap:wrap;">
              <span class="muted" style="font-size:12px;">${esc(moveLabel)}</span>
              <select
                style="padding:5px 8px; border-radius:8px; border:1px solid #cfd6df; font-size:12px; background:#fff; color:#1c2026;"
                onchange="moveRecipeToCollectionInApp('${esc(r.recipe_uid)}', this.value)"
              >${optsHtml}</select>
            </div>
          </div>
          <button class="action" onclick="selectRecipeFromCollection('${esc(r.recipe_uid)}')">${esc(t("openRecipeBtn"))}</button>
        `;
        colFeed.appendChild(row);
      });
    }

    function renderProfile(user, storesPayload, recipes, collections, quotaObj) {
      if (!user) return;
      lastUser = user;
      const lang = user.lang || "uk";
      applyTranslations(lang);
      markActiveLang(lang);

      const newColTitle = document.getElementById("lbl-new-col-title");
      const newColInp = document.getElementById("inp-new-col");
      const newColBtn = document.getElementById("btn-create-col");
      if (newColTitle) newColTitle.textContent = lang === "en" ? "📁 My collections" : "📁 Мої колекції";
      if (newColInp) newColInp.placeholder = lang === "en" ? "New collection name (e.g. Breakfast)..." : "Назва нової колекції (напр. Сніданки)...";
      if (newColBtn) newColBtn.textContent = lang === "en" ? "➕ Create" : "➕ Створити";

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

      const qRow = document.getElementById("row-acc-quota");
      const rRow = document.getElementById("row-acc-reset");
      if (user.is_premium) {
        if (qRow) qRow.classList.add("hidden");
        if (rRow) rRow.classList.add("hidden");
      } else if (quotaObj) {
        if (qRow) qRow.classList.remove("hidden");
        if (rRow) rRow.classList.remove("hidden");
        setTxt("lbl-acc-quota", lang === "en" ? "Generations left (7d):" : "Залишилось генерацій (7д):");
        setTxt("lbl-acc-reset", lang === "en" ? "Reset in:" : "До скидання лічильника:");
        setTxt("val-quota", quotaObj.remaining_text || `${quotaObj.remaining ?? 0} / ${quotaObj.limit ?? 10}`);
        setTxt("val-reset", quotaObj.reset_in_text || "—");
      }

      const nameInp = document.getElementById("inp-name");
      const cityInp = document.getElementById("inp-city");
      if (nameInp) nameInp.value = user.custom_name || user.name || "";
      if (cityInp) cityInp.value = user.city || "";

      const isPrem = Boolean(user.is_premium);
      const colTab = document.getElementById("tab-btn-collections");
      const afTab = document.getElementById("tab-btn-airfryers");
      if (colTab) colTab.textContent = (lang === "en" ? "📁 Collections" : "📁 Колекції") + (isPrem ? "" : " 🔒");
      if (afTab) afTab.textContent = (lang === "en" ? "🍟 Air Fryers" : "🍟 Аерогрилі") + (isPrem ? "" : " 🔒");
      if (collections) renderCollectionsChips(collections);
      if (storesPayload) renderStores(storesPayload);
      if (recipes) renderCollectionRecipesList(recipes);
      setTxt("status-text", t("syncedStatus"));
    }

    async function renameSelectedCollectionInApp() {
      const col = (lastCollections || []).find(c => String(c.name || "").toLowerCase() === selectedCollectionFilter.toLowerCase());
      if (!col) return;
      const promptTxt = currentLang === "en" ? "New collection name:" : ("Нова назва колекції:");
      const nextName = window.prompt(promptTxt, col.name);
      if (!nextName || !nextName.trim()) return;
      const data = await callApi("/api/collections/rename", "POST", { id: col.id, name: nextName.trim() });
      if (data && data.ok) {
        selectedCollectionFilter = nextName.trim();
        refreshAccount();
      }
    }

    const SEASONAL_LOGO_DECO = {
      christmas: `<svg viewBox="0 0 64 46" width="34" height="24" xmlns="http://www.w3.org/2000/svg"><path d="M8 34 C14 8, 36 2, 54 18 C46 20, 42 26, 42 32 Z" fill="#d32f2f" stroke="#7f0000" stroke-width="2"/><rect x="4" y="30" width="40" height="10" rx="5" fill="#fffdf7" stroke="#e0e0e0" stroke-width="1.5"/><circle cx="56" cy="20" r="6" fill="#fffdf7" stroke="#e0e0e0" stroke-width="1.5"/></svg>`,
      winter: `<span style="font-size:15px;display:inline-block;transform:translate(2px,-1px);">❄️</span>`,
      easter: `<span style="font-size:14px;display:inline-block;transform:translate(2px,-1px);">🐰</span>`,
      spring: `<span style="font-size:14px;display:inline-block;transform:translate(2px,-1px);">🌸</span>`,
      summer: `<span style="font-size:15px;display:inline-block;transform:translate(2px,-1px);">🕶️</span>`,
      autumn: `<span style="font-size:14px;display:inline-block;transform:translate(2px,-1px);">🍁</span>`,
      romantic: `<span style="font-size:14px;display:inline-block;transform:translate(2px,-1px);">💖</span>`
    };

    const SEASONAL_THEMES = [
      {
        id: "christmas",
        icons: [{ ch: "🎄", cls: "s-anim-tree" }, { ch: "🎁", cls: "s-anim-bauble" }],
        label: { uk: "Різдво і Новий рік", en: "Christmas & New Year", pl: "Boże Narodzenie" },
        subTag: { uk: "🎅 Зі святами!", en: "🎅 Happy Holidays!", pl: "🎅 Wesołych Świąt!" },
        prompt: {
          uk: "Святкова страва до Різдва та Нового року",
          en: "Festive Christmas and New Year dish",
          pl: "Świąteczne danie na Boże Narodzenie i Nowy Rok"
        },
        bg: "linear-gradient(160deg, #103c2b 0%, #1d5c42 42%, #8e1e2c 100%)",
        glyphs: ["🎄", "🎁", "🔔", "⭐"]
      },
      {
        id: "winter",
        icons: [{ ch: "❄️", cls: "s-anim-snow" }],
        label: { uk: "Зима", en: "Winter", pl: "Zima" },
        subTag: { uk: "❄️ Зимове меню", en: "❄️ Winter Menu", pl: "❄️ Zimowe menu" },
        prompt: {
          uk: "Зимова зігріваюча ситна страва",
          en: "Cozy warming winter comfort dish",
          pl: "Rozgrzewające sycące danie zimowe"
        },
        bg: "linear-gradient(160deg, #1b3b5c 0%, #3a6fa0 48%, #d7ecfa 100%)",
        glyphs: ["❄️", "🍲", "🧣", "✨"]
      },
      {
        id: "easter",
        icons: [{ ch: "🌷", cls: "s-anim-bloom" }, { ch: "🥚", cls: "s-anim-bauble" }],
        label: { uk: "Великдень", en: "Easter", pl: "Wielkanoc" },
        subTag: { uk: "🥚 Світлий Великдень", en: "🥚 Happy Easter!", pl: "🥚 Wesołych Świąt!" },
        prompt: {
          uk: "Святкова страва або випічка до Великодня",
          en: "Traditional festive Easter dish or baking",
          pl: "Tradycyjne danie lub wypiek wielkanocny"
        },
        bg: "linear-gradient(155deg, #fff3c4 0%, #e6f7d9 52%, #ffe0f0 100%)",
        glyphs: ["🌷", "🥚", "🌿", "✨"]
      },
      {
        id: "spring",
        icons: [{ ch: "🌸", cls: "s-anim-bloom" }],
        label: { uk: "Весна", en: "Spring", pl: "Wiosna" },
        subTag: { uk: "🌸 Весняна свіжість", en: "🌸 Spring Fresh", pl: "🌸 Wiosenna świeżość" },
        prompt: {
          uk: "Легка весняна страва зі свіжою зеленню та овочами",
          en: "Light fresh spring dish with herbs and vegetables",
          pl: "Lekkie wiosenne danie ze świeżymi ziołami i warzywami"
        },
        bg: "linear-gradient(155deg, #d8f5e0 0%, #f8fff9 50%, #ffdce8 100%)",
        glyphs: ["🌸", "🥗", "🌿", "🍋"]
      },
      {
        id: "summer",
        icons: [{ ch: "☀️", cls: "s-anim-sun" }],
        label: { uk: "Літо і гриль", en: "Summer & Grill", pl: "Lato i grill" },
        subTag: { uk: "☀️ Сезон грилю", en: "☀️ Grill Season", pl: "☀️ Sezon grillowy" },
        prompt: {
          uk: "Літня страва на грилі або освіжаюча легка закуска",
          en: "Summer grill dish or refreshing light meal",
          pl: "Letnie danie z grilla lub lekka przekąska"
        },
        bg: "linear-gradient(155deg, #ffe082 0%, #fff8dc 48%, #b2ebf2 100%)",
        glyphs: ["☀️", "🍉", "🔥", "🥗"]
      },
      {
        id: "autumn",
        icons: [{ ch: "🍂", cls: "s-anim-leaf" }],
        label: { uk: "Осінь", en: "Autumn", pl: "Jesień" },
        subTag: { uk: "🍁 Затишна осінь", en: "🍁 Cozy Autumn", pl: "🍁 Przytulna jesień" },
        prompt: {
          uk: "Затишна осіння страва з гарбуза, грибів або яблук",
          en: "Cozy autumn recipe with pumpkin, mushrooms, or apples",
          pl: "Jesienne danie z dyni, grzybów lub jabłek"
        },
        bg: "linear-gradient(155deg, #6d2e18 0%, #c66927 52%, #f5d8b5 100%)",
        glyphs: ["🍂", "🎃", "🍄", "🍁"]
      },
      {
        id: "romantic",
        icons: [{ ch: "💖", cls: "s-anim-heart" }],
        label: { uk: "Романтична вечеря", en: "Romantic Dinner", pl: "Romantyczna kolacja" },
        subTag: { uk: "💖 Для двох", en: "💖 For Two", pl: "💖 Dla dwojga" },
        prompt: {
          uk: "Вишукана вечеря на двох",
          en: "Elegant romantic dinner for two",
          pl: "Wyjątkowa romantyczna kolacja dla dwojga"
        },
        bg: "linear-gradient(155deg, #6b1d3f 0%, #c24b75 50%, #fde2ec 100%)",
        glyphs: ["💖", "🕯️", "🍷", "🌹"]
      }
    ];

    let selectedSeasonalThemeId = "";
    try { selectedSeasonalThemeId = localStorage.getItem("ijlab_seasonal_theme") || ""; } catch (e) {}

    const ANIM_THEMES = [
      { bg: "linear-gradient(135deg, #fbf8f3 0%, #f7efe2 50%, #fbf6ee 100%)", glyphs: ["🍳", "🌿", "🍅", "✨"] },
      { bg: "linear-gradient(135deg, #fff9f2 0%, #fcefe1 50%, #fff7ed 100%)", glyphs: ["🍟", "🧄", "🥕", "🔥"] },
      { bg: "linear-gradient(135deg, #f6fbf7 0%, #e9f5ec 50%, #f4faf5 100%)", glyphs: ["🥗", "🥑", "🍋", "🌿"] }
    ];
    let animThemeIdx = 0;

    function _applyThemeBodyClass(themeId) {
      SEASONAL_THEMES.forEach(tItem => document.body.classList.remove("theme-" + tItem.id));
      const deco = document.getElementById("ijlab-logo-deco");
      const sub = document.getElementById("ijlab-brand-sub");
      const lang = I18N[currentLang] ? currentLang : "uk";
      if (themeId) {
        document.body.classList.add("theme-" + themeId);
        const th = SEASONAL_THEMES.find(x => x.id === themeId);
        if (deco) deco.innerHTML = SEASONAL_LOGO_DECO[themeId] || "";
        if (sub && th && th.subTag) sub.textContent = th.subTag[lang] || th.subTag.uk;
      } else {
        if (deco) deco.innerHTML = "";
        if (sub) sub.textContent = "AI Chef";
      }
    }

    function applyThemeVisuals(bg, glyphsList, themeId) {
      document.body.classList.add("anim-theme-active");
      _applyThemeBodyClass(themeId || "");
      document.body.style.backgroundImage = bg;
      const layer = document.getElementById("ijlab-anim-layer");
      if (layer && Array.isArray(glyphsList) && glyphsList.length) {
        const glyphs = layer.querySelectorAll(".anim-glyph");
        glyphs.forEach((el, i) => {
          el.textContent = glyphsList[i % glyphsList.length];
        });
      }
    }

    function applyAnimatedCulinaryTheme() {
      if (selectedSeasonalThemeId) {
        const activeTheme = SEASONAL_THEMES.find(x => x.id === selectedSeasonalThemeId);
        if (activeTheme) {
          applyThemeVisuals(activeTheme.bg, activeTheme.glyphs, activeTheme.id);
          return;
        }
      }
      const theme = ANIM_THEMES[animThemeIdx % ANIM_THEMES.length];
      applyThemeVisuals(theme.bg, theme.glyphs, "");
      animThemeIdx += 1;
    }

    function renderSeasonalThemesBar() {
      const strip = document.getElementById("seasonal-themes-strip");
      if (!strip) return;
      const lang = I18N[currentLang] ? currentLang : "uk";
      const resetLbl = lang === "en" ? "Classic" : (lang === "pl" ? "Klasyczny" : "Звичайна");
      const chips = SEASONAL_THEMES.map(item => {
        const isActive = selectedSeasonalThemeId === item.id;
        const iconsHtml = item.icons
          .map(ic => `<span class="s-ico ${ic.cls}" aria-hidden="true">${ic.ch}</span>`)
          .join("");
        const title = (item.label && (item.label[lang] || item.label.uk)) || "";
        return `<button type="button" class="season-chip${isActive ? " active" : ""}" onclick="selectSeasonalTheme('${item.id}')">${iconsHtml}<span>${esc(title)}</span></button>`;
      }).join("");
      const resetChip = selectedSeasonalThemeId
        ? `<button type="button" class="season-chip reset-chip" onclick="selectSeasonalTheme('')">✕ ${esc(resetLbl)}</button>`
        : "";
      strip.innerHTML = chips + resetChip;
    }

    function selectSeasonalTheme(themeId) {
      const lang = I18N[currentLang] ? currentLang : "uk";
      if (!themeId) {
        selectedSeasonalThemeId = "";
        try { localStorage.removeItem("ijlab_seasonal_theme"); } catch (e) {}
        renderSeasonalThemesBar();
        applyAnimatedCulinaryTheme();
        return;
      }
      const item = SEASONAL_THEMES.find(x => x.id === themeId);
      if (!item) return;
      selectedSeasonalThemeId = item.id;
      try { localStorage.setItem("ijlab_seasonal_theme", item.id); } catch (e) {}
      renderSeasonalThemesBar();
      applyThemeVisuals(item.bg, item.glyphs, item.id);
      const inp = document.getElementById("inp-recipe-prompt");
      if (inp) {
        inp.value = (item.prompt && (item.prompt[lang] || item.prompt.uk)) || "";
        switchTab("recipes");
      }
    }

    renderSeasonalThemesBar();
    applyAnimatedCulinaryTheme();
    setInterval(applyAnimatedCulinaryTheme, 18000);

    async function deleteSelectedCollectionInApp() {
      const col = (lastCollections || []).find(c => String(c.name || "").toLowerCase() === selectedCollectionFilter.toLowerCase());
      if (!col) return;
      const data = await callApi("/api/collections/delete", "POST", { id: col.id });
      if (data && data.ok) {
        selectedCollectionFilter = "ALL";
        refreshAccount();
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
      if (ctx.userToken) headers["X-User-Token"] = ctx.userToken;
      if (ctx.uid) headers["X-Telegram-User-Id"] = String(ctx.uid);
      if (ctx.gid) headers["X-Guest-Id"] = ctx.gid;
      if (ctx.urlHash) headers["X-Telegram-Hash"] = ctx.urlHash;

      let fullUrl = url;
      if (method === "GET") {
        const q = [];
        if (ctx.initData) q.push("initData=" + encodeURIComponent(ctx.initData));
        if (ctx.userToken) q.push("t=" + encodeURIComponent(ctx.userToken));
        if (ctx.uid) q.push("uid=" + encodeURIComponent(String(ctx.uid)));
        if (ctx.gid) q.push("gid=" + encodeURIComponent(ctx.gid));
        if (q.length) fullUrl += (url.includes("?") ? "&" : "?") + q.join("&");
      }

      const opts = { method, headers, cache: "no-store" };
      if (method !== "GET") {
        opts.body = JSON.stringify({
          ...(payload || {}),
          initData: ctx.initData || undefined,
          userToken: ctx.userToken || undefined,
          uid: ctx.uid || undefined,
          gid: ctx.gid || undefined,
          first_name: ctx.firstName || undefined,
          language_code: ctx.langCode || undefined,
          urlHash: ctx.urlHash || undefined
        });
      }

      const resp = await fetch(fullUrl, opts);
      return await resp.json();
    }

    let refreshSeq = 0;

    let authRetryCount = 0;

    let _refreshPromise = null;
    let _lastRefreshTs = 0;
    async function refreshAccount(force = false) {
      const now = Date.now();
      if (_refreshPromise) return _refreshPromise;
      if (!force && lastUser && (now - _lastRefreshTs) < 2500) return;
      _refreshPromise = _refreshAccountImpl().finally(() => {
        _lastRefreshTs = Date.now();
        _refreshPromise = null;
      });
      return _refreshPromise;
    }

    async function _refreshAccountImpl() {
      const reqSeq = ++refreshSeq;
      const reqCtx = getAuthContext();
      if (!reqCtx.initData && !reqCtx.userToken && !reqCtx.uid && authRetryCount < 2) {
        authRetryCount += 1;
        setTimeout(refreshAccount, 180);
        return;
      }
      try {
        const data = await callApi("/api/user/profile", "GET", null);
        if (reqSeq !== refreshSeq) return;
        const liveCtx = getAuthContext();
        if (liveCtx.uid && data && data.user && Number(data.user.telegram_id) !== Number(liveCtx.uid)) {
          return;
        }
        if (reqCtx.uid && liveCtx.uid && Number(reqCtx.uid) !== Number(liveCtx.uid)) {
          return;
        }
        if (data && data.ok && data.user) {
          authRetryCount = 0;
          if (data.signed_token) {
            _savePersistentAuth(Number(data.user.telegram_id || 0), String(data.signed_token), "");
            try {
              const curUrl = new URL(window.location.href);
              if (curUrl.searchParams.has("t")) {
                curUrl.searchParams.delete("t");
                window.history.replaceState({}, "", curUrl.toString());
              }
            } catch (e) {}
          } else if (data.user.telegram_id) {
            _savePersistentAuth(Number(data.user.telegram_id), "", "");
          }
          renderProfile(data.user, data.city_stores, data.recipes, data.collections, data.quota);
          const chosenRec = data.active_recipe || (data.recipes && data.recipes[0]) || null;
          if (chosenRec) {
            if (!activeRecipe || activeRecipe.recipe_uid !== chosenRec.recipe_uid) {
              cookingMode = "standard";
              displayServings = Number(chosenRec.servings || 2);
            }
            renderSingleActiveRecipe(chosenRec);
          } else {
            renderSingleActiveRecipe(null);
          }
          if (data.airfryers) renderAirfryersList(data.airfryers);
        } else {
          const errMsg = (data && data.error) || "Відкрийте Mini App через кнопку в чаті Telegram";
          setTxt("status-text", errMsg);
          setTxt("active-recipe-container", errMsg);
          setTxt("collections-feed", errMsg);
          setTxt("airfryers-feed", errMsg);
        }
      } catch (e) {
        const netErr = "Помилка з'єднання із сервером. Оновіть сторінку.";
        setTxt("status-text", netErr);
        setTxt("active-recipe-container", netErr);
      }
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
          renderProfile(data.user, data.city_stores, data.recipes, data.collections, data.quota);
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
          const remTxt = (data.quota && !data.quota.is_premium) ? ` (${data.quota.remaining}/${data.quota.limit})` : "";
          if (statusEl) statusEl.textContent = t("generatedStatus") + remTxt;
          if (data.active_recipe) {
            cookingMode = "standard";
            displayServings = Number(data.active_recipe.servings || 2);
            renderSingleActiveRecipe(data.active_recipe);
          }
          refreshAccount();
        } else if (statusEl) {
          statusEl.classList.add("err-text");
          statusEl.textContent = (data && data.error) || "Error";
        }
      } catch (e) {}
    }

    function uploadRecipePhotoInApp(inputEl) {
      if (!inputEl || !inputEl.files || !inputEl.files[0]) return;
      const file = inputEl.files[0];
      const promptInp = document.getElementById("inp-recipe-prompt");
      const statusEl = document.getElementById("recipe-gen-status");
      const noteTxt = promptInp ? promptInp.value.trim() : "";
      if (statusEl) {
        statusEl.classList.remove("err-text");
        statusEl.textContent = t("photoAnalyzingStatus");
      }
      const reader = new FileReader();
      reader.onload = async function (ev) {
        try {
          const dataUrl = String((ev && ev.target && ev.target.result) || "");
          const data = await callApi("/api/recipes/generate", "POST", {
            prompt: noteTxt,
            image_base64: dataUrl,
            image_mime: file.type || "image/jpeg"
          });
          if (data && data.ok) {
            if (promptInp) promptInp.value = "";
            const remTxt = (data.quota && !data.quota.is_premium) ? ` (${data.quota.remaining}/${data.quota.limit})` : "";
            if (statusEl) statusEl.textContent = t("generatedStatus") + remTxt;
            if (data.active_recipe) {
              cookingMode = "standard";
              displayServings = Number(data.active_recipe.servings || 2);
              renderSingleActiveRecipe(data.active_recipe);
            }
            refreshAccount();
          } else if (statusEl) {
            statusEl.classList.add("err-text");
            statusEl.textContent = (data && data.error) || "Error";
          }
        } catch (err) {
          if (statusEl) {
            statusEl.classList.add("err-text");
            statusEl.textContent = "Error";
          }
        } finally {
          inputEl.value = "";
        }
      };
      reader.readAsDataURL(file);
    }

    async function toggleFavoriteInApp(recipeUid) {
      try {
        const data = await callApi("/api/recipes/favorite", "POST", { recipe_uid: recipeUid });
        if (data && data.ok) {
          refreshAccount();
        }
      } catch (e) {}
    }

    async function changeLang(lang) {
      applyTranslations(lang);
      markActiveLang(lang);
      if (lastUser) {
        lastUser.lang = lang;
        renderProfile(lastUser, lastStores, lastRecipes, lastCollections);
        if (activeRecipe) renderSingleActiveRecipe(activeRecipe);
      }
      try {
        const data = await callApi("/api/user/lang", "POST", { lang });
        if (data && data.ok && data.user) {
          renderProfile(data.user, data.city_stores, data.recipes, data.collections, data.quota);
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

    const _stepTimersState = {};
    let _cookSessionTimer = { seconds: 0, remaining: 0, running: false, interval: null };

    function _playTimerAlarm() {
      try {
        const AudioCtx = window.AudioContext || window.webkitAudioContext;
        if (!AudioCtx) return;
        const ctx = new AudioCtx();
        [0, 0.25, 0.5].forEach((offset) => {
          const osc = ctx.createOscillator();
          const gain = ctx.createGain();
          osc.type = "sine";
          osc.frequency.setValueAtTime(880, ctx.currentTime + offset);
          gain.gain.setValueAtTime(0.18, ctx.currentTime + offset);
          gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + offset + 0.2);
          osc.connect(gain);
          gain.connect(ctx.destination);
          osc.start(ctx.currentTime + offset);
          osc.stop(ctx.currentTime + offset + 0.2);
        });
      } catch (e) {}
      try {
        if (tg && tg.HapticFeedback && tg.HapticFeedback.notificationOccurred) {
          tg.HapticFeedback.notificationOccurred("success");
        }
      } catch (e) {}
    }

    function _fmtMmSs(sec) {
      const s = Math.max(0, Number(sec || 0));
      const mm = String(Math.floor(s / 60)).padStart(2, "0");
      const ss = String(s % 60).padStart(2, "0");
      return `${mm}:${ss}`;
    }

    function _extractMinutesList(text) {
      const out = [];
      const reTime = /(\\d+)(?:\\s*[–-]\\s*(\\d+))?\\s*(?:хв|мин|min)/gi;
      let m;
      while ((m = reTime.exec(String(text || ""))) !== null) {
        const val = parseInt(m[2] || m[1], 10);
        if (val >= 1 && val <= 240 && !out.includes(val)) out.push(val);
      }
      return out.slice(0, 3);
    }

    function _syncServerTimerStart(timerKey, seconds, label) {
      try {
        callApi("/api/timer/start", "POST", {
          timer_key: String(timerKey || "cook_session"),
          seconds: Math.max(5, Math.round(Number(seconds || 0))),
          label: String(label || "").slice(0, 120)
        }).then((res) => {
          if (res && res.ok) {
            const box = document.getElementById("ijlab-timer-tg-hint");
            if (box) {
              box.textContent = currentLang === "en" ? "🔔 Notification will arrive in Telegram" : "🔔 Сповіщення прийде в Telegram";
              box.style.display = "block";
            }
          }
        }).catch(() => {});
      } catch (e) {}
    }

    function _syncServerTimerCancel(timerKey) {
      try {
        callApi("/api/timer/cancel", "POST", {
          timer_key: String(timerKey || "")
        }).catch(() => {});
      } catch (e) {}
    }

    function toggleStepTimer(key, minutes) {
      if (!_stepTimersState[key]) {
        _stepTimersState[key] = { total: minutes * 60, remaining: minutes * 60, running: false, interval: null };
      }
      const st = _stepTimersState[key];
      if (st.running) {
        clearInterval(st.interval);
        st.interval = null;
        st.running = false;
        _syncServerTimerCancel(key);
        updateWowTimerDom();
        return;
      }
      if (st.remaining <= 0) st.remaining = st.total;
      st.running = true;
      const lbl = activeRecipe && activeRecipe.title ? activeRecipe.title : "";
      _syncServerTimerStart(key, st.remaining, lbl);
      st.interval = setInterval(() => {
        st.remaining -= 1;
        if (st.remaining <= 0) {
          st.remaining = 0;
          clearInterval(st.interval);
          st.interval = null;
          st.running = false;
          _playTimerAlarm();
        }
        updateWowTimerDom();
      }, 1000);
      updateWowTimerDom();
    }

    function resetStepTimer(key, minutes) {
      const st = _stepTimersState[key];
      if (st && st.interval) clearInterval(st.interval);
      _stepTimersState[key] = { total: minutes * 60, remaining: minutes * 60, running: false, interval: null };
      _syncServerTimerCancel(key);
      updateWowTimerDom();
    }

    function setCookSessionMinutes(mins) {
      if (_cookSessionTimer.interval) clearInterval(_cookSessionTimer.interval);
      _cookSessionTimer = { seconds: mins * 60, remaining: mins * 60, running: false, interval: null };
      _syncServerTimerCancel("cook_session");
      updateWowTimerDom();
    }

    function toggleCookSessionTimer() {
      const defaultSec = (_cookSessionTimer.seconds > 0) ? _cookSessionTimer.seconds : 10 * 60;
      if (!_cookSessionTimer.seconds) {
        _cookSessionTimer.seconds = defaultSec;
        _cookSessionTimer.remaining = defaultSec;
      }
      if (_cookSessionTimer.running) {
        clearInterval(_cookSessionTimer.interval);
        _cookSessionTimer.interval = null;
        _cookSessionTimer.running = false;
        _syncServerTimerCancel("cook_session");
        updateWowTimerDom();
        return;
      }
      if (_cookSessionTimer.remaining <= 0) _cookSessionTimer.remaining = _cookSessionTimer.seconds;
      _cookSessionTimer.running = true;
      const lbl = activeRecipe && activeRecipe.title ? activeRecipe.title : "";
      _syncServerTimerStart("cook_session", _cookSessionTimer.remaining, lbl);
      _cookSessionTimer.interval = setInterval(() => {
        _cookSessionTimer.remaining -= 1;
        if (_cookSessionTimer.remaining <= 0) {
          _cookSessionTimer.remaining = 0;
          clearInterval(_cookSessionTimer.interval);
          _cookSessionTimer.interval = null;
          _cookSessionTimer.running = false;
          _playTimerAlarm();
        }
        updateWowTimerDom();
      }, 1000);
      updateWowTimerDom();
    }

    function resetCookSessionTimer() {
      if (_cookSessionTimer.interval) clearInterval(_cookSessionTimer.interval);
      const sec = _cookSessionTimer.seconds || (10 * 60);
      _cookSessionTimer = { seconds: sec, remaining: sec, running: false, interval: null };
      _syncServerTimerCancel("cook_session");
      updateWowTimerDom();
    }

    function updateWowTimerDom() {
      const sessionBox = document.getElementById("ijlab-cook-session-timer");
      if (sessionBox && activeRecipe) {
        const curSec = _cookSessionTimer.seconds ? _cookSessionTimer.remaining : (10 * 60);
        const startLbl = currentLang === "en" ? "Start" : "Старт";
        const pauseLbl = currentLang === "en" ? "Pause" : "Пауза";
        const resetLbl = currentLang === "en" ? "Reset" : "Скинути";
        const tLbl = currentLang === "en" ? "Timer" : "Таймер";
        sessionBox.innerHTML = `
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;padding:10px 12px;margin-bottom:10px;border-radius:12px;border:1px solid #e6dac8;background:#fffdf9;">
            <div><strong>⏱ ${esc(tLbl)}:</strong> <span style="font-weight:800;font-size:15px;">${_fmtMmSs(curSec)}</span><div id="ijlab-timer-tg-hint" style="display:none;font-size:11px;color:#2e7d32;margin-top:2px;"></div></div>
            <div style="display:flex;gap:6px;flex-wrap:wrap;">
              <button type="button" class="action" style="padding:6px 10px;font-size:12px;" onclick="setCookSessionMinutes(3)">3 ${currentLang === "en" ? "m" : "хв"}</button>
              <button type="button" class="action" style="padding:6px 10px;font-size:12px;" onclick="setCookSessionMinutes(10)">10 ${currentLang === "en" ? "m" : "хв"}</button>
              <button type="button" class="action" style="padding:6px 10px;font-size:12px;" onclick="setCookSessionMinutes(15)">15 ${currentLang === "en" ? "m" : "хв"}</button>
              <button type="button" class="action" style="padding:6px 10px;font-size:12px;" onclick="toggleCookSessionTimer()">${_cookSessionTimer.running ? pauseLbl : startLbl}</button>
              <button type="button" class="action sec" style="padding:6px 10px;font-size:12px;" onclick="resetCookSessionTimer()">${resetLbl}</button>
            </div>
          </div>
        `;
      }

      const listEl = document.getElementById("recipe-steps-list-container");
      if (!listEl || !activeRecipe) return;
      const stepsArr = (cookingMode === "airfryer" && activeRecipe.airfryer_steps && activeRecipe.airfryer_steps.length)
        ? activeRecipe.airfryer_steps
        : (activeRecipe.steps || []);
      const cards = listEl.querySelectorAll(".step-card-box");
      cards.forEach((card, idx) => {
        const rawStep = stepsArr[idx] || "";
        const minsList = _extractMinutesList(rawStep);
        let badgeWrap = card.querySelector(".step-timer-controls");
        if (!minsList.length) {
          if (badgeWrap) badgeWrap.remove();
          return;
        }
        if (!badgeWrap) {
          badgeWrap = document.createElement("div");
          badgeWrap.className = "step-timer-controls";
          badgeWrap.style.cssText = "margin-top:6px;display:flex;align-items:center;gap:6px;flex-wrap:wrap;";
          const rightCol = card.lastElementChild || card;
          rightCol.appendChild(badgeWrap);
        }
        const m = minsList[0];
        const key = `${activeRecipe.recipe_uid || "r"}_${cookingMode}_${idx}_${m}`;
        const st = _stepTimersState[key];
        const rem = st ? st.remaining : m * 60;
        const isRun = Boolean(st && st.running);
        const startLbl = currentLang === "en" ? `⏱ ${m}m` : `⏱ ${m} хв`;
        const pauseLbl = "⏸";
        const resetLbl = "↺";
        badgeWrap.innerHTML = `
          <span style="font-weight:700;font-size:12px;">${_fmtMmSs(rem)}</span>
          <button type="button" class="action" style="padding:4px 9px;font-size:12px;" onclick="toggleStepTimer('${key}', ${m})">${isRun ? pauseLbl : startLbl}</button>
          <button type="button" class="action sec" style="padding:4px 8px;font-size:12px;" onclick="resetStepTimer('${key}', ${m})">${resetLbl}</button>
        `;
      });
    }

    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") {
        getAuthContext();
        refreshAccount(false);
      }
    });
    window.addEventListener("focus", () => {
      getAuthContext();
      refreshAccount(false);
    });
    window.addEventListener("pageshow", () => {
      getAuthContext();
      refreshAccount(false);
    });

    loadCustomEmojiPack();
    refreshAccount(true);
    setTimeout(() => { if (!lastUser) refreshAccount(true); }, 1400);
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
    rendered_html = (
        MINI_APP_HTML
        .replace("__DEV_USERNAME__", html_lib.escape(DEVELOPER_USERNAME))
        .replace("__DEV_EMAIL__", html_lib.escape(SUPPORT_EMAIL))
    )
    return Response(rendered_html, mimetype="text/html; charset=utf-8")


def get_user_recipes_list(telegram_id: int) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM recipes WHERE telegram_id = ? ORDER BY id DESC LIMIT 500",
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
            "chef_tip": nut.get("chef_tip", ""),
            "airfryer_tip": nut.get("airfryer_tip", ""),
            "airfryer_steps": nut.get("airfryer_steps", []),
            "is_favorite": bool(r["is_favorite"]),
            "collection_name": r["collection_name"] or "",
        })
    return result


def set_active_recipe_for_user(telegram_id: int, recipe_uid: str) -> None:
    clean_uid = str(recipe_uid or "").strip()
    if not clean_uid:
        update_user_fields(telegram_id, active_recipe_uid="")
        return
    rec = get_recipe_by_uid(clean_uid, telegram_id=int(telegram_id))
    if rec:
        update_user_fields(telegram_id, active_recipe_uid=clean_uid)


def get_active_recipe_for_user(telegram_id: int) -> Optional[Dict[str, Any]]:
    user = get_or_create_user(telegram_id)
    active_uid = str(user.get("active_recipe_uid") or "").strip()
    all_recs = get_user_recipes_list(telegram_id)
    if not all_recs:
        return None
    if active_uid:
        matched = next((r for r in all_recs if r.get("recipe_uid") == active_uid), None)
        if matched:
            return matched
    return all_recs[0]


_CUSTOM_EMOJI_PACK_CACHE: Dict[str, Any] = {"ts": 0.0, "map": {}}
_CUSTOM_EMOJI_BYTES_CACHE: Dict[str, Tuple[bytes, str]] = {}
_CUSTOM_EMOJI_LOCK = threading.Lock()


def _emoji_to_hex_key(emo: str) -> str:
    clean = str(emo or "").replace("\ufe0f", "").strip()
    if not clean:
        return ""
    return "-".join(f"{ord(ch):x}" for ch in clean)


DEFAULT_FOOD_EMOJI_PACKS = (
    "NutritionFood",
    "DeliciousFoodEmoji",
    "FoodPremStik_by_TgEmodziBot",
    "BakingSodaHanami07",
    "Nutritionist_by_EmojicBot",
)


def _configured_emoji_packs() -> List[str]:
    raw = (os.getenv("EMOJI_PACK_NAMES") or "").strip()
    if not raw:
        return list(DEFAULT_FOOD_EMOJI_PACKS)
    parsed = [p.strip() for p in raw.split(",") if p.strip()]
    return parsed or list(DEFAULT_FOOD_EMOJI_PACKS)


def get_nutrition_emoji_pack_map(pack_names: Optional[Any] = None) -> Dict[str, str]:
    now = time.time()
    with _CUSTOM_EMOJI_LOCK:
        cached_map = _CUSTOM_EMOJI_PACK_CACHE.get("map") or {}
        if cached_map and (now - float(_CUSTOM_EMOJI_PACK_CACHE.get("ts") or 0.0)) < 86400:
            return cached_map
    if isinstance(pack_names, str):
        names = [p.strip() for p in pack_names.split(",") if p.strip()]
    elif pack_names:
        names = [str(p).strip() for p in pack_names if str(p).strip()]
    else:
        names = _configured_emoji_packs()

    new_map: Dict[str, str] = {}
    loaded_packs: List[str] = []
    for pname in names:
        try:
            ss = bot.get_sticker_set(pname)
            added = 0
            for st in (getattr(ss, "stickers", None) or []):
                emo = (getattr(st, "emoji", None) or "").strip()
                if not emo:
                    continue
                hk = _emoji_to_hex_key(emo)
                if not hk or hk in new_map:
                    continue
                is_anim = bool(getattr(st, "is_animated", False))
                is_vid = bool(getattr(st, "is_video", False))
                fid = None
                if not is_anim and not is_vid:
                    fid = getattr(st, "file_id", None)
                else:
                    thumb = getattr(st, "thumbnail", None) or getattr(st, "thumb", None)
                    if thumb:
                        fid = getattr(thumb, "file_id", None)
                if fid:
                    new_map[hk] = str(fid)
                    added += 1
            if added or getattr(ss, "stickers", None):
                loaded_packs.append(pname)
                print(f"[EMOJI_PACK] loaded={pname} added={added} total={len(new_map)}")
        except Exception as exc:
            logger.warning("Failed to load sticker set %s: %s", pname, exc)
            print(f"[EMOJI_PACK_WARN] pack={pname} err={exc}")

    if new_map:
        with _CUSTOM_EMOJI_LOCK:
            _CUSTOM_EMOJI_PACK_CACHE["ts"] = time.time()
            _CUSTOM_EMOJI_PACK_CACHE["map"] = new_map
            _CUSTOM_EMOJI_PACK_CACHE["packs"] = loaded_packs
        return new_map
    return _CUSTOM_EMOJI_PACK_CACHE.get("map") or {}


@app.route("/api/emoji_pack", methods=["GET"])
def api_emoji_pack():
    pack_map = get_nutrition_emoji_pack_map()
    with _CUSTOM_EMOJI_LOCK:
        loaded_packs = list(_CUSTOM_EMOJI_PACK_CACHE.get("packs") or [])
    resp = jsonify({
        "ok": True,
        "pack": loaded_packs[0] if loaded_packs else "NutritionFood",
        "packs": loaded_packs,
        "count": len(pack_map),
        "map": {hk: f"/api/emoji_icon/{hk}" for hk in pack_map},
    })
    resp.headers["Cache-Control"] = "public, max-age=3600"
    return resp


@app.route("/api/emoji_icon/<hex_key>", methods=["GET"])
def api_emoji_icon(hex_key: str):
    if not re.fullmatch(r"[0-9a-f\-]{1,40}", hex_key or ""):
        return Response(status=404)
    cached = _CUSTOM_EMOJI_BYTES_CACHE.get(hex_key)
    if not cached:
        pack_map = get_nutrition_emoji_pack_map()
        fid = pack_map.get(hex_key)
        if not fid:
            return Response(status=404)
        try:
            finfo = bot.get_file(fid)
            raw_bytes = bot.download_file(finfo.file_path)
            fpath = str(getattr(finfo, "file_path", "") or "").lower()
            if fpath.endswith(".png"):
                mime = "image/png"
            elif fpath.endswith(".jpg") or fpath.endswith(".jpeg"):
                mime = "image/jpeg"
            else:
                mime = "image/webp"
            cached = (raw_bytes, mime)
            if len(_CUSTOM_EMOJI_BYTES_CACHE) > 150:
                _CUSTOM_EMOJI_BYTES_CACHE.clear()
            _CUSTOM_EMOJI_BYTES_CACHE[hex_key] = cached
        except Exception as exc:
            logger.warning("Failed to download emoji icon %s: %s", hex_key, exc)
            return Response(status=404)
    return Response(cached[0], mimetype=cached[1], headers={"Cache-Control": "public, max-age=604800"})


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
    image_b64 = str(body.get("image_base64") or "").strip()
    image_mime = str(body.get("image_mime") or "image/jpeg").strip()
    if not prompt and not image_b64:
        return jsonify({"ok": False, "error": "Enter a dish, URL, or attach an image"}), 400
    if image_b64 and not user_has_premium(user):
        feat = {"uk": "Рецепт по фото", "en": "Photo-to-Recipe", "pl": "Przepis ze zdjęcia"}.get(user["lang"], "Photo-to-Recipe")
        clean_prem_err = re.sub(r"<[^>]+>", "", format_premium_required_msg(user["lang"], feat))
        return jsonify({"ok": False, "error": clean_prem_err, "premium_required": True}), 403

    allowed, quota_info = consume_weekly_generation(user)
    if not allowed:
        clean_err = re.sub(r"<[^>]+>", "", format_quota_reminder_html(quota_info, user["lang"], exhausted=True))
        return jsonify({"ok": False, "error": clean_err, "quota": quota_info, "premium_required": True}), 429

    try:
        if image_b64:
            if "," in image_b64:
                image_b64 = image_b64.split(",", 1)[1]
            img_raw = base64.b64decode(image_b64)
            rec = analyze_image_recipe_structured(
                image_bytes=img_raw,
                mime_type=image_mime,
                caption_text=prompt,
                lang=user["lang"],
                active_af=get_active_airfryer(user["telegram_id"]),
            )
        else:
            rec = generate_recipe_structured(prompt, lang=user["lang"], active_af=get_active_airfryer(user["telegram_id"]))
    except Exception as exc:
        if not quota_info.get("is_premium"):
            update_user_fields(user["telegram_id"], weekly_recipes_used=max(0, int(quota_info["used"]) - 1))
        clean_err = re.sub(r"<[^>]+>", "", format_generation_error(exc, user["lang"]))
        return jsonify({"ok": False, "error": clean_err}), 502

    uid = save_recipe_for_user(user["telegram_id"], rec, is_favorite=0)
    set_active_recipe_for_user(user["telegram_id"], uid)
    return jsonify({
        "ok": True,
        "recipe_uid": uid,
        "recipe": rec,
        "active_recipe": get_active_recipe_for_user(user["telegram_id"]),
        "quota": quota_info,
    })


@app.route("/api/recipes/cooking_mode", methods=["POST"])
def api_recipe_cooking_mode():
    """Перемикає режим приготування рецепта в Mini App: 'standard' або 'airfryer'."""
    user, err = extract_authed_user()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    recipe_uid = str(body.get("recipe_uid") or "").strip()
    mode = str(body.get("mode") or "standard").strip().lower()
    recipe = get_recipe_by_uid(recipe_uid, telegram_id=user["telegram_id"])
    if not recipe:
        return jsonify({"ok": False, "error": "Recipe not found"}), 404

    if mode != "airfryer":
        return jsonify({
            "ok": True,
            "mode": "standard",
            "steps": recipe.get("steps", []),
        })

    if not user_has_premium(user):
        return jsonify({
            "ok": False,
            "error": re.sub(r"<[^>]+>", "", format_premium_required_msg(user["lang"], "Аерогриль")),
            "premium_required": True,
        }), 403

    af_steps = recipe.get("airfryer_steps") or []
    af_tip = recipe.get("airfryer_tip") or ""

    if not af_steps:
        active_af = get_active_airfryer(user["telegram_id"])
        try:
            adapted_html = adapt_recipe_for_airfryer(recipe, active_af, lang=user["lang"])
            clean_lines = [
                re.sub(r"<[^>]+>", "", ln).lstrip("•- ").strip()
                for ln in adapted_html.splitlines()
                if ln.strip()
            ]
            af_steps = clean_lines if clean_lines else recipe.get("steps", [])
            if not af_tip:
                af_tip = clean_lines[0] if clean_lines else ""
            update_recipe_airfryer_steps(recipe_uid, af_steps, af_tip=af_tip)
        except Exception:
            af_steps = recipe.get("steps", [])

    return jsonify({
        "ok": True,
        "mode": "airfryer",
        "steps": af_steps,
        "airfryer_tip": af_tip,
    })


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
    if recipe_uid in RECIPE_CACHE:
        RECIPE_CACHE[recipe_uid]["is_favorite"] = bool(new_val)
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
    return jsonify({
        "ok": True,
        "collections": get_user_collections(user["telegram_id"], lang=user["lang"]),
        "recipes": get_user_recipes_list(user["telegram_id"]),
    })


@app.route("/api/recipes/select_active", methods=["POST"])
def api_select_active_recipe():
    user, err = extract_authed_user()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    recipe_uid = str(body.get("recipe_uid") or "").strip()
    if not recipe_uid:
        return jsonify({"ok": False, "error": "Missing recipe_uid"}), 400
    set_active_recipe_for_user(user["telegram_id"], recipe_uid)
    return jsonify({
        "ok": True,
        "active_recipe": get_active_recipe_for_user(user["telegram_id"]),
    })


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
        action = str(body.get("action") or "add").strip().lower()
        af_id = int(body.get("id") or 0) or None
        if action == "activate" and af_id:
            set_active_airfryer(uid, af_id)
        elif action == "delete" and af_id:
            delete_user_airfryer(uid, af_id)
        elif action == "update" and af_id:
            model_name = str(body.get("model_name") or "").strip()
            vol = float(body.get("volume_l") or 5.0)
            pwr = int(body.get("power_w") or 1700)
            add_or_update_airfryer(uid, model_name, vol, pwr, af_id=af_id)
        else:
            model_name = str(body.get("model_name") or "").strip()
            vol = float(body.get("volume_l") or 5.0)
            pwr = int(body.get("power_w") or 1700)
            if model_name:
                add_or_update_airfryer(uid, model_name, vol, pwr, af_id=None)
    return jsonify({"ok": True, "airfryers": get_user_airfryers(uid)})


def _user_payload(user: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "telegram_id": user["telegram_id"],
        "name": user["display_name"],
        "custom_name": user.get("custom_name") or "",
        "tg_first_name": user.get("tg_first_name") or "",
        "city": user["city"],
        "lang": user["lang"],
        "is_premium": user["is_premium"],
        "is_admin": user["is_admin"],
        "plan_label": user["plan_label"],
        "premium_until_iso": user["premium_until_iso"],
    }


@app.route("/api/user/profile", methods=["GET", "POST"])
def api_user_profile():
    user, err = extract_authed_user()
    if err:
        return err

    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        updates: Dict[str, Any] = {}
        if "name" in body and str(body["name"]).strip():
            updates["custom_name"] = str(body["name"]).strip()[:60]
        if "city" in body and str(body["city"]).strip():
            updates["city"] = str(body["city"]).strip()[:80]
        if "lang" in body and str(body["lang"]).strip():
            updates["lang"] = normalize_lang(str(body["lang"]))
        user = update_user_fields(user["telegram_id"], **updates)

    quota_obj = get_user_weekly_quota(user)
    return jsonify({
        "ok": True,
        "user": _user_payload(user),
        "signed_token": make_signed_user_token(user["telegram_id"]),
        "personal_webapp_url": build_user_webapp_url(user["telegram_id"]),
        "quota": quota_obj,
        "city_stores": build_city_stores(user["city"], lang=user["lang"]),
        "active_recipe": get_active_recipe_for_user(user["telegram_id"]),
        "recipes": get_user_recipes_list(user["telegram_id"]),
        "collections": get_user_collections(user["telegram_id"], lang=user["lang"]),
        "airfryers": get_user_airfryers(user["telegram_id"]),
    })


@app.route("/api/user/lang", methods=["POST"])
def api_user_lang():
    user, err = extract_authed_user()
    if err:
        return err

    body = request.get_json(silent=True) or {}
    lang = normalize_lang(str(body.get("lang") or DEFAULT_LANG))
    updated = update_user_fields(user["telegram_id"], lang=lang)
    try:
        bot.send_message(
            updated["telegram_id"],
            _pick_lang({
                "en": f"🌐 Language synced from Mini App: <b>{LANG_LABELS['en']}</b>",
                "uk": f"🌐 Мову синхронізовано з Mini App: <b>{LANG_LABELS['uk']}</b>",
            }, lang),
            reply_markup=main_menu_keyboard(lang, updated["telegram_id"]),
        )
    except Exception:
        pass
    return jsonify({
        "ok": True,
        "user": _user_payload(updated),
        "quota": get_user_weekly_quota(updated),
        "city_stores": build_city_stores(updated["city"], lang=updated["lang"]),
        "active_recipe": get_active_recipe_for_user(updated["telegram_id"]),
        "recipes": get_user_recipes_list(updated["telegram_id"]),
        "collections": get_user_collections(updated["telegram_id"], lang=updated["lang"]),
    })


@app.route("/api/premium/invoice", methods=["POST"])
def api_premium_invoice():
    user, err = extract_authed_user()
    if err:
        return err

    body = request.get_json(silent=True) or {}
    plan = str(body.get("plan") or "30").strip()
    if plan == "365":
        days, stars = 365, PRICE_365_DAYS_STARS
    else:
        days, stars = 30, PRICE_30_DAYS_STARS

    try:
        send_stars_invoice(user["telegram_id"], user["telegram_id"], days, stars, user["lang"])
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Failed to send invoice: {exc}"}), 500

    return jsonify({"ok": True, "days": days, "stars": stars})


@app.route("/api/feedback", methods=["POST"])
def api_feedback():
    user, err = extract_authed_user()
    if err:
        return err

    body = request.get_json(silent=True) or {}
    category = str(body.get("category") or "idea").strip().lower()
    message_txt = str(body.get("message") or "").strip()

    if len(message_txt) < 3:
        return jsonify({"ok": False, "error": "Повідомлення занадто коротке"}), 400

    cat_labels = {
        "idea": "💡 Нова ідея",
        "bug": "🐞 Повідомлення про помилку",
        "other": "💬 Питання / Звернення",
    }
    cat_title = cat_labels.get(category, "📩 Звернення")

    uid = int(user["telegram_id"])
    disp_name = html_lib.escape(str(user.get("display_name") or f"User {uid}"))
    city_str = html_lib.escape(str(user.get("city") or "—"))
    plan_str = html_lib.escape(str(user.get("plan_label") or "Basic"))
    safe_msg = html_lib.escape(message_txt[:1500])

    admin_msg = (
        f"<b>{cat_title} — ЇжLab Mini App</b>\n\n"
        f"👤 <b>Користувач:</b> {disp_name} (<code>{uid}</code>)\n"
        f"📍 <b>Місто:</b> {city_str} | <b>Тариф:</b> {plan_str}\n\n"
        f"📝 <b>Текст звернення:</b>\n{safe_msg}"
    )

    recipients = set(ADMIN_IDS)
    raw_admin_chat = (os.getenv("ADMIN_CHAT_ID") or "").strip()
    if raw_admin_chat:
        try:
            recipients.add(int(raw_admin_chat))
        except ValueError:
            pass

    if not recipients:
        return jsonify({"ok": False, "error": "ADMIN_ID not configured on server"}), 500

    sent_any = False
    for chat_id in recipients:
        try:
            bot.send_message(chat_id, admin_msg, parse_mode="HTML")
            sent_any = True
        except Exception:
            pass

    if not sent_any:
        return jsonify({"ok": False, "error": "Could not deliver message to developer"}), 502

    return jsonify({"ok": True})


@app.route("/health", methods=["GET"])
def healthcheck():
    return jsonify({"ok": True, "service": "ijlab", "db_path": DB_PATH})


# ==============================================================================
# Запуск Flask + Telegram Polling
# ==============================================================================

def _init_url_recipe_cache_table() -> None:
    with get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS url_recipe_cache (
                cache_key TEXT PRIMARY KEY,
                recipe_json TEXT NOT NULL,
                created_at INTEGER NOT NULL
            )
            """
        )
        conn.commit()


def _normalize_cache_url(url: str) -> str:
    if not url:
        return ""
    u = url.strip()
    try:
        p = urlparse(u)
        host = (p.netloc or "").lower()
        # Для Instagram/TikTok/Facebook прибираємо трекінгові параметри типу hvrq, gwpx, igsh, fbclid
        if any(sn in host for sn in ("instagram.com", "facebook.com", "tiktok.com")):
            return f"{p.scheme.lower()}://{host}{p.path.rstrip('/')}"
    except Exception:
        pass
    return u.split("#", 1)[0].rstrip("/")


def get_cached_url_recipe(source_url: str, lang: str) -> Optional[Dict[str, Any]]:
    norm_u = _normalize_cache_url(source_url)
    if not norm_u:
        return None
    ckey = hashlib.sha256(f"{norm_u}|{lang}".encode("utf-8")).hexdigest()
    now_ts = int(time.time())
    try:
        _init_url_recipe_cache_table()
        with get_conn() as conn:
            row = conn.execute(
                "SELECT recipe_json, created_at FROM url_recipe_cache WHERE cache_key = ?",
                (ckey,),
            ).fetchone()
            if row and (now_ts - int(row["created_at"] or 0)) < 14 * 86400:
                data = json.loads(row["recipe_json"])
                if isinstance(data, dict) and data.get("title"):
                    return data
    except Exception:
        pass
    return None


def save_cached_url_recipe(source_url: str, lang: str, recipe: Dict[str, Any]) -> None:
    norm_u = _normalize_cache_url(source_url)
    if not norm_u or not recipe:
        return
    ckey = hashlib.sha256(f"{norm_u}|{lang}".encode("utf-8")).hexdigest()
    try:
        _init_url_recipe_cache_table()
        with get_conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO url_recipe_cache (cache_key, recipe_json, created_at) VALUES (?, ?, ?)",
                (ckey, json.dumps(recipe, ensure_ascii=False), int(time.time())),
            )
            conn.commit()
    except Exception:
        pass


def _init_bot_timers_table() -> None:
    with get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS bot_timers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                minutes INTEGER NOT NULL,
                lang TEXT DEFAULT 'uk',
                end_ts INTEGER NOT NULL,
                notified INTEGER DEFAULT 0,
                label TEXT DEFAULT '',
                timer_key TEXT DEFAULT ''
            )
            """
        )
        cols = _get_table_columns(conn, "bot_timers")
        if "label" not in cols:
            conn.execute("ALTER TABLE bot_timers ADD COLUMN label TEXT DEFAULT ''")
        if "timer_key" not in cols:
            conn.execute("ALTER TABLE bot_timers ADD COLUMN timer_key TEXT DEFAULT ''")
        conn.commit()


@bot.callback_query_handler(func=lambda c: c.data and c.data.startswith("af_timer_"))
def handle_af_timer_callback(call: types.CallbackQuery) -> None:
    user = get_or_create_user(call.from_user.id, call.from_user.first_name or "", call.from_user.language_code)
    lang = user["lang"]
    raw_m = call.data.replace("af_timer_", "", 1)
    if not raw_m.isdigit():
        bot.answer_callback_query(call.id)
        return
    mins = max(1, min(240, int(raw_m)))
    end_ts = int(time.time()) + mins * 60
    _init_bot_timers_table()
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO bot_timers (chat_id, minutes, lang, end_ts, notified) VALUES (?, ?, ?, ?, 0)",
            (call.message.chat.id, mins, lang, end_ts),
        )
        conn.commit()
    started_alert = {
        "en": f"⏱ Timer set for {mins} min",
        "pl": f"⏱ Timer ustawiony na {mins} min",
        "uk": f"⏱ Таймер на {mins} хв запущено",
    }[lang]
    started_msg = {
        "en": f"⏱ <b>Timer started for {mins} min.</b> I will notify you when time is up!",
        "pl": f"⏱ <b>Timer uruchomiony na {mins} min.</b> Dam znać, gdy czas minie!",
        "uk": f"⏱ <b>Таймер запущено на {mins} хв.</b> Повідомлю, щойно час завершиться!",
    }[lang]
    bot.answer_callback_query(call.id, started_alert)
    bot.send_message(call.message.chat.id, started_msg)


@app.route("/api/timer/start", methods=["POST"])
def api_timer_start():
    user, err = extract_authed_user()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    try:
        raw_sec = int(body.get("seconds") or 0)
    except Exception:
        raw_sec = 0
    if raw_sec <= 0:
        try:
            raw_sec = int(body.get("minutes") or 0) * 60
        except Exception:
            raw_sec = 0
    if raw_sec <= 0:
        return jsonify({"ok": False, "error": "Invalid duration"}), 400
    secs = max(5, min(240 * 60, raw_sec))
    mins = max(1, (secs + 59) // 60)
    timer_key = str(body.get("timer_key") or "cook_session").strip()[:80]
    label = str(body.get("label") or "").strip()[:120]
    chat_id = int(user["telegram_id"])
    lang = normalize_lang(user.get("lang"))
    end_ts = int(time.time()) + secs
    _init_bot_timers_table()
    with get_conn() as conn:
        if timer_key:
            conn.execute(
                "UPDATE bot_timers SET notified = 1 WHERE chat_id = ? AND timer_key = ? AND notified = 0",
                (chat_id, timer_key),
            )
        cur = conn.execute(
            "INSERT INTO bot_timers (chat_id, minutes, lang, end_ts, notified, label, timer_key) VALUES (?, ?, ?, ?, 0, ?, ?)",
            (chat_id, mins, lang, end_ts, label, timer_key),
        )
        timer_id = cur.lastrowid
        conn.commit()
    return jsonify({"ok": True, "timer_id": timer_id, "end_ts": end_ts, "minutes": mins})


@app.route("/api/timer/cancel", methods=["POST"])
def api_timer_cancel():
    user, err = extract_authed_user()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    timer_key = str(body.get("timer_key") or "").strip()[:80]
    chat_id = int(user["telegram_id"])
    _init_bot_timers_table()
    with get_conn() as conn:
        if timer_key:
            conn.execute(
                "UPDATE bot_timers SET notified = 1 WHERE chat_id = ? AND timer_key = ? AND notified = 0",
                (chat_id, timer_key),
            )
        else:
            conn.execute(
                "UPDATE bot_timers SET notified = 1 WHERE chat_id = ? AND notified = 0",
                (chat_id,),
            )
        conn.commit()
    return jsonify({"ok": True})


def _bot_timers_loop() -> None:
    _init_bot_timers_table()
    while True:
        try:
            now_ts = int(time.time())
            with get_conn() as conn:
                due = conn.execute(
                    "SELECT id, chat_id, minutes, lang, label FROM bot_timers WHERE notified = 0 AND end_ts <= ?",
                    (now_ts,),
                ).fetchall()
                for row in due:
                    r_lang = normalize_lang(row["lang"])
                    r_mins = int(row["minutes"] or 1)
                    r_label = str(row["label"] or "").strip()
                    lbl_part = f" — <i>{html_lib.escape(r_label)}</i>" if r_label else ""
                    done_txt = {
                        "en": f"⏰ <b>Time's up!</b> Your <b>{r_mins} min</b> timer{lbl_part} has finished.",
                        "pl": f"⏰ <b>Czas minął!</b> Timer na <b>{r_mins} min</b>{lbl_part} zakończył się.",
                        "uk": f"⏰ <b>Час вийшов!</b> Таймер на <b>{r_mins} хв</b>{lbl_part} завершився.",
                    }[r_lang]
                    try:
                        bot.send_message(row["chat_id"], done_txt)
                    except Exception:
                        pass
                    conn.execute("UPDATE bot_timers SET notified = 1 WHERE id = ?", (row["id"],))
                conn.commit()
        except Exception:
            pass
        time.sleep(2)


_WEBHOOK_SECRET = hashlib.sha256((BOT_TOKEN or "ijlab").encode("utf-8")).hexdigest()[:24]


@app.route("/health", methods=["GET"])
def api_health():
    return jsonify({"ok": True}), 200


_SEEN_UPDATE_LOCK = threading.Lock()
_SEEN_UPDATE_IDS: Dict[int, float] = {}


@app.route(f"/tg_webhook/{_WEBHOOK_SECRET}", methods=["POST"])
def telegram_webhook_handler():
    raw_json = request.get_data(as_text=True)
    if not raw_json:
        return "empty", 400
    try:
        upd = types.Update.de_json(raw_json)
        if upd:
            uid_upd = getattr(upd, "update_id", None)
            if uid_upd is not None:
                now_ts = time.monotonic()
                with _SEEN_UPDATE_LOCK:
                    if uid_upd in _SEEN_UPDATE_IDS:
                        return "OK", 200
                    if len(_SEEN_UPDATE_IDS) > 500:
                        cutoff = now_ts - 300.0
                        stale = [k for k, v in _SEEN_UPDATE_IDS.items() if v < cutoff]
                        for k in stale[:250]:
                            _SEEN_UPDATE_IDS.pop(k, None)
                        if len(_SEEN_UPDATE_IDS) > 500:
                            _SEEN_UPDATE_IDS.clear()
                    _SEEN_UPDATE_IDS[uid_upd] = now_ts
            threading.Thread(target=bot.process_new_updates, args=([upd],), daemon=True).start()
    except Exception as wh_exc:
        print(f"[WEBHOOK_ERR] {wh_exc}")
    return "OK", 200


def run_bot_polling() -> None:
    if not BOT_TOKEN or BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
        print("WARNING: BOT_TOKEN is not set. Telegram polling skipped.")
        return
    def _bg_setup() -> None:
        try:
            bot.set_chat_menu_button(
                menu_button=types.MenuButtonWebApp(
                    type="web_app",
                    text="📱 ЇжLab",
                    web_app=types.WebAppInfo(url=WEBAPP_FULL_URL),
                )
            )
            bot.set_my_commands([
                types.BotCommand("start", "Запустити бота"),
                types.BotCommand("menu", "Показати кнопки меню"),
                types.BotCommand("favorites", "Улюблені рецепти"),
                types.BotCommand("collections", "Колекції"),
                types.BotCommand("premium", "ЇжLab Преміум"),
                types.BotCommand("timer", "Таймер готування"),
                types.BotCommand("help", "Допомога"),
            ])
        except Exception as setup_exc:
            print(f"[POLL_SETUP_WARN] {setup_exc}")
        try:
            get_nutrition_emoji_pack_map()
        except Exception:
            pass

    threading.Thread(target=_bg_setup, daemon=True).start()

    if WEBAPP_BASE_URL.startswith("https://"):
        time.sleep(1.5)
        wh_url = f"{WEBAPP_BASE_URL}/tg_webhook/{_WEBHOOK_SECRET}"
        try:
            bot.set_webhook(
                url=wh_url,
                drop_pending_updates=False,
                allowed_updates=["message", "callback_query", "pre_checkout_query"],
            )
            print(f"[WEBHOOK] Active at {WEBAPP_BASE_URL}/tg_webhook/***")
            return
        except Exception as wh_set_exc:
            print(f"[WEBHOOK_SETUP_WARN] {wh_set_exc} — falling back to polling")

    time.sleep(1.0)
    try:
        bot.remove_webhook(drop_pending_updates=False)
    except Exception:
        pass
    while True:
        try:
            print("Starting Telegram Bot polling...")
            bot.infinity_polling(timeout=10, long_polling_timeout=10, skip_pending=False)
        except Exception as poll_exc:
            print(f"[POLL_ERR] {poll_exc} — restarting in 2s...")
            time.sleep(2.0)


init_db()

if __name__ == "__main__":
    _init_bot_timers_table()
    threading.Thread(target=_bot_timers_loop, daemon=True).start()
    t = threading.Thread(target=run_bot_polling, daemon=True)
    t.start()
    port = int(os.getenv("PORT", "8080"))
    try:
        from waitress import serve as _waitress_serve  # type: ignore
        print(f"Serving Flask via Waitress WSGI on 0.0.0.0:{port}")
        _waitress_serve(app, host="0.0.0.0", port=port, threads=16)
    except ImportError:
        app.run(host="0.0.0.0", port=port, threaded=True, use_reloader=False)