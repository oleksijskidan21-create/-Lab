import os
import re
import io
import asyncio
import logging
import sqlite3
from datetime import datetime, timedelta
from urllib.parse import quote, urlparse, unquote
from aiohttp import web
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.types import ReplyKeyboardMarkup, KeyboardButton, LabeledPrice
from aiogram.utils.keyboard import InlineKeyboardBuilder
from google import genai
from google.genai import types as genai_types

TOKEN = os.getenv("TOKEN")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
SECRET_PASSWORD = os.getenv("SECRET_PASSWORD")

ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))

logging.basicConfig(level=logging.INFO)

bot = Bot(token=TOKEN)
dp = Dispatcher()

ai_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

MESSAGE_RECIPES = {}
WAITING_FOR_AIRFRYER = set()
WAITING_FOR_COLLECTION_NAME = set()

DB_DIR = "/data" if os.path.isdir("/data") else "."
DB_FILE = os.path.join(DB_DIR, "favorites.db")

def get_main_keyboard(is_prem: bool = False):
    prem_badge = "👑 Преміум Активно" if is_prem else "💎 ЇжLab Преміум"
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(text="📊 Мій раціон"),
                KeyboardButton(text="⭐ Улюблені рецепти")
            ],
            [
                KeyboardButton(text="📦 Моя база продуктів"),
                KeyboardButton(text="🍟 Мій аерогриль")
            ],
            [
                KeyboardButton(text="📁 Колекції"),
                KeyboardButton(text=prem_badge)
            ],
            [
                KeyboardButton(text="📖 Допомога")
            ]
        ],
        resize_keyboard=True,
        input_field_placeholder="Обери дію або надішли фото/штрих-код..."
    )

def init_db():
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS favorites (
            user_id INTEGER,
            title TEXT,
            url TEXT,
            collection_id INTEGER DEFAULT 0,
            UNIQUE(user_id, title)
        )
    """)
    try:
        cursor.execute("ALTER TABLE favorites ADD COLUMN collection_id INTEGER DEFAULT 0")
    except Exception:
        pass

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS authorized_users (
            user_id INTEGER PRIMARY KEY
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS daily_food_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            log_date TEXT,
            meal_text TEXT,
            calories REAL,
            protein REAL,
            fat REAL,
            carbs REAL
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS custom_products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            name TEXT,
            kcal_per_100g REAL,
            protein_per_100g REAL,
            fat_per_100g REAL,
            carbs_per_100g REAL,
            image_url TEXT,
            UNIQUE(user_id, name)
        )
    """)
    try:
        cursor.execute("ALTER TABLE custom_products ADD COLUMN image_url TEXT")
    except Exception:
        pass

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS user_appliances (
            user_id INTEGER PRIMARY KEY,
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
    conn.commit()
    conn.close()

init_db()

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

def db_set_airfryer(user_id: int, model_name: str):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO user_appliances (user_id, airfryer_model)
        VALUES (?, ?)
        ON CONFLICT(user_id) DO UPDATE SET airfryer_model=excluded.airfryer_model
        """,
        (user_id, model_name.strip())
    )
    conn.commit()
    conn.close()

def db_get_airfryer(user_id: int) -> str:
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT airfryer_model FROM user_appliances WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()
    conn.close()
    return row[0] if row and row[0] else ""

def db_delete_airfryer(user_id: int) -> bool:
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM user_appliances WHERE user_id = ?", (user_id,))
    conn.commit()
    deleted = cursor.rowcount > 0
    conn.close()
    return deleted

def db_add_favorite(user_id: int, title: str, url: str, collection_id: int = 0):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    try:
        cursor.execute(
            "INSERT OR IGNORE INTO favorites (user_id, title, url, collection_id) VALUES (?, ?, ?, ?)",
            (user_id, title, url, collection_id)
        )
        conn.commit()
        added = cursor.rowcount > 0
    except Exception as e:
        logging.error("Помилка БД: %s", e)
        added = False
    conn.close()
    return added

def db_get_favorites(user_id: int, collection_id: int = 0):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT rowid, title, url FROM favorites WHERE user_id = ? AND collection_id = ? ORDER BY rowid ASC",
        (user_id, collection_id)
    )
    rows = cursor.fetchall()
    conn.close()
    return [{"id": row[0], "title": row[1], "url": row[2]} for row in rows]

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

def db_add_collection(user_id: int, name: str) -> bool:
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    try:
        cursor.execute("INSERT INTO user_collections (user_id, name) VALUES (?, ?)", (user_id, name.strip()))
        conn.commit()
        added = True
    except Exception:
        added = False
    conn.close()
    return added

def db_add_food_log(user_id: int, meal_text: str, kcal: float, prot: float, fat: float, carbs: float):
    today = datetime.now().strftime("%Y-%m-%d")
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO daily_food_log (user_id, log_date, meal_text, calories, protein, fat, carbs) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (user_id, today, meal_text[:150], kcal, prot, fat, carbs)
    )
    conn.commit()
    conn.close()

def db_get_today_summary(user_id: int):
    today = datetime.now().strftime("%Y-%m-%d")
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, meal_text, calories, protein, fat, carbs FROM daily_food_log WHERE user_id = ? AND log_date = ?",
        (user_id, today)
    )
    rows = cursor.fetchall()
    conn.close()
    return rows

def db_delete_last_food_log(user_id: int) -> bool:
    today = datetime.now().strftime("%Y-%m-%d")
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id FROM daily_food_log WHERE user_id = ? AND log_date = ? ORDER BY id DESC LIMIT 1",
        (user_id, today)
    )
    row = cursor.fetchone()
    if row:
        cursor.execute("DELETE FROM daily_food_log WHERE id = ?", (row[0],))
        conn.commit()
        conn.close()
        return True
    conn.close()
    return False

def db_add_custom_product(user_id: int, name: str, kcal: float, p: float, f: float, c: float, image_url: str = ""):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO custom_products (user_id, name, kcal_per_100g, protein_per_100g, fat_per_100g, carbs_per_100g, image_url)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id, name) DO UPDATE SET
            kcal_per_100g=excluded.kcal_per_100g,
            protein_per_100g=excluded.protein_per_100g,
            fat_per_100g=excluded.fat_per_100g,
            carbs_per_100g=excluded.carbs_per_100g,
            image_url=COALESCE(NULLIF(excluded.image_url, ''), custom_products.image_url)
        """,
        (user_id, name.lower().strip(), kcal, p, f, c, image_url)
    )
    conn.commit()
    conn.close()

