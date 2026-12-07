import os
import re
import json
import asyncio
import logging
import sqlite3
from pathlib import Path
from datetime import datetime, timedelta
from urllib.parse import quote, urlparse, unquote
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

logging.basicConfig(level=logging.INFO)

bot = Bot(token=TOKEN)
dp = Dispatcher()

ai_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

MESSAGE_RECIPES = {}
PENDING_RECIPE_REQUESTS = {}
WAITING_FOR_AIRFRYER = set()
WAITING_FOR_COLLECTION_NAME = set()
WAITING_FOR_ONBOARDING_NAME = set()
WAITING_FOR_ONBOARDING_CITY = set()
WAITING_FOR_CITY_UPDATE = set()

BASE_DIR = Path(__file__).resolve().parent
DB_DIR = "/data" if os.path.isdir("/data") else str(BASE_DIR)
DB_FILE = os.path.join(DB_DIR, "recipes_lab.db")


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
            city TEXT
        )
    """)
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
    conn.commit()
    conn.close()


init_db()


def get_user_profile(user_id: int):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT name, city FROM user_profiles WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()
    conn.close()
    if row:
        return {"name": row[0] or "", "city": row[1] or ""}
    return {"name": "", "city": ""}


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


def activate_user_premium(user_id: int, days: int = 30):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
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


def build_favorites_message(user_id: int, collection_id: int = 0):
    favs = db_get_favorites(user_id, collection_id)
    cols = db_get_collections(user_id)

    col_name = "⭐ Загальні улюблені рецепти"
    if collection_id != 0:
        found_col = next((c for c in cols if c["id"] == collection_id), None)
        if found_col:
            col_name = f"📁 Колекція: {found_col['name']}"

    text = f"{col_name}\n\n"
    if not favs:
        text += "У цій папці поки немає збережених рецептів.\n"

    builder = InlineKeyboardBuilder()
    row_sizes = []

    for idx, item in enumerate(favs, 1):
        fav_id = item["id"]
        title = item["title"]
        url = item["url"]
        text += f"{idx}. **{title}**\n"
        if url:
            builder.button(text=f"▶️ {idx}. {title[:16]}...", url=url)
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
        parts = [p for p in path.split("/") if p and p not in ("reel", "reels", "p", "watch", "shorts", "video")]
        if parts:
            slug = re.sub(r"[-_]+", " ", parts[-1]).strip()
            if len(slug) > 3 and not re.fullmatch(r"[A-Za-z0-9_-]{8,15}", slug):
                return slug
    except Exception:
        pass
    return ""


def generate_with_fallback(contents, use_search: bool = False) -> str:
    if not ai_client:
        raise RuntimeError("Не вказано GEMINI_API_KEY у змінних середовища Railway.")

    preferred_models = [
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
        "gemini-3-flash-preview",
        "gemini-2.5-pro",
    ]
    last_error = None
    tried = set()

    config = None
    if use_search:
        try:
            config = genai_types.GenerateContentConfig(
                tools=[{"google_search": {}}]
            )
        except Exception:
            config = None

    for model_name in preferred_models:
        tried.add(model_name)
        try:
            kwargs = {"model": model_name, "contents": contents}
            if config:
                kwargs["config"] = config
            response = ai_client.models.generate_content(**kwargs)
            if response and response.text:
                return response.text
        except Exception as e:
            last_error = e
            if config:
                try:
                    response = ai_client.models.generate_content(model=model_name, contents=contents)
                    if response and response.text:
                        return response.text
                except Exception as e2:
                    last_error = e2

    try:
        for m in ai_client.models.list():
            raw_name = getattr(m, "name", "")
            clean_name = raw_name.replace("models/", "")
            if not clean_name or clean_name in tried:
                continue
            skip_words = ("embedding", "imagen", "veo", "tts", "audio", "image", "aqa", "bison", "gecko")
            if any(w in clean_name.lower() for w in skip_words):
                continue
            tried.add(clean_name)
            try:
                response = ai_client.models.generate_content(model=clean_name, contents=contents)
                if response and response.text:
                    return response.text
            except Exception as e:
                last_error = e
    except Exception as e:
        last_error = e

    raise RuntimeError(f"Помилка моделі Gemini: {last_error}")


async def download_valid_image_bytes(image_url: str) -> bytes | None:
    if not image_url or not image_url.startswith("http"):
        return None
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        "Referer": "https://www.google.com/"
    }
    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
            async with session.get(image_url, allow_redirects=True) as resp:
                if resp.status == 200:
                    ct = resp.headers.get("Content-Type", "").lower()
                    if "image" in ct or any(image_url.lower().split("?")[0].endswith(ext) for ext in (".jpg", ".jpeg", ".png", ".webp")):
                        data = await resp.read()
                        if len(data) > 2048:
                            return data
    except Exception as e:
        logging.warning("Не вдалося завантажити фото %s: %s", image_url, e)
    return None


async def fetch_page_metadata(url: str) -> dict:
    headers = {
        "User-Agent": "Mozilla/5.0 (Linux; Android 13; SM-G991B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36",
        "Accept-Language": "uk-UA,uk;q=0.9,en-US;q=0.8,en;q=0.7",
    }
    meta = {"title": "", "description": "", "image": ""}
    clean_url = url.split("?")[0]
    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
            if "youtube.com" in url or "youtu.be" in url:
                oembed_url = f"https://www.youtube.com/oembed?url={quote(url, safe='')}&format=json"
                async with session.get(oembed_url) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        meta["title"] = data.get("title", "")
                        if data.get("thumbnail_url"):
                            meta["image"] = data.get("thumbnail_url", "")
                        return meta
            elif "tiktok.com" in url:
                oembed_url = f"https://www.tiktok.com/oembed?url={quote(url, safe='')}"
                async with session.get(oembed_url) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        meta["title"] = data.get("title", "")
                        if data.get("thumbnail_url"):
                            meta["image"] = data.get("thumbnail_url", "")
                        return meta
            elif "instagram.com" in url:
                for ig_oembed in (
                    f"https://www.instagram.com/oembed/?url={quote(clean_url, safe='')}",
                    f"https://api.instagram.com/oembed/?url={quote(clean_url, safe='')}",
                ):
                    try:
                        async with session.get(ig_oembed) as resp:
                            if resp.status == 200:
                                data = await resp.json(content_type=None)
                                if data.get("title"):
                                    meta["title"] = data.get("title", "")
                                if data.get("thumbnail_url"):
                                    meta["image"] = data.get("thumbnail_url", "")
                                return meta
                    except Exception:
                        pass

            og_headers = {
                "User-Agent": "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)",
                "Accept-Language": "uk-UA,uk;q=0.9,en-US;q=0.8,en;q=0.7",
            }
            async with session.get(clean_url if "instagram.com" in url else url, headers=og_headers, allow_redirects=True) as resp:
                if resp.status == 200:
                    html = await resp.text(errors="ignore")
                    og_title = re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']', html, re.I)
                    if not og_title:
                        og_title = re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:title["\']', html, re.I)
                    og_desc = re.search(r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']+)["\']', html, re.I)
                    if not og_desc:
                        og_desc = re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:description["\']', html, re.I)
                    og_image = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']', html, re.I)
                    if not og_image:
                        og_image = re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']', html, re.I)

                    if og_title:
                        meta["title"] = og_title.group(1).strip()
                    if og_desc:
                        meta["description"] = og_desc.group(1).strip()
                    if og_image:
                        meta["image"] = og_image.group(1).strip().replace("&amp;", "&")
    except Exception as e:
        logging.warning("Не вдалося отримати метадані з %s: %s", url, e)
    return meta


async def find_real_food_image_url(dish_query: str) -> str:
    headers = {"User-Agent": "YizhLabRecipeBot/1.0 (https://t.me/XARCHI_BOT)"}
    try:
        timeout = aiohttp.ClientTimeout(total=8)
        async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
            en_query = dish_query
            try:
                tr_prompt = f"Translate this dish name into 2-4 simple English words for a food photo search. Return ONLY the English words: '{dish_query}'"
                tr_res = await asyncio.to_thread(generate_with_fallback, tr_prompt, False)
                if tr_res and len(tr_res.strip()) < 60:
                    en_query = re.sub(r"[^a-zA-Z0-9\s]", "", tr_res).strip()
            except Exception:
                pass

            for q_str in (en_query, dish_query):
                if not q_str:
                    continue
                ov_url = f"https://api.openverse.org/v1/images/?q={quote(q_str + ' food')}&page_size=5"
                try:
                    async with session.get(ov_url) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            for item in data.get("results", []):
                                img_u = item.get("url") or item.get("thumbnail")
                                if img_u and img_u.startswith("http"):
                                    return img_u
                except Exception:
                    pass

                wm_url = (
                    f"https://commons.wikimedia.org/w/api.php?action=query&generator=search"
                    f"&gsrsearch={quote(q_str)}&gsrnamespace=6&gsrlimit=5&prop=imageinfo&iiprop=url&format=json"
                )
                try:
                    async with session.get(wm_url) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            pages = data.get("query", {}).get("pages", {})
                            for p in pages.values():
                                iinfo = p.get("imageinfo", [])
                                if iinfo and iinfo[0].get("url"):
                                    u = iinfo[0]["url"]
                                    if any(u.lower().endswith(ext) for ext in (".jpg", ".jpeg", ".png", ".webp")):
                                        return u
                except Exception:
                    pass
    except Exception:
        pass
    return ""


async def search_real_food_image_bytes(dish_query: str) -> bytes | None:
    img_u = await find_real_food_image_url(dish_query)
    if img_u:
        b = await download_valid_image_bytes(img_u)
        if b:
            return b
    return None


def resolve_city_stores(city: str):
    c = (city or "").strip().lower()
    stores_catalog = [
        {
            "name": "Сільпо",
            "search_url": "https://silpo.ua/search?find={q}",
            "cities": ["київ", "запоріжжя", "дніпро", "львів", "одеса", "харків", "вінниця", "полтава", "черкаси", "житомир", "суми", "рівне", "луцьк", "тернопіль", "івано-франківськ", "ужгород", "хмельницький", "чернівці", "кропивницький", "миколаїв", "херсон", "чернігів", "кривий ріг", "маріуполь", "біла церква", "бровари", "ірпінь", "буча"]
        },
        {
            "name": "АТБ-Маркет",
            "search_url": "https://www.atbmarket.com/catalog/search?query={q}",
            "cities": ["київ", "запоріжжя", "дніпро", "львів", "одеса", "харків", "вінниця", "полтава", "черкаси", "житомир", "суми", "рівне", "луцьк", "тернопіль", "івано-франківськ", "ужгород", "хмельницький", "чернівці", "кропивницький", "миколаїв", "херсон", "чернігів", "кривий ріг", "кам'янське", "нікополь", "мелітополь", "бердянськ", "павлоград", "кременчук"]
        },
        {
            "name": "VARUS",
            "search_url": "https://varus.ua/search?q={q}",
            "cities": ["київ", "запоріжжя", "дніпро", "кривий ріг", "кам'янське", "нікополь", "павлоград", "бровари", "вишгород"]
        },
        {
            "name": "Ашан (Zakaz)",
            "search_url": "https://auchan.zakaz.ua/uk/search/?q={q}",
            "cities": ["київ", "запоріжжя", "дніпро", "львів", "одеса", "харків", "кривий ріг", "житомир", "чернівці"]
        },
        {
            "name": "NOVUS (Zakaz)",
            "search_url": "https://novus.zakaz.ua/uk/search/?q={q}",
            "cities": ["київ", "бровари", "ірпінь", "буча", "вишневе", "бориспіль", "рівне", "тернопіль", "житомир", "миколаїв"]
        },
        {
            "name": "METRO (Zakaz)",
            "search_url": "https://metro.zakaz.ua/uk/search/?q={q}",
            "cities": ["київ", "запоріжжя", "дніпро", "львів", "одеса", "харків", "вінниця", "полтава", "житомир", "рівне", "івано-франківськ", "чернівці", "кривий ріг", "миколаїв"]
        },
        {
            "name": "Рукавичка",
            "search_url": "https://rukavychka.ua/?s={q}&post_type=product",
            "cities": ["львів", "івано-франківськ", "тернопіль", "луцьк", "рівне", "хмельницький", "ужгород"]
        },
        {
            "name": "Таврія В (Zakaz)",
            "search_url": "https://tavriav.zakaz.ua/uk/search/?q={q}",
            "cities": ["одеса", "миколаїв", "херсон", "харків", "хмельницький", "чорноморськ", "ізмаїл"]
        },
        {
            "name": "РОСТ",
            "search_url": "https://rost.kh.ua/search?q={q}",
            "cities": ["харків"]
        },
        {
            "name": "Класс",
            "search_url": "https://klassmarket.ua/search?q={q}",
            "cities": ["харків"]
        }
    ]
    if not c:
        return [s for s in stores_catalog if s["name"] in ("Сільпо", "АТБ-Маркет", "VARUS")]

    matched = [s for s in stores_catalog if any(city_item in c or c in city_item for city_item in s["cities"])]
    if not matched:
        return [s for s in stores_catalog if s["name"] in ("Сільпо", "АТБ-Маркет", "VARUS")]
    return matched


AIRFRYER_KEYWORDS = ("аерогриль", "аерогрилі", "айрогриль", "айрогрилі", "airfryer", "air fryer", "мультипіч", "мультипечі")


def has_airfryer_mention(text: str) -> bool:
    low = (text or "").lower()
    return any(w in low for w in AIRFRYER_KEYWORDS)


async def generate_structured_recipe(user_id: int, user_text: str, selected_airfryer: str = "", force_airfryer: bool = False) -> dict:
    url_match = re.search(r"(https?://\S+)", user_text)
    source_url = url_match.group(1) if url_match else ""
    extra_text = user_text.replace(source_url, "").strip() if source_url else user_text

    context_block = ""
    is_fallback_mode = False
    page_image = ""

    if source_url:
        meta = await fetch_page_metadata(source_url)
        page_image = meta.get("image", "")
        slug_hint = extract_slug_hint(source_url)
        extracted_info = []
        title_val = meta.get("title", "").strip()
        if title_val and title_val.lower() not in ("instagram", "tiktok", "youtube"):
            extracted_info.append(f"Заголовок: {title_val}")
        if meta.get("description"):
            extracted_info.append(f"Опис: {meta['description']}")
        if slug_hint:
            extracted_info.append(f"Підказка: {slug_hint}")
        if extra_text:
            extracted_info.append(f"Запит: {extra_text}")

        if extracted_info:
            context_block = "\n".join(extracted_info)
        else:
            is_fallback_mode = True
            context_block = f"Посилання: {source_url}. Опис недоступний через захист соцмережі, підбери популярний смачний рецепт страви, якщо вказано додатковий текст: {extra_text}"
    else:
        context_block = f"Назва страви або запит: {user_text}"

    is_prem = is_user_premium(user_id)
    profile = get_user_profile(user_id)
    user_city = profile.get("city", "").strip()
    city_stores = resolve_city_stores(user_city)
    store_names_str = ", ".join([s["name"] for s in city_stores])

    wants_airfryer = force_airfryer or bool(selected_airfryer) or has_airfryer_mention(context_block + " " + user_text)

    if wants_airfryer:
        model_label = f" моделі '{selected_airfryer}'" if selected_airfryer else ""
        airfryer_instruction = (
            f"Страву готуємо в аерогрилі (мультипечі){model_label}. "
            "Обов'язково заповни поле airfryer_mode (температура, час та короткі поради для аерогриля)."
        )
    else:
        airfryer_instruction = (
            "ВАЖЛИВО: Користувач НЕ просив готувати в аерогрилі, і в рецепті не згадується аерогриль/мультипіч. "
            "Залиш поле airfryer_mode порожнім рядком \"\" і НЕ згадуй аерогриль у кроках приготування!"
        )

    prompt = (
        f"Запит користувача:\n{context_block}\n"
        f"{airfryer_instruction}\n"
        f"Місто користувача: '{user_city or 'не вказано'}'. Доступні супермаркети у цьому місті: {store_names_str}.\n"
        "Поверни відповідь ВИКЛЮЧНО у форматі валідного JSON (без ```json та без будь-якого зайвого тексту) українською мовою за такою структурою:\n"
        "{\n"
        '  "title": "Назва страви",\n'
        '  "servings": 2,\n'
        '  "chef_tip": "Коротка порада від шефа (1 речення)",\n'
        '  "airfryer_mode": "",\n'
        '  "kbzhu_portion": {"kcal": 265, "p": 24, "f": 9, "c": 22},\n'
        '  "kbzhu_100g": {"kcal": 145, "p": 13, "f": 5, "c": 12},\n'
        '  "ingredients": [\n'
        '    {"name": "Назва продукту", "emoji": "🥩", "amount": 400, "unit": "г", "kcal_100g": 165, "p_100g": 31, "f_100g": 3.6, "c_100g": 0, "store": "Назва магазину"}\n'
        "  ],\n"
        '  "steps": [\n'
        '    "Крок 1...",\n'
        '    "Крок 2..."\n'
        "  ]\n"
        "}\n"
        "Правила для JSON:\n"
        "- kbzhu_portion та kbzhu_100g — об'єкти з числами (калорії kcal, білки p, жири f, вуглеводи c) на 1 порцію та на 100 г готової страви.\n"
        "- Для кожного інгредієнта вкажи релевантне емодзі (emoji, наприклад 🥕, 🍗, 🍚, 🧅, 🧀, 🥚), базову назву продукту українською (без зайвих слів, щоб легко шукалось у супермаркеті), числове amount, unit ('г', 'мл', 'шт.', 'ст. л.', 'ч. л.'), а також точні КБЖВ цього продукту на 100 г (kcal_100g, p_100g, f_100g, c_100g).\n"
        f"- У полі store обирай ТІЛЬКИ магазини зі списку доступних у місті ({store_names_str}), надаючи перевагу Сільпо, АТБ-Маркет та VARUS."
    )

    raw_resp = await asyncio.to_thread(generate_with_fallback, prompt, wants_airfryer)
    cleaned_json = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_resp.strip(), flags=re.I)

    try:
        recipe_obj = json.loads(cleaned_json)
    except Exception:
        m = re.search(r"\{[\s\S]*\}", cleaned_json)
        if m:
            recipe_obj = json.loads(m.group(0))
        else:
            raise ValueError("Не вдалося розпізнати структуру рецепта від AI.")

    title = recipe_obj.get("title", "Рецепт").strip()
    if not page_image or not page_image.startswith("http"):
        page_image = await find_real_food_image_url(title)

    store_map = {s["name"].lower(): s for s in city_stores}
    default_store = city_stores[0] if city_stores else {"name": "Сільпо", "search_url": "https://silpo.ua/search?find={q}"}

    enriched_ingredients = []
    for ing in recipe_obj.get("ingredients", []):
        ing_name = str(ing.get("name", "")).strip()
        ing_emoji = str(ing.get("emoji", "🥗") or "🥗").strip()
        try:
            ing_amount = float(ing.get("amount", 1))
        except Exception:
            ing_amount = 1.0
        ing_unit = str(ing.get("unit", "шт.")).strip()
        raw_store = str(ing.get("store", default_store["name"])).strip()

        matched_store = default_store
        for s_key, s_val in store_map.items():
            if s_key in raw_store.lower() or raw_store.lower() in s_key:
                matched_store = s_val
                break

        store_url = matched_store["search_url"].format(q=quote(ing_name))
        enriched_ingredients.append({
            "name": ing_name,
            "emoji": ing_emoji,
            "amount": ing_amount,
            "unit": ing_unit,
            "kcal_100g": round(float(ing.get("kcal_100g", 0) or 0), 1),
            "p_100g": round(float(ing.get("p_100g", 0) or 0), 1),
            "f_100g": round(float(ing.get("f_100g", 0) or 0), 1),
            "c_100g": round(float(ing.get("c_100g", 0) or 0), 1),
            "store": matched_store["name"],
            "store_url": store_url,
            "checked": False
        })

    af_mode_val = str(recipe_obj.get("airfryer_mode", "") or "").strip() if wants_airfryer else ""

    kp = recipe_obj.get("kbzhu_portion") or {}
    k100 = recipe_obj.get("kbzhu_100g") or {}
    kbzhu_portion = {
        "kcal": round(float(kp.get("kcal", 0) or 0)),
        "p": round(float(kp.get("p", 0) or 0), 1),
        "f": round(float(kp.get("f", 0) or 0), 1),
        "c": round(float(kp.get("c", 0) or 0), 1),
    }
    kbzhu_100g = {
        "kcal": round(float(k100.get("kcal", 0) or 0)),
        "p": round(float(k100.get("p", 0) or 0), 1),
        "f": round(float(k100.get("f", 0) or 0), 1),
        "c": round(float(k100.get("c", 0) or 0), 1),
    }

    return {
        "title": title,
        "servings": int(recipe_obj.get("servings", 2) or 2),
        "chef_tip": recipe_obj.get("chef_tip", ""),
        "airfryer_mode": af_mode_val,
        "kbzhu_portion": kbzhu_portion,
        "kbzhu_100g": kbzhu_100g,
        "ingredients": enriched_ingredients,
        "steps": recipe_obj.get("steps", []),
        "image_url": page_image,
        "source_url": source_url,
        "is_fallback": is_fallback_mode,
        "city": user_city,
        "city_stores": [{"name": s["name"], "url": s["search_url"].format(q=quote(title))} for s in city_stores],
        "is_premium": is_prem
    }


def format_recipe_markdown(recipe_data: dict) -> str:
    lines = []
    if recipe_data.get("is_fallback"):
        lines.append("⚠️ *Рецепт підготовано на основі аналогу через захист соцмережі!*\n")

    lines.append(f"🍽️ **{recipe_data['title']}** (на {recipe_data.get('servings', 2)} порц.)\n")

    if recipe_data.get("chef_tip"):
        lines.append(f"📝 **Порада від шефа:** {recipe_data['chef_tip']}\n")

    if recipe_data.get("airfryer_mode"):
        lines.append(f"🍟 **Режим аерогриля:** {recipe_data['airfryer_mode']}\n")

    lines.append("🛒 **Інгредієнти:**")
    for ing in recipe_data.get("ingredients", []):
        amt = int(ing["amount"]) if float(ing["amount"]).is_integer() else ing["amount"]
        em = ing.get("emoji", "•")
        lines.append(f"{em} {ing['name']} — {amt} {ing['unit']}")
    lines.append("")

    lines.append("👩‍🍳 **Приготування:**")
    for idx, step in enumerate(recipe_data.get("steps", []), 1):
        lines.append(f"{idx}. {step}")

    kp = recipe_data.get("kbzhu_portion") or {}
    k100 = recipe_data.get("kbzhu_100g") or {}
    if kp.get("kcal"):
        lines.append(
            f"\n🔥 **КБЖВ на порцію:** {kp['kcal']} ккал (🥩 Б: {kp['p']}г, 🥑 Ж: {kp['f']}г, 🌾 В: {kp['c']}г)"
        )
    if k100.get("kcal"):
        lines.append(
            f"⚖️ **КБЖВ на 100 г:** {k100['kcal']} ккал (🥩 Б: {k100['p']}г, 🥑 Ж: {k100['f']}г, 🌾 В: {k100['c']}г)"
        )

    return "\n".join(lines)


def format_shopping_list_markdown(recipe_data: dict) -> str:
    city_label = f" ({recipe_data['city']})" if recipe_data.get("city") else ""
    lines = [
        f"🛍️ **Список покупок для страви «{recipe_data.get('title', 'Рецепт')}»{city_label}:**\n",
        "_Натисніть на продукт, щоб відкрити пошук у магазині:_\n"
    ]
    for ing in recipe_data.get("ingredients", []):
        amt = int(ing["amount"]) if float(ing["amount"]).is_integer() else ing["amount"]
        em = ing.get("emoji", "•")
        lines.append(f"{em} [{ing['name']} ({amt} {ing['unit']}) — {ing['store']}]({ing['store_url']})")

    stores = recipe_data.get("city_stores", [])
    if stores:
        store_links = " | ".join([f"[{s['name']}]({s['url']})" for s in stores])
        lines.append(f"\n🏪 **Магазини вашого міста:** {store_links}")

    return "\n".join(lines)


async def send_welcome_menu(message: types.Message, user_id: int):
    is_prem = is_user_premium(user_id)
    profile = get_user_profile(user_id)
    user_name = profile["name"] if profile and profile.get("name") else "Друже"
    user_city = profile["city"] if profile and profile.get("city") else "не вказано"

    inline_kb = InlineKeyboardBuilder()
    has_webapp = bool(WEBAPP_URL and WEBAPP_URL.startswith("https://"))
    if has_webapp:
        inline_kb.button(text="📱 Відкрити додаток ЇжLab App", web_app=WebAppInfo(url=WEBAPP_URL))
        inline_kb.adjust(1)

    welcome_text = (
        f"Привіт, {user_name}! Я 🥙 ЇжLab 🔎\n\n"
        f"📍 Твоє місто: {user_city}\n\n"
        "Твій персональний AI-шеф для найкращих рецептів та аерогрилів!\n\n"
        "🔥 Що є всередині бота та Mini App:\n"
        "• 📱 Внутрішній додаток ЇжLab — створення рецептів вручну або через AI, автоматичний перерахунок КБЖВ (на порцію та 100 г) і список покупок.\n"
        "• 🛍️ Список покупок (окремою кнопкою під рецептом) — перехід на сайти магазинів вашого міста (Сільпо, АТБ, VARUS тощо).\n"
        "• 🍟 Мульти-аерогриль (Преміум) — збереження моделей ваших мультипечей і точний підбір температур.\n"
        "• 📁 Колекції рецептів — перенесення зі «Загальних» у власні папки."
    )

    try:
        await message.answer(
            welcome_text,
            reply_markup=inline_kb.as_markup() if has_webapp else None
        )
    except Exception as e:
        logging.error("Помилка відправки інлайн-кнопки WebApp: %s", e)
        await message.answer(welcome_text)

    await message.answer("Оберіть дію в меню нижче 👇", reply_markup=get_main_keyboard(is_prem))


@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    if not is_user_authorized(user_id):
        await message.answer("🔐 Привіт! Цей бот захищений паролем.\n\nБудь ласка, введіть секретний пароль доступу:")
        return

    profile = get_user_profile(user_id)
    if not profile or not profile.get("name"):
        WAITING_FOR_ONBOARDING_NAME.add(user_id)
        await message.answer("👋 Вітаю у ЇжLab! Давайте познайомимось.\n\nЯк вас звати?")
        return
    if not profile.get("city"):
        WAITING_FOR_ONBOARDING_CITY.add(user_id)
        await message.answer(f"Радий знайомству, {profile['name']}! 😊\n\nЗ якого ви міста? (Це допоможе підказувати магазини саме вашого міста у списку покупок)")
        return

    await send_welcome_menu(message, user_id)


@dp.message(Command("profile"))
@dp.message(F.text == "👤 Профіль / Місто")
async def cmd_profile(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    if not is_user_authorized(user_id):
        await message.answer("🔐 Спочатку введіть правильний пароль доступу!")
        return

    profile = get_user_profile(user_id) or {"name": "Не вказано", "city": "Не вказано"}
    builder = InlineKeyboardBuilder()
    builder.button(text="✏️ Змінити ім'я", callback_data="edit_profile_name")
    builder.button(text="🏙 Змінити місто", callback_data="edit_profile_city")
    builder.adjust(1)

    await message.answer(
        f"👤 **Ваш профіль:**\n\n"
        f"• Ім'я: **{profile['name'] or 'Не вказано'}**\n"
        f"• Місто: **{profile['city'] or 'Не вказано'}**\n\n"
        "Місто використовується у Преміум-версії для підбору супермаркетів, які є саме у вашому населеному пункті.",
        reply_markup=builder.as_markup(),
        parse_mode="Markdown"
    )


@dp.callback_query(lambda c: c.data == "edit_profile_name")
async def cb_edit_profile_name(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    clear_all_waiting_states(user_id)
    WAITING_FOR_ONBOARDING_NAME.add(user_id)
    await callback.message.answer("✏️ Введіть ваше нове ім'я:", reply_markup=get_cancel_keyboard())
    await callback.answer()


@dp.callback_query(lambda c: c.data == "edit_profile_city")
async def cb_edit_profile_city(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    clear_all_waiting_states(user_id)
    WAITING_FOR_CITY_UPDATE.add(user_id)
    await callback.message.answer(
        "🏙 Введіть назву вашого міста (наприклад: Запоріжжя, Київ, Львів, Дніпро):",
        reply_markup=get_cancel_keyboard()
    )
    await callback.answer()


@dp.callback_query(lambda c: c.data == "cancel_any_input")
async def cb_cancel_any_input(callback: types.CallbackQuery):
    clear_all_waiting_states(callback.from_user.id)
    await callback.answer("Скасовано")
    try:
        await callback.message.delete()
    except Exception:
        pass


@dp.message(Command("grant_prem"))
async def cmd_grant_prem(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    if user_id != ADMIN_ID or ADMIN_ID == 0:
        return
    parts = message.text.split()
    if len(parts) < 2:
        await message.answer("Використання: `/grant_prem user_id`", parse_mode="Markdown")
        return
    try:
        target_id = int(parts[1])
        activate_user_premium(target_id, days=365)
        await message.answer(f"✅ Успішно видано Преміум на 1 рік для користувача `{target_id}`!", parse_mode="Markdown")
    except Exception as e:
        await message.answer(f"Помилка: {e}")


@dp.message(Command("help"))
@dp.message(F.text == "📖 Допомога")
async def cmd_help(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    if not is_user_authorized(user_id):
        await message.answer("🔐 Спочатку введіть правильний пароль доступу!")
        return

    is_prem = is_user_premium(user_id)
    await message.answer(
        "📖 **Довідка по роботі з ЇжLab:**\n\n"
        "1️⃣ **Mini App («📱 Відкрити ЇжLab App»):** Додаток всередині Telegram, де можна створювати рецепти через AI або додавати власні вручну, змінювати вагу продуктів із миттєвим перерахунком КБЖВ та купувати інгредієнти в магазинах вашого міста.\n"
        "2️⃣ **Рецепти в чаті:** Надішліть посилання на соцмережу (Instagram, TikTok, YouTube) або назву страви.\n"
        "3️⃣ **Список покупок:** Натисніть кнопку «🛍️ Список покупок» під рецептом, щоб отримати прямі посилання на товари у магазинах вашого міста.\n"
        "4️⃣ **Мої аерогрилі (Преміум):** Додавайте моделі своїх мультипечей у вкладці «🍟 Мої аерогрилі» для точного підбору режимів.",
        reply_markup=get_main_keyboard(is_prem),
        parse_mode="Markdown"
    )


@dp.message(Command("premium"))
@dp.message(F.text.in_({"💎 ЇжLab Преміум", "👑 Преміум Активно"}))
async def cmd_premium(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    if not is_user_authorized(user_id):
        await message.answer("🔐 Спочатку введіть правильний пароль доступу!")
        return

    if is_user_premium(user_id):
        conn = sqlite3.connect(DB_FILE)
        cursor = conn.cursor()
        cursor.execute("SELECT expires_at FROM user_subscriptions WHERE user_id = ?", (user_id,))
        row = cursor.fetchone()
        conn.close()
        exp_str = row[0] if row else "Назавжди (Адмін)"
        await message.answer(
            f"👑 **У вас активна підписка ЇжLab Преміум!**\n\n"
            f"⏳ Термін дії до: **{exp_str}**\n\n"
            "Вам доступні безліміт рецептів, безліміт колекцій, окремий список покупок із переходом на сайти магазинів вашого міста та додавання власних моделей аерогрилів!",
            reply_markup=get_main_keyboard(True),
            parse_mode="Markdown"
        )
        return

    builder = InlineKeyboardBuilder()
    builder.button(text="⭐ Преміум на 1 місяць (150 Stars)", callback_data="buy_prem_150")
    builder.button(text="🔥 Преміум на 1 рік (1500 Stars)", callback_data="buy_prem_1500")
    builder.adjust(1)

    await message.answer(
        "💎 **ЇжLab Преміум**\n\n"
        "Отримайте максимум можливостей:\n"
        "• ♾️ **Безліміт рецептів** (без ліміту в 10 рецептів на тиждень)\n"
        "• 🛍️ **Розумний список покупок** із прямим переходом на сайти супермаркетів вашого міста\n"
        "• 🍟 **Мої аерогрилі** — збереження моделей ваших мультипечей та адаптація під них\n"
        "• 📁 **Безліміт колекцій** (більше ніж 3 папки)\n\n"
        "Оберіть зручний тариф:",
        reply_markup=builder.as_markup(),
        parse_mode="Markdown"
    )


@dp.callback_query(lambda c: c.data in ("buy_prem_150", "buy_prem_1500"))
async def cb_buy_prem(callback: types.CallbackQuery):
    await callback.answer()
    if callback.data == "buy_prem_150":
        prices = [LabeledPrice(label="ЇжLab Преміум (1 місяць)", amount=150)]
        payload = "premium_monthly_150"
        desc = "Підписка на 1 місяць: безліміт рецептів, колекцій, аерогрилів та список покупок"
    else:
        prices = [LabeledPrice(label="ЇжLab Преміум (1 рік)", amount=1500)]
        payload = "premium_yearly_1500"
        desc = "Вигідна підписка на 1 рік"

    await bot.send_invoice(
        chat_id=callback.from_user.id,
        title="ЇжLab Преміум",
        description=desc,
        payload=payload,
        currency="XTR",
        prices=prices
    )


@dp.pre_checkout_query()
async def pre_checkout_handler(pre_checkout_query: types.PreCheckoutQuery):
    await bot.answer_pre_checkout_query(pre_checkout_query.id, ok=True)


@dp.message(F.successful_payment)
async def successful_payment_handler(message: types.Message):
    user_id = message.from_user.id
    payment = message.successful_payment
    if payment.invoice_payload == "premium_monthly_150":
        activate_user_premium(user_id, days=30)
    elif payment.invoice_payload == "premium_yearly_1500":
        activate_user_premium(user_id, days=365)

    await message.answer(
        "🎉 **Вітаємо! Оплата пройшла успішно!**\n\n"
        "Ваша підписка **ЇжLab Преміум** активована! 👑\n"
        "Тепер вам доступний безліміт рецептів, колекцій, збереження аерогрилів та список покупок із переходом у магазини.",
        reply_markup=get_main_keyboard(is_prem=True),
        parse_mode="Markdown"
    )


@dp.message(Command("airfryers"))
@dp.message(F.text == "🍟 Мої аерогрилі")
async def cmd_airfryers(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    if not is_user_authorized(user_id):
        await message.answer("🔐 Спочатку введіть правильний пароль доступу!")
        return

    if not is_user_premium(user_id):
        builder = InlineKeyboardBuilder()
        builder.button(text="⭐ Преміум на 1 місяць (150 Stars)", callback_data="buy_prem_150")
        builder.button(text="🔥 Преміум на 1 рік (1500 Stars)", callback_data="buy_prem_1500")
        builder.adjust(1)
        await message.answer(
            "💎 **Додавання власних моделей аерогрилів доступне лише у ЇжLab Преміум!**\n\n"
            "Підключіть Преміум, щоб зберігати моделі ваших мультипечей та отримувати точні режими температури й часу під кожну з них:",
            reply_markup=builder.as_markup(),
            parse_mode="Markdown"
        )
        return

    fryers = db_get_airfryers(user_id)
    builder = InlineKeyboardBuilder()
    text = "🍟 **Ваші збережені аерогрилі:**\n\n"
    if not fryers:
        text += "У вас поки немає збережених аерогрилів.\n"
    else:
        for f in fryers:
            text += f"🔹 {f['model']}\n"
            builder.button(text=f"🗑 Видалити: {f['model'][:18]}", callback_data=f"del_af:{f['id']}")
        builder.adjust(1)

    builder.row(types.InlineKeyboardButton(text="➕ Додати аерогриль", callback_data="add_airfryer_prompt"))
    await message.answer(text, reply_markup=builder.as_markup(), parse_mode="Markdown")


@dp.callback_query(lambda c: c.data == "add_airfryer_prompt")
async def cb_add_airfryer_prompt(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    clear_all_waiting_states(user_id)
    if not is_user_premium(user_id):
        builder = InlineKeyboardBuilder()
        builder.button(text="⭐ Преміум на 1 місяць (150 Stars)", callback_data="buy_prem_150")
        builder.button(text="🔥 Преміум на 1 рік (1500 Stars)", callback_data="buy_prem_1500")
        builder.adjust(1)
        await callback.message.answer(
            "💎 **Додавання аерогрилів доступне лише у ЇжLab Преміум!**",
            reply_markup=builder.as_markup(),
            parse_mode="Markdown"
        )
        await callback.answer()
        return

    WAITING_FOR_AIRFRYER.add(user_id)
    builder = InlineKeyboardBuilder()
    builder.button(text="❌ Скасувати", callback_data="cancel_af_input")
    builder.adjust(1)
    await callback.message.answer(
        "✏️ Напишіть назву та модель вашого аерогриля (наприклад: *Philips NA221/00* або *Cosori 6.4L*):",
        reply_markup=builder.as_markup(),
        parse_mode="Markdown"
    )
    await callback.answer()


@dp.callback_query(lambda c: c.data == "cancel_af_input")
async def cb_cancel_af(callback: types.CallbackQuery):
    WAITING_FOR_AIRFRYER.discard(callback.from_user.id)
    await callback.answer("Скасовано")
    try:
        await callback.message.delete()
    except Exception:
        pass


@dp.callback_query(lambda c: c.data and c.data.startswith("del_af:"))
async def cb_delete_airfryer(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    try:
        af_id = int(callback.data.split(":", 1)[1])
        db_delete_airfryer(user_id, af_id)
        await callback.answer("🗑 Аерогриль видалено!", show_alert=True)
        fryers = db_get_airfryers(user_id)
        builder = InlineKeyboardBuilder()
        text = "🍟 **Ваші збережені аерогрилі:**\n\n"
        if not fryers:
            text += "У вас поки немає збережених аерогрилів.\n"
        else:
            for f in fryers:
                text += f"🔹 {f['model']}\n"
                builder.button(text=f"🗑 Видалити: {f['model'][:18]}", callback_data=f"del_af:{f['id']}")
            builder.adjust(1)
        builder.row(types.InlineKeyboardButton(text="➕ Додати аерогриль", callback_data="add_airfryer_prompt"))
        await callback.message.edit_text(text, reply_markup=builder.as_markup(), parse_mode="Markdown")
    except Exception as e:
        await callback.answer(f"Помилка: {e}", show_alert=True)


@dp.message(Command("collections"))
@dp.message(F.text == "📁 Колекції")
async def cmd_collections(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    if not is_user_authorized(user_id):
        await message.answer("🔐 Спочатку введіть правильний пароль доступу!")
        return

    text, markup = build_favorites_message(user_id, collection_id=0)
    await message.answer(text, reply_markup=markup, parse_mode="Markdown")


@dp.callback_query(lambda c: c.data and c.data.startswith("show_col:"))
async def cb_show_collection(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    try:
        col_id = int(callback.data.split(":", 1)[1])
    except ValueError:
        col_id = 0

    text, markup = build_favorites_message(user_id, collection_id=col_id)
    try:
        await callback.message.edit_text(text, reply_markup=markup, parse_mode="Markdown")
    except Exception:
        await callback.message.answer(text, reply_markup=markup, parse_mode="Markdown")
    await callback.answer()


@dp.callback_query(lambda c: c.data and c.data.startswith("move_fav_menu:"))
async def cb_move_fav_menu(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    parts = callback.data.split(":")
    try:
        fav_id = int(parts[1])
        current_col_id = int(parts[2])
    except ValueError:
        await callback.answer("⚠️ Помилка запиту", show_alert=True)
        return

    cols = db_get_collections(user_id)
    builder = InlineKeyboardBuilder()
    if current_col_id != 0:
        builder.button(text="⭐ Загальні улюблені", callback_data=f"do_move_fav:{fav_id}:0:{current_col_id}")
    for c in cols:
        if c["id"] != current_col_id:
            builder.button(text=f"📁 {c['name']}", callback_data=f"do_move_fav:{fav_id}:{c['id']}:{current_col_id}")
    builder.button(text="🔙 Назад", callback_data=f"show_col:{current_col_id}")
    builder.adjust(1)

    await callback.message.edit_text(
        "📂 **Оберіть колекцію, куди перенести цей рецепт:**",
        reply_markup=builder.as_markup(),
        parse_mode="Markdown"
    )
    await callback.answer()


@dp.callback_query(lambda c: c.data and c.data.startswith("do_move_fav:"))
async def cb_do_move_fav(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    parts = callback.data.split(":")
    try:
        fav_id = int(parts[1])
        target_col_id = int(parts[2])
        source_col_id = int(parts[3])
    except ValueError:
        await callback.answer("⚠️ Помилка перенесення", show_alert=True)
        return

    moved = db_move_favorite(user_id, fav_id, target_col_id)
    if moved:
        await callback.answer("✅ Рецепт перенесено!", show_alert=False)
    else:
        await callback.answer("⚠️ Не вдалося перенести рецепт.", show_alert=True)

    text, markup = build_favorites_message(user_id, collection_id=source_col_id)
    await callback.message.edit_text(text, reply_markup=markup, parse_mode="Markdown")


@dp.callback_query(lambda c: c.data == "new_collection_prompt")
async def cb_new_collection_prompt(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    clear_all_waiting_states(user_id)
    cols = db_get_collections(user_id)
    if not is_user_premium(user_id) and len(cols) >= 3:
        builder = InlineKeyboardBuilder()
        builder.button(text="💎 Оформити Преміум", callback_data="buy_prem_prompt")
        builder.adjust(1)
        await callback.message.answer(
            "📁 У вас вже є 3 безкоштовні колекції.\n"
            "Щоб створювати більше колекцій без обмежень, оформіть **ЇжLab Преміум**!",
            reply_markup=builder.as_markup(),
            parse_mode="Markdown"
        )
        await callback.answer()
        return

    WAITING_FOR_COLLECTION_NAME.add(user_id)
    builder = InlineKeyboardBuilder()
    builder.button(text="❌ Скасувати", callback_data="cancel_col_input")
    builder.adjust(1)
    await callback.message.answer(
        "📁 Напишіть назву нової колекції (наприклад: *«Сніданки»*, *«Десерти»*):",
        reply_markup=builder.as_markup(),
        parse_mode="Markdown"
    )
    await callback.answer()


@dp.callback_query(lambda c: c.data == "buy_prem_prompt")
async def cb_buy_prem_prompt(callback: types.CallbackQuery):
    builder = InlineKeyboardBuilder()
    builder.button(text="⭐ Преміум на 1 місяць (150 Stars)", callback_data="buy_prem_150")
    builder.button(text="🔥 Преміум на 1 рік (1500 Stars)", callback_data="buy_prem_1500")
    builder.adjust(1)
    await callback.message.answer(
        "💎 **Функція доступна у ЇжLab Преміум!**\n\n"
        "Хочете підключити Преміум, щоб отримати розумний список покупок по магазинах вашого міста, безліміт рецептів, аерогрилів та колекцій?",
        reply_markup=builder.as_markup(),
        parse_mode="Markdown"
    )
    await callback.answer()


@dp.callback_query(lambda c: c.data == "show_shopping_list")
async def cb_show_shopping_list(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    if not is_user_premium(user_id):
        builder = InlineKeyboardBuilder()
        builder.button(text="⭐ Преміум на 1 місяць (150 Stars)", callback_data="buy_prem_150")
        builder.button(text="🔥 Преміум на 1 рік (1500 Stars)", callback_data="buy_prem_1500")
        builder.adjust(1)
        await callback.message.answer(
            "💎 **Список покупок із прямими посиланнями на магазини вашого міста доступний у ЇжLab Преміум!**\n\n"
            "Хочете підключити Преміум?",
            reply_markup=builder.as_markup(),
            parse_mode="Markdown"
        )
        await callback.answer()
        return

    msg_id = callback.message.message_id
    recipe_info = MESSAGE_RECIPES.get(msg_id)
    if not recipe_info or not recipe_info.get("data"):
        await callback.answer("⚠️ Дані рецепта застаріли. Згенеруйте рецепт ще раз.", show_alert=True)
        return

    try:
        recipe_data = json.loads(recipe_info["data"])
    except Exception:
        await callback.answer("⚠️ Помилка читання списку покупок.", show_alert=True)
        return

    shop_text = format_shopping_list_markdown(recipe_data)
    await callback.message.answer(shop_text, parse_mode="Markdown", disable_web_page_preview=True)
    await callback.answer()


@dp.callback_query(lambda c: c.data == "adapt_airfryer")
async def cb_adapt_airfryer(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    msg_id = callback.message.message_id
    recipe_info = MESSAGE_RECIPES.get(msg_id)
    if not recipe_info or not recipe_info.get("title"):
        await callback.answer("⚠️ Дані рецепта застаріли. Надішліть запит ще раз.", show_alert=True)
        return

    title = recipe_info["title"]
    fryers = db_get_airfryers(user_id) if is_user_premium(user_id) else []
    if len(fryers) > 1:
        PENDING_RECIPE_REQUESTS[user_id] = f"{title} в аерогрилі"
        builder = InlineKeyboardBuilder()
        for f in fryers:
            safe_model = f['model'].replace(":", "-")
            builder.button(text=f"🍟 {f['model']}", callback_data=f"pick_af:{f['id']}:{safe_model}")
        builder.adjust(1)
        await callback.message.answer(
            "🍟 У вас збережено кілька аерогрилів. Оберіть, у якому з них будете готувати:",
            reply_markup=builder.as_markup(),
            parse_mode="Markdown"
        )
        await callback.answer()
        return

    selected_af = fryers[0]['model'] if len(fryers) == 1 else ""
    await callback.answer()
    await process_recipe_generation(callback.message, user_id, f"{title} в аерогрилі", selected_airfryer=selected_af, force_airfryer=True)


@dp.callback_query(lambda c: c.data == "cancel_col_input")
async def cb_cancel_col(callback: types.CallbackQuery):
    WAITING_FOR_COLLECTION_NAME.discard(callback.from_user.id)
    await callback.answer("Скасовано")
    try:
        await callback.message.delete()
    except Exception:
        pass


@dp.callback_query(lambda c: c.data and c.data.startswith("del_fav:"))
async def cb_delete_favorite(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    parts = callback.data.split(":")
    try:
        fav_id = int(parts[1])
        col_id = int(parts[2]) if len(parts) > 2 else 0
    except ValueError:
        await callback.answer("⚠️ Некоректний запит.", show_alert=True)
        return

    deleted = db_delete_favorite(user_id, fav_id)
    if deleted:
        await callback.answer("🗑 Рецепт видалено!", show_alert=False)
        text, markup = build_favorites_message(user_id, collection_id=col_id)
        try:
            await callback.message.edit_text(text, reply_markup=markup, parse_mode="Markdown")
        except Exception:
            await callback.message.answer(text, reply_markup=markup, parse_mode="Markdown")
    else:
        await callback.answer("ℹ️ Рецепт уже видалено.", show_alert=True)


@dp.message(Command("favorites"))
@dp.message(F.text == "⭐ Улюблені рецепти")
async def cmd_favorites(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    if not is_user_authorized(user_id):
        await message.answer("🔐 Спочатку введіть правильний пароль доступу!")
        return

    text, markup = build_favorites_message(user_id, collection_id=0)
    await message.answer(text, reply_markup=markup, parse_mode="Markdown")


@dp.callback_query(lambda c: c.data == "save_fav_prompt")
async def cb_save_fav_prompt(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    msg_id = callback.message.message_id
    recipe_info = MESSAGE_RECIPES.get(msg_id, {"title": "Рецепт", "url": "", "data": ""})
    cols = db_get_collections(user_id)
    if not cols:
        added = db_add_favorite(user_id, recipe_info["title"], recipe_info["url"], collection_id=0, recipe_data=recipe_info.get("data", ""))
        if added:
            await callback.answer("✅ Збережено в улюблені!", show_alert=True)
        else:
            await callback.answer("ℹ️ Рецепт уже в улюблених!", show_alert=True)
        return

    builder = InlineKeyboardBuilder()
    builder.button(text="⭐ Загальні улюблені", callback_data=f"save_to_col:0:{msg_id}")
    for c in cols:
        builder.button(text=f"📁 {c['name']}", callback_data=f"save_to_col:{c['id']}:{msg_id}")
    builder.adjust(1)
    await callback.message.answer("📁 Оберіть колекцію для збереження:", reply_markup=builder.as_markup())
    await callback.answer()


@dp.callback_query(lambda c: c.data and c.data.startswith("save_to_col:"))
async def cb_save_to_collection(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    parts = callback.data.split(":")
    try:
        col_id = int(parts[1])
        orig_msg_id = int(parts[2]) if len(parts) > 2 else callback.message.message_id
    except ValueError:
        col_id = 0
        orig_msg_id = callback.message.message_id

    recipe_info = MESSAGE_RECIPES.get(orig_msg_id, {"title": "Рецепт", "url": "", "data": ""})
    added = db_add_favorite(user_id, recipe_info["title"], recipe_info["url"], collection_id=col_id, recipe_data=recipe_info.get("data", ""))
    if added:
        await callback.answer("✅ Успішно збережено в колекцію!", show_alert=True)
    else:
        await callback.answer("ℹ️ Рецепт уже в списку!", show_alert=True)
    try:
        await callback.message.delete()
    except Exception:
        pass


@dp.callback_query(lambda c: c.data and c.data.startswith("pick_af:"))
async def cb_pick_airfryer(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    parts = callback.data.split(":")
    af_model = parts[2] if len(parts) > 2 else "Аерогриль"

    query_text = PENDING_RECIPE_REQUESTS.pop(user_id, "")
    if not query_text:
        await callback.answer("⚠️ Час запиту минув. Будь ласка, надішліть запит знову.", show_alert=True)
        return

    await callback.answer()
    await process_recipe_generation(callback.message, user_id, query_text, selected_airfryer=af_model, force_airfryer=True)


async def process_recipe_generation(message: types.Message, user_id: int, user_text: str, selected_airfryer: str = "", force_airfryer: bool = False):
    status_msg = await message.answer("🔍 Витягую рецепт та шукаю апетитне фото...")
    try:
        recipe_data = await generate_structured_recipe(user_id, user_text, selected_airfryer=selected_airfryer, force_airfryer=force_airfryer)
        recipe_text = format_recipe_markdown(recipe_data)
        recipe_title = recipe_data["title"]
        source_url = recipe_data.get("source_url", "")
        page_image = recipe_data.get("image_url", "")
        is_prem = recipe_data.get("is_premium", False)
        recipe_json_str = json.dumps(recipe_data, ensure_ascii=False)

        photo_bytes = None
        if page_image and page_image.startswith("http"):
            photo_bytes = await download_valid_image_bytes(page_image)
        if not photo_bytes:
            photo_bytes = await search_real_food_image_bytes(recipe_title)

        await status_msg.delete()

        keyboard = InlineKeyboardBuilder()
        cols = db_get_collections(user_id)
        if cols:
            keyboard.button(text="⭐ Зберегти в колекцію", callback_data="save_fav_prompt")
        else:
            keyboard.button(text="⭐ Зберегти в улюблені", callback_data="save_fav_prompt")

        if is_prem:
            keyboard.button(text="🛍️ Список покупок (магазини)", callback_data="show_shopping_list")
        else:
            keyboard.button(text="🛍️ Список покупок (Преміум)", callback_data="show_shopping_list")

        if not recipe_data.get("airfryer_mode"):
            keyboard.button(text="🍟 Адаптувати під аерогриль", callback_data="adapt_airfryer")

        if WEBAPP_URL and WEBAPP_URL.startswith("https://"):
            keyboard.button(text="📱 Змінити кількість продуктів в App", web_app=WebAppInfo(url=WEBAPP_URL))

        if source_url:
            keyboard.button(text="🔗 Дивитися оригінал", url=source_url)
        keyboard.adjust(1)

        if photo_bytes:
            try:
                input_photo = BufferedInputFile(photo_bytes, filename="dish.jpg")
                sent_msg = await message.answer_photo(
                    photo=input_photo,
                    caption=recipe_text[:1024],
                    reply_markup=keyboard.as_markup() if len(recipe_text) <= 1024 else None,
                    parse_mode="Markdown"
                )
                MESSAGE_RECIPES[sent_msg.message_id] = {"title": recipe_title, "url": source_url, "data": recipe_json_str}
                if len(recipe_text) > 1024:
                    sent_msg2 = await message.answer(
                        text=recipe_text[1024:],
                        reply_markup=keyboard.as_markup(),
                        parse_mode="Markdown"
                    )
                    MESSAGE_RECIPES[sent_msg2.message_id] = {"title": recipe_title, "url": source_url, "data": recipe_json_str}
                return
            except Exception as img_err:
                logging.warning("Помилка відправки фото в Telegram: %s", img_err)

        sent_msg = await message.answer(
            text=recipe_text,
            reply_markup=keyboard.as_markup(),
            parse_mode="Markdown"
        )
        MESSAGE_RECIPES[sent_msg.message_id] = {"title": recipe_title, "url": source_url, "data": recipe_json_str}

    except Exception as e:
        logging.error("Помилка генерації рецепта: %s", e)
        await status_msg.edit_text(f"⚠️ Помилка AI: {str(e)[:250]}")


@dp.message()
async def handle_message(message: types.Message):
    user_text = (message.text or message.caption or "").strip()
    user_id = message.from_user.id
    if not user_text:
        return

    if not is_user_authorized(user_id):
        if SECRET_PASSWORD and user_text == SECRET_PASSWORD:
            authorize_user_in_db(user_id)
            profile = get_user_profile(user_id)
            if not profile or not profile.get("name"):
                WAITING_FOR_ONBOARDING_NAME.add(user_id)
                await message.answer("✅ Пароль вірний! Доступ відкрито 🎉\n\nЯк вас звати?")
                return
            await send_welcome_menu(message, user_id)
        else:
            await message.answer("❌ Неправильний пароль. Спробуйте ще раз:")
        return

    if user_id in WAITING_FOR_ONBOARDING_NAME:
        WAITING_FOR_ONBOARDING_NAME.discard(user_id)
        set_user_name(user_id, user_text)
        profile = get_user_profile(user_id)
        if not profile or not profile.get("city"):
            WAITING_FOR_ONBOARDING_CITY.add(user_id)
            await message.answer(
                f"Приємно познайомитись, {user_text}! 😊\n\n"
                "З якого ви міста? (Це потрібно для підбору магазинів саме вашого міста у списку покупок)"
            )
        else:
            is_prem = is_user_premium(user_id)
            await message.answer(f"✅ Ім'я оновлено на {user_text}!", reply_markup=get_main_keyboard(is_prem))
        return

    if user_id in WAITING_FOR_ONBOARDING_CITY:
        WAITING_FOR_ONBOARDING_CITY.discard(user_id)
        set_user_city(user_id, user_text)
        await send_welcome_menu(message, user_id)
        return

    if user_id in WAITING_FOR_CITY_UPDATE:
        WAITING_FOR_CITY_UPDATE.discard(user_id)
        set_user_city(user_id, user_text)
        is_prem = is_user_premium(user_id)
        await message.answer(
            f"✅ Місто оновлено на {user_text}! 🏙",
            reply_markup=get_main_keyboard(is_prem)
        )
        return

    if user_id in WAITING_FOR_AIRFRYER:
        WAITING_FOR_AIRFRYER.discard(user_id)
        if not is_user_premium(user_id):
            await message.answer("💎 Додавання аерогрилів доступне лише у ЇжLab Преміум!", reply_markup=get_main_keyboard(False))
            return
        db_add_airfryer(user_id, user_text)
        fryers_count = len(db_get_airfryers(user_id))
        await message.answer(
            f"✅ Аерогриль успішно додано! (Всього збережено: {fryers_count}) 🍟",
            reply_markup=get_main_keyboard(True)
        )
        return

    if user_id in WAITING_FOR_COLLECTION_NAME:
        WAITING_FOR_COLLECTION_NAME.discard(user_id)
        col_id = db_add_collection(user_id, user_text)
        is_prem = is_user_premium(user_id)
        if col_id:
            await message.answer(
                f"✅ Колекцію «{user_text}» створено! 📁",
                reply_markup=get_main_keyboard(is_prem)
            )
        else:
            builder = InlineKeyboardBuilder()
            builder.button(text="💎 Оформити Преміум", callback_data="buy_prem_prompt")
            builder.adjust(1)
            await message.answer(
                "⚠️ Не вдалося створити колекцію. Можливо, ви досягли ліміту у 3 колекції для безкоштовного тарифу. Оформіть Преміум для безліміту!",
                reply_markup=builder.as_markup()
            )
        return

    if not check_and_increment_recipe_limit(user_id):
        builder = InlineKeyboardBuilder()
        builder.button(text="⭐ Преміум на 1 місяць (150 Stars)", callback_data="buy_prem_150")
        builder.button(text="🔥 Преміум на 1 рік (1500 Stars)", callback_data="buy_prem_1500")
        builder.adjust(1)
        await message.answer(
            "⏳ Ви вичерпали ліміт у **10 безкоштовних рецептів на тиждень**!\n\n"
            "Оформіть **ЇжLab Преміум**, щоб отримати безліміт рецептів без обмежень:",
            reply_markup=builder.as_markup(),
            parse_mode="Markdown"
        )
        return

    airfryers = db_get_airfryers(user_id) if is_user_premium(user_id) else []
    needs_airfryer_check = has_airfryer_mention(user_text)

    if needs_airfryer_check and len(airfryers) > 1:
        PENDING_RECIPE_REQUESTS[user_id] = user_text
        builder = InlineKeyboardBuilder()
        for f in airfryers:
            safe_model = f['model'].replace(":", "-")
            builder.button(text=f"🍟 {f['model']}", callback_data=f"pick_af:{f['id']}:{safe_model}")
        builder.adjust(1)
        await message.answer(
            "🍟 У вас збережено кілька аерогрилів. Оберіть, у якому з них будете готувати:",
            reply_markup=builder.as_markup(),
            parse_mode="Markdown"
        )
        return

    selected_af = airfryers[0]['model'] if (needs_airfryer_check and len(airfryers) == 1) else ""
    await process_recipe_generation(
        message,
        user_id,
        user_text,
        selected_airfryer=selected_af,
        force_airfryer=needs_airfryer_check
    )


# ==================== TELEGRAM MINI APP (WEBAPP + API) ====================

async def health_check(request):
    return web.Response(text="🥙ЇжLab🔎 Recipe Bot & Mini App is running!")


async def serve_webapp(request):
    candidates = [
        BASE_DIR / "webapp_index.html",
        BASE_DIR / "webapp" / "index.html",
        BASE_DIR / "index.html",
        Path("/data/webapp_index.html"),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return web.FileResponse(str(candidate))
    return web.Response(text="WebApp UI not found", status=404)


async def api_bootstrap(request):
    user_id = int(request.query.get("user_id", "0"))
    if not user_id:
        return web.json_response({"error": "missing user_id"}, status=400)

    profile = get_user_profile(user_id)
    is_prem = is_user_premium(user_id)
    airfryers = db_get_airfryers(user_id) if is_prem else []
    collections = db_get_collections(user_id)
    favorites = db_get_favorites(user_id, collection_id=None)
    weekly_used = get_weekly_usage(user_id)
    city_stores = resolve_city_stores(profile.get("city", ""))

    return web.json_response({
        "user_id": user_id,
        "profile": profile,
        "is_premium": is_prem,
        "weekly_used": weekly_used,
        "weekly_limit": None if is_prem else 10,
        "airfryers": airfryers,
        "collections": collections,
        "favorites": favorites,
        "city_stores": [{"name": s["name"], "search_url": s["search_url"]} for s in city_stores]
    })


async def api_generate_recipe(request):
    body = await request.json()
    user_id = int(body.get("user_id", 0))
    query = str(body.get("query", "")).strip()
    airfryer = str(body.get("airfryer", "")).strip()

    if not user_id:
        return web.json_response({"error": "Відкрийте додаток безпосередньо через кнопку в Telegram боті"}, status=400)
    if not query:
        return web.json_response({"error": "Вкажіть запит або посилання"}, status=400)

    if not check_and_increment_recipe_limit(user_id):
        return web.json_response({
            "error": "limit_reached",
            "message": "Вичерпано ліміт 10 безкоштовних рецептів на тиждень. Оформіть Преміум!"
        }, status=403)

    try:
        recipe_data = await generate_structured_recipe(
            user_id,
            query,
            selected_airfryer=airfryer if is_user_premium(user_id) else "",
            force_airfryer=bool(airfryer) or has_airfryer_mention(query)
        )
        return web.json_response({"recipe": recipe_data})
    except Exception as e:
        logging.error("API generate error: %s", e)
        return web.json_response({"error": str(e)}, status=500)


async def api_calculate_manual_recipe(request):
    body = await request.json()
    user_id = int(body.get("user_id", 0))
    title = str(body.get("title", "")).strip()
    servings = max(1, int(body.get("servings", 2) or 2))
    raw_ingredients = body.get("ingredients", [])
    steps = [str(s).strip() for s in body.get("steps", []) if str(s).strip()]

    if not user_id or not title or not raw_ingredients:
        return web.json_response({"error": "Заповніть назву страви та хоча б один продукт"}, status=400)

    profile = get_user_profile(user_id)
    user_city = profile.get("city", "").strip()
    city_stores = resolve_city_stores(user_city)
    default_store = city_stores[0] if city_stores else {"name": "Сільпо", "search_url": "https://silpo.ua/search?find={q}"}

    ing_lines = "\n".join([f"- {i.get('name')} ({i.get('amount')} {i.get('unit')})" for i in raw_ingredients])
    prompt = (
        f"Користувач вручну ввів рецепт страви '{title}' на {servings} порц. з такими інгредієнтами:\n"
        f"{ing_lines}\n"
        "Поверни ВИКЛЮЧНО валідний JSON (без ```json) українською мовою:\n"
        "{\n"
        '  "kbzhu_portion": {"kcal": 0, "p": 0, "f": 0, "c": 0},\n'
        '  "kbzhu_100g": {"kcal": 0, "p": 0, "f": 0, "c": 0},\n'
        '  "ingredients": [\n'
        '    {"name": "Назва продукту", "emoji": "🥕", "kcal_100g": 0, "p_100g": 0, "f_100g": 0, "c_100g": 0}\n'
        "  ]\n"
        "}\n"
        "Розрахуй точні КБЖВ кожного продукту на 100 г (kcal_100g, p_100g, f_100g, c_100g), підбери релевантне емодзі (emoji) до кожного продукту, "
        "а також порахуй сумарні КБЖВ на 1 порцію (kbzhu_portion) та на 100 г готової страви (kbzhu_100g)."
    )

    ai_meta = {}
    try:
        raw_resp = await asyncio.to_thread(generate_with_fallback, prompt, False)
        cleaned_json = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_resp.strip(), flags=re.I)
        ai_meta = json.loads(cleaned_json)
    except Exception as e:
        logging.warning("Помилка AI-розрахунку ручного рецепта: %s", e)

    ai_ings = ai_meta.get("ingredients", [])
    enriched_ingredients = []
    for idx, ing in enumerate(raw_ingredients):
        ing_name = str(ing.get("name", "")).strip()
        try:
            ing_amount = float(ing.get("amount", 100))
        except Exception:
            ing_amount = 100.0
        ing_unit = str(ing.get("unit", "г")).strip()
        meta_item = ai_ings[idx] if idx < len(ai_ings) else {}
        store_obj = city_stores[idx % len(city_stores)] if city_stores else default_store

        enriched_ingredients.append({
            "name": ing_name,
            "emoji": str(meta_item.get("emoji", "🥗") or "🥗").strip(),
            "amount": ing_amount,
            "unit": ing_unit,
            "kcal_100g": round(float(meta_item.get("kcal_100g", 0) or 0), 1),
            "p_100g": round(float(meta_item.get("p_100g", 0) or 0), 1),
            "f_100g": round(float(meta_item.get("f_100g", 0) or 0), 1),
            "c_100g": round(float(meta_item.get("c_100g", 0) or 0), 1),
            "store": store_obj["name"],
            "store_url": store_obj["search_url"].format(q=quote(ing_name)),
            "checked": False
        })

    kp = ai_meta.get("kbzhu_portion") or {}
    k100 = ai_meta.get("kbzhu_100g") or {}
    recipe_data = {
        "title": title,
        "servings": servings,
        "chef_tip": "Авторський домашній рецепт",
        "airfryer_mode": "",
        "kbzhu_portion": {
            "kcal": round(float(kp.get("kcal", 0) or 0)),
            "p": round(float(kp.get("p", 0) or 0), 1),
            "f": round(float(kp.get("f", 0) or 0), 1),
            "c": round(float(kp.get("c", 0) or 0), 1),
        },
        "kbzhu_100g": {
            "kcal": round(float(k100.get("kcal", 0) or 0)),
            "p": round(float(k100.get("p", 0) or 0), 1),
            "f": round(float(k100.get("f", 0) or 0), 1),
            "c": round(float(k100.get("c", 0) or 0), 1),
        },
        "ingredients": enriched_ingredients,
        "steps": steps or ["Підготувати інгредієнти та приготувати за власним смаком."],
        "image_url": "",
        "source_url": "",
        "is_fallback": False,
        "city": user_city,
        "city_stores": [{"name": s["name"], "url": s["search_url"].format(q=quote(title))} for s in city_stores],
        "is_premium": is_user_premium(user_id)
    }
    return web.json_response({"recipe": recipe_data})


async def api_save_favorite(request):
    body = await request.json()
    user_id = int(body.get("user_id", 0))
    title = str(body.get("title", "")).strip()
    url = str(body.get("url", "")).strip()
    collection_id = int(body.get("collection_id", 0))
    recipe_data = body.get("recipe_data", {})

    if not user_id or not title:
        return web.json_response({"error": "Некоректні дані"}, status=400)

    recipe_str = json.dumps(recipe_data, ensure_ascii=False) if isinstance(recipe_data, dict) else str(recipe_data)
    db_add_favorite(user_id, title, url, collection_id=collection_id, recipe_data=recipe_str)
    return web.json_response({"ok": True, "favorites": db_get_favorites(user_id, None)})


async def api_delete_favorites(request):
    body = await request.json()
    user_id = int(body.get("user_id", 0))
    fav_ids = body.get("fav_ids", [])
    if not user_id or not isinstance(fav_ids, list):
        return web.json_response({"error": "Некоректні дані"}, status=400)

    for fid in fav_ids:
        db_delete_favorite(user_id, int(fid))
    return web.json_response({"ok": True, "favorites": db_get_favorites(user_id, None)})


async def api_move_favorite(request):
    body = await request.json()
    user_id = int(body.get("user_id", 0))
    fav_id = int(body.get("fav_id", 0))
    target_col = int(body.get("collection_id", 0))
    db_move_favorite(user_id, fav_id, target_col)
    return web.json_response({"ok": True, "favorites": db_get_favorites(user_id, None)})


async def api_collections(request):
    body = await request.json()
    user_id = int(body.get("user_id", 0))
    action = body.get("action", "add")
    if action == "add":
        name = str(body.get("name", "")).strip()
        if not name:
            return web.json_response({"error": "Вкажіть назву"}, status=400)
        col_id = db_add_collection(user_id, name)
        if not col_id:
            return web.json_response({"error": "Ліміт 3 колекції на безкоштовному тарифі або така назва вже існує"}, status=403)
    elif action == "delete":
        col_id = int(body.get("col_id", 0))
        db_delete_collection(user_id, col_id)
    return web.json_response({"ok": True, "collections": db_get_collections(user_id), "favorites": db_get_favorites(user_id, None)})


async def api_airfryers(request):
    body = await request.json()
    user_id = int(body.get("user_id", 0))
    if not is_user_premium(user_id):
        return web.json_response({"error": "Додавання аерогрилів доступне лише у ЇжLab Преміум!"}, status=403)
    action = body.get("action", "add")
    if action == "add":
        model = str(body.get("model", "")).strip()
        if model:
            db_add_airfryer(user_id, model)
    elif action == "delete":
        af_id = int(body.get("id", 0))
        db_delete_airfryer(user_id, af_id)
    return web.json_response({"ok": True, "airfryers": db_get_airfryers(user_id)})


async def api_profile(request):
    body = await request.json()
    user_id = int(body.get("user_id", 0))
    name = str(body.get("name", "")).strip()
    city = str(body.get("city", "")).strip()
    if name:
        set_user_name(user_id, name)
    if city:
        set_user_city(user_id, city)
    profile = get_user_profile(user_id)
    city_stores = resolve_city_stores(profile.get("city", ""))
    return web.json_response({
        "ok": True,
        "profile": profile,
        "city_stores": [{"name": s["name"], "search_url": s["search_url"]} for s in city_stores]
    })


async def api_send_prem_invoice(request):
    body = await request.json()
    user_id = int(body.get("user_id", 0))
    plan = body.get("plan", "150")
    if not user_id:
        return web.json_response({"error": "no user"}, status=400)
    if plan == "1500":
        prices = [LabeledPrice(label="ЇжLab Преміум (1 рік)", amount=1500)]
        payload = "premium_yearly_1500"
        desc = "Вигідна підписка на 1 рік"
    else:
        prices = [LabeledPrice(label="ЇжLab Преміум (1 місяць)", amount=150)]
        payload = "premium_monthly_150"
        desc = "Підписка на 1 місяць: безліміт рецептів, колекцій, аерогрилів та список покупок"

    await bot.send_invoice(
        chat_id=user_id,
        title="ЇжLab Преміум",
        description=desc,
        payload=payload,
        currency="XTR",
        prices=prices
    )
    return web.json_response({"ok": True})


async def start_web_server():
    app = web.Application()
    app.router.add_get("/", health_check)
    app.router.add_get("/webapp", serve_webapp)
    app.router.add_get("/api/bootstrap", api_bootstrap)
    app.router.add_post("/api/generate", api_generate_recipe)
    app.router.add_post("/api/manual_recipe", api_calculate_manual_recipe)
    app.router.add_post("/api/favorites/save", api_save_favorite)
    app.router.add_post("/api/favorites/delete", api_delete_favorites)
    app.router.add_post("/api/favorites/move", api_move_favorite)
    app.router.add_post("/api/collections", api_collections)
    app.router.add_post("/api/airfryers", api_airfryers)
    app.router.add_post("/api/profile", api_profile)
    app.router.add_post("/api/premium/invoice", api_send_prem_invoice)

    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()


async def main():
    await start_web_server()
    await bot.delete_webhook(drop_pending_updates=True)
    if WEBAPP_URL and WEBAPP_URL.startswith("https://"):
        try:
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(text="ЇжLab App", web_app=WebAppInfo(url=WEBAPP_URL))
            )
        except Exception as e:
            logging.warning("Не вдалося встановити кнопку меню WebApp: %s", e)
    print(f"🥙ЇжLab🔎 Recipe Bot запущено! WebApp URL: {WEBAPP_URL}")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
