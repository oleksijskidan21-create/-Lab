import os
import re
import asyncio
import logging
import sqlite3
from urllib.parse import quote, urlparse, unquote
from aiohttp import web
from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from aiogram.utils.keyboard import InlineKeyboardBuilder
from google import genai
from google.genai import types as genai_types

TOKEN = os.getenv("TOKEN")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

SECRET_PASSWORD = "3208"

logging.basicConfig(level=logging.INFO)

bot = Bot(token=TOKEN)
dp = Dispatcher()

ai_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

MESSAGE_RECIPES = {}

# --- БАЗА ДАНИХ SQLITE ---
DB_FILE = "favorites.db"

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
        logging.error(f"Помилка БД: {e}")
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

def generate_with_fallback(prompt: str, use_search: bool = False) -> str:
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
            kwargs = {"model": model_name, "contents": prompt}
            if config:
                kwargs["config"] = config
            response = ai_client.models.generate_content(**kwargs)
            if response and response.text:
                return response.text
        except Exception as e:
            if config:
                # Повтор без google_search, якщо інструмент не підтримується
                try:
                    response = ai_client.models.generate_content(model=model_name, contents=prompt)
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
                response = ai_client.models.generate_content(model=clean_name, contents=prompt)
                if response and response.text:
                    return response.text
            except Exception as e:
                last_error = e
    except Exception as e:
        last_error = e

    raise RuntimeError(f"Помилка моделі Gemini: {last_error}")

async def fetch_page_metadata(url: str) -> dict:
    """Спроба витягнути заголовок та опис відео/посту за посиланням."""
    import aiohttp
    headers = {
        "User-Agent": "Mozilla/5.0 (Linux; Android 13; SM-G991B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36",
        "Accept-Language": "uk-UA,uk;q=0.9,en-US;q=0.8,en;q=0.7",
    }
    meta = {"title": "", "description": "", "image": ""}
    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
            # Для YouTube та TikTok пробуємо oEmbed
            if "youtube.com" in url or "youtu.be" in url:
                oembed_url = f"https://www.youtube.com/oembed?url={quote(url, safe='')}&format=json"
                async with session.get(oembed_url) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        meta["title"] = data.get("title", "")
                        meta["image"] = data.get("thumbnail_url", "")
                        return meta
            elif "tiktok.com" in url:
                oembed_url = f"https://www.tiktok.com/oembed?url={quote(url, safe='')}"
                async with session.get(oembed_url) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        meta["title"] = data.get("title", "")
                        meta["image"] = data.get("thumbnail_url", "")
                        return meta

            # Загальний парсинг OpenGraph тегів (og:title, og:description, og:image)
            async with session.get(url, allow_redirects=True) as resp:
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

                    if og_title:
                        meta["title"] = og_title.group(1).strip()
                    if og_desc:
                        meta["description"] = og_desc.group(1).strip()
                    if og_img:
                        meta["image"] = og_img.group(1).strip()
    except Exception as e:
        logging.warning(f"Не вдалося отримати метадані з {url}: {e}")
    return meta

async def find_dish_photo_from_web(dish_query: str) -> str:
    """Шукає реальне фото готової страви в інтернеті (Wikimedia Commons / тематичний пошук)."""
    import aiohttp
    headers = {"User-Agent": "YizhLabBot/1.0 (Telegram Culinary Assistant)"}
    try:
        # Перекладаємо назву страви англійською для точного пошуку фото в мережі
        en_query = await asyncio.to_thread(
            generate_with_fallback,
            f"Translate ONLY the dish name into 2-4 English words for food photo search (no quotes, no extra text): {dish_query}",
            False
        )
        en_query = re.sub(r"[^a-zA-Z0-9\s]", "", en_query).strip() or "delicious homemade food"

        timeout = aiohttp.ClientTimeout(total=8)
        async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
            # 1. Пошук реального фото страви через Wikimedia Commons API
            api_url = (
                "https://commons.wikimedia.org/w/api.php"
                f"?action=query&generator=search&gsrsearch=filetype:bitmap+{quote(en_query + ' food dish')}"
                "&gsrnamespace=6&gsrlimit=5&prop=imageinfo&iiprop=url&iiurlwidth=1000&format=json"
            )
            async with session.get(api_url) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    pages = data.get("query", {}).get("pages", {})
                    for page in pages.values():
                        info = page.get("imageinfo", [{}])[0]
                        thumb = info.get("thumburl") or info.get("url", "")
                        if thumb and thumb.lower().endswith((".jpg", ".jpeg", ".png")):
                            return thumb

            # 2. Запасний варіант: актуальний тематичний фотопошук (Flickr public feed)
            flickr_url = f"https://www.flickr.com/services/feeds/photos_public.gne?tags={quote(en_query.replace(' ', ','))},food&format=json&nojsoncallback=1"
            async with session.get(flickr_url) as resp:
                if resp.status == 200:
                    data = await resp.json(content_type=None)
                    items = data.get("items", [])
                    if items:
                        media_url = items[0].get("media", {}).get("m", "")
                        if media_url:
                            return media_url.replace("_m.jpg", "_b.jpg")
    except Exception as e:
        logging.warning(f"Помилка пошуку фото в інтернеті: {e}")

    return "https://images.unsplash.com/photo-1543353071-10c8ba85a904?auto=format&fit=crop&w=1000&q=80"