def db_get_custom_products(user_id: int):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT name, kcal_per_100g, protein_per_100g, fat_per_100g, carbs_per_100g, image_url FROM custom_products WHERE user_id = ?",
        (user_id,)
    )
    rows = cursor.fetchall()
    conn.close()
    return rows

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
            builder.button(text=f"▶️ {idx}. {title[:18]}...", url=url)
            builder.button(text=f"🗑 Видалити #{idx}", callback_data=f"del_fav:{fav_id}:{collection_id}")
            row_sizes.extend([1, 1])
        else:
            builder.button(text=f"🗑 Видалити #{idx}. {title[:16]}", callback_data=f"del_fav:{fav_id}:{collection_id}")
            row_sizes.append(1)

    if cols:
        builder.button(text="⭐ Загальні", callback_data="show_col:0")
        row_sizes.append(1)
        for c in cols:
            if c["id"] != collection_id:
                builder.button(text=f"📁 {c['name']}", callback_data=f"show_col:{c['id']}")
                row_sizes.append(1)

    if is_user_premium(user_id):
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
    preferred_models = [
        "gemini-3-flash-preview",
        "gemini-3.1-flash-lite-preview",
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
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
            if config:
                try:
                    response = ai_client.models.generate_content(model=model_name, contents=contents)
                    if response and response.text:
                        return response.text
                except Exception as e2:
                    last_error = e2
            else:
                last_error = e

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

async def fetch_page_metadata(url: str) -> dict:
    import aiohttp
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
                        meta["image"] = og_image.group(1).strip()
    except Exception as e:
        logging.warning("Не вдалося отримати метадані з %s: %s", url, e)
    return meta

def is_food_diary_query(text: str) -> bool:
    lower = text.lower()
    if any(w in lower for w in ("рецепт", "аерогриль", "аерогрилі", "айрогриль", "айрогрилі", "приготувати", "як зготувати")):
        return False
    triggers = (
        "я сьогодні їв", "сьогодні їв", "я їв", "я з'їв", "я зїв", "з'їв сьогодні",
        "ще з'їв", "ще зїв", "додай до раціону", "додати до раціону", "додай ",
        "порахуй кбжу", "порахуй кбжв", "кбжу", "кбжв", "скільки калорій",
        "на сніданок", "на обід", "на вечерю", "перекус", "мій раціон", "за день"
    )
    if any(t in lower for t in triggers):
        return True
    if re.search(r"\d+\s*(г|гр|грам|мл|шт|шмат|порц)", lower):
        return True
    return False

def parse_and_save_kcal(user_id: int, meal_desc: str, ai_response: str):
    kcal_m = re.search(r"Разом[^\n]*?(\d+(?:[.,]\d+)?)\s*ккал", ai_response, re.I)
    prot_m = re.search(r"Разом[^\n]*?Б:\s*(\d+(?:[.,]\d+)?)", ai_response, re.I)
    fat_m = re.search(r"Разом[^\n]*?Ж:\s*(\d+(?:[.,]\d+)?)", ai_response, re.I)
    carb_m = re.search(r"Разом[^\n]*?В:\s*(\d+(?:[.,]\d+)?)", ai_response, re.I)

    if kcal_m:
        kcal = float(kcal_m.group(1).replace(",", "."))
        prot = float(prot_m.group(1).replace(",", ".")) if prot_m else 0.0
        fat = float(fat_m.group(1).replace(",", ".")) if fat_m else 0.0
        carbs = float(carb_m.group(1).replace(",", ".")) if carb_m else 0.0
        db_add_food_log(user_id, meal_desc, kcal, prot, fat, carbs)

@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    user_id = message.from_user.id
    WAITING_FOR_AIRFRYER.discard(user_id)
    WAITING_FOR_COLLECTION_NAME.discard(user_id)
    if not is_user_authorized(user_id):
        await message.answer("🔐 Привіт! Цей бот захищений паролем.\n\nБудь ласка, введіть секретний пароль доступу:")
        return

    is_prem = is_user_premium(user_id)
    await message.answer(
        "Привіт! Я 🥙 **ЇжLab** 🔎\n\n"
        "Твій персональний AI-шеф та нутриціолог у Telegram!\n\n"
        "🔥 **Що я вмію:**\n"
        "• 📸 **КБЖВ по фото страви або штрих-коду** — надішли фото упаковки зі штрих-кодом, і я розпізнаю продукт, порахую КБЖВ та автоматично збережу його у твою базу з фото!\n"
        "• 🥗 **Гнучкий щоденник харчування** — пиши порції протягом дня: *«Чай з лимоном 300 мл, піца 250 г»*.\n"
        "• 📦 **Власна база продуктів** — твої відскановані продукти зберігаються тут автоматично.\n"
        "• 🍟 **Мій аерогриль** — точні режими під твою модель.\n"
        "• 📁 **Кастомні колекції** — створюй власні папки для рецептів (Преміум).\n"
        "• 💎 **ЇжLab Преміум** — безліміт, сканер штрих-кодів та колекції за Telegram Stars!",
        reply_markup=get_main_keyboard(is_prem),
        parse_mode="Markdown"
    )

@dp.message(Command("grant_prem"))
async def cmd_grant_prem(message: types.Message):
    user_id = message.from_user.id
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
    WAITING_FOR_AIRFRYER.discard(user_id)
    WAITING_FOR_COLLECTION_NAME.discard(user_id)
    if not is_user_authorized(user_id):
        await message.answer("🔐 Спочатку введіть правильний пароль доступу!")
        return

    await message.answer(
        "📖 **Довідка по роботі з ЇжLab:**\n\n"
        "1️⃣ **Сканер штрих-кодів та упаковок:** Надішліть фото будь-якого штрих-коду на товарі або фото упаковки продукту (доступно в Преміум). Бот розпізнає товар, знайде його КБЖВ на 100 г, підтягне фото і **автоматично збереже у вашу базу продуктів**!\n"
        "2️⃣ **Щоденник харчування:** Пишіть порції у довільній формі, усе сумується у `/today`.\n"
        "3️⃣ **Колекції та аерогриль:** Кнопка «📁 Колекції» (для преміум-папок) та «🍟 Мій аерогриль».",
        parse_mode="Markdown"
    )

@dp.message(Command("premium"))
@dp.message(F.text.in_({"💎 ЇжLab Преміум", "👑 Преміум Активно"}))
async def cmd_premium(message: types.Message):
    user_id = message.from_user.id
    WAITING_FOR_AIRFRYER.discard(user_id)
    WAITING_FOR_COLLECTION_NAME.discard(user_id)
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
            "Вам доступні сканер штрих-кодів з автозбереженням, безліміт рецептів та кастомні колекції!",
            parse_mode="Markdown"
        )
        return

    builder = InlineKeyboardBuilder()
    builder.button(text="⭐ Преміум на 1 місяць (150 Stars)", callback_data="buy_prem_150")
    builder.button(text="🔥 Преміум на 1 рік / 1200 грн (1500 Stars)", callback_data="buy_prem_1500")
    builder.adjust(1)

    await message.answer(
        "💎 **ЇжLab Преміум**\n\n"
        "Отримайте максимум можливостей:\n"
        "• 📷 **Сканер штрих-кодів та упаковок** з автозбереженням у базу та картинкою продукту!\n"
        "• ♾️ **Безліміт рецептів** з Instagram, TikTok, YouTube та фото\n"
        "• 📁 **Кастомні колекції** (власні папки та розділи рецептів)\n"
        "• 🍟 **Розумний аерогриль+** (адаптація під об'єм вашої чаші)\n\n"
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
        desc = "Підписка на 1 місяць: сканер штрих-кодів, безліміт та колекції"
    else:
        prices = [LabeledPrice(label="ЇжLab Преміум (1 рік)", amount=1500)]
        payload = "premium_yearly_1500"
        desc = "Вигідна підписка на 1 рік (еквівалент 1200 грн)"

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
        "Тепер вам доступний сканер штрих-кодів з автозбереженням, колекції та безліміт.",
        reply_markup=get_main_keyboard(is_prem=True),
        parse_mode="Markdown"
    )

