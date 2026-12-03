import os
import asyncio
import logging
import sqlite3
from aiohttp import web
from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from aiogram.utils.keyboard import InlineKeyboardBuilder
from google import genai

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

def generate_recipe_sync(prompt: str) -> str:
    # Спочатку пробуємо найактуальніші моделі (Gemini 3 та 2.5)
    preferred_models = [
        "gemini-3-flash-preview",
        "gemini-3.1-flash-lite-preview",
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
        "gemini-2.5-pro",
    ]
    last_error = None
    tried = set()

    for model_name in preferred_models:
        tried.add(model_name)
        try:
            response = ai_client.models.generate_content(
                model=model_name,
                contents=prompt,
            )
            if response and response.text:
                logging.info(f"Успішно згенеровано через модель: {model_name}")
                return response.text
        except Exception as e:
            last_error = e
            logging.warning(f"Модель {model_name} не спрацювала: {e}")

    # Динамічний пошук будь-якої доступної моделі generateContent через API
    available_names = []
    try:
        for m in ai_client.models.list():
            raw_name = getattr(m, "name", "")
            clean_name = raw_name.replace("models/", "")
            if not clean_name:
                continue
            available_names.append(clean_name)

            # Пропускаємо моделі для картинок, відео, звуку та ембедінгів
            skip_words = ("embedding", "imagen", "veo", "tts", "audio", "image", "aqa", "bison", "gecko")
            if any(w in clean_name.lower() for w in skip_words):
                continue
            if clean_name in tried:
                continue

            tried.add(clean_name)
            try:
                response = ai_client.models.generate_content(
                    model=clean_name,
                    contents=prompt,
                )
                if response and response.text:
                    logging.info(f"Успішно згенеровано через знайдену модель: {clean_name}")
                    return response.text
            except Exception as e:
                last_error = e
                logging.warning(f"Знайдена модель {clean_name} не підійшла: {e}")
    except Exception as e:
        last_error = e

    raise RuntimeError(
        f"Доступні моделі: {', '.join(available_names[:10]) or 'немає'}. Остання помилка: {last_error}"
    )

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
        "• Зберігати рецепти назавжди у базу даних SQLite 🗄️\n"
        "• Раховувати КБЖВ\n\n"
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
        "1️⃣ Скинь посилання на відео або назву страви.\n"
        "2️⃣ Використовуй /favorites для перегляду збереженого.",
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

    text = "⭐ **Ваші улюблені рецепти (назавжди):**\n\n"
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
    user_text = (message.text or "").strip()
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
                "✅ Пароль вірний! Доступ відкрито назавжди 🎉\n\nТепер ви можете надсилати посилання на рецепти або назви страв!",
                reply_markup=builder.as_markup()
            )
        else:
            await message.answer("❌ Неправильний пароль. Спробуйте ще раз:")
        return

    if not ai_client:
        await message.answer("⚠️ Штучний інтелект ще не налаштовано на серверах. Додайте ключ Gemini API!")
        return

    is_url = user_text.startswith("http://") or user_text.startswith("https://")
    source_url = user_text if is_url else ""

    status_msg = await message.answer("🍳 Готую рецепт та КБЖВ...")

    try:
        prompt = (
            f"Користувач надіслав запит: '{user_text}'. "
            "Сформуй супер-гарний, структурований рецепт українською мовою з емодзі за цим посиланням або назвою:\n"
            "🍽️ **НАЗВА СТРАВИ**\n\n"
            "📝 **Порада від шефа**\n\n"
            "🛒 **Інгредієнти:**\n"
            "(маркований список з емодзі та грамуванням)\n\n"
            "👩‍🍳 **Покрокове приготування:**\n"
            "(нумеровані кроки)\n\n"
            "🔥 **Харчова цінність (КБЖВ):**\n"
            "• На 100 г: 💧 Калорії — ... ккал | 🥩 Білки — ... г | 🥑 Жири — ... г | 🍞 Вуглеводи — ... г\n"
            "• На всю порцію: ...\n"
        )

        recipe_text = await asyncio.to_thread(generate_recipe_sync, prompt)
        await status_msg.delete()

        recipe_title = recipe_text.split("\n")[0].replace("🍽️", "").replace("**", "").strip()

        photo_url = "https://images.unsplash.com/photo-1543353071-10c8ba85a904?auto=format&fit=crop&w=1000&q=80"

        keyboard = InlineKeyboardBuilder()
        keyboard.button(text="⭐ Зберегти в улюблені", callback_data="save_fav")
        if source_url:
            keyboard.button(text="🔗 Дивитися оригінал відео", url=source_url)
        keyboard.adjust(1)

        if len(recipe_text) <= 1024:
            sent_msg = await message.answer_photo(
                photo=photo_url,
                caption=recipe_text,
                reply_markup=keyboard.as_markup(),
                parse_mode="Markdown"
            )
        else:
            await message.answer_photo(
                photo=photo_url,
                caption=f"🍽️ **{recipe_title}**",
                parse_mode="Markdown"
            )
            sent_msg = await message.answer(
                text=recipe_text,
                reply_markup=keyboard.as_markup(),
                parse_mode="Markdown"
            )

        MESSAGE_RECIPES[sent_msg.message_id] = {"title": recipe_title, "url": source_url}

    except Exception as e:
        logging.error(f"Помилка при генерації рецепта через Gemini: {e}")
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
            if "НАЗВА" in line or "**" in line:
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
        await callback.answer("✅ Рецепт успішно збережено в базу даних назавжди!", show_alert=True)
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