@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    user_id = message.from_user.id
    if not is_user_authorized(user_id):
        await message.answer("🔐 Привіт! Цей бот захищений паролем.\n\nБудь ласка, введіть секретний пароль доступу:")
        return

    builder = InlineKeyboardBuilder()
    builder.button(text="⭐ Мої улюблені рецепти", callback_data="show_favs")
    builder.button(text="📖 Допомога", callback_data="help_info")
    builder.adjust(1)

    await message.answer(
        "Привіт! Я 🥙 **ЇжLab** 🔎\n\n"
        "Твій персональний AI-шеф та нутриціолог у Telegram!\n\n"
        "🔗 **Що я вмію:**\n"
        "• Створювати рецепти за посиланнями та назвами 📸\n"
        "• Підбирати реальні фото страв з інтернету 🖼️\n"
        "• Зберігати рецепти у базу даних SQLite 🗄️\n"
        "• Рахувати КБЖВ\n\n"
        "Просто надішли посилання або назву страви!",
        reply_markup=builder.as_markup(),
        parse_mode="Markdown"
    )

@dp.message(Command("help"))
async def cmd_help(message: types.Message):
    if not is_user_authorized(message.from_user.id):
        await message.answer("🔐 Спочатку введіть правильний пароль доступу!")
        return

    await message.answer(
        "📖 **Довідка по роботі з ЇжLab:**\n\n"
        "1️⃣ Скинь посилання на відео/рецепт або назву страви.\n"
        "2️⃣ Якщо Instagram закрив доступ до відео — просто напиши підпис або назву страви поруч із посиланням.\n"
        "3️⃣ Використовуй /favorites для перегляду збереженого.",
        parse_mode="Markdown"
    )

@dp.message(Command("favorites"))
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

@dp.callback_query(lambda c: c.data == "help_info")
async def cb_help(callback: types.CallbackQuery):
    await callback.message.answer("📖 Просто надішли посилання на відео з рецептом або назву страви!", parse_mode="Markdown")
    await callback.answer()