@dp.message(Command("airfryer"))
@dp.message(F.text == "🍟 Мій аерогриль")
async def cmd_airfryer(message: types.Message):
    user_id = message.from_user.id
    WAITING_FOR_AIRFRYER.discard(user_id)
    WAITING_FOR_COLLECTION_NAME.discard(user_id)
    if not is_user_authorized(user_id):
        await message.answer("🔐 Спочатку введіть правильний пароль доступу!")
        return

    current_model = db_get_airfryer(user_id)
    builder = InlineKeyboardBuilder()
    if current_model:
        builder.button(text="✏️ Змінити модель аерогриля", callback_data="set_airfryer_prompt")
        builder.button(text="🗑 Видалити модель", callback_data="del_airfryer")
        builder.adjust(1)
        await message.answer(
            f"🍟 **Ваш збережений аерогриль:**\n"
            f"🔹 **{current_model}**\n\n"
            "Рецепти для аерогриля автоматично підбираються під вашу модель.",
            reply_markup=builder.as_markup(),
            parse_mode="Markdown"
        )
    else:
        WAITING_FOR_AIRFRYER.add(user_id)
        builder.button(text="❌ Скасувати", callback_data="cancel_airfryer_input")
        builder.adjust(1)
        await message.answer(
            "🍟 **Налаштування моделі аерогриля**\n\n"
            "Напишіть у відповідь модель вашого аерогриля (наприклад: *Philips NA221/00* або *Cosori 6.4L*).",
            reply_markup=builder.as_markup(),
            parse_mode="Markdown"
        )

