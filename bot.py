import os
import asyncio
import logging
import tempfile
import sqlite3
import yt_dlp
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
AUTHORIZED_USERS = set()

# --- НАЛАШТУВАННЯ БАЗИ ДАНИХ SQLITE ---
DB_FILE = "favorites.db"

def init_db():
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS favorites (
            user_id INTEGER,
            title TEXT,
            url TEXT,
            UNIQUE(user_id, title)
        )
    ''')
    conn.commit()
    conn.close()

init_db()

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


def fetch_social_media_data(url: str, temp_dir: str):
    ydl_opts = {
        'format': 'worst[ext=mp4]/worst',
        'outtmpl': os.path.join(temp_dir, 'video.%(ext)s'),
        'quiet': True,
        'no_warnings': True,
        'socket_timeout': 10,
        'max_filesize': 25 * 1024 * 1024,
    }
    description = ""
    title = ""
    video_path = None

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            title = info.get('title', '')
            description = info.get('description', '')
            filename = ydl.prepare_filename(info)
            if os.path.exists(filename):
                video_path = filename
    except Exception as e:
        logging.warning(f"Не вдалося завантажити відеофайл напряму: {e}")

    if not description:
        try:
            ydl_opts_meta = {'quiet': True, 'no_warnings': True, 'skip_download': True}
            with yt_dlp.YoutubeDL(ydl_opts_meta) as ydl:
                info = ydl.extract_info(url, download=False)
                title = info.get('title', '') or title
                description = info.get('description', '') or description
        except Exception as inner_e:
            logging.error(f"Не вдалося витягнути опис через yt-dlp: {inner_e}")

    return title, description, video_path

@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    user_id = message.from_user.id
    if user_id not in AUTHORIZED_USERS:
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
        "• Витягувати рецепти з посилань з фото-обкладинкою страви 📸\n"
        "• Зберігати рецепти назавжди у базу даних SQLite 🗄️\n"
        "• Раховувати КБЖВ за назвою чи інгредієнтом\n\n"
        "Просто надішли посилання або назву страви!",
        reply_markup=builder.as_markup(),
        parse_mode="Markdown"
    )

@dp.message(Command("help"))
async def cmd_help(message: types.Message):
    if message.from_user.id not in AUTHORIZED_USERS:
        await message.answer("🔐 Спочатку введіть правильний пароль доступу!")
        return
        
    await message.answer(
        "📖 **Довідка по роботі з ЇжLab:**\n\n"
        "1️⃣ **Як отримати рецепт з відео?**\n"
        "Скинь посилання на Reels, TikTok або YouTube-шортс. Бот надішле фото страви та детальний рецепт.\n\n"
        "2️⃣ **Команди:**\n"
        "/favorites - Переглянути надійні збережені рецепти",
        parse_mode="Markdown"
    )

@dp.message(Command("favorites"))
async def cmd_favorites(message: types.Message):
    user_id = message.from_user.id
    if user_id not in AUTHORIZED_USERS:
        await message.answer("🔐 Спочатку введіть правильний пароль доступу!")
        return

    favs = db_get_favorites(user_id)
    if not favs:
        await message.answer("⭐ У вас поки немає збережених улюблених рецептів.\nНатискайте «⭐ Зберегти в улюблені» під рецептами!")
        return

    text = "⭐ **Ваші улюблені рецепти (зберігаються назавжди):**\n\n"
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

    if user_id not in AUTHORIZED_USERS:
        if user_text == SECRET_PASSWORD:
            AUTHORIZED_USERS.add(user_id)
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

    is_url = user_text.startswith("http://") or user_text.startswith("https://") or "instagram.com" in user_text or "tiktok.com" in user_text or "youtu" in user_text
    source_url = user_text if is_url else ""

    status_msg = await message.answer("📥 Готую апетитну фото-обкладинку та рецепт...")

    if is_url:
        with tempfile.TemporaryDirectory() as temp_dir:
            loop = asyncio.get_running_loop()
            title, description, video_path = await loop.run_in_executor(
                None, fetch_social_media_data, user_text, temp_dir
            )

            if not description and not video_path:
                description = f"Пряме посилання на рецепт: {user_text}"

            prompt = (
                "Ти професійний шеф-кухар та нутриціолог. Користувач надіслав посилання на рецепт у соцмережах.\n"
                f"Заголовок сторінки/відео: {title}\n"
                f"Текстовий опис або посилання: {description}\n\n"
                "Сформуй супер-гарний, структурований рецепт українською мовою з емодзі:\n"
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

            uploaded_file = None
            try:
                contents = [prompt]
                if video_path:
                    uploaded_file = ai_client.files.upload(file=video_path)
                    while uploaded_file.state.name == "PROCESSING":
                        await asyncio.sleep(2)
                        uploaded_file = ai_client.files.get(name=uploaded_file.name)
                    if uploaded_file.state.name == "ACTIVE":
                        contents.append(uploaded_file)

                response = ai_client.models.generate_content(
                    model='gemini-3.5-flash-lite',
                    contents=contents,
                )
                await status_msg.delete()
                
                recipe_text = response.text
                recipe_title = recipe_text.split('\n')[0].replace("🍽️", "").replace("**", "").strip()
                
                photo_url = "https://images.unsplash.com/photo-1543353071-10c8ba85a904?auto=format&fit=crop&w=1000&q=80"
                
                keyboard = InlineKeyboardBuilder()
                keyboard.button(text="⭐ Зберегти в улюблені", callback_data="save_fav")
                if source_url:
                    keyboard.button(text="🔗 Дивитися оригінал відео", url=source_url)
                keyboard.adjust(1)
                
                sent_msg = await message.answer_photo(
                    photo=photo_url,
                    caption=recipe_text,
                    reply_markup=keyboard.as_markup(),
                    parse_mode="Markdown"
                )
                MESSAGE_RECIPES[sent_msg.message_id] = {"title": recipe_title, "url": source_url}

            except Exception as e:
                logging.error(f"Помилка при аналізі за посиланням AI: {e}")
                await status_msg.edit_text("⚠️ Виникла помилка під час обробки рецепта. Спробуйте ще раз!")
            finally:
                if uploaded_file:
                    try:
                        ai_client.files.delete(name=uploaded_file.name)
                    except Exception:
                        pass
    else:
        try:
            prompt = (
                f"Користувач надіслав запит: '{user_text}'. "
                "Запропонуй найкращий популярний рецепт із цим продуктом або розпиши вказану страву українською мовою:\n"
                "🍽️ **НАЗВА СТРАВИ**\n\n"
                "📝 **Порада від шефа**\n\n"
                "🛒 **Інгредієнти:**\n"
                "(з грамуванням, списком з емодзі)\n\n"
                "👩‍🍳 **Покрокове приготування:**\n"
                "(нумеровані кроки)\n\n"
                "🔥 **Харчова цінність (КБЖВ):**\n"
                "• На 100 г: 💧 Калорії — ... ккал | 🥩 Білки — ... г | 🥑 Жири — ... г | 🍞 Вуглеводи — ... г\n"
                "• На всю порцію: ...\n"
            )

            response = ai_client.models.generate_content(
                model='gemini-3.5-flash-lite',
                contents=prompt,
            )
            await status_msg.delete()
            
            recipe_text = response.text
            recipe_title = recipe_text.split('\n')[0].replace("🍽️", "").replace("**", "").strip()
            
            photo_url = "https://images.unsplash.com/photo-1498837167922-ddd27525d352?auto=format&fit=crop&w=1000&q=80"
            
            keyboard = InlineKeyboardBuilder()
            keyboard.button(text="⭐ Зберегти в улюблені", callback_data="save_fav")
            keyboard.adjust(1)
            
            sent_msg = await message.answer_photo(
                photo=photo_url,
                caption=recipe_text,
                reply_markup=keyboard.as_markup(),
                parse_mode="Markdown"
            )
            MESSAGE_RECIPES[sent_msg.message_id] = {"title": recipe_title, "url": ""}

        except Exception as e:
            logging.error(f"Помилка при запиті до AI: {e}")
            await status_msg.edit_text("⚠️ Виникла помилка під час обробки рецепта. Спробуйте ще раз трохи пізніше!")

@dp.callback_query(lambda c: c.data == "save_fav")
async def process_save_favorite(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    msg_id = callback.message.message_id
    
    if msg_id in MESSAGE_RECIPES:
        recipe_info = MESSAGE_RECIPES[msg_id]
    else:
        recipe_text = callback.message.caption or callback.message.text or ""
        lines = [line.strip() for line in recipe_text.split('\n') if line.strip()]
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
                    if btn.url and ("instagram.com" in btn.url or "tiktok.com" in btn.url or "youtu" in btn.url):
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
