import os
import re
import hmac
import io
import asyncio
import logging
import sqlite3
from datetime import datetime
from urllib.parse import quote, urlparse, unquote
from html import unescape as html_unescape
from aiohttp import web
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.types import ReplyKeyboardMarkup, KeyboardButton, BufferedInputFile
from aiogram.utils.keyboard import InlineKeyboardBuilder
from google import genai
from google.genai import types as genai_types

TOKEN = os.getenv("TOKEN")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
PEXELS_API_KEY = os.getenv("PEXELS_API_KEY", "")
# Модель для генерації картинок. Можна змінити через змінну IMAGE_MODEL, не чіпаючи код.
IMAGE_MODELS = [m for m in (os.getenv("IMAGE_MODEL"), "gemini-2.5-flash-image") if m]

# Пароль доступу береться зі змінної середовища SECRET_PASSWORD (у коді його немає).
SECRET_PASSWORD = os.getenv("SECRET_PASSWORD", "").strip()

logging.basicConfig(level=logging.INFO)

bot = Bot(token=TOKEN)
dp = Dispatcher()

ai_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

MESSAGE_RECIPES = {}

DB_DIR = "/data" if os.path.isdir("/data") else "."
DB_FILE = os.path.join(DB_DIR, "favorites.db")

def get_main_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(text="📊 Мій раціон"),
                KeyboardButton(text="⭐ Улюблені рецепти")
            ],
            [
                KeyboardButton(text="📦 Моя база продуктів"),
                KeyboardButton(text="📖 Допомога")
            ]
        ],
        resize_keyboard=True,
        input_field_placeholder="Обери дію або надішли фото/посилання..."
    )

def init_db():
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS favorites (
            user_id INTEGER,
            title TEXT,
            url TEXT,
            UNIQUE(user_id, title)
        )
    """)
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
            UNIQUE(user_id, name)
        )
    """)
    conn.commit()
    conn.close()

init_db()

def is_user_authorized(user_id: int) -> bool:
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

def db_add_favorite(user_id: int, title: str, url: str):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    try:
        cursor.execute("INSERT OR IGNORE INTO favorites (user_id, title, url) VALUES (?, ?, ?)", (user_id, title, url))
        conn.commit()
        added = cursor.rowcount > 0
    except Exception as e:
        logging.error("Помилка БД: %s", e)
        added = False
    conn.close()
    return added

def db_get_favorites(user_id: int):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT title, url FROM favorites WHERE user_id = ?", (user_id,))
    rows = cursor.fetchall()
    conn.close()
    return [{"title": row[0], "url": row[1]} for row in rows]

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

