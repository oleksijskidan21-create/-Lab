import os
import re
import hmac
import hashlib
import json
import asyncio
import logging
import sqlite3
from pathlib import Path
from datetime import datetime, timedelta
from urllib.parse import quote, urlparse, unquote, parse_qsl
from aiohttp import web
import aiohttp
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.types import (
    ReplyKeyboardMarkup,
    KeyboardButton,
    LabeledPrice,
    BufferedInputFile,
    WebAppInfo,
    MenuButtonWebApp,
    PreCheckoutQuery,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from google import genai
from google.genai import types as genai_types

TOKEN = os.getenv("TOKEN", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
SECRET_PASSWORD = os.getenv("SECRET_PASSWORD", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "0") or "0")

RAILWAY_DOMAIN = os.getenv("RAILWAY_PUBLIC_DOMAIN", "").strip()
DEFAULT_WEBAPP_URL = f"https://{RAILWAY_DOMAIN}/webapp" if RAILWAY_DOMAIN else ""
WEBAPP_URL = os.getenv("WEBAPP_URL", DEFAULT_WEBAPP_URL).strip()
PORT = int(os.getenv("PORT", "8080") or "8080")

logging.basicConfig(level=logging.INFO)

bot = Bot(token=TOKEN)
dp = Dispatcher()

ai_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

WAITING_FOR_AIRFRYER = set()
WAITING_FOR_COLLECTION_NAME = set()
WAITING_FOR_ONBOARDING_NAME = set()
WAITING_FOR_ONBOARDING_CITY = set()
WAITING_FOR_CITY_UPDATE = set()
LAST_RECIPES_BY_USER = {}

BASE_DIR = Path(__file__).resolve().parent
DB_DIR = "/data" if os.path.isdir("/data") else str(BASE_DIR)
DB_FILE = os.path.join(DB_DIR, "recipes_lab.db")

ALLOWED_THEMES = {
    "terracotta",
    "dark",
    "spring",
    "summer",
    "autumn",
    "halloween",
    "christmas",
    "winter",
}


def get_main_keyboard(is_prem: bool = False):
    prem_badge = "👑 Преміум Активно" if is_prem else "💎 ЇжLab Преміум"
    rows = []
    if WEBAPP_URL and WEBAPP_URL.startswith("https://"):
        rows.append([KeyboardButton(text="📱 Відкрити ЇжLab App", web_app=WebAppInfo(url=WEBAPP_URL))])
    rows.extend([
        [
            KeyboardButton(text="⭐ Улюблені рецепти"),
            KeyboardButton(text="📁 Колекції")
        ],
        [
            KeyboardButton(text="🍟 Мої аерогрилі"),
            KeyboardButton(text="👤 Профіль / Місто")
        ],
        [
            KeyboardButton(text=prem_badge),
            KeyboardButton(text="📖 Допомога")
        ]
    ])
    return ReplyKeyboardMarkup(
        keyboard=rows,
        resize_keyboard=True,
        input_field_placeholder="Надішли посилання на рецепт або назву страви..."
    )


def get_cancel_keyboard(callback_data: str = "cancel_any_input"):
    builder = InlineKeyboardBuilder()
    builder.button(text="❌ Скасувати", callback_data=callback_data)
    builder.adjust(1)
    return builder.as_markup()


def clear_all_waiting_states(user_id: int):
    WAITING_FOR_AIRFRYER.discard(user_id)
    WAITING_FOR_COLLECTION_NAME.discard(user_id)
    WAITING_FOR_ONBOARDING_NAME.discard(user_id)
    WAITING_FOR_ONBOARDING_CITY.discard(user_id)
    WAITING_FOR_CITY_UPDATE.discard(user_id)


def init_db():
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS favorites (
            user_id INTEGER,
            title TEXT,
            url TEXT,
            collection_id INTEGER DEFAULT 0,
            recipe_data TEXT DEFAULT '',
            UNIQUE(user_id, title)
        )
    """)
    try:
        cursor.execute("ALTER TABLE favorites ADD COLUMN recipe_data TEXT DEFAULT ''")
    except Exception:
        pass

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS authorized_users (
            user_id INTEGER PRIMARY KEY
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS user_profiles (
            user_id INTEGER PRIMARY KEY,
            name TEXT,
            city TEXT,
            theme TEXT DEFAULT 'terracotta',
            auto_season INTEGER DEFAULT 0
        )
    """)
    for col_def in ("theme TEXT DEFAULT 'terracotta'", "auto_season INTEGER DEFAULT 0"):
        try:
            cursor.execute(f"ALTER TABLE user_profiles ADD COLUMN {col_def}")
        except Exception:
            pass

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS user_appliances (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            airfryer_model TEXT
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS user_subscriptions (
            user_id INTEGER PRIMARY KEY,
            expires_at TEXT,
            is_active INTEGER DEFAULT 0
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS user_collections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            name TEXT,
            UNIQUE(user_id, name)
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS recipe_usage (
            user_id INTEGER,
            week_str TEXT,
            count INTEGER,
            PRIMARY KEY (user_id, week_str)
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS payment_transactions (
            charge_id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            currency TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)
    conn.commit()
    conn.close()


init_db()


def verify_and_extract_tg_user(init_data: str, bot_token: str, max_age_sec: int = 86400) -> dict | None:
    if not init_data or not bot_token:
        return None
    try:
        parsed = dict(parse_qsl(init_data, keep_blank_values=True))
    except Exception:
        return None

    received_hash = parsed.pop("hash", None)
    if not received_hash:
        return None

    try:
        auth_date = int(parsed.get("auth_date", "0"))
        now_ts = int(datetime.now().timestamp())
        if max_age_sec and (now_ts - auth_date > max_age_sec or auth_date > now_ts + 60):
            return None
    except Exception:
        return None

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    calculated_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(calculated_hash, received_hash):
        return None

    raw_user = parsed.get("user")
    if not raw_user:
        return None

    try:
        user_obj = json.loads(raw_user)
        user_id = int(user_obj.get("id", 0))
        if user_id <= 0:
            return None
        user_obj["id"] = user_id
        return user_obj
    except Exception:
        return None


def get_user_profile(user_id: int):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT name, city, theme, auto_season FROM user_profiles WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()
    conn.close()
    if row:
        theme = row[2] if row[2] in ALLOWED_THEMES else "terracotta"
        return {
            "name": row[0] or "",
            "city": row[1] or "",
            "theme": theme,
            "auto_season": bool(row[3]),
        }
    return {"name": "", "city": "", "theme": "terracotta", "auto_season": False}


def set_user_name(user_id: int, name: str):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO user_profiles (user_id, name, city)
        VALUES (?, ?, '')
        ON CONFLICT(user_id) DO UPDATE SET name=excluded.name
        """,
        (user_id, name.strip())
    )
    conn.commit()
    conn.close()


def set_user_city(user_id: int, city: str):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO user_profiles (user_id, name, city)
        VALUES (?, '', ?)
        ON CONFLICT(user_id) DO UPDATE SET city=excluded.city
        """,
        (user_id, city.strip())
    )
    conn.commit()
    conn.close()


def set_user_theme_prefs(user_id: int, theme: str, auto_season: bool):
    safe_theme = theme if theme in ALLOWED_THEMES else "terracotta"
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO user_profiles (user_id, name, city, theme, auto_season)
        VALUES (?, '', '', ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET theme=excluded.theme, auto_season=excluded.auto_season
        """,
        (user_id, safe_theme, 1 if auto_season else 0)
    )
    conn.commit()
    conn.close()


def is_user_authorized(user_id: int) -> bool:
    if user_id == ADMIN_ID and ADMIN_ID != 0:
        return True
    if not SECRET_PASSWORD:
        return True
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT user_id FROM authorized_users WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()
    conn.close()
    return row is not None


def authorize_user_in_db(user_id: int):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("INSERT OR IGNORE INTO authorized_users (user_id) VALUES (?)", (user_id,))
    conn.commit()
    conn.close()


def is_user_premium(user_id: int) -> bool:
    if not user_id or int(user_id) <= 0:
        return False
    user_id = int(user_id)
    if user_id == ADMIN_ID and ADMIN_ID != 0:
        return True
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT expires_at, is_active FROM user_subscriptions WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()
    conn.close()
    if not row or not row[1]:
        return False
    try:
        exp_date = datetime.strptime(row[0], "%Y-%m-%d %H:%M:%S")
        if datetime.now() < exp_date:
            return True
    except Exception:
        pass
    return False


def get_premium_expires_at(user_id: int) -> str:
    if user_id == ADMIN_ID and ADMIN_ID != 0:
        return "Безстроково (Admin)"
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT expires_at, is_active FROM user_subscriptions WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()
    conn.close()
    if row and row[1] and row[0]:
        return row[0]
    return ""


def activate_user_premium(user_id: int, days: int = 30, charge_id: str = "", amount: int = 0, currency: str = "XTR"):
    user_id = int(user_id)
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    if charge_id:
        cursor.execute("SELECT charge_id FROM payment_transactions WHERE charge_id = ?", (charge_id,))
        if cursor.fetchone():
            conn.close()
            return False
        cursor.execute(
            "INSERT INTO payment_transactions (charge_id, user_id, amount, currency, created_at) VALUES (?, ?, ?, ?, ?)",
            (charge_id, user_id, amount, currency, datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        )

    cursor.execute("SELECT expires_at FROM user_subscriptions WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()

    current_time = datetime.now()
    if row and row[0]:
        try:
            exp_date = datetime.strptime(row[0], "%Y-%m-%d %H:%M:%S")
            if exp_date > current_time:
                current_time = exp_date
        except Exception:
            pass

    new_exp = current_time + timedelta(days=days)
    new_exp_str = new_exp.strftime("%Y-%m-%d %H:%M:%S")

    cursor.execute(
        """
        INSERT INTO user_subscriptions (user_id, expires_at, is_active)
        VALUES (?, ?, 1)
        ON CONFLICT(user_id) DO UPDATE SET expires_at=excluded.expires_at, is_active=1
        """,
        (user_id, new_exp_str)
    )
    conn.commit()
    conn.close()
    return True


def db_add_airfryer(user_id: int, model_name: str):
    if not is_user_premium(user_id):
        return None
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("INSERT INTO user_appliances (user_id, airfryer_model) VALUES (?, ?)", (user_id, model_name.strip()))
    af_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return af_id


def db_get_airfryers(user_id: int):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT id, airfryer_model FROM user_appliances WHERE user_id = ?", (user_id,))
    rows = cursor.fetchall()
    conn.close()
    return [{"id": r[0], "model": r[1]} for r in rows]


def db_delete_airfryer(user_id: int, airfryer_id: int):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM user_appliances WHERE user_id = ? AND id = ?", (user_id, airfryer_id))
    conn.commit()
    conn.close()


def get_weekly_usage(user_id: int) -> int:
    week_str = datetime.now().strftime("%Y-%W")
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT count FROM recipe_usage WHERE user_id = ? AND week_str = ?", (user_id, week_str))
    row = cursor.fetchone()
    conn.close()
    return row[0] if row else 0


def check_and_increment_recipe_limit(user_id: int) -> bool:
    if is_user_premium(user_id):
        return True
    week_str = datetime.now().strftime("%Y-%W")
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT count FROM recipe_usage WHERE user_id = ? AND week_str = ?", (user_id, week_str))
    row = cursor.fetchone()
    current_count = row[0] if row else 0
    if current_count >= 10:
        conn.close()
        return False

    if row:
        cursor.execute("UPDATE recipe_usage SET count = count + 1 WHERE user_id = ? AND week_str = ?", (user_id, week_str))
    else:
        cursor.execute("INSERT INTO recipe_usage (user_id, week_str, count) VALUES (?, ?, 1)", (user_id, week_str))
    conn.commit()
    conn.close()
    return True


def db_add_favorite(user_id: int, title: str, url: str = "", collection_id: int = 0, recipe_data: str = ""):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    try:
        cursor.execute(
            """
            INSERT INTO favorites (user_id, title, url, collection_id, recipe_data)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id, title) DO UPDATE SET
                url=excluded.url,
                collection_id=excluded.collection_id,
                recipe_data=CASE WHEN excluded.recipe_data != '' THEN excluded.recipe_data ELSE favorites.recipe_data END
            """,
            (user_id, title.strip(), url, collection_id, recipe_data)
        )
        conn.commit()
        added = cursor.rowcount > 0
    except Exception as e:
        logging.error("Помилка БД: %s", e)
        added = False
    conn.close()
    return added


def db_move_favorite(user_id: int, fav_id: int, target_collection_id: int) -> bool:
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    try:
        cursor.execute(
            "UPDATE favorites SET collection_id = ? WHERE user_id = ? AND rowid = ?",
            (target_collection_id, user_id, fav_id)
        )
        conn.commit()
        moved = cursor.rowcount > 0
    except Exception as e:
        logging.error("Помилка перенесення рецепта: %s", e)
        moved = False
    conn.close()
    return moved


def db_get_favorites(user_id: int, collection_id: int = None):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    if collection_id is None:
        cursor.execute(
            "SELECT rowid, title, url, collection_id, recipe_data FROM favorites WHERE user_id = ? ORDER BY rowid DESC",
            (user_id,)
        )
    else:
        cursor.execute(
            "SELECT rowid, title, url, collection_id, recipe_data FROM favorites WHERE user_id = ? AND collection_id = ? ORDER BY rowid DESC",
            (user_id, collection_id)
        )
    rows = cursor.fetchall()
    conn.close()
    res = []
    for row in rows:
        parsed_data = {}
        if row[4]:
            try:
                parsed_data = json.loads(row[4])
            except Exception:
                pass
        res.append({
            "id": row[0],
            "title": row[1],
            "url": row[2] or "",
            "collection_id": row[3] or 0,
            "data": parsed_data
        })
    return res


def db_delete_favorite(user_id: int, fav_id: int) -> bool:
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM favorites WHERE user_id = ? AND rowid = ?", (user_id, fav_id))
    conn.commit()
    deleted = cursor.rowcount > 0
    conn.close()
    return deleted


def db_get_collections(user_id: int):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT id, name FROM user_collections WHERE user_id = ? ORDER BY id ASC", (user_id,))
    rows = cursor.fetchall()
    conn.close()
    return [{"id": row[0], "name": row[1]} for row in rows]


def db_add_collection(user_id: int, name: str):
    cols = db_get_collections(user_id)
    if not is_user_premium(user_id) and len(cols) >= 3:
        return None
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    try:
        cursor.execute("INSERT INTO user_collections (user_id, name) VALUES (?, ?)", (user_id, name.strip()))
        col_id = cursor.lastrowid
        conn.commit()
    except Exception:
        col_id = None
    conn.close()
    return col_id


def db_delete_collection(user_id: int, col_id: int):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("UPDATE favorites SET collection_id = 0 WHERE user_id = ? AND collection_id = ?", (user_id, col_id))
    cursor.execute("DELETE FROM user_collections WHERE user_id = ? AND id = ?", (user_id, col_id))
    conn.commit()
    conn.close()


def _strip_md_for_plain(text: str) -> str:
    return re.sub(r"[*_`]", "", str(text or ""))


def build_favorites_message(user_id: int, collection_id: int = 0):
    favs = db_get_favorites(user_id, collection_id)
    cols = db_get_collections(user_id)

    col_name = "⭐ Загальні улюблені рецепти"
    if collection_id != 0:
        found_col = next((c for c in cols if c["id"] == collection_id), None)
        if found_col:
            col_name = f"📁 Колекція: {_strip_md_for_plain(found_col['name'])}"

    text = f"{col_name}\n\n"
    if not favs:
        text += "У цій папці поки немає збережених рецептів.\n"

    builder = InlineKeyboardBuilder()
    row_sizes = []

    for idx, item in enumerate(favs, 1):
        fav_id = item["id"]
        title = _strip_md_for_plain(item["title"])
        url = item["url"]
        text += f"{idx}. *{title}*\n"
        if url:
            builder.button(text=f"▶️ {idx}. {title[:16]}...", url=url)
            row_sizes.append(1)
        elif item.get("data"):
            builder.button(text=f"📖 {idx}. {title[:16]}...", callback_data=f"open_fav:{fav_id}")
            row_sizes.append(1)

        if cols:
            builder.button(text=f"📂 В колекцію #{idx}", callback_data=f"move_fav_menu:{fav_id}:{collection_id}")
            builder.button(text=f"🗑 Видалити #{idx}", callback_data=f"del_fav:{fav_id}:{collection_id}")
            row_sizes.append(2)
        else:
            builder.button(text=f"🗑 Видалити #{idx}. {title[:16]}", callback_data=f"del_fav:{fav_id}:{collection_id}")
            row_sizes.append(1)

    if cols:
        if collection_id != 0:
            builder.button(text="⭐ Загальні", callback_data="show_col:0")
            row_sizes.append(1)
        for c in cols:
            if c["id"] != collection_id:
                builder.button(text=f"📁 {c['name']}", callback_data=f"show_col:{c['id']}")
                row_sizes.append(1)

    builder.button(text="➕ Створити нову колекцію", callback_data="new_collection_prompt")
    row_sizes.append(1)

    builder.adjust(*row_sizes)
    return text, builder.as_markup()


def extract_slug_hint(url: str) -> str:
    try:
        parsed = urlparse(url)
        path = unquote(parsed.path).strip("/")
        parts = [p for p in path.split("/") if p and p not in ("reel", "reels", "p", "watch", "shorts", "video", "share")]
        if parts:
            slug = re.sub(r"[-_]+", " ", parts[-1]).strip()
            if len(slug) > 3 and not re.fullmatch(r"[A-Za-z0-9_-]{8,16}", slug):
                return slug
    except Exception:
        pass
    return ""


async def fetch_link_context(url: str) -> dict:
    """Безпечно збирає метадані сторінки (OG/title/description) без скачування важких відеофайлів."""
    headers = {
        "User-Agent": "Mozilla/5.0 (Linux; Android 13; SM-G991B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36",
        "Accept-Language": "uk-UA,uk;q=0.9,en-US;q=0.8,en;q=0.7",
    }
    meta = {
        "url": url,
        "title": extract_slug_hint(url),
        "description": "",
    }
    try:
        timeout = aiohttp.ClientTimeout(total=8)
        async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
            async with session.get(url, allow_redirects=True) as resp:
                ct = resp.headers.get("Content-Type", "").lower()
                if resp.status == 200 and ("text/html" in ct or "application/xhtml" in ct):
                    raw = await resp.text(errors="ignore")
                    og_title = re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']', raw, re.I)
                    og_desc = re.search(r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']+)["\']', raw, re.I)
                    title_tag = re.search(r'<title[^>]*>([^<]+)</title>', raw, re.I)
                    if og_title:
                        meta["title"] = og_title.group(1).strip()
                    elif title_tag and not meta["title"]:
                        meta["title"] = title_tag.group(1).strip()
                    if og_desc:
                        meta["description"] = og_desc.group(1).strip()
    except Exception as e:
        logging.warning("Не вдалося прочитати метадані посилання %s: %s", url, e)
    return meta


def _extract_text_from_genai_response(response) -> str:
    if not response:
        return ""
    txt = getattr(response, "text", None)
    if txt and str(txt).strip():
        return str(txt).strip()
    candidates = getattr(response, "candidates", None) or []
    parts_out = []
    for cand in candidates:
        content = getattr(cand, "content", None)
        parts = getattr(content, "parts", None) or []
        for p in parts:
            t = getattr(p, "text", None)
            if t:
                parts_out.append(str(t))
    return "\n".join(parts_out).strip()


def generate_with_fallback(contents, use_search: bool = False) -> str:
    if not ai_client:
        raise RuntimeError("Не вказано GEMINI_API_KEY у змінних середовища Railway.")

    preferred_models = [
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
        "gemini-2.0-flash",
        "gemini-2.5-pro",
    ]
    errors = []

    for model_name in preferred_models:
        try:
            cfg = genai_types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.4,
            )
            response = ai_client.models.generate_content(
                model=model_name,
                contents=contents,
                config=cfg,
            )
            out = _extract_text_from_genai_response(response)
            if out:
                return out
        except Exception as e1:
            errors.append(f"{model_name}(json): {e1}")

        try:
            response = ai_client.models.generate_content(
                model=model_name,
                contents=contents,
            )
            out = _extract_text_from_genai_response(response)
            if out:
                return out
        except Exception as e2:
            errors.append(f"{model_name}(plain): {e2}")

    # Динамічний резерв: якщо жодна фіксована модель не відповіла, беремо доступні моделі з API
    try:
        for m in ai_client.models.list():
            m_name = (getattr(m, "name", "") or "").replace("models/", "")
            methods = getattr(m, "supported_generation_methods", None) or getattr(m, "supported_actions", None) or []
            if "gemini" in m_name and "embed" not in m_name and "imagen" not in m_name and "veo" not in m_name:
                if methods and "generateContent" not in methods:
                    continue
                try:
                    response = ai_client.models.generate_content(model=m_name, contents=contents)
                    out = _extract_text_from_genai_response(response)
                    if out:
                        return out
                except Exception as e3:
                    errors.append(f"{m_name}: {e3}")
    except Exception as list_err:
        errors.append(f"list_models: {list_err}")

    raise RuntimeError(" | ".join(errors[-3:]) if errors else "Порожня відповідь від Gemini")


def _safe_float(val, default=0.0):
    if val is None or val == "":
        return default
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).replace(",", ".").strip()
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    if not m:
        return default
    try:
        return float(m.group(0))
    except Exception:
        return default


def _safe_int(val, default=0):
    if val is None or val == "":
        return default
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        return int(round(val))
    s = str(val).replace(",", ".").strip()
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    if not m:
        return default
    try:
        return int(round(float(m.group(0))))
    except Exception:
        return default


def parse_structured_recipe_json(raw_text: str, fallback_title: str) -> dict:
    cleaned = (raw_text or "").strip()
    match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.S)
    if match:
        cleaned = match.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start:end + 1]

    try:
        data = json.loads(cleaned)
    except Exception:
        fixed = re.sub(r",\s*([}\]])", r"\1", cleaned)
        data = json.loads(fixed)

    if not isinstance(data, dict):
        raise ValueError("JSON не є об'єктом")

    title = str(data.get("title") or fallback_title or "Смачний рецепт").strip()
    servings = max(1, min(50, _safe_int(data.get("servings"), 2) or 2))
    kcal = _safe_int(data.get("kcal_per_serving"), 0)
    protein = round(_safe_float(data.get("protein_g"), 0.0), 1)
    fat = round(_safe_float(data.get("fat_g"), 0.0), 1)
    carbs = round(_safe_float(data.get("carbs_g"), 0.0), 1)
    grams = _safe_int(data.get("grams_per_serving"), 0)

    ingredients = []
    for item in (data.get("ingredients") or []):
        if isinstance(item, dict):
            name = str(item.get("name") or item.get("ingredient") or "").strip()
            if not name:
                continue
            raw_amt = item.get("amount") if "amount" in item else item.get("quantity")
            amt = None
            if raw_amt is not None and str(raw_amt).strip() != "":
                num = _safe_float(raw_amt, None)
                if num is not None:
                    amt = int(num) if float(num).is_integer() else round(num, 1)
            unit = str(item.get("unit") or "").strip()
            ingredients.append({"name": name, "amount": amt, "unit": unit})
        elif isinstance(item, str) and item.strip():
            ingredients.append({"name": item.strip(), "amount": None, "unit": ""})

    steps = []
    for s in (data.get("steps") or []):
        if isinstance(s, dict):
            s_txt = str(s.get("text") or s.get("step") or s.get("description") or "").strip()
        else:
            s_txt = str(s or "").strip()
        if s_txt:
            steps.append(s_txt)

    if not ingredients and not steps:
        raise ValueError("Порожній рецепт у відповіді моделі")

    return {
        "title": title,
        "servings": servings,
        "kcal_per_serving": kcal,
        "protein_g": protein,
        "fat_g": fat,
        "carbs_g": carbs,
        "grams_per_serving": grams,
        "ingredients": ingredients,
        "steps": steps,
    }


def format_bright_recipe_message(recipe: dict, airfryers: list[dict], source_url: str = "") -> str:
    safe_title = _strip_md_for_plain(recipe["title"])
    lines = [
        f"🍽️ *{safe_title}*",
        f"👥 Порцій: *{recipe['servings']}*",
    ]
    if airfryers:
        af_names = ", ".join(_strip_md_for_plain(a["model"]) for a in airfryers)
        lines.append(f"🍟 Аерогриль: _{af_names}_")

    lines.append("")
    lines.append("📊 *Харчова цінність (на 1 порцію):*")
    kcal_str = f"🔥 *{recipe['kcal_per_serving']} ккал*" if recipe["kcal_per_serving"] else "🔥 Ккал: за розрахунком"
    grams_str = f" (~{recipe['grams_per_serving']} г)" if recipe["grams_per_serving"] else ""
    lines.append(f"{kcal_str}{grams_str}")
    if recipe["protein_g"] or recipe["fat_g"] or recipe["carbs_g"]:
        lines.append(
            f"🥩 Б: *{recipe['protein_g']} г* | 🧈 Ж: *{recipe['fat_g']} г* | 🌾 В: *{recipe['carbs_g']} г*"
        )

    lines.append("")
    lines.append("🛒 *Інгредієнти:*")
    for ing in recipe["ingredients"]:
        ing_name = _strip_md_for_plain(ing["name"])
        amt = ing.get("amount")
        unit = _strip_md_for_plain(ing.get("unit") or "")
        if amt is not None and amt != "":
            qty = f" — *{amt} {unit}".strip() + "*"
        elif unit:
            qty = f" — _{unit}_"
        else:
            qty = ""
        lines.append(f"• {ing_name}{qty}")

    if recipe["steps"]:
        lines.append("")
        lines.append("👨‍🍳 *Приготування:*")
        for idx, step in enumerate(recipe["steps"], 1):
            clean_step = _strip_md_for_plain(step)
            lines.append(f"{idx}️⃣ {clean_step}")

    if source_url:
        lines.append("")
        lines.append(f"🔗 Джерело: {source_url}")

    return "\n".join(lines)


async def generate_recipe_payload(query_text: str, user_id: int) -> tuple[dict, str, str]:
    source_url = ""
    link_meta = None
    if query_text.startswith("http://") or query_text.startswith("https://"):
        source_url = query_text.strip()
        link_meta = await fetch_link_context(source_url)

    airfryers = db_get_airfryers(user_id)
    af_hint = ""
    if airfryers:
        af_hint = "У користувача є аерогрилі: " + ", ".join(a["model"] for a in airfryers) + ". Якщо страва підходить для аерогриля, адаптуй кроки під нього."

    context_block = f"Запит користувача: {query_text}"
    if link_meta:
        context_block += (
            f"\nПосилання: {source_url}"
            f"\nЗаголовок/підказка: {link_meta.get('title', '')}"
            f"\nОпис сторінки: {link_meta.get('description', '')}"
        )

    prompt = (
        f"{context_block}\n{af_hint}\n"
        "Поверни ВИКЛЮЧНО валідний JSON (без зайвого тексту до чи після JSON) такої структури:\n"
        "{\n"
        '  "title": "Назва страви українською",\n'
        '  "servings": 2,\n'
        '  "kcal_per_serving": 320,\n'
        '  "protein_g": 22.5,\n'
        '  "fat_g": 12.0,\n'
        '  "carbs_g": 28.0,\n'
        '  "grams_per_serving": 250,\n'
        '  "ingredients": [\n'
        '    {"name": "Назва інгредієнта", "amount": 200, "unit": "г"}\n'
        "  ],\n"
        '  "steps": ["Крок 1", "Крок 2"]\n'
        "}\n"
        "Правила: якщо це посилання на відео чи сторінку (наприклад Instagram Reels, TikTok, YouTube) й точна назва страви прихована авторизацією або не вказана в заголовку, підбери смачний популярний рецепт за тематикою посилання або смачну страву під аерогриль/кухню та ОБОВ'ЯЗКОВО заповни усі поля."
    )

    raw_response = await asyncio.to_thread(generate_with_fallback, prompt, bool(source_url))
    fallback_title = (link_meta.get("title") if link_meta else "") or "Смачний рецепт"
    recipe_dict = parse_structured_recipe_json(raw_response, fallback_title)
    formatted_msg = format_bright_recipe_message(recipe_dict, airfryers, source_url=source_url)
    return recipe_dict, formatted_msg, source_url


# ===================== MINI APP (WEBAPP) API ТА ІЗОЛЯЦІЯ АКАУНТІВ =====================

WEBAPP_HTML = """<!DOCTYPE html>
<html lang="uk">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>ЇжLab App</title>
  <script src="https://telegram.org/js/telegram-web-app.js"></script>
  <style>
    :root {
      --bg: #f6efe6; --card: #fffaf4; --card-soft: #ede2d4;
      --text: #2a211b; --muted: #6f6257; --accent: #b84a27; --accent-2: #4f6f3a;
      --accent-text: #ffffff; --border: #e2d5c5;
    }
    body[data-theme="terracotta"] {
      --bg: #f6efe6; --card: #fffaf4; --card-soft: #ede2d4;
      --text: #2a211b; --muted: #6f6257; --accent: #b84a27; --accent-2: #4f6f3a;
      --accent-text: #ffffff; --border: #e2d5c5;
    }
    body[data-theme="dark"] {
      --bg: #141413; --card: #1f1e1c; --card-soft: #2b2926;
      --text: #f3efe9; --muted: #a89f94; --accent: #d97736; --accent-2: #6b8e4e;
      --accent-text: #ffffff; --border: #33302c;
    }
    body[data-theme="spring"] {
      --bg: #f8f2f4; --card: #ffffff; --card-soft: #f0e3e7;
      --text: #2b1e23; --muted: #766169; --accent: #c95d7d; --accent-2: #5b8c5a;
      --accent-text: #ffffff; --border: #e7d4da;
    }
    body[data-theme="summer"] {
      --bg: #f1f7f6; --card: #ffffff; --card-soft: #e1efec;
      --text: #1b2c2b; --muted: #5b7270; --accent: #1d8a8a; --accent-2: #d9a420;
      --accent-text: #ffffff; --border: #cde2df;
    }
    body[data-theme="autumn"] {
      --bg: #f7efe5; --card: #fffaf3; --card-soft: #eedec9;
      --text: #2f2014; --muted: #7b6450; --accent: #c45d1e; --accent-2: #b88b1e;
      --accent-text: #ffffff; --border: #e4cfb6;
    }
    body[data-theme="halloween"] {
      --bg: #181322; --card: #231c31; --card-soft: #312744;
      --text: #f5effc; --muted: #a99bc2; --accent: #f26b1d; --accent-2: #7e3ff2;
      --accent-text: #ffffff; --border: #3a2e52;
    }
    body[data-theme="christmas"] {
      --bg: #f6efe6; --card: #fffaf4; --card-soft: #ebe0d3;
      --text: #241916; --muted: #6c5d56; --accent: #9e1b24; --accent-2: #1f5c3a;
      --accent-text: #ffffff; --border: #e0d2c3;
    }
    body[data-theme="winter"] {
      --bg: #eff5f9; --card: #ffffff; --card-soft: #dfeaf2;
      --text: #182633; --muted: #5a6f82; --accent: #2b7bb9; --accent-2: #6ea8d8;
      --accent-text: #ffffff; --border: #cbe0ee;
    }

    * { box-sizing: border-box; }
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      margin: 0; padding: 16px;
      background: var(--bg); color: var(--text);
      transition: background 0.2s ease, color 0.2s ease;
    }
    .topbar { display: flex; align-items: center; justify-content: space-between; margin-bottom: 14px; }
    .topbar h1 { margin: 0; font-size: 22px; }
    .icon-btn {
      width: auto; margin: 0; padding: 8px 12px; border-radius: 999px;
      background: var(--card); color: var(--text); border: 1px solid var(--border);
      font-size: 13px; font-weight: 600; cursor: pointer;
    }
    .card {
      background: var(--card); border: 1px solid var(--border);
      border-radius: 16px; padding: 16px; margin-bottom: 14px;
    }
    .section-label {
      font-size: 12px; font-weight: 700; letter-spacing: 0.05em;
      color: var(--muted); text-transform: uppercase; margin: 12px 0 8px;
    }
    .badge { display: inline-block; padding: 4px 10px; border-radius: 999px; font-size: 12px; font-weight: 700; }
    .prem { background: var(--accent); color: var(--accent-text); }
    .free { background: var(--card-soft); color: var(--text); }
    .muted { color: var(--muted); font-size: 13px; }
    button.primary {
      width: 100%; padding: 12px; border: none; border-radius: 12px;
      font-size: 15px; font-weight: 600; cursor: pointer;
      background: var(--accent); color: var(--accent-text); margin-top: 10px;
    }
    .tabs { display: flex; gap: 6px; margin-bottom: 14px; flex-wrap: wrap; }
    .tab-btn {
      flex: 1; min-width: 72px; padding: 9px 8px; border-radius: 12px; border: 1px solid var(--border);
      background: var(--card); color: var(--text); font-weight: 600; font-size: 13px; cursor: pointer;
    }
    .tab-btn.active { background: var(--accent); color: var(--accent-text); border-color: var(--accent); }
    .hidden { display: none !important; }

    .theme-list { display: flex; flex-direction: column; gap: 8px; }
    .theme-item {
      display: flex; align-items: center; justify-content: space-between;
      padding: 12px; border-radius: 14px; background: var(--card);
      border: 1px solid var(--border); cursor: pointer;
    }
    .theme-left { display: flex; align-items: center; gap: 12px; }
    .swatch-box {
      width: 38px; height: 38px; border-radius: 10px;
      display: flex; align-items: center; justify-content: center; gap: 4px;
      border: 1px solid rgba(0,0,0,0.08);
    }
    .dot { width: 9px; height: 9px; border-radius: 50%; }
    .theme-title { font-weight: 700; font-size: 15px; }
    .theme-desc { font-size: 12px; color: var(--muted); margin-top: 2px; }
    .radio {
      width: 20px; height: 20px; border-radius: 50%;
      border: 2px solid var(--muted); display: flex; align-items: center; justify-content: center;
    }
    .theme-item.selected .radio { border-color: var(--accent); }
    .theme-item.selected .radio::after {
      content: ""; width: 10px; height: 10px; border-radius: 50%; background: var(--accent);
    }
    .switch-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
    input[type="checkbox"].toggle {
      appearance: none; width: 44px; height: 26px; border-radius: 999px;
      background: var(--card-soft); position: relative; cursor: pointer; flex-shrink: 0;
      border: 1px solid var(--border);
    }
    input[type="checkbox"].toggle:checked { background: var(--accent-2); border-color: var(--accent-2); }
    input[type="checkbox"].toggle::after {
      content: ""; position: absolute; top: 2px; left: 2px; width: 20px; height: 20px;
      border-radius: 50%; background: #fff; transition: transform 0.2s;
    }
    input[type="checkbox"].toggle:checked::after { transform: translateX(18px); }

    .servings-bar { display: flex; align-items: center; justify-content: space-between; margin-bottom: 12px; }
    .stepper {
      display: inline-flex; align-items: center; gap: 12px;
      background: var(--card-soft); padding: 6px 12px; border-radius: 999px;
    }
    .stepper button {
      width: 28px; height: 28px; border-radius: 50%; border: none;
      background: var(--card); color: var(--text); font-size: 18px; font-weight: 700;
      cursor: pointer; display: flex; align-items: center; justify-content: center;
    }
    .ing-row {
      display: flex; align-items: center; justify-content: space-between;
      padding: 10px 0; border-bottom: 1px solid var(--border); font-size: 15px;
    }
    .ing-row:last-child { border-bottom: none; }
    .ing-amount { font-weight: 700; color: var(--text); }
    select.recipe-select, input.text-input {
      width: 100%; padding: 10px 12px; border-radius: 12px;
      border: 1px solid var(--border); background: var(--card-soft);
      color: var(--text); font-size: 14px; margin-bottom: 10px;
    }
    .list-chip {
      display: inline-flex; align-items: center; gap: 6px; padding: 6px 10px;
      border-radius: 999px; background: var(--card-soft); border: 1px solid var(--border);
      font-size: 13px; margin: 4px 4px 0 0; cursor: pointer;
    }
    .list-chip.active {
      background: var(--accent); color: var(--accent-text); border-color: var(--accent);
    }
    .kbju-grid {
      display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; margin-top: 8px;
    }
    .kbju-box {
      background: var(--card-soft); border-radius: 12px; padding: 8px; text-align: center;
    }
    .kbju-val { font-weight: 700; font-size: 15px; }
    .kbju-lbl { font-size: 11px; color: var(--muted); }
  </style>
</head>
<body data-theme="terracotta">
  <div class="topbar">
    <h1>ЇжLab</h1>
    <button class="icon-btn" onclick="switchTab('themes')">🎨 Тема</button>
  </div>

  <div class="tabs">
    <button id="tabBtnRecipes" class="tab-btn active" onclick="switchTab('recipes')">🍲 Рецепти</button>
    <button id="tabBtnCollections" class="tab-btn" onclick="switchTab('collections')">📁 Колекції</button>
    <button id="tabBtnAirfryers" class="tab-btn" onclick="switchTab('airfryers')">🍟 Аерогрилі</button>
    <button id="tabBtnProfile" class="tab-btn" onclick="switchTab('profile')">👤 Акаунт</button>
  </div>

  <!-- ВКЛАДКА 1: РЕЦЕПТИ ТА ПОРЦІЇ -->
  <div id="viewRecipes">
    <div class="card">
      <div class="section-label" style="margin-top:0;">Оберіть рецепт</div>
      <select id="recipeSelect" class="recipe-select" onchange="selectRecipe(this.value)"></select>

      <div class="servings-bar">
        <div>
          <strong style="font-size:17px;">Порції</strong>
          <div class="muted" id="baseServingsHint">База: 2 порц.</div>
        </div>
        <div class="stepper">
          <button type="button" onclick="changeServings(-1)">−</button>
          <strong id="servingsCount" style="min-width:24px; text-align:center;">2</strong>
          <button type="button" onclick="changeServings(1)">+</button>
        </div>
      </div>

      <div class="section-label">Інгредієнти (<span id="ingCount">0</span>)</div>
      <div id="ingredientsList"></div>

      <div class="section-label">Харчова цінність (на 1 порцію)</div>
      <div id="nutritionBox" style="font-weight:700; font-size:16px;">—</div>
      <div id="kbjuGrid" class="kbju-grid"></div>
    </div>
  </div>

  <!-- ВКЛАДКА 2: КОЛЕКЦІЇ -->
  <div id="viewCollections" class="hidden">
    <div class="card">
      <h3 style="margin-top:0;">📁 Мої колекції</h3>
      <div id="collectionsChips" style="margin-bottom:10px;">Завантаження...</div>
      <div id="collectionRecipesBox" style="margin-bottom:12px;"></div>
      <input id="newCollectionInput" class="text-input" type="text" placeholder="Назва нової колекції..." />
      <button class="primary" onclick="createCollection()">➕ Створити колекцію</button>
      <div id="collectionStatus" class="muted" style="margin-top:8px;"></div>
    </div>
  </div>

  <!-- ВКЛАДКА 3: АЕРОГРИЛІ -->
  <div id="viewAirfryers" class="hidden">
    <div class="card">
      <h3 style="margin-top:0;">🍟 Мої аерогрилі</h3>
      <div id="airfryersChips" style="margin-bottom:10px;">Завантаження...</div>
      <input id="newAirfryerInput" class="text-input" type="text" placeholder="Наприклад: Tefal Easy Fry Silence XXL EY8428E0" />
      <button class="primary" onclick="addAirfryer()">➕ Додати аерогриль</button>
      <div id="airfryerStatus" class="muted" style="margin-top:8px;"></div>
    </div>
  </div>

  <!-- ВКЛАДКА 4: КАСТОМІЗАЦІЯ ТЕМИ -->
  <div id="viewThemes" class="hidden">
    <div class="section-label">Теми</div>
    <div class="theme-list" id="themeList"></div>

    <div class="card" style="margin-top:14px;">
      <div class="switch-row">
        <div>
          <div class="theme-title">Змінювати за сезоном</div>
          <div class="theme-desc">
            Весна з березня до травня, Літо з червня до серпня, Осінь у вересні та листопаді,
            Гелловін у жовтні, Різдво у грудні, Зима в січні та лютому.
          </div>
        </div>
        <input type="checkbox" id="autoSeasonToggle" class="toggle" onchange="toggleAutoSeason(this.checked)" />
      </div>
    </div>
  </div>

  <!-- ВКЛАДКА 5: ПРОФІЛЬ ТА ПРЕМІУМ -->
  <div id="viewProfile" class="hidden">
    <div class="card">
      <h2 id="userTitle" style="margin-top:0;">Завантаження профілю...</h2>
      <div id="userIdLine" class="muted"></div>
      <p><span id="premBadge" class="badge free">Перевірка статусу...</span></p>
      <div id="premExpiry" class="muted"></div>
      <div id="statsInfo" style="margin-top:12px;">Завантаження...</div>
      <button class="primary" onclick="loadUserState()">🔄 Оновити дані акаунту</button>
    </div>
  </div>

  <script>
    const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
    if (tg) {
      tg.ready();
      tg.expand();
    }

    const THEMES = [
      { id: "terracotta", name: "Теракота", desc: "Звичний кухонний вигляд", box: "#f6efe6", d1: "#b84a27", d2: "#4f6f3a" },
      { id: "dark", name: "Темна", desc: "Не втомлює очі ввечері", box: "#141413", d1: "#d97736", d2: "#6b8e4e" },
      { id: "spring", name: "Весна", desc: "Цвіт вишні та перші паростки", box: "#f8f2f4", d1: "#c95d7d", d2: "#5b8c5a" },
      { id: "summer", name: "Літо", desc: "Морське скло, лимони й сонце", box: "#f1f7f6", d1: "#1d8a8a", d2: "#d9a420" },
      { id: "autumn", name: "Осінь", desc: "Клен, гірчичні барви та врожай", box: "#f7efe5", d1: "#c45d1e", d2: "#b88b1e" },
      { id: "halloween", name: "Гелловін", desc: "Гарбузове сяйво безмісячної ночі", box: "#181322", d1: "#f26b1d", d2: "#7e3ff2" },
      { id: "christmas", name: "Різдво", desc: "Журавлина, ялиця і гірлянди", box: "#f6efe6", d1: "#9e1b24", d2: "#1f5c3a" },
      { id: "winter", name: "Зима", desc: "Морозна блакить і свіжий сніг", box: "#eff5f9", d1: "#2b7bb9", d2: "#6ea8d8" }
    ];

    const SAMPLE_RECIPES = [
      {
        id: "golubtsi",
        title: "Голубці з м'ясом та рисом",
        collectionId: 0,
        baseServings: 2,
        kcalPerServing: 340,
        proteinG: 21.0,
        fatG: 14.5,
        carbsG: 29.0,
        gramsPerServing: 260,
        ingredients: [
          { name: "Капуста білокачанна", amount: 600, unit: "г" },
          { name: "Фарш свинячо-яловичий", amount: 300, unit: "г" },
          { name: "Рис", amount: 100, unit: "г" },
          { name: "Цибуля ріпчаста", amount: 100, unit: "г" },
          { name: "Томатна паста", amount: 50, unit: "г" }
        ]
      }
    ];

    let allRecipes = [...SAMPLE_RECIPES];
    let currentRecipe = allRecipes[0];
    let currentServings = currentRecipe.baseServings;
    let selectedTheme = "terracotta";
    let autoSeasonEnabled = false;
    let userCollections = [];
    let selectedCollectionId = 0;

    function getSeasonalThemeId(date = new Date()) {
      const m = date.getMonth() + 1;
      if (m >= 3 && m <= 5) return "spring";
      if (m >= 6 && m <= 8) return "summer";
      if (m === 10) return "halloween";
      if (m === 9 || m === 11) return "autumn";
      if (m === 12) return "christmas";
      return "winter";
    }

    function applyThemeToDocument() {
      const effectiveTheme = autoSeasonEnabled ? getSeasonalThemeId() : selectedTheme;
      document.body.setAttribute("data-theme", effectiveTheme);
      renderThemeList();
      const toggle = document.getElementById("autoSeasonToggle");
      if (toggle) toggle.checked = autoSeasonEnabled;
    }

    function renderThemeList() {
      const container = document.getElementById("themeList");
      if (!container) return;
      const effectiveTheme = autoSeasonEnabled ? getSeasonalThemeId() : selectedTheme;
      container.innerHTML = "";
      THEMES.forEach((t) => {
        const div = document.createElement("div");
        div.className = "theme-item" + (effectiveTheme === t.id ? " selected" : "");
        div.onclick = () => selectTheme(t.id);
        div.innerHTML = `
          <div class="theme-left">
            <div class="swatch-box" style="background:${t.box};">
              <span class="dot" style="background:${t.d1};"></span>
              <span class="dot" style="background:${t.d2};"></span>
            </div>
            <div>
              <div class="theme-title">${t.name}</div>
              <div class="theme-desc">${t.desc}</div>
            </div>
          </div>
          <div class="radio"></div>
        `;
        container.appendChild(div);
      });
    }

    async function saveThemePrefs() {
      const uid = getActiveUserId();
      if (uid) {
        localStorage.setItem(`iizhlab_u_${uid}_theme`, selectedTheme);
        localStorage.setItem(`iizhlab_u_${uid}_auto_season`, autoSeasonEnabled ? "1" : "0");
      }
      try {
        await apiRequest("/api/theme", {
          method: "POST",
          body: JSON.stringify({ theme: selectedTheme, auto_season: autoSeasonEnabled })
        });
      } catch (_) {}
    }

    function selectTheme(themeId) {
      selectedTheme = themeId;
      autoSeasonEnabled = false;
      applyThemeToDocument();
      saveThemePrefs();
    }

    function toggleAutoSeason(checked) {
      autoSeasonEnabled = Boolean(checked);
      applyThemeToDocument();
      saveThemePrefs();
    }

    function formatScaledAmount(baseAmount, unit, ratio) {
      if (baseAmount === null || baseAmount === undefined || baseAmount === "") return "";
      const scaled = baseAmount * ratio;
      let formatted;
      if (unit === "г" || unit === "мл") {
        formatted = scaled >= 10 ? Math.round(scaled) : Math.round(scaled * 10) / 10;
      } else {
        formatted = Number.isInteger(scaled) ? scaled : Math.round(scaled * 10) / 10;
      }
      return unit ? `${formatted} ${unit}` : `${formatted}`;
    }

    function renderRecipe() {
      if (!currentRecipe) return;
      document.getElementById("servingsCount").textContent = currentServings;
      document.getElementById("baseServingsHint").textContent = `База: ${currentRecipe.baseServings} порц.`;
      const ratio = currentServings / (currentRecipe.baseServings || 1);

      const list = document.getElementById("ingredientsList");
      list.innerHTML = "";
      const items = currentRecipe.ingredients || [];
      document.getElementById("ingCount").textContent = items.length;

      items.forEach((ing) => {
        const row = document.createElement("div");
        row.className = "ing-row";
        const amountText = formatScaledAmount(ing.amount, ing.unit || "", ratio);
        row.innerHTML = `
          <span>${ing.name}</span>
          <span class="ing-amount">${amountText}</span>
        `;
        list.appendChild(row);
      });

      const kcal = currentRecipe.kcalPerServing ? `🔥 ${currentRecipe.kcalPerServing} ккал на порцію` : "🔥 КБЖВ на порцію";
      const grams = currentRecipe.gramsPerServing ? ` (~${currentRecipe.gramsPerServing} г)` : "";
      document.getElementById("nutritionBox").textContent = kcal + grams;

      const grid = document.getElementById("kbjuGrid");
      grid.innerHTML = `
        <div class="kbju-box"><div class="kbju-val">${currentRecipe.kcalPerServing || 0}</div><div class="kbju-lbl">Ккал</div></div>
        <div class="kbju-box"><div class="kbju-val">${currentRecipe.proteinG || 0} г</div><div class="kbju-lbl">Білки</div></div>
        <div class="kbju-box"><div class="kbju-val">${currentRecipe.fatG || 0} г</div><div class="kbju-lbl">Жири</div></div>
        <div class="kbju-box"><div class="kbju-val">${currentRecipe.carbsG || 0} г</div><div class="kbju-lbl">Вуглеводи</div></div>
      `;
    }

    function changeServings(delta) {
      const next = Math.max(1, Math.min(100, currentServings + delta));
      if (next === currentServings) return;
      currentServings = next;
      renderRecipe();
    }

    function renderRecipeSelector() {
      const sel = document.getElementById("recipeSelect");
      sel.innerHTML = "";
      allRecipes.forEach((r) => {
        const opt = document.createElement("option");
        opt.value = r.id;
        opt.textContent = r.title;
        sel.appendChild(opt);
      });
    }

    function selectRecipe(recipeId) {
      const found = allRecipes.find((r) => String(r.id) === String(recipeId));
      if (!found) return;
      currentRecipe = found;
      currentServings = found.baseServings || 2;
      renderRecipe();
    }

    function renderCollectionsView() {
      const colsEl = document.getElementById("collectionsChips");
      const boxEl = document.getElementById("collectionRecipesBox");
      if (!colsEl || !boxEl) return;

      const chips = [
        `<span class="list-chip ${selectedCollectionId === 0 ? 'active' : ''}" onclick="openCollectionInApp(0)">⭐ Загальні</span>`
      ];
      userCollections.forEach((c) => {
        chips.push(
          `<span class="list-chip ${selectedCollectionId === c.id ? 'active' : ''}" onclick="openCollectionInApp(${c.id})">📁 ${c.name}</span>`
        );
      });
      colsEl.innerHTML = chips.join("");

      const filtered = allRecipes.filter((r) => r.id !== "golubtsi" && Number(r.collectionId || 0) === Number(selectedCollectionId));
      if (filtered.length === 0) {
        boxEl.innerHTML = '<div class="muted" style="padding:8px 0;">У цій колекції поки немає рецептів.</div>';
      } else {
        boxEl.innerHTML = filtered.map((r) => `
          <div class="ing-row" style="cursor:pointer;" onclick="openRecipeFromCollection('${r.id}')">
            <span>🍽️ ${r.title}</span>
            <span class="muted">Відкрити →</span>
          </div>
        `).join("");
      }
    }

    function openCollectionInApp(colId) {
      selectedCollectionId = Number(colId);
      renderCollectionsView();
    }

    function openRecipeFromCollection(recipeId) {
      selectRecipe(recipeId);
      const sel = document.getElementById("recipeSelect");
      if (sel) sel.value = recipeId;
      switchTab("recipes");
    }

    function switchTab(tab) {
      document.getElementById("viewRecipes").classList.toggle("hidden", tab !== "recipes");
      document.getElementById("viewCollections").classList.toggle("hidden", tab !== "collections");
      document.getElementById("viewAirfryers").classList.toggle("hidden", tab !== "airfryers");
      document.getElementById("viewThemes").classList.toggle("hidden", tab !== "themes");
      document.getElementById("viewProfile").classList.toggle("hidden", tab !== "profile");

      document.getElementById("tabBtnRecipes").classList.toggle("active", tab === "recipes");
      document.getElementById("tabBtnCollections").classList.toggle("active", tab === "collections");
      document.getElementById("tabBtnAirfryers").classList.toggle("active", tab === "airfryers");
      document.getElementById("tabBtnProfile").classList.toggle("active", tab === "profile");
    }

    function getActiveUserId() {
      return tg && tg.initDataUnsafe && tg.initDataUnsafe.user ? String(tg.initDataUnsafe.user.id) : "";
    }

    function enforceAccountIsolation() {
      const currentId = getActiveUserId();
      const prevId = sessionStorage.getItem("iizhlab_active_uid");
      if (prevId && currentId && prevId !== currentId) {
        localStorage.clear();
        sessionStorage.clear();
      }
      if (currentId) {
        sessionStorage.setItem("iizhlab_active_uid", currentId);
      }
    }

    async function apiRequest(url, options = {}) {
      enforceAccountIsolation();
      const initData = tg ? (tg.initData || "") : "";
      if (!initData) {
        throw new Error("Відкрийте додаток лише всередині Telegram.");
      }
      const headers = Object.assign({}, options.headers || {}, {
        "Content-Type": "application/json",
        "X-Telegram-Init-Data": initData
      });
      const response = await fetch(url, Object.assign({}, options, { headers, cache: "no-store" }));
      const data = await response.json();
      if (!response.ok) {
        throw new Error(data.error || "Помилка авторизації");
      }
      return data;
    }

    async function createCollection() {
      const inp = document.getElementById("newCollectionInput");
      const statusEl = document.getElementById("collectionStatus");
      const name = (inp.value || "").trim();
      if (!name) return;
      try {
        await apiRequest("/api/collections", { method: "POST", body: JSON.stringify({ name }) });
        inp.value = "";
        statusEl.textContent = "✅ Колекцію створено";
        await loadUserState();
      } catch (e) {
        statusEl.textContent = e.message;
      }
    }

    async function addAirfryer() {
      const inp = document.getElementById("newAirfryerInput");
      const statusEl = document.getElementById("airfryerStatus");
      const model = (inp.value || "").trim();
      if (!model) return;
      try {
        await apiRequest("/api/airfryers", { method: "POST", body: JSON.stringify({ model }) });
        inp.value = "";
        statusEl.textContent = "✅ Аерогриль додано";
        await loadUserState();
      } catch (e) {
        statusEl.textContent = e.message;
      }
    }

    async function loadUserState() {
      try {
        const data = await apiRequest("/api/me");
        selectedTheme = data.theme || "terracotta";
        autoSeasonEnabled = Boolean(data.auto_season);
        applyThemeToDocument();

        if (Array.isArray(data.saved_recipes) && data.saved_recipes.length > 0) {
          allRecipes = [...data.saved_recipes, ...SAMPLE_RECIPES];
          renderRecipeSelector();
          selectRecipe(allRecipes[0].id);
        }

        userCollections = Array.isArray(data.collections) ? data.collections : [];
        renderCollectionsView();

        const afEl = document.getElementById("airfryersChips");
        if (Array.isArray(data.airfryers) && data.airfryers.length > 0) {
          afEl.innerHTML = data.airfryers.map((a) => `<span class="list-chip">🍟 ${a.model}</span>`).join("");
        } else {
          afEl.innerHTML = '<span class="muted">Аерогрилів поки немає.</span>';
        }

        document.getElementById("userTitle").textContent = data.name ? `Привіт, ${data.name}!` : `Користувач #${data.user_id}`;
        document.getElementById("userIdLine").textContent = `Telegram ID: ${data.user_id}`;
        const badge = document.getElementById("premBadge");
        if (data.is_premium) {
          badge.textContent = "👑 Преміум Активно";
          badge.className = "badge prem";
          document.getElementById("premExpiry").textContent = data.expires_at ? `Діє до: ${data.expires_at}` : "";
        } else {
          badge.textContent = "Базовий тариф";
          badge.className = "badge free";
          document.getElementById("premExpiry").textContent = `Використано рецептів цього тижня: ${data.weekly_used}/10`;
        }
        document.getElementById("statsInfo").textContent =
          `Улюблених: ${data.favorites_count} | Колекцій: ${data.collections_count} | Аерогрилів: ${data.airfryers_count}`;
      } catch (err) {
        document.getElementById("userTitle").textContent = "Помилка доступу";
        document.getElementById("statsInfo").textContent = err.message;
      }
    }

    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") {
        loadUserState();
      }
    });

    renderThemeList();
    renderRecipeSelector();
    renderRecipe();
    loadUserState();
  </script>