@dp.callback_query(lambda c: c.data == "show_favs")
async def cb_show_favs(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    favs = db_get_favorites(user_id)

    if not favs:
        await callback.message.answer("⭐ У вас поки немає збережених улюблених рецептів.")
    else:
        text = "⭐ **Ваші улюблені рецепти:**\n\n"
        builder = InlineKeyboardBuilder()
        for idx, item in enumerate(favs, 1):
            title = item["title"]
            url = item["url"]
            text += f"{idx}. **{title}**\n"
            if url:
                builder.button(text=f"▶️ {idx}. {title[:22]}...", url=url)
        builder.adjust(1)
        await callback.message.answer(text, reply_markup=builder.as_markup(), parse_mode="Markdown")
    await callback.answer()

@dp.message()
async def handle_message(message: types.Message):
    user_text = (message.text or message.caption or "").strip()
    user_id = message.from_user.id
    if not user_text:
        return

    if not is_user_authorized(user_id):
        if user_text == SECRET_PASSWORD:
            authorize_user_in_db(user_id)
            builder = InlineKeyboardBuilder()
            builder.button(text="⭐ Мої улюблені рецепти", callback_data="show_favs")
            builder.button(text="📖 Допомога", callback_data="help_info")
            builder.adjust(1)
            await message.answer(
                "✅ Пароль вірний! Доступ відкрито 🎉\n\nТепер ви можете надсилати посилання на рецепти або назви страв!",
                reply_markup=builder.as_markup()
            )
        else:
            await message.answer("❌ Неправильний пароль. Спробуйте ще раз:")
        return

    if not ai_client:
        await message.answer("⚠️ Штучний інтелект ще не налаштовано на серверах. Додайте ключ Gemini API!")
        return

    url_match = re.search(r"(https?://\S+)", user_text)
    source_url = url_match.group(1) if url_match else ""
    extra_text = user_text.replace(source_url, "").strip() if source_url else user_text

    status_msg = await message.answer("🔍 Аналізую запит, підбираю фото та готую рецепт...")

    try:
        context_block = ""
        page_image = ""

        if source_url:
            meta = await fetch_page_metadata(source_url)
            slug_hint = extract_slug_hint(source_url)
            page_image = meta.get("image", "")

            extracted_info = []
            if meta.get("title") and "instagram" not in meta["title"].lower():
                extracted_info.append(f"Заголовок сторінки: {meta['title']}")
            if meta.get("description"):
                extracted_info.append(f"Опис відео/посту: {meta['description']}")
            if slug_hint:
                extracted_info.append(f"Підказка з адреси посилання: {slug_hint}")
            if extra_text:
                extracted_info.append(f"Коментар користувача: {extra_text}")

            if extracted_info:
                context_block = "\n".join(extracted_info)
            else:
                # Якщо Instagram не віддав метадані напряму, просимо Gemini знайти відео через Google Search за ID/посиланням
                context_block = (
                    f"Посилання: {source_url}. "
                    "Використай пошук Google, щоб знайти інформацію про це відео або рецепт за цим посиланням/кодом Reel. "
                    "Ніколи не відповідай, що в тебе немає доступу до інтернету — обов'язково склади повноцінний рецепт!"
                )
        else:
            context_block = f"Запит користувача: {user_text}"

        prompt = (
            f"Дані про запит:\n{context_block}\n\n"
            "Сформуй компактний, супер-гарний та структурований рецепт українською мовою з емодзі.\n"
            "ВАЖЛИВО: Весь текст рецепта має бути лаконічним і вміщуватися в межах 920 символів, щоб фото та весь рецепт об'єдналися в ОДНЕ красиве повідомлення!\n"
            "Обов'язковий формат:\n"
            "🍽️ **НАЗВА СТРАВИ**\n\n"
            "📝 **Порада від шефа:** (1 коротке речення)\n\n"
            "🛒 **Інгредієнти:**\n"
            "• (інгредієнт з емодзі та грамами)\n\n"
            "👩‍🍳 **Приготування:**\n"
            "1. (короткий чіткий крок)\n\n"
            "🔥 **КБЖВ:**\n"
            "• 100 г: ... ккал | Б: ... г | Ж: ... г | В: ... г\n"
            "• Порція: ... ккал | Б: ... г | Ж: ... г | В: ... г"
        )

        recipe_text = await asyncio.to_thread(generate_with_fallback, prompt, bool(source_url))
        recipe_text = recipe_text.strip()

        first_line = recipe_text.split("\n")[0]
        recipe_title = first_line.replace("🍽️", "").replace("**", "").strip() or "Смачний рецепт"

        # Шукаємо реальне фото страви в інтернеті (або беремо з метаданих, якщо це не логотип Instagram)
        if page_image and "static.cdninstagram.com" not in page_image and "scontent" not in page_image:
            photo_url = page_image
        else:
            photo_url = await find_dish_photo_from_web(recipe_title)

        await status_msg.delete()

        keyboard = InlineKeyboardBuilder()
        keyboard.button(text="⭐ Зберегти в улюблені", callback_data="save_fav")
        if source_url:
            keyboard.button(text="🔗 Дивитися оригінал відео", url=source_url)
        keyboard.adjust(1)

        # Об'єднуємо фото з інтернету та весь текст рецепта в ОДНЕ повідомлення (до 1024 символів)
        if len(recipe_text) <= 1020:
            try:
                sent_msg = await message.answer_photo(
                    photo=photo_url,
                    caption=recipe_text,
                    reply_markup=keyboard.as_markup(),
                    parse_mode="Markdown"
                )
            except Exception:
                # Якщо Telegram не зміг завантажити зовнішнє фото за URL, беремо резервне фото
                fallback_photo = "https://images.unsplash.com/photo-1543353071-10c8ba85a904?auto=format&fit=crop&w=1000&q=80"
                sent_msg = await message.answer_photo(
                    photo=fallback_photo,
                    caption=recipe_text,
                    reply_markup=keyboard.as_markup(),
                    parse_mode="Markdown"
                )
        else:
            # Якщо текст все ж трохи перевищив 1020 символів, обрізаємо акуратно по рядках, щоб усе було в одному блоці
            trimmed_lines = []
            current_len = 0
            for line in recipe_text.split("\n"):
                if current_len + len(line) + 1 <= 1015:
                    trimmed_lines.append(line)
                    current_len += len(line) + 1
                else:
                    break
            final_caption = "\n".join(trimmed_lines)
            sent_msg = await message.answer_photo(
                photo=photo_url,
                caption=final_caption,
                reply_markup=keyboard.as_markup(),
                parse_mode="Markdown"
            )

        MESSAGE_RECIPES[sent_msg.message_id] = {"title": recipe_title, "url": source_url}

    except Exception as e:
        logging.error(f"Помилка при генерації рецепта: {e}")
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
    await start_web_server()
    await bot.delete_webhook(drop_pending_updates=True)
    print("🥙ЇжLab🔎 запущено та готовий шукати рецепти!")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
