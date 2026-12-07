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
PENDING_RECIPE_REQUESTS = {} # user_id -> recipe query text awaiting airfryer selection
WAITING_FOR_AIRFRYER = set()
WAITING_FOR_COLLECTION_NAME = set()

DB_DIR = "/data" if os.path.isdir("/data") else "."
DB_FILE = os.path.join(DB_DIR, "recipes_lab.db")

def get_main_keyboard(is_prem: bool = False):
    prem_badge = "👑 Преміум Активно" if is_prem else "💎 ЇжLab Преміум"
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(text="⭐ Улюблені рецепти"),
                KeyboardButton(text="📁 Колекції")
            ],
            [
                KeyboardButton(text="🍟 Мої аерогрилі"),
                KeyboardButton(text=prem_badge)
            ],
            [
                KeyboardButton(text="📖 Допомога")
            ]
        ],
        resize_keyboard=True,
        input_field_placeholder="Надішли посилання на рецепт або назву страви..."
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
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS authorized_users (
            user_id INTEGER PRIMARY KEY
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
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("INSERT INTO user_appliances (user_id, airfryer_model) VALUES (?, ?)", (user_id, model_name.strip()))
    conn.commit()
    conn.close()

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
    cols = db_get_collections(user_id)
    if not is_user_premium(user_id) and len(cols) >= 3:
        return False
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

async def fetch_appetizing_image(dish_query: str) -> str:
    prompt = (
        f"Знайди пряме посилання на апетитну якісну фотографії готовї страви: '{dish_query}' в інтернеті. "
        "Поверни ВИКЛЮЧНО пряме посилання (URL) на зображення (jpg, png, webp), без жодних додаткових слів чи тегів."
    )
    try:
        res = await asyncio.to_thread(generate_with_fallback, prompt, True)
        url_match = re.search(r"(https?://\S+?\.(?:jpg|jpeg|png|webp)(?:\?\S*)?)", res, re.I)
        if url_match:
            return url_match.group(1)
        # fallback if any http url returned
        url_match2 = re.search(r"(https?://\S+)", res)
        if url_match2:
            return url_match2.group(1).strip()
    except Exception:
        pass
    return ""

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
        "Твій персональний AI-шеф для найкращих рецептів та аерогрилів!\n\n"
        "🔥 **Що я вмію:**\n"
        "• 🍳 **Створення рецептів** з посилань або в ручному режимі з апетитними фото.\n"
        "• 🛒 **Список покупок** з підказками, де і в яких магазинах придбати інгредієнти.\n"
        "• 🍟 **Розумний аерогриль** — вибір конкретного пристрою для точного налаштування часу та температури.\n"
        "• 📁 **Колекції рецептів** (до 3-х безкоштовно або безліміт у Преміум).\n"
        "• 💎 **Безліміт рецептів** з підпискою ЇжLab Преміум (10 безкоштовно на тиждень)!",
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
        "1️⃣ **Рецепти:** Надішліть посилання на соцмережу (Instagram, TikTok, YouTube) або просто назву страви. Бот знайде або сформує рецепт з інгредієнтами, списком покупок та режимом для аерогриля.\n"
        "2️⃣ **Аерогрилі:** У розділі «🍟 Мої аерогрилі» ви можете додати скільки завгодно ваших моделей пристроїв.\n"
        "3️⃣ **Колекції та Преміум:** Створюйте папки для рецептів та насолоджуйтесь безлімітом!",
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
            "Вам доступні безліміт рецептів, безліміт колекцій та розширений підбір аерогрилів!",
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
        "• 📁 **Безліміт колекцій** (більше ніж 3 папки)\n"
        "• 🍟 **Мульти-аерогриль** та розширені рекомендації\n\n"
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
        desc = "Підписка на 1 місяць: безліміт рецептів та колекцій"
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
        "Тепер вам доступний безліміт рецептів та колекцій.",
        reply_markup=get_main_keyboard(is_prem=True),
        parse_mode="Markdown"
    )

@dp.message(Command("airfryers"))
@dp.message(F.text == "🍟 Мої аерогрилі")
async def cmd_airfryers(message: types.Message):
    user_id = message.from_user.id
    WAITING_FOR_AIRFRYER.discard(user_id)
    WAITING_FOR_COLLECTION_NAME.discard(user_id)
    if not is_user_authorized(user_id):
        await message.answer("🔐 Спочатку введіть правильний пароль доступу!")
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
    await callback.message.answer("💎 Оберіть тариф підписки **ЇжLab Преміум**:", reply_markup=builder.as_markup(), parse_mode="Markdown")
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