@dp.callback_query(lambda c: c.data == "set_airfryer_prompt")
async def cb_set_airfryer_prompt(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    WAITING_FOR_AIRFRYER.add(user_id)
    builder = InlineKeyboardBuilder()
    builder.button(text="❌ Скасувати", callback_data="cancel_airfryer_input")
    builder.adjust(1)
    await callback.message.answer(
        "✏️ Введіть модель аерогриля:",
        reply_markup=builder.as_markup(),
        parse_mode="Markdown"
    )
    await callback.answer()

@dp.callback_query(lambda c: c.data == "cancel_airfryer_input")
async def cb_cancel_airfryer(callback: types.CallbackQuery):
    WAITING_FOR_AIRFRYER.discard(callback.from_user.id)
    await callback.answer("Скасовано")
    try:
        await callback.message.delete()
    except Exception:
        pass

@dp.callback_query(lambda c: c.data == "del_airfryer")
async def cb_delete_airfryer(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    WAITING_FOR_AIRFRYER.discard(user_id)
    db_delete_airfryer(user_id)
    await callback.answer("🗑 Модель видалено!", show_alert=True)
    try:
        await callback.message.edit_text("ℹ️ Модель аерогриля видалено.", parse_mode="Markdown")
    except Exception:
        pass

@dp.message(Command("products"))
@dp.message(F.text == "📦 Моя база продуктів")
async def cmd_products(message: types.Message):
    user_id = message.from_user.id
    WAITING_FOR_AIRFRYER.discard(user_id)
    WAITING_FOR_COLLECTION_NAME.discard(user_id)
    if not is_user_authorized(user_id):
        await message.answer("🔐 Спочатку введіть правильний пароль доступу!")
        return

    prods = db_get_custom_products(user_id)
    if not prods:
        await message.answer(
            "📦 Ваша персональна база продуктів поки порожня.\n\n"
            "Надішліть фото штрих-коду товару або додайте вручну:\n"
            "`/add_product Піца домашня | 235 | 13 | 8 | 26`",
            parse_mode="Markdown"
        )
        return

    lines = ["📦 **Ваша персональна база продуктів (на 100 г):**\n"]
    for i, (name, kcal, p, f, c, img_url) in enumerate(prods, 1):
        img_tag = f" [🖼️]({img_url})" if img_url else ""
        lines.append(f"{i}. **{name.capitalize()}**{img_tag} — {kcal:.0f} ккал (Б: {p} | Ж: {f} | В: {c})")
    await message.answer("\n".join(lines), parse_mode="Markdown", disable_web_page_preview=True)

@dp.message(Command("add_product"))
async def cmd_add_product(message: types.Message):
    user_id = message.from_user.id
    WAITING_FOR_AIRFRYER.discard(user_id)
    WAITING_FOR_COLLECTION_NAME.discard(user_id)
    if not is_user_authorized(user_id):
        await message.answer("🔐 Спочатку введіть правильний пароль доступу!")
        return

    raw = message.text.replace("/add_product", "", 1).strip()
    parts = [p.strip() for p in raw.split("|")]
    if len(parts) != 5:
        await message.answer(
            "📦 **Як додати свій продукт у базу (значення на 100 г):**\n\n"
            "`/add_product Назва | Калорії | Білки | Жири | Вуглеводи`",
            parse_mode="Markdown"
        )
        return

    try:
        name = parts[0]
        kcal = float(parts[1].replace(",", "."))
        prot = float(parts[2].replace(",", "."))
        fat = float(parts[3].replace(",", "."))
        carbs = float(parts[4].replace(",", "."))
        db_add_custom_product(user_id, name, kcal, prot, fat, carbs)
        await message.answer(f"✅ Продукт **{name}** збережено у вашу базу!", parse_mode="Markdown")
    except ValueError:
        await message.answer("⚠️ Помилка у цифрах. Перевірте формат.", parse_mode="Markdown")

@dp.message(Command("today"))
@dp.message(F.text == "📊 Мій раціон")
async def cmd_today(message: types.Message):
    user_id = message.from_user.id
    WAITING_FOR_AIRFRYER.discard(user_id)
    WAITING_FOR_COLLECTION_NAME.discard(user_id)
    if not is_user_authorized(user_id):
        await message.answer("🔐 Спочатку введіть правильний пароль доступу!")
        return

    rows = db_get_today_summary(user_id)
    if not rows:
        await message.answer("📊 За сьогодні ще немає записів.\n\nНадішліть фото їжі або напишіть, що ви сьогодні їли!")
        return

    total_kcal = sum(r[2] for r in rows)
    total_p = sum(r[3] for r in rows)
    total_f = sum(r[4] for r in rows)
    total_c = sum(r[5] for r in rows)

    lines = ["📊 **Ваш раціон за сьогодні:**\n"]
    for i, (_, meal, kcal, p, f, c) in enumerate(rows, 1):
        lines.append(f"{i}. {meal} — **{kcal:.0f} ккал** (Б: {p:.1f} | Ж: {f:.1f} | В: {c:.1f})")

    lines.append(
        f"\n🔥 **Разом за день:**\n"
        f"💧 Калорії: **{total_kcal:.0f} ккал**\n"
        f"🥩 Білки: **{total_p:.1f} г** | 🥑 Жири: **{total_f:.1f} г** | 🍞 Вуглеводи: **{total_c:.1f} г**"
    )
    builder = InlineKeyboardBuilder()
    builder.button(text="↩️ Скасувати останній запис", callback_data="undo_last_meal")
    builder.adjust(1)
    await message.answer("\n".join(lines), reply_markup=builder.as_markup(), parse_mode="Markdown")

@dp.message(Command("undo"))
async def cmd_undo(message: types.Message):
    user_id = message.from_user.id
    if not is_user_authorized(user_id):
        return
    if db_delete_last_food_log(user_id):
        await message.answer("↩️ Останній запис із сьогоднішнього раціону видалено!", parse_mode="Markdown")
    else:
        await message.answer("ℹ️ За сьогодні немає записів для видалення.")

@dp.message(Command("collections"))
@dp.message(F.text == "📁 Колекції")
async def cmd_collections(message: types.Message):
    user_id = message.from_user.id
    WAITING_FOR_AIRFRYER.discard(user_id)
    WAITING_FOR_COLLECTION_NAME.discard(user_id)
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

@dp.callback_query(lambda c: c.data == "new_collection_prompt")
async def cb_new_collection_prompt(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    if not is_user_premium(user_id):
        await callback.answer("💎 Створення колекцій доступне лише для Преміум!", show_alert=True)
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
    WAITING_FOR_AIRFRYER.discard(user_id)
    WAITING_FOR_COLLECTION_NAME.discard(user_id)
    if not is_user_authorized(user_id):
        await message.answer("🔐 Спочатку введіть правильний пароль доступу!")
        return

    text, markup = build_favorites_message(user_id, collection_id=0)
    await message.answer(text, reply_markup=markup, parse_mode="Markdown")

@dp.callback_query(lambda c: c.data == "save_fav_prompt")
async def cb_save_fav_prompt(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    cols = db_get_collections(user_id)
    if not cols:
        msg_id = callback.message.message_id
        recipe_info = MESSAGE_RECIPES.get(msg_id, {"title": "Рецепт", "url": ""})
        added = db_add_favorite(user_id, recipe_info["title"], recipe_info["url"], collection_id=0)
        if added:
            await callback.answer("✅ Збережено в улюблені!", show_alert=True)
        else:
            await callback.answer("ℹ️ Рецепт уже в улюблених!", show_alert=True)
        return

    builder = InlineKeyboardBuilder()
    builder.button(text="⭐ Загальні улюблені", callback_data="save_to_col:0")
    for c in cols:
        builder.button(text=f"📁 {c['name']}", callback_data=f"save_to_col:{c['id']}")
    builder.adjust(1)
    await callback.message.answer("📁 Оберіть колекцію:", reply_markup=builder.as_markup())
    await callback.answer()

@dp.callback_query(lambda c: c.data and c.data.startswith("save_to_col:"))
async def cb_save_to_collection(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    try:
        col_id = int(callback.data.split(":", 1)[1])
    except ValueError:
        col_id = 0

    msg_id = callback.message.reply_to_message.message_id if callback.message.reply_to_message else callback.message.message_id
    recipe_info = MESSAGE_RECIPES.get(msg_id, {"title": "Рецепт", "url": ""})
    
    added = db_add_favorite(user_id, recipe_info["title"], recipe_info["url"], collection_id=col_id)
    if added:
        await callback.answer("✅ Успішно збережено в колекцію!", show_alert=True)
    else:
        await callback.answer("ℹ️ Рецепт уже в списку!", show_alert=True)
    try:
        await callback.message.delete()
    except Exception:
        pass

@dp.callback_query(lambda c: c.data == "undo_last_meal")
async def cb_undo_meal(callback: types.CallbackQuery):
    if db_delete_last_food_log(callback.from_user.id):
        await callback.answer("↩️ Останній запис видалено!", show_alert=True)
        await callback.message.answer("↩️ Останній прийом їжі видалено.")
    else:
        await callback.answer("Немає записів для видалення.", show_alert=True)

@dp.callback_query(lambda c: c.data == "show_today_kcal")
async def cb_show_today(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    rows = db_get_today_summary(user_id)
    if not rows:
        await callback.message.answer("📊 За сьогодні ще немає записів.")
    else:
        total_kcal = sum(r[2] for r in rows)
        total_p = sum(r[3] for r in rows)
        total_f = sum(r[4] for r in rows)
        total_c = sum(r[5] for r in rows)
        lines = ["📊 **Ваш раціон за сьогодні:**\n"]
        for i, (_, meal, kcal, p, f, c) in enumerate(rows, 1):
            lines.append(f"{i}. {meal} — **{kcal:.0f} ккал**")
        lines.append(
            f"\n🔥 **Разом за день:** **{total_kcal:.0f} ккал**\n"
            f"🥩 Б: {total_p:.1f} г | 🥑 Ж: {total_f:.1f} г | 🍞 В: {total_c:.1f} г"
        )
        builder = InlineKeyboardBuilder()
        builder.button(text="↩️ Скасувати останній запис", callback_data="undo_last_meal")
        builder.adjust(1)
        await callback.message.answer("\n".join(lines), reply_markup=builder.as_markup(), parse_mode="Markdown")
    await callback.answer()

@dp.message(F.photo)
async def handle_photo_scan_or_kcal(message: types.Message):
    user_id = message.from_user.id
    WAITING_FOR_AIRFRYER.discard(user_id)
    WAITING_FOR_COLLECTION_NAME.discard(user_id)
    if not is_user_authorized(user_id):
        await message.answer("🔐 Спочатку введіть секретний пароль доступу:")
        return

    if not ai_client:
        await message.answer("⚠️ Штучний інтелект ще не налаштовано.")
        return

    caption = (message.caption or "").strip()
    lower_cap = caption.lower()

    status_msg = await message.answer("📷 Аналізую фото...")

    try:
        photo = message.photo[-1]
        file_info = await bot.get_file(photo.file_id)
        buf = io.BytesIO()
        await bot.download_file(file_info.file_path, buf)
        image_bytes = buf.getvalue()

        if is_user_premium(user_id):
            prompt = (
                "Проаналізуй це фото. Якщо на фото зображено штрих-код товару, етикетку зі складом/КБЖВ або упаковку магазинного продукту — "
                "визнач точну назву продукту, його харчову цінність на 100 г (Калорії, Білки, Жири, Вуглеводи) за допомогою пошуку, "
                "а також знайди пряме посилання на зображення (картинку) цього продукту в інтернеті.\n"
                "Якщо це звичайна готова страва на тарілці (не магазинний продукт/штрих-код), відповідай: NOT_A_BARCODE.\n\n"
                "Якщо це штрих-код/продукт, відповідай СУВОРО за шаблоном:\n"
                "🏷️ **Назва продукту:** (назва)\n"
                "📊 **КБЖВ на 100 г:** (ккал) ккал | Б: (білки) г | Ж: (жири) г | В: (вуглеводи) г\n"
                "🖼️ **Фото URL:** (пряме посилання на картинку або порожньо)\n"
                "💡 **Опис:** (1 коротке речення)"
            )
            contents = [
                genai_types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg"),
                prompt,
            ]
            result_text = await asyncio.to_thread(generate_with_fallback, contents, True)
            result_text = result_text.strip()

            if "NOT_A_BARCODE" not in result_text:
                name_m = re.search(r"Назва продукту:\*\*\s*(.+)", result_text)
                kcal_m = re.search(r"КБЖВ на 100 г:\*\*\s*(\d+(?:[.,]\d+)?)\s*ккал", result_text, re.I)
                p_m = re.search(r"Б:\s*(\d+(?:[.,]\d+)?)", result_text, re.I)
                f_m = re.search(r"Ж:\s*(\d+(?:[.,]\d+)?)", result_text, re.I)
                c_m = re.search(r"В:\s*(\d+(?:[.,]\d+)?)", result_text, re.I)
                img_m = re.search(r"Фото URL:\*\*\s*(https?://\S+)", result_text, re.I)

                if name_m and kcal_m:
                    prod_name = name_m.group(1).strip()
                    kcal = float(kcal_m.group(1).replace(",", "."))
                    p = float(p_m.group(1).replace(",", ".")) if p_m else 0.0
                    f = float(f_m.group(1).replace(",", ".")) if f_m else 0.0
                    c = float(c_m.group(1).replace(",", ".")) if c_m else 0.0
                    img_url = img_m.group(1).strip() if img_m else ""

                    db_add_custom_product(user_id, prod_name, kcal, p, f, c, img_url)

                    await status_msg.delete()
                    reply_text = (
                        f"✅ **Продукт розпізнано та автоматично додано у вашу базу!** 📦\n\n"
                        f"{result_text}\n\n"
                        f"💡 Тепер ви можете написати: *«{prod_name} 150 г»*, і бот порахує калорії з вашої бази!"
                    )
                    if img_url and img_url.startswith("http"):
                        try:
                            await message.answer_photo(photo=img_url, caption=reply_text, parse_mode="Markdown")
                            return
                        except Exception:
                            pass
                    await message.answer(reply_text, parse_mode="Markdown")
                    return
        elif any(w in lower_cap for w in ("штрих", "код", "скан")):
            await status_msg.delete()
            await message.answer("💎 **Сканер штрих-кодів та упаковок доступний у підписці ЇжLab Преміум!**\nНатисніть «💎 ЇжLab Преміум», щоб активувати.", parse_mode="Markdown")
            return

        prompt_food = (
            "Ти професійний нутриціолог. Проаналізуй це фото їжі"
            f"{f' (уточнення: {caption})' if caption else ''}.\n"
            "Визнач усі страви/інгредієнти на фото, оціни приблизну вагу порції в грамах і розрахуй КБЖВ.\n"
            "Відповідай бездоганною літературною українською мовою, чітко за шаблоном:\n"
            "🍽️ **Розпізнана страва:** (назва)\n\n"
            "⚖️ **Склад та орієнтовна вага:**\n"
            "• (продукт — ~... г: ... ккал)\n\n"
            "🔥 **Разом за порцію:** ... ккал | Б: ... г | Ж: ... г | В: ... г\n"
            "💡 **Коментар нутриціолога:** (1 коротке речення)"
        )
        contents_food = [
            genai_types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg"),
            prompt_food,
        ]
        result_food = await asyncio.to_thread(generate_with_fallback, contents_food, False)
        result_food = result_food.strip()

        meal_title_match = re.search(r"Розпізнана страва:\*\*\s*(.+)", result_food)
        meal_name = meal_title_match.group(1).strip() if meal_title_match else (caption or "Страва з фото")
        parse_and_save_kcal(user_id, meal_name, result_food)

        builder = InlineKeyboardBuilder()
        builder.button(text="📊 Мій раціон за сьогодні", callback_data="show_today_kcal")
        builder.adjust(1)

        await status_msg.delete()
        await message.answer(result_food, reply_markup=builder.as_markup(), parse_mode="Markdown")

    except Exception as e:
        logging.error("Помилка при обробці фото: %s", e)
        await status_msg.edit_text(f"⚠️ Не вдалося обробити зображення: {str(e)[:200]}")

@dp.message()
async def handle_message(message: types.Message):
    user_text = (message.text or message.caption or "").strip()
    user_id = message.from_user.id
    if not user_text:
        return

    if not is_user_authorized(user_id):
        if SECRET_PASSWORD and user_text == SECRET_PASSWORD:
            authorize_user_in_db(user_id)
            is_prem = is_user_premium(user_id)
            await message.answer(
                "✅ Пароль вірний! Доступ відкрито 🎉\n\n"
                "Надсилайте фото, штрих-коди або пишіть що ви їли!",
                reply_markup=get_main_keyboard(is_prem),
                parse_mode="Markdown"
            )
        else:
            await message.answer("❌ Неправильний пароль. Спробуйте ще раз:")
        return

    if user_id in WAITING_FOR_AIRFRYER:
        WAITING_FOR_AIRFRYER.discard(user_id)
        db_set_airfryer(user_id, user_text)
        is_prem = is_user_premium(user_id)
        await message.answer(
            f"✅ Модель аерогриля збережено: **{user_text}** 🍟",
            reply_markup=get_main_keyboard(is_prem),
            parse_mode="Markdown"
        )
        return

    if user_id in WAITING_FOR_COLLECTION_NAME:
        WAITING_FOR_COLLECTION_NAME.discard(user_id)
        added = db_add_collection(user_id, user_text)
        is_prem = is_user_premium(user_id)
        if added:
            await message.answer(
                f"✅ Колекцію **«{user_text}»** створено! 📁",
                reply_markup=get_main_keyboard(is_prem),
                parse_mode="Markdown"
            )
        else:
            await message.answer("⚠️ Така колекція вже існує.", reply_markup=get_main_keyboard(is_prem))
        return

    if not ai_client:
        await message.answer("⚠️ Штучний інтелект не налаштовано.")
        return

    if is_food_diary_query(user_text) and "http" not in user_text:
        status_msg = await message.answer("🧮 Рахую калорії та БЖВ з урахуванням ваших грамів...")
        try:
            custom_prods = db_get_custom_products(user_id)
            custom_block = ""
            if custom_prods:
                items_str = "\n".join(
                    f"- {name}: {kcal} ккал, Б: {p} г, Ж: {f} г, В: {c} г (на 100 г)"
                    for name, kcal, p, f, c, _ in custom_prods
                )
                custom_block = f"\nПерсональна база продуктів користувача:\n{items_str}\n"

            prompt = (
                f"Користувач написав що він з'їв: '{user_text}'.\n"
                f"{custom_block}"
                "Розрахуй калорійність та БЖВ пропорційно до вказаної ваги.\n"
                "Відповідай бездоганною літературною українською мовою, за шаблоном:\n"
                "🥗 **Розрахунок КБЖВ:**\n\n"
                "• (продукт / страва, вага) — ... ккал (Б: ... г | Ж: ... г | В: ... г)\n\n"
                "🔥 **Разом:** ... ккал | Б: ... г | Ж: ... г | В: ... г\n"
                "💡 **Порада:** (1 коротке речення)"
            )
            result_text = await asyncio.to_thread(generate_with_fallback, prompt, False)
            result_text = result_text.strip()

            clean_desc = re.sub(r"^(я\s+)?(сьогодні\s+)?(ще\s+)?(з['’]?їв|їв|додай)[:\s,-]*", "", user_text, flags=re.I).strip() or user_text
            parse_and_save_kcal(user_id, clean_desc, result_text)

            builder = InlineKeyboardBuilder()
            builder.button(text="📊 Мій раціон за сьогодні", callback_data="show_today_kcal")
            builder.button(text="↩️ Скасувати цей запис", callback_data="undo_last_meal")
            builder.adjust(1)

            await status_msg.delete()
            await message.answer(result_text, reply_markup=builder.as_markup(), parse_mode="Markdown")
        except Exception as e:
            logging.error("Помилка розрахунку КБЖВ: %s", e)
            await status_msg.edit_text(f"⚠️ Помилка розрахунку: {str(e)[:200]}")
        return

    url_match = re.search(r"(https?://\S+)", user_text)
    source_url = url_match.group(1) if url_match else ""
    extra_text = user_text.replace(source_url, "").strip() if source_url else user_text

    status_msg = await message.answer("🔍 Витягую рецепт...")

    try:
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
                context_block = f"Посилання: {source_url}. Опис недоступний через захист соцмережі, але підбери популярний смачний рецепт страви, яка ідеально підходить для приготування (наприклад, у аерогрилі або на сковороді), якщо вказано додатковий текст: {extra_text}"
        else:
            context_block = f"Назва страви або запит: {user_text}"

        airfryer_model = db_get_airfryer(user_id)
        airfryer_instruction = ""
        if airfryer_model:
            airfryer_instruction = (
                f"\nВАЖЛИВО ПРО ТЕХНІКУ КОРИСТУВАЧА:\n"
                f"У користувача є аерогриль моделі: **{airfryer_model}**.\n"
                f"Якщо рецепт стосується аерогриля — адаптуй його під характеристики **{airfryer_model}** та додай блок:\n"
                f"🍟 **Режим для {airfryer_model}:** (програма, температура, час)\n"
            )

        prompt = (
            f"Дані про запит:\n{context_block}\n"
            f"{airfryer_instruction}\n"
            "Сформуй апетитний та чітко структурований рецепт виключно українською мовою.\n"
            "Формат:\n"
            "🍽️ **НАЗВА СТРАВИ**\n\n"
            "📝 **Порада від шефа:** (1 речення)\n\n"
            "🛒 **Інгредієнти:**\n"
            "• (інгредіент з грамами)\n\n"
            "👩‍🍳 **Приготування:**\n"
            "1. (крок)\n\n"
            "🔥 **КБЖВ:**\n"
            "• 100 г: ... ккал | Б: ... г | Ж: ... г | В: ... г\n"
            "• Порція: ... ккал | Б: ... г | Ж: ... г | В: ... г"
        )

        use_search = bool(airfryer_model and any(w in (context_block + user_text).lower() for w in ("аерогриль", "аерогрилі", "айрогриль", "айрогрилі", "airfryer", "мультипіч")))
        recipe_text = await asyncio.to_thread(generate_with_fallback, prompt, use_search)
        recipe_text = recipe_text.strip()

        if is_fallback_mode:
            warning_header = "⚠️ *Рецепт підготовано на основі аналогу через захист соцмережі!*\n\n"
            recipe_text = warning_header + recipe_text

        recipe_title = "Рецепт"
        title_match = re.search(r"🍽️\s*\*\*([^\*]+)\*\*", recipe_text)
        if title_match:
            recipe_title = title_match.group(1).strip()

        await status_msg.delete()

        keyboard = InlineKeyboardBuilder()
        cols = db_get_collections(user_id)
        if cols and is_user_premium(user_id):
            keyboard.button(text="⭐ Зберегти в колекцію", callback_data="save_fav_prompt")
        else:
            keyboard.button(text="⭐ Зберегти в улюблені", callback_data="save_fav_prompt")

        if source_url:
            keyboard.button(text="🔗 Дивитися оригінал", url=source_url)
        keyboard.adjust(1)

        if page_image and page_image.startswith("http"):
            try:
                sent_msg = await message.answer_photo(
                    photo=page_image,
                    caption=recipe_text[:1024],
                    reply_markup=keyboard.as_markup() if len(recipe_text) <= 1024 else None,
                    parse_mode="Markdown"
                )
                if len(recipe_text) > 1024:
                    sent_msg = await message.answer(
                        text=recipe_text[1024:],
                        reply_markup=keyboard.as_markup(),
                        parse_mode="Markdown"
                    )
                MESSAGE_RECIPES[sent_msg.message_id] = {"title": recipe_title, "url": source_url}
                return
            except Exception:
                pass

        sent_msg = await message.answer(
            text=recipe_text,
            reply_markup=keyboard.as_markup(),
            parse_mode="Markdown"
        )
        MESSAGE_RECIPES[sent_msg.message_id] = {"title": recipe_title, "url": source_url}

    except Exception as e:
        logging.error("Помилка генерації рецепта: %s", e)
        await status_msg.edit_text(f"⚠️ Помилка AI: {str(e)[:250]}")

async def health_check(request):
    return web.Response(text="🥙ЇжLab🔎 is running!")

async def start_web_server():
    app = web.Application()
    app.router.add_get("/", health_check)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()

async def main():
    await start_web_server()
    await bot.delete_webhook(drop_pending_updates=True)
    print("🥙ЇжLab🔎 запущено!")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