def db_add_custom_product(user_id: int, name: str, kcal: float, p: float, f: float, c: float):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO custom_products (user_id, name, kcal_per_100g, protein_per_100g, fat_per_100g, carbs_per_100g)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id, name) DO UPDATE SET
            kcal_per_100g=excluded.kcal_per_100g,
            protein_per_100g=excluded.protein_per_100g,
            fat_per_100g=excluded.fat_per_100g,
            carbs_per_100g=excluded.carbs_per_100g
        """,
        (user_id, name.lower().strip(), kcal, p, f, c)
    )
    conn.commit()
    conn.close()

def db_get_custom_products(user_id: int):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT name, kcal_per_100g, protein_per_100g, fat_per_100g, carbs_per_100g FROM custom_products WHERE user_id = ?",
        (user_id,)
    )
    rows = cursor.fetchall()
    conn.close()
    return rows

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
                        meta["image"] = data.get("thumbnail_url", "") or ""
                        return meta
            elif "tiktok.com" in url:
                oembed_url = f"https://www.tiktok.com/oembed?url={quote(url, safe='')}"
                async with session.get(oembed_url) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        meta["title"] = data.get("title", "")
                        meta["image"] = data.get("thumbnail_url", "") or ""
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
                                    meta["image"] = data.get("thumbnail_url", "") or ""
                                    return meta
                    except Exception:
                        pass

                embed_base = clean_url.rstrip("/") + "/embed/captioned/"
                bot_headers = {
                    "User-Agent": "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)",
                    "Accept-Language": "uk-UA,uk;q=0.9,en-US;q=0.8",
                }
                try:
                    async with session.get(embed_base, headers=bot_headers, allow_redirects=True) as resp:
                        if resp.status == 200:
                            html = await resp.text(errors="ignore")
                            cap_match = re.search(r'class=["\']Caption["\'][^>]*>(.*?)</div>', html, re.S | re.I)
                            if cap_match:
                                raw_cap = re.sub(r"<[^>]+>", " ", cap_match.group(1))
                                raw_cap = re.sub(r"\s+", " ", raw_cap).strip()
                                if raw_cap:
                                    meta["description"] = raw_cap[:1500]
                                    img_match = re.search(r'<img[^>]+class=["\']EmbeddedMediaImage["\'][^>]+src=["\']([^"\']+)', html, re.I)
                                    if img_match:
                                        meta["image"] = html_unescape(img_match.group(1)).strip()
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

                    og_img = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']', html, re.I)
                    if not og_img:
                        og_img = re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']', html, re.I)
                    if og_img:
                        meta["image"] = html_unescape(og_img.group(1)).strip()

                    if og_title:
                        meta["title"] = og_title.group(1).strip()
                    if og_desc:
                        meta["description"] = og_desc.group(1).strip()
    except Exception as e:
        logging.warning("Не вдалося отримати метадані з %s: %s", url, e)
    return meta

async def download_image_bytes(url: str):
    import aiohttp
    try:
        timeout = aiohttp.ClientTimeout(total=15)
        headers = {"User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36"}
        async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
            async with session.get(url, allow_redirects=True) as resp:
                if resp.status != 200:
                    return None
                ctype = resp.headers.get("Content-Type", "").lower()
                if not ctype.startswith("image/"):
                    return None
                data = await resp.read()
                if not data or len(data) > 9_500_000:
                    return None
                return data
    except Exception as e:
        logging.warning("Не вдалося завантажити картинку %s: %s", url[:80], e)
        return None

def extract_main_ingredients(recipe_text: str, limit: int = 4) -> list:
    m = re.search(r"Інгредієнти:\*\*(.*?)(?:Приготування|$)", recipe_text, re.S)
    block = m.group(1) if m else ""
    items = []
    for line in block.splitlines():
        line = line.strip()
        if not line.startswith(("•", "-", "*")):
            continue
        line = re.sub(r"^[•\-\*]\s*", "", line)
        line = re.sub(r"[^\w\s,'’-]", " ", line)
        line = re.sub(r"\d+[.,]?\d*", " ", line)
        line = re.sub(r"\b(г|гр|мл|кг|л|шт|ст|ч)\b", " ", line, flags=re.I)
        line = re.sub(r"\s+", " ", line).strip(" ,-")
        if line:
            items.append(line)
        if len(items) >= limit:
            break
    return items

def get_english_dish_info(title: str, ingredients_ua: list):
    fallback_ing = ", ".join(ingredients_ua)
    prompt = (
        "Translate into English. Reply with exactly two lines and nothing else:\n"
        "DISH: <short natural English name of the dish>\n"
        "INGREDIENTS: <up to 4 main ingredients, comma separated, in English>\n\n"
        f"Dish: {title}\nIngredients: {fallback_ing}"
    )
    try:
        text = generate_with_fallback(prompt, False)
        dish_m = re.search(r"DISH:\s*(.+)", text)
        ing_m = re.search(r"INGREDIENTS:\s*(.+)", text)
        dish = dish_m.group(1).strip() if dish_m else title
        ing = ing_m.group(1).strip() if ing_m else fallback_ing
        return dish, ing
    except Exception as e:
        logging.warning("Не вдалося перекласти назву страви: %s", e)
        return title, fallback_ing

_DISCOVERED_IMAGE_MODELS = None

def _discover_image_models(exclude: set) -> list:
    """Шукає серед моделей акаунта ті, що вміють малювати (якщо назву моделі змінили)."""
    global _DISCOVERED_IMAGE_MODELS
    if _DISCOVERED_IMAGE_MODELS is None:
        found = []
        try:
            for m in ai_client.models.list():
                clean = (getattr(m, "name", "") or "").replace("models/", "")
                low = clean.lower()
                if "image" not in low or "imagen" in low:
                    continue
                actions = getattr(m, "supported_actions", None)
                if actions and "generateContent" not in actions:
                    continue
                found.append(clean)
        except Exception as e:
            logging.warning("Не вдалося отримати список моделей для картинок: %s", e)
        _DISCOVERED_IMAGE_MODELS = found
    return [m for m in _DISCOVERED_IMAGE_MODELS if m not in exclude][:3]

def _try_image_model(model_name: str, prompt: str):
    """Повертає (байти або None, чи вичерпано ліміт)."""
    for modalities in (["IMAGE"], ["TEXT", "IMAGE"]):
        try:
            response = ai_client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=genai_types.GenerateContentConfig(response_modalities=modalities),
            )
            candidates = getattr(response, "candidates", None) or []
            if not candidates or not candidates[0].content:
                continue
            for part in candidates[0].content.parts or []:
                inline = getattr(part, "inline_data", None)
                if inline and inline.data:
                    return inline.data, False
        except Exception as e:
            logging.warning("Генерація картинки (%s, %s) не вдалася: %s", model_name, modalities, e)
            if "429" in str(e) or "RESOURCE_EXHAUSTED" in str(e):
                return None, True
    return None, False

def generate_image_bytes(dish_en: str, ingredients_en: str):
    if not ai_client:
        return None
    ing_part = f" ({ingredients_en})" if ingredients_en else ""
    prompt = (
        f"appetizing photo of {dish_en}{ing_part}, served on a plate, "
        "top-down view, natural light, no text, no people, no watermark"
    )
    tried = set()
    for model_name in IMAGE_MODELS:
        tried.add(model_name)
        data, quota_hit = _try_image_model(model_name, prompt)
        if data:
            return data
        if quota_hit:
            return None
    for model_name in _discover_image_models(tried):
        data, quota_hit = _try_image_model(model_name, prompt)
        if data:
            return data
        if quota_hit:
            return None
    return None

async def search_pexels(query: str):
    import aiohttp
    if not PEXELS_API_KEY or not query:
        return None
    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(
                "https://api.pexels.com/v1/search",
                params={"query": f"{query} food dish", "per_page": 5, "orientation": "landscape"},
                headers={"Authorization": PEXELS_API_KEY},
            ) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json()
                photos = data.get("photos") or []
                if photos:
                    src_obj = photos[0].get("src", {})
                    return src_obj.get("large") or src_obj.get("medium") or src_obj.get("original")
    except Exception as e:
        logging.warning("Pexels не відповів: %s", e)
    return None

async def fetch_dish_image(recipe_title: str, recipe_text: str, meta_image: str = ""):
    """Повертає об'єкт для answer_photo (BufferedInputFile або URL) або None."""
    try:
        if meta_image:
            data = await download_image_bytes(meta_image)
            if data:
                return BufferedInputFile(data, filename="dish.jpg")

        ingredients_ua = extract_main_ingredients(recipe_text)
        dish_en, ingredients_en = await asyncio.to_thread(get_english_dish_info, recipe_title, ingredients_ua)

        data = await asyncio.to_thread(generate_image_bytes, dish_en, ingredients_en)
        if data:
            return BufferedInputFile(data, filename="dish.png")

        return await search_pexels(dish_en)
    except Exception as e:
        logging.warning("Не вдалося підготувати картинку страви: %s", e)
        return None