@dp.callback_query(lambda c: c.data and c.data.startswith("pick_af:"))
async def cb_pick_airfryer(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    parts = callback.data.split(":")
    af_id = parts[1]
    af_model = parts[2] if len(parts) > 2 else "Аерогриль"
    
    query_text = PENDING_RECIPE_REQUESTS.pop(user_id, "")
    if not query_text:
        await callback.answer("⚠️ Час запиту минув. Будь ласка, надішліть запит знову.", show_alert=True)
        return

    await callback.answer()
    await process_recipe_generation(callback.message, user_id, query_text, selected_airfryer=af_model)

async def process_recipe_generation(message: types.Message, user_id: int, user_text: str, selected_airfryer: str = ""):
    status_msg = await message.answer("🔍 Витягую рецепт та формую список покупок...")
    try:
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

        airfryer_instruction = ""
        if selected_airfryer:
            airfryer_instruction = (
                f"\nВАЖЛИВО ПРО ВИБРАНУ ТЕХНІКУ:\n"
                f"Користувач обрав для приготування аерогриль: **{selected_airfryer}**.\n"
                f"Обов'язково адаптуй час та температуру під цей пристрій та додай блок:\n"
                f"🍟 **Режим для {selected_airfryer}:** (температура, час, поради з приготування)\n"
            )

        prompt = (
            f"Дані про запит:\n{context_block}\n"
            f"{airfryer_instruction}\n"
            "Сформуй апетитний та чітко структурований рецепт виключно українською мовою.\n"
            "Обов'язково додай розділ зі списком покупок (де і в якому місті/магазині краще придбати інгредієнти, наприклад Сільпо, АТБ або ринок у Запоріжжі).\n"
            "Формат:\n"
            "🍽️ **НАЗВА СТРАВИ**\n\n"
            "📝 **Порада від шефа:** (1 речення)\n\n"
            "🛒 **Інгредієнти:**\n"
            "• (інгредіент з грамами)\n\n"
            "🛍️ **Список покупок та де купити:**\n"
            "• (продукт — де краще купити / магазин)\n\n"
            "👩‍🍳 **Приготування:**\n"
            "1. (крок)\n\n"
            "🔥 **КБЖВ порції (орієнтовно):** ... ккал"
        )

        use_search = bool(selected_airfryer or any(w in (context_block + user_text).lower() for w in ("аерогриль", "аерогрилі", "айрогриль", "айрогрилі", "airfryer", "мультипіч")))
        recipe_text = await asyncio.to_thread(generate_with_fallback, prompt, use_search)
        recipe_text = recipe_text.strip()

        if is_fallback_mode:
            warning_header = "⚠️ *Рецепт підготовано на основі аналогу через захист соцмережі!*\n\n"
            recipe_text = warning_header + recipe_text

        recipe_title = "Рецепт"
        title_match = re.search(r"🍽️\s*\*\*([^\*]+)\*\*", recipe_text)
        if title_match:
            recipe_title = title_match.group(1).strip()

        # If image is missing, fetch from internet
        if not page_image or not page_image.startswith("http"):
            page_image = await fetch_appetizing_image(recipe_title)

        await status_msg.delete()

        keyboard = InlineKeyboardBuilder()
        cols = db_get_collections(user_id)
        if cols:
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
                "Надсилайте посилання на рецепти або назви страв!",
                reply_markup=get_main_keyboard(is_prem),
                parse_mode="Markdown"
            )
        else:
            await message.answer("❌ Неправильний пароль. Спробуйте ще раз:")
        return

    if user_id in WAITING_FOR_AIRFRYER:
        WAITING_FOR_AIRFRYER.discard(user_id)
        db_add_airfryer(user_id, user_text)
        is_prem = is_user_premium(user_id)
        fryers_count = len(db_get_airfryers(user_id))
        await message.answer(
            f"✅ Аерогриль успішно додано! (Всього збережено: {fryers_count}) 🍟",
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
            builder = InlineKeyboardBuilder()
            builder.button(text="💎 Оформити Преміум", callback_data="buy_prem_prompt")
            builder.adjust(1)
            await message.answer(
                "⚠️ Не вдалося створити колекцію. Можливо, ви досягли ліміту у 3 колекції для безкоштовного тарифу. Оформіть Преміум для безліміту!",
                reply_markup=builder.as_markup(),
                parse_mode="Markdown"
            )
        return

    # Check recipe usage limits for free tier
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

    # Check if airfryer selection is needed
    airfryers = db_get_airfryers(user_id)
    lower_text = user_text.lower()
    needs_airfryer_check = any(w in lower_text for w in ("аерогриль", "аерогрилі", "айрогриль", "айрогрилі", "airfryer", "мультипіч"))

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

    selected_af = airfryers[0]['model'] if len(airfryers) == 1 else ""
    await process_recipe_generation(message, user_id, user_text, selected_airfryer=selected_af)

async def health_check(request):
    return web.Response(text="🥙ЇжLab🔎 Recipe Bot is running!")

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
    print("🥙ЇжLab🔎 Recipe Bot запущено!")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