</body>
</html>
"""


def get_verified_user_from_request(request: web.Request) -> dict | None:
    init_data = request.headers.get("X-Telegram-Init-Data", "").strip()
    return verify_and_extract_tg_user(init_data, TOKEN)


async def webapp_index(request: web.Request) -> web.Response:
    return web.Response(
        text=WEBAPP_HTML,
        content_type="text/html",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
        },
    )


async def api_me(request: web.Request) -> web.Response:
    tg_user = get_verified_user_from_request(request)
    if not tg_user:
        return web.json_response({"error": "Невалідний підпис Telegram initData"}, status=401)

    user_id = int(tg_user["id"])
    is_prem = is_user_premium(user_id)
    profile = get_user_profile(user_id)
    favs = db_get_favorites(user_id)
    cols = db_get_collections(user_id)
    afs = db_get_airfryers(user_id)

    saved_recipes = []
    for f in favs:
        d = f.get("data") or {}
        if isinstance(d.get("ingredients"), list) and d["ingredients"]:
            saved_recipes.append({
                "id": f"fav_{f['id']}",
                "title": f["title"],
                "collectionId": f.get("collection_id") or 0,
                "baseServings": int(d.get("servings") or 2),
                "kcalPerServing": d.get("kcal_per_serving") or 0,
                "proteinG": d.get("protein_g") or 0,
                "fatG": d.get("fat_g") or 0,
                "carbsG": d.get("carbs_g") or 0,
                "gramsPerServing": d.get("grams_per_serving") or 0,
                "ingredients": d["ingredients"],
            })

    return web.json_response(
        {
            "user_id": user_id,
            "name": profile["name"] or tg_user.get("first_name", ""),
            "city": profile["city"],
            "theme": profile["theme"],
            "auto_season": profile["auto_season"],
            "is_premium": is_prem,
            "expires_at": get_premium_expires_at(user_id) if is_prem else "",
            "weekly_used": get_weekly_usage(user_id),
            "favorites_count": len(favs),
            "collections_count": len(cols),
            "collections": cols,
            "airfryers_count": len(afs),
            "airfryers": afs,
            "saved_recipes": saved_recipes,
        },
        headers={"Cache-Control": "no-store"},
    )


async def api_theme(request: web.Request) -> web.Response:
    tg_user = get_verified_user_from_request(request)
    if not tg_user:
        return web.json_response({"error": "Unauthorized"}, status=401)

    user_id = int(tg_user["id"])
    body = await request.json()
    theme = str(body.get("theme", "terracotta")).strip()
    auto_season = bool(body.get("auto_season", False))
    set_user_theme_prefs(user_id, theme, auto_season)
    return web.json_response({"ok": True, "theme": theme, "auto_season": auto_season})


async def api_collections(request: web.Request) -> web.Response:
    tg_user = get_verified_user_from_request(request)
    if not tg_user:
        return web.json_response({"error": "Unauthorized"}, status=401)

    user_id = int(tg_user["id"])
    body = await request.json()
    name = str(body.get("name", "")).strip()
    if not name:
        return web.json_response({"error": "Вкажіть назву колекції"}, status=400)
    col_id = db_add_collection(user_id, name)
    if not col_id:
        return web.json_response({"error": "Ліміт колекцій або дублікат назви"}, status=400)
    return web.json_response({"id": col_id, "name": name})


async def api_add_airfryer(request: web.Request) -> web.Response:
    tg_user = get_verified_user_from_request(request)
    if not tg_user:
        return web.json_response({"error": "Unauthorized"}, status=401)

    user_id = int(tg_user["id"])
    if not is_user_premium(user_id):
        return web.json_response({"error": "Функція доступна лише для Преміум цього акаунту"}, status=403)

    body = await request.json()
    model = str(body.get("model", "")).strip()
    if not model:
        return web.json_response({"error": "Вкажіть модель аерогриля"}, status=400)

    af_id = db_add_airfryer(user_id, model)
    return web.json_response({"id": af_id, "model": model})


# ===================== TELEGRAM BOT HANDLERS =====================

@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    is_prem = is_user_premium(user_id)
    profile = get_user_profile(user_id)
    if not profile["name"] and message.from_user.first_name:
        set_user_name(user_id, message.from_user.first_name)

    await message.answer(
        f"Вітаю у *ЇжLab*!\nВаш ID: `{user_id}`\nСтатус: {'👑 Преміум активний' if is_prem else 'Базовий тариф (10 рецептів/тиждень)'}",
        parse_mode="Markdown",
        reply_markup=get_main_keyboard(is_prem=is_prem),
    )


@dp.callback_query(F.data == "cancel_any_input")
async def cb_cancel_any_input(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    clear_all_waiting_states(user_id)
    is_prem = is_user_premium(user_id)
    await callback.message.answer("Дію скасовано.", reply_markup=get_main_keyboard(is_prem=is_prem))
    await callback.answer()


@dp.callback_query(F.data.startswith("show_col:"))
async def cb_show_collection(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    try:
        col_id = int(callback.data.split(":", 1)[1])
    except Exception:
        col_id = 0
    text, markup = build_favorites_message(user_id, col_id)
    try:
        await callback.message.edit_text(text, parse_mode="Markdown", reply_markup=markup)
    except Exception:
        await callback.message.answer(text, parse_mode="Markdown", reply_markup=markup)
    await callback.answer()


@dp.callback_query(F.data.startswith("move_fav_menu:"))
async def cb_move_fav_menu(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    parts = callback.data.split(":")
    fav_id = int(parts[1])
    back_col_id = int(parts[2]) if len(parts) > 2 else 0
    cols = db_get_collections(user_id)
    builder = InlineKeyboardBuilder()
    builder.button(text="⭐ Загальні улюблені", callback_data=f"move_fav_to:{fav_id}:0:{back_col_id}")
    for c in cols:
        builder.button(text=f"📁 {c['name']}", callback_data=f"move_fav_to:{fav_id}:{c['id']}:{back_col_id}")
    builder.button(text="⬅️ Назад", callback_data=f"show_col:{back_col_id}")
    builder.adjust(1)
    await callback.message.edit_text("📂 Оберіть колекцію для рецепта:", reply_markup=builder.as_markup())
    await callback.answer()


@dp.callback_query(F.data.startswith("move_fav_to:"))
async def cb_move_fav_to(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    parts = callback.data.split(":")
    fav_id = int(parts[1])
    target_col_id = int(parts[2])
    back_col_id = int(parts[3]) if len(parts) > 3 else 0
    db_move_favorite(user_id, fav_id, target_col_id)
    text, markup = build_favorites_message(user_id, back_col_id)
    await callback.message.edit_text(text, parse_mode="Markdown", reply_markup=markup)
    await callback.answer("✅ Переміщено!")


@dp.callback_query(F.data.startswith("del_fav:"))
async def cb_delete_favorite(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    parts = callback.data.split(":")
    fav_id = int(parts[1])
    col_id = int(parts[2]) if len(parts) > 2 else 0
    db_delete_favorite(user_id, fav_id)
    text, markup = build_favorites_message(user_id, col_id)
    await callback.message.edit_text(text, parse_mode="Markdown", reply_markup=markup)
    await callback.answer("🗑 Видалено")


@dp.callback_query(F.data.startswith("open_fav:"))
async def cb_open_favorite(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    fav_id = int(callback.data.split(":", 1)[1])
    favs = db_get_favorites(user_id)
    found = next((f for f in favs if f["id"] == fav_id), None)
    if not found or not found.get("data"):
        await callback.answer("Деталі рецепта не знайдено.", show_alert=True)
        return
    airfryers = db_get_airfryers(user_id)
    msg = format_bright_recipe_message(found["data"], airfryers, source_url=found.get("url", ""))
    try:
        await callback.message.answer(msg[:4090], parse_mode="Markdown")
    except Exception:
        await callback.message.answer(_strip_md_for_plain(msg)[:4090])
    await callback.answer()


@dp.message(F.text.in_({"💎 ЇжLab Преміум", "👑 Преміум Активно"}))
async def handle_premium_menu(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    if is_user_premium(user_id):
        exp = get_premium_expires_at(user_id)
        await message.answer(
            f"👑 *Преміум підписка активна* для акаунту `{user_id}`.\nДіє до: `{exp}`",
            parse_mode="Markdown",
            reply_markup=get_main_keyboard(is_prem=True),
        )
        return

    builder = InlineKeyboardBuilder()
    builder.button(text="⭐ Оформити на 30 днів (150 Stars)", callback_data="buy_premium_stars")
    builder.adjust(1)
    await message.answer(
        "💎 *ЇжLab Преміум* прив'язується персонально до вашого Telegram-акаунту:\n"
        "• Безлімітна генерація рецептів\n"
        "• Необмежена кількість колекцій\n"
        "• Профілі ваших аерогрилів\n\n"
        "Натисніть кнопку нижче для оплати через Telegram Stars:",
        parse_mode="Markdown",
        reply_markup=builder.as_markup(),
    )


@dp.callback_query(F.data == "buy_premium_stars")
async def cb_buy_premium_stars(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    await bot.send_invoice(
        chat_id=callback.message.chat.id,
        title="ЇжLab Преміум (30 днів)",
        description=f"Персональна підписка ЇжLab для Telegram ID {user_id}",
        payload=f"premium_30d:{user_id}",
        currency="XTR",
        prices=[LabeledPrice(label="ЇжLab Преміум 30 днів", amount=150)],
    )
    await callback.answer()


@dp.pre_checkout_query()
async def process_pre_checkout(pre_checkout_query: PreCheckoutQuery):
    payload = pre_checkout_query.invoice_payload or ""
    expected_prefix = f"premium_30d:{pre_checkout_query.from_user.id}"
    if payload != expected_prefix:
        await bot.answer_pre_checkout_query(
            pre_checkout_query.id,
            ok=False,
            error_message="Невідповідність акаунту платника. Спробуйте створити рахунок заново.",
        )
        return
    await bot.answer_pre_checkout_query(pre_checkout_query.id, ok=True)


@dp.message(F.successful_payment)
async def process_successful_payment(message: types.Message):
    payment = message.successful_payment
    payer_id = message.from_user.id
    if payment.invoice_payload != f"premium_30d:{payer_id}":
        logging.warning("Невідповідність payload при оплаті: payer=%s payload=%s", payer_id, payment.invoice_payload)
        return

    activated = activate_user_premium(
        user_id=payer_id,
        days=30,
        charge_id=payment.telegram_payment_charge_id,
        amount=payment.total_amount,
        currency=payment.currency,
    )
    if activated:
        await message.answer(
            f"🎉 Оплата успішна! Преміум активовано персонально для акаунту `{payer_id}` на 30 днів.",
            parse_mode="Markdown",
            reply_markup=get_main_keyboard(is_prem=True),
        )


@dp.message(F.text == "⭐ Улюблені рецепти")
async def handle_favorites(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    text, markup = build_favorites_message(user_id, 0)
    await message.answer(text, parse_mode="Markdown", reply_markup=markup)


@dp.message(F.text == "📁 Колекції")
async def handle_collections(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    cols = db_get_collections(user_id)
    builder = InlineKeyboardBuilder()
    builder.button(text="⭐ Загальні улюблені", callback_data="show_col:0")
    for c in cols:
        builder.button(text=f"📁 {c['name']}", callback_data=f"show_col:{c['id']}")
    builder.button(text="➕ Створити нову колекцію", callback_data="new_collection_prompt")
    builder.adjust(1)
    await message.answer("📁 *Ваші колекції рецептів:*", parse_mode="Markdown", reply_markup=builder.as_markup())


@dp.callback_query(F.data == "new_collection_prompt")
async def cb_new_collection_prompt(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    cols = db_get_collections(user_id)
    if not is_user_premium(user_id) and len(cols) >= 3:
        await callback.answer("На базовому тарифі доступно до 3 колекцій. Потрібен Преміум.", show_alert=True)
        return
    clear_all_waiting_states(user_id)
    WAITING_FOR_COLLECTION_NAME.add(user_id)
    await callback.message.answer("📁 Введіть назву нової колекції:", reply_markup=get_cancel_keyboard())
    await callback.answer()


@dp.message(F.text == "🍟 Мої аерогрилі")
async def handle_airfryers(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    if not is_user_premium(user_id):
        await message.answer(
            "🍟 Керування профілями аерогрилів доступне лише з підпискою *ЇжLab Преміум*.",
            parse_mode="Markdown",
            reply_markup=get_main_keyboard(is_prem=False),
        )
        return
    afs = db_get_airfryers(user_id)
    lines = ["🍟 *Ваші аерогрилі:*"]
    if afs:
        for a in afs:
            lines.append(f"• {_strip_md_for_plain(a['model'])}")
    else:
        lines.append("Поки що не додано жодного пристрою.")
    WAITING_FOR_AIRFRYER.add(user_id)
    lines.append("\nНадішліть назву моделі аерогриля, щоб додати її, або натисніть Скасувати:")
    await message.answer("\n".join(lines), parse_mode="Markdown", reply_markup=get_cancel_keyboard())


@dp.message(F.text == "👤 Профіль / Місто")
async def handle_profile(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    profile = get_user_profile(user_id)
    is_prem = is_user_premium(user_id)
    WAITING_FOR_CITY_UPDATE.add(user_id)
    await message.answer(
        f"👤 *Профіль*\nID: `{user_id}`\nІм'я: {_strip_md_for_plain(profile['name']) or '—'}\nМісто: {_strip_md_for_plain(profile['city']) or '—'}\n"
        f"Тариф: {'👑 Преміум' if is_prem else 'Базовий'}\n\nНадішліть нову назву міста для оновлення або натисніть Скасувати:",
        parse_mode="Markdown",
        reply_markup=get_cancel_keyboard(),
    )


@dp.message(F.text == "📖 Допомога")
async def handle_help(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    is_prem = is_user_premium(user_id)
    await message.answer(
        "🍽️ Надішліть назву страви або посилання на рецепт, щоб отримати яскравий рецепт із КБЖВ, інгредієнтами та кроками приготування.",
        reply_markup=get_main_keyboard(is_prem=is_prem),
    )


@dp.message(F.text)
async def handle_text_message(message: types.Message):
    user_id = message.from_user.id
    text = (message.text or "").strip()
    if not text:
        return

    is_prem = is_user_premium(user_id)

    if text.startswith("http://") or text.startswith("https://"):
        clear_all_waiting_states(user_id)

    if user_id in WAITING_FOR_COLLECTION_NAME:
        WAITING_FOR_COLLECTION_NAME.discard(user_id)
        col_id = db_add_collection(user_id, text)
        if col_id:
            await message.answer(f"✅ Колекцію «{text}» створено!", reply_markup=get_main_keyboard(is_prem=is_prem))
        else:
            await message.answer(
                "Не вдалося створити колекцію (перевірте ліміт або унікальність назви).",
                reply_markup=get_main_keyboard(is_prem=is_prem),
            )
        return

    if user_id in WAITING_FOR_AIRFRYER:
        WAITING_FOR_AIRFRYER.discard(user_id)
        if not is_prem:
            await message.answer("Потрібна активна підписка Преміум.", reply_markup=get_main_keyboard(is_prem=False))
            return
        db_add_airfryer(user_id, text)
        await message.answer(f"✅ Аерогриль «{text}» додано!", reply_markup=get_main_keyboard(is_prem=True))
        return

    if user_id in WAITING_FOR_CITY_UPDATE:
        WAITING_FOR_CITY_UPDATE.discard(user_id)
        set_user_city(user_id, text)
        await message.answer(f"✅ Місто оновлено: {text}", reply_markup=get_main_keyboard(is_prem=is_prem))
        return

    if not check_and_increment_recipe_limit(user_id):
        await message.answer(
            "Ви вичерпали тижневий ліміт (10 рецептів). Оформіть *💎 ЇжLab Преміум* для безлімітного доступу.",
            parse_mode="Markdown",
            reply_markup=get_main_keyboard(is_prem=False),
        )
        return

    wait_msg = await message.answer("⏳ Готую яскравий рецепт із КБЖВ...")
    try:
        recipe_dict, formatted_msg, source_url = await generate_recipe_payload(text, user_id)
        LAST_RECIPES_BY_USER[user_id] = recipe_dict
        db_add_favorite(
            user_id=user_id,
            title=recipe_dict["title"],
            url=source_url,
            collection_id=0,
            recipe_data=json.dumps(recipe_dict, ensure_ascii=False),
        )
        try:
            await wait_msg.edit_text(formatted_msg[:4090], parse_mode="Markdown")
        except Exception as md_err:
            logging.warning("Markdown edit_text fallback: %s", md_err)
            await wait_msg.edit_text(_strip_md_for_plain(formatted_msg)[:4090])
    except Exception as e:
        logging.error("Помилка генерації рецепта: %s", e, exc_info=True)
        err_short = str(e)[:180]
        await wait_msg.edit_text(f"Не вдалося згенерувати рецепт ({err_short}). Перевірте GEMINI_API_KEY або спробуйте ще раз.")


async def start_web_server():
    app = web.Application()
    app.router.add_get("/webapp", webapp_index)
    app.router.add_get("/api/me", api_me)
    app.router.add_post("/api/theme", api_theme)
    app.router.add_post("/api/collections", api_collections)
    app.router.add_post("/api/airfryers", api_add_airfryer)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    logging.info("WebApp сервер запущено на порту %s", PORT)


async def main():
    if WEBAPP_URL and WEBAPP_URL.startswith("https://"):
        try:
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(text="ЇжLab App", web_app=WebAppInfo(url=WEBAPP_URL))
            )
        except Exception as e:
            logging.warning("Не вдалося оновити кнопку меню WebApp: %s", e)

    await start_web_server()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