CAPTION_LIMIT = 1024

def split_for_caption(text: str, limit: int = CAPTION_LIMIT):
    """Ділить текст на частину для підпису до фото (до 1024 символів) і решту."""
    if len(text) <= limit:
        return text, ""
    blocks = text.split("\n\n")
    head = ""
    for i, block in enumerate(blocks):
        candidate = f"{head}\n\n{block}" if head else block
        if len(candidate) > limit:
            if head:
                return head, "\n\n".join(blocks[i:])
            break
        head = candidate
    else:
        return head, ""
    lines = text.split("\n")
    head = ""
    for i, line in enumerate(lines):
        candidate = f"{head}\n{line}" if head else line
        if len(candidate) > limit:
            return head, "\n".join(lines[i:])
        head = candidate
    return head, ""

async def answer_markdown_safe(message: types.Message, text: str, reply_markup=None):
    try:
        return await message.answer(text=text, reply_markup=reply_markup, parse_mode="Markdown")
    except Exception as e:
        logging.warning("Markdown не прийнято, надсилаю без форматування: %s", e)
        return await message.answer(text=text, reply_markup=reply_markup)

async def send_recipe_message(message: types.Message, final_text: str, photo, reply_markup):
    """Фото + рецепт як одне ціле. Повертає повідомлення, до якого прикріплені кнопки."""
    if photo:
        head, rest = split_for_caption(final_text)
        photo_msg = None
        for mode in ("Markdown", None):
            try:
                photo_msg = await message.answer_photo(
                    photo=photo,
                    caption=head or None,
                    parse_mode=mode,
                    reply_markup=None if rest else reply_markup,
                )
                break
            except Exception as e:
                logging.warning("Не вдалося надіслати фото (parse_mode=%s): %s", mode, e)
        if photo_msg:
            if not rest:
                return photo_msg
            return await answer_markdown_safe(message, rest, reply_markup)
    return await answer_markdown_safe(message, final_text, reply_markup)

def is_food_diary_query(text: str) -> bool:
    lower = text.lower()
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
    if not is_user_authorized(user_id):
        await message.answer("🔐 Привіт! Цей бот захищений паролем.\n\nБудь ласка, введіть секретний пароль доступу:")
        return

    await message.answer(
        "Привіт! Я 🥙 **ЇжLab** 🔎\n\n"
        "Твій персональний AI-шеф та нутриціолог у Telegram!\n\n"
        "🔥 **Що я вмію:**\n"
        "• 📸 **КБЖВ по фото страви** — просто надішли фото тарілки!\n"
        "• 🥗 **Гнучкий щоденник харчування** — пиши порції протягом дня: *«Чай з лимоном 300 мл, піца 250 г»*, а потім додавай ще!\n"
        "• 📦 **Власна база продуктів** — зберігай свої страви (`/add_product`) для точного підрахунку\n"
        "• 📖 **Рецепти з КБЖВ** — за назвою або посиланням на відео з Instagram / TikTok / YouTube",
        reply_markup=get_main_keyboard(),
        parse_mode="Markdown"
    )

@dp.message(Command("help"))
@dp.message(F.text == "📖 Допомога")
async def cmd_help(message: types.Message):
    if not is_user_authorized(message.from_user.id):
        await message.answer("🔐 Спочатку введіть правильний пароль доступу!")
        return

    await message.answer(
        "📖 **Довідка по роботі з ЇжLab:**\n\n"
        "1️⃣ **Щоденник харчування з грамами:** Пиши у довільній формі: *«Чай з цукром 300 мл, піца домашня з куркою 250 г»*. Можеш додавати нові прийоми їжі скільки завгодно разів на день — усе підсумовується у `/today`.\n"
        "2️⃣ **Видалити останній запис:** `/undo` — якщо помилився з вагою або продуктом.\n"
        "3️⃣ **Своя база продуктів:** Напиши `/add_product Піца домашня | 245 | 12 | 9 | 28` (Назва | Ккал | Б | Ж | В на 100 г). Потім бот використовуватиме твої точні цифри!\n"
        "4️⃣ **Аналіз фото їжі:** Надішли фото страви — я розпізнаю продукти та порахую КБЖВ.",
        parse_mode="Markdown"
    )

@dp.message(Command("add_product"))
async def cmd_add_product(message: types.Message):
    user_id = message.from_user.id
    if not is_user_authorized(user_id):
        await message.answer("🔐 Спочатку введіть правильний пароль доступу!")
        return

    raw = message.text.replace("/add_product", "", 1).strip()
    parts = [p.strip() for p in raw.split("|")]
    if len(parts) != 5:
        await message.answer(
            "📦 **Як додати свій продукт у базу (значення на 100 г):**\n\n"
            "`/add_product Назва | Калорії | Білки | Жири | Вуглеводи`\n\n"
            "**Приклад:**\n"
            "`/add_product Піца домашня з куркою | 235 | 13.5 | 8.2 | 26.0`",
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
        await message.answer(
            f"✅ Продукт **{name}** збережено у вашу базу!\n"
            f"На 100 г: **{kcal:.0f} ккал** (Б: {prot} | Ж: {fat} | В: {carbs})\n\n"
            f"Тепер просто пишіть наприклад: *«{name} 250 г»*, і я порахую за вашою базою!",
            parse_mode="Markdown"
        )
    except ValueError:
        await message.answer("⚠️ Помилка у цифрах. Перевірте формат: `/add_product Назва | 235 | 13 | 8 | 26`", parse_mode="Markdown")

@dp.message(Command("products"))
@dp.message(F.text == "📦 Моя база продуктів")
async def cmd_products(message: types.Message):
    user_id = message.from_user.id
    if not is_user_authorized(user_id):
        await message.answer("🔐 Спочатку введіть правильний пароль доступу!")
        return

    prods = db_get_custom_products(user_id)
    if not prods:
        await message.answer(
            "📦 Ваша персональна база продуктів поки порожня.\n\n"
            "Додайте свою страву командою:\n"
            "`/add_product Піца домашня | 235 | 13 | 8 | 26`",
            parse_mode="Markdown"
        )
        return

    lines = ["📦 **Ваша персональна база продуктів (на 100 г):**\n"]
    for i, (name, kcal, p, f, c) in enumerate(prods, 1):
        lines.append(f"{i}. **{name.capitalize()}** — {kcal:.0f} ккал (Б: {p} | Ж: {f} | В: {c})")
    await message.answer("\n".join(lines), parse_mode="Markdown")

@dp.message(Command("undo"))
async def cmd_undo(message: types.Message):
    user_id = message.from_user.id
    if not is_user_authorized(user_id):
        return
    if db_delete_last_food_log(user_id):
        await message.answer("↩️ Останній запис із сьогоднішнього раціону видалено! Перевірте `/today`.", parse_mode="Markdown")
    else:
        await message.answer("ℹ️ За сьогодні немає записів для видалення.")

@dp.message(Command("today"))
@dp.message(F.text == "📊 Мій раціон")
async def cmd_today(message: types.Message):
    user_id = message.from_user.id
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

@dp.message(Command("favorites"))
@dp.message(F.text == "⭐ Улюблені рецепти")
async def cmd_favorites(message: types.Message):
    user_id = message.from_user.id
    if not is_user_authorized(user_id):
        await message.answer("🔐 Спочатку введіть правильний пароль доступу!")
        return

    favs = db_get_favorites(user_id)
    if not favs:
        await message.answer("⭐ У вас поки немає збережених улюблених рецептів.")
        return

    text = "⭐ **Ваші улюблені рецепти:**\n\n"
    builder = InlineKeyboardBuilder()

    for idx, item in enumerate(favs, 1):
        title = item["title"]
        url = item["url"]
        text += f"{idx}. **{title}**\n"
        if url:
            builder.button(text=f"▶️ {idx}. {title[:22]}...", url=url)

    builder.adjust(1)
    await message.answer(text, reply_markup=builder.as_markup() if favs else None, parse_mode="Markdown")

@dp.callback_query(lambda c: c.data == "undo_last_meal")
async def cb_undo_meal(callback: types.CallbackQuery):
    if db_delete_last_food_log(callback.from_user.id):
        await callback.answer("↩️ Останній запис видалено!", show_alert=True)
        await callback.message.answer("↩️ Останній прийом їжі видалено. Натисніть «📊 Мій раціон», щоб побачити оновлені дані.")
    else:
        await callback.answer("Немає записів для видалення.", show_alert=True)

@dp.callback_query(lambda c: c.data == "show_today_kcal")
async def cb_show_today(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    rows = db_get_today_summary(user_id)
    if not rows:
        await callback.message.answer("📊 За сьогодні ще немає записів. Надішліть фото їжі або напишіть, що ви сьогодні їли!")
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
async def handle_photo_kcal(message: types.Message):
    user_id = message.from_user.id
    if not is_user_authorized(user_id):
        await message.answer("🔐 Спочатку введіть секретний пароль доступу:")
        return

    if not ai_client:
        await message.answer("⚠️ Штучний інтелект ще не налаштовано. Додайте ключ Gemini API!")
        return

    caption = (message.caption or "").strip()
    status_msg = await message.answer("📸 Аналізую фото страви та розраховую КБЖВ...")

    try:
        photo = message.photo[-1]
        file_info = await bot.get_file(photo.file_id)
        buf = io.BytesIO()
        await bot.download_file(file_info.file_path, buf)
        image_bytes = buf.getvalue()

        prompt = (
            "Ти професійний нутриціолог. Проаналізуй це фото їжі"
            f"{f' (уточнення користувача: {caption})' if caption else ''}.\n"
            "Визнач усі страви/інгредієнти на фото, оціни приблизну вагу порції в грамах і розрахуй КБЖВ.\n"
            "Відповідай бездоганною літературною українською мовою без русизмів чи кальок, чітко за шаблоном:\n"
            "🍽️ **Розпізнана страва:** (назва)\n\n"
            "⚖️ **Склад та орієнтовна вага:**\n"
            "• (продукт — ~... г: ... ккал)\n\n"
            "🔥 **Разом за порцію:** ... ккал | Б: ... г | Ж: ... г | В: ... г\n"
            "💡 **Коментар нутриціолога:** (1 коротке речення)"
        )

        contents = [
            genai_types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg"),
            prompt,
        ]

        result_text = await asyncio.to_thread(generate_with_fallback, contents, False)
        result_text = result_text.strip()

        meal_title_match = re.search(r"Розпізнана страва:\*\*\s*(.+)", result_text)
        meal_name = meal_title_match.group(1).strip() if meal_title_match else (caption or "Страва з фото")
        parse_and_save_kcal(user_id, meal_name, result_text)

        builder = InlineKeyboardBuilder()
        builder.button(text="📊 Мій раціон за сьогодні", callback_data="show_today_kcal")
        builder.adjust(1)

        await status_msg.delete()
        await message.answer(result_text, reply_markup=builder.as_markup(), parse_mode="Markdown")

    except Exception as e:
        logging.error("Помилка при аналізі фото: %s", e)
        await status_msg.edit_text(f"⚠️ Не вдалося розпізнати фото: {str(e)[:200]}")

@dp.message()
async def handle_message(message: types.Message):
    user_text = (message.text or message.caption or "").strip()
    user_id = message.from_user.id
    if not user_text:
        return

    if not is_user_authorized(user_id):
        if SECRET_PASSWORD and hmac.compare_digest(user_text.encode("utf-8"), SECRET_PASSWORD.encode("utf-8")):
            authorize_user_in_db(user_id)
            await message.answer(
                "✅ Пароль вірний! Доступ відкрито 🎉\n\n"
                "Надсилайте **фото їжі**, пишіть **що ви сьогодні їли з грамами**, або вводьте **назву страви**!",
                reply_markup=get_main_keyboard(),
                parse_mode="Markdown"
            )
        elif not SECRET_PASSWORD:
            await message.answer("⚠️ Пароль доступу ще не налаштовано на сервері. Зверніться до адміністратора бота.")
        else:
            await message.answer("❌ Неправильний пароль. Спробуйте ще раз:")
        return

    if not ai_client:
        await message.answer("⚠️ Штучний інтелект ще не налаштовано на серверах. Додайте ключ Gemini API!")
        return

    if is_food_diary_query(user_text) and "http" not in user_text:
        status_msg = await message.answer("🧮 Рахую калорії та БЖВ з урахуванням ваших грамів...")
        try:
            custom_prods = db_get_custom_products(user_id)
            custom_block = ""
            if custom_prods:
                items_str = "\n".join(
                    f"- {name}: {kcal} ккал, Б: {p} г, Ж: {f} г, В: {c} г (на 100 г)"
                    for name, kcal, p, f, c in custom_prods
                )
                custom_block = (
                    "\nПерсональна база продуктів користувача (якщо страва збігається або схожа — ОБОВ'ЯЗКОВО рахуй пропорційно до вказаних грамів за цими даними):\n"
                    f"{items_str}\n"
                )

            prompt = (
                f"Користувач написав що він з'їв: '{user_text}'.\n"
                f"{custom_block}"
                "Розрахуй калорійність та БЖВ для кожного продукту/страви точно пропорційно до вказаної ваги в грамах чи мілілітрах (якщо вага не вказана — візьми стандартну середню порцію і вкажи її в дужках).\n"
                "Відповідай бездоганною літературною українською мовою без кальок чи русизмів, чітко за шаблоном:\n"
                "🥗 **Розрахунок КБЖВ:**\n\n"
                "• (продукт / страва, вага) — ... ккал (Б: ... г | Ж: ... г | В: ... г)\n\n"
                "🔥 **Разом:** ... ккал | Б: ... г | Ж: ... г | В: ... г\n"
                "💡 **Порада:** (1 коротке речення про баланс раціону)"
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
        link_failed = False
        meta_image = ""

        if source_url:
            meta = await fetch_page_metadata(source_url)
            meta_image = meta.get("image", "")
            slug_hint = extract_slug_hint(source_url)

            extracted_info = []
            title_val = meta.get("title", "").strip()
            if title_val and title_val.lower() not in ("instagram", "tiktok", "youtube"):
                extracted_info.append(f"Заголовок / текст допису: {title_val}")
            if meta.get("description"):
                extracted_info.append(f"Опис відео/посту: {meta['description']}")
            if slug_hint:
                extracted_info.append(f"Підказка з адреси посилання: {slug_hint}")
            if extra_text:
                extracted_info.append(f"Назва/опис від користувача: {extra_text}")

            if extracted_info:
                context_block = "\n".join(extracted_info)
            else:
                link_failed = True
                dish_hint = slug_hint or extra_text
                if dish_hint:
                    context_block = f"Страва або тема: {dish_hint}"
                else:
                    context_block = "Популярна домашня страва"

        else:
            context_block = f"Назва страви або запит: {user_text}"

        notice_text = "⚠️ *Рецепт, який ви скинули, неможливо напряму обробити через захист соцмережі, тому ми підготували для вас схожий смачний аналог, щоб було що приготувати!* 🔥\n\n" if link_failed else ""

        prompt = (
            f"Дані про запит:\n{context_block}\n\n"
            "Сформуй апетитний та чітко структурований рецепт.\n"
            "СУВОРІ ПРАВИЛА МОВИ:\n"
            "1. Пиши ВИКЛЮЧНО бездоганною літературною українською мовою.\n"
            "2. КАТЕГОРИЧНО ЗАБОРОНЕНО використовувати кальки, русизми чи штучні конструкції (наприклад, замість 'тане на роті' пиши ТІЛЬКИ 'тане в роті' або 'надзвичайно ніжний').\n"
            "3. Назва страви має бути природною, апетитною і грамотною.\n\n"
            "Обов'язковий формат:\n"
            "🍽️ **НАЗВА СТРАВИ**\n\n"
            "📝 **Порада від шефа:** (1 коротке речення)\n\n"
            "🛒 **Інгредієнти:**\n"
            "• (інгредінт з емодзі та грамами)\n\n"
            "👩‍🍳 **Приготування:**\n"
            "1. (короткий чіткий крок)\n\n"
            "🔥 **КБЖВ:**\n"
            "• 100 г: ... ккал | Б: ... г | Ж: ... г | В: ... г\n"
            "• Порція: ... ккал | Б: ... г | Ж: ... г | В: ... г"
        )

        recipe_text = await asyncio.to_thread(generate_with_fallback, prompt, False)
        recipe_text = recipe_text.strip()

        final_text = notice_text + recipe_text

        recipe_title = "Апетитний рецепт"
        title_match = re.search(r"🍽️\s*\*\*([^\*]+)\*\*", recipe_text)
        if title_match and title_match.group(1).strip():
            recipe_title = title_match.group(1).strip()

        photo = await fetch_dish_image(recipe_title, recipe_text, meta_image)

        keyboard = InlineKeyboardBuilder()
        keyboard.button(text="⭐ Зберегти в улюблені", callback_data="save_fav")
        if source_url:
            keyboard.button(text="🔗 Дивитися оригінал відео", url=source_url)
        keyboard.adjust(1)

        sent_msg = await send_recipe_message(message, final_text, photo, keyboard.as_markup())

        MESSAGE_RECIPES[sent_msg.message_id] = {"title": recipe_title, "url": source_url}

        try:
            await status_msg.delete()
        except Exception:
            pass

    except Exception as e:
        logging.error("Помилка при генерації рецепта: %s", e)
        await status_msg.edit_text(f"⚠️ Помилка AI: {str(e)[:250]}")

@dp.callback_query(lambda c: c.data == "save_fav")
async def process_save_favorite(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    msg_id = callback.message.message_id

    if msg_id in MESSAGE_RECIPES:
        recipe_info = MESSAGE_RECIPES[msg_id]
    else:
        recipe_text = callback.message.caption or callback.message.text or ""
        lines = [line.strip() for line in recipe_text.split("\n") if line.strip()]
        recipe_title = "Рецепт"
        for line in lines:
            if "🍽️" in line or "**" in line:
                recipe_title = line.replace("🍽️", "").replace("**", "").strip()
                break
        if not recipe_title and lines:
            recipe_title = lines[0]

        found_url = ""
        if callback.message.reply_markup:
            for row in callback.message.reply_markup.inline_keyboard:
                for btn in row:
                    if btn.url and ("http://" in btn.url or "https://" in btn.url):
                        found_url = btn.url
                        break

        recipe_info = {"title": recipe_title, "url": found_url}

    added = db_add_favorite(user_id, recipe_info["title"], recipe_info["url"])
    if added:
        await callback.answer("✅ Рецепт успішно збережено в базу даних!", show_alert=True)
    else:
        await callback.answer("ℹ️ Цей рецепт уже є у вашому списку улюблених!", show_alert=True)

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
    if not SECRET_PASSWORD:
        logging.error("Змінну середовища SECRET_PASSWORD не задано: нові користувачі не зможуть отримати доступ!")
    await start_web_server()
    await bot.delete_webhook(drop_pending_updates=True)
    print("🥙ЇжLab🔎 запущено та готовий працювати!")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
