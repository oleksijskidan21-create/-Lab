import os
import asyncio
import logging
import tempfile
import yt_dlp
from aiohttp import web
from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from aiogram.utils.keyboard import InlineKeyboardBuilder
from google import genai

TOKEN = os.getenv("TOKEN")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

logging.basicConfig(level=logging.INFO)

bot = Bot(token=TOKEN)
dp = Dispatcher()

ai_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

# Сховище улюблених рецептів (у пам'яті)
USER_FAVORITES = {}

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
    builder = InlineKeyboardBuilder()
    # Кнопка для відкриття майбутнього Web App або швидких команд
    builder.button(text="⭐ Мої улюблені рецепти", callback_data="show_favs")
    builder.button(text="📖 Допомога", callback_data="help_info")
    builder.adjust(1)

    await message.answer(
        "Привіт! Я 🥙 **ЇжLab** 🔎

"
        "Твій персональний AI-шеф та нутриціолог у Telegram!

"
        "🔗 **Що я вмію:**
"
        "• Витягувати рецепти з посилань (Instagram Reels, TikTok, YouTube Shorts)
"
        "• Шукати рецепти та рахувати КБЖВ за назвою страви чи інгредієнтом
"
        "• Зберігати улюблені страви в один клік

"
        "Просто надішли посилання або назву страви!",
        reply_markup=builder.as_markup(),
        parse_mode="Markdown"
    )

@dp.message(Command("help"))
async def cmd_help(message: types.Message):
    await message.answer(
        "📖 **Довідка по роботі з 🥙ЇжLab🔎:**

"
        "1️⃣ **Як отримати рецепт з відео?**
"
        "Просто скінь ссилку на Reels, TikTok або YouTube-шортс сюди в чат.

"
        "2️⃣ **Як знайти за назвою?**
"
        "Напиши назву страви або навіть один інгредієнт (наприклад, «Лосось» або «Сирники»).

"
        "3️⃣ **Команди бота:**
"
        "/start - Перезапустити бота
"
        "/favorites - Переглянути збережені рецепти
"
        "/help - Показати цю довідку",
        parse_mode="Markdown"
    )

@dp.message(Command("favorites"))
async def cmd_favorites(message: types.Message):
    user_id = message.from_user.id
    favs = USER_FAVORITES.get(user_id, [])
    
    if not favs:
        await message.answer("⭐ У вас поки немає збережених улюблених рецептів.
Натискайте кнопку «⭐ Зберегти в улюблені» під згенерованими рецептами!")
        return

    text = "⭐ **Ваші улюблені рецепти:**

"
    for idx, recipe in enumerate(favs, 1):
        text += f"{idx}. {recipe}
"
    await message.answer(text, parse_mode="Markdown")

@dp.callback_query(lambda c: c.data == "help_info")
async def cb_help(callback: types.CallbackQuery):
    await callback.message.answer(
        "📖 **Довідка:** просто надішли посилання на відео з рецептом або назву страви, і я все розпишу!",
        parse_mode="Markdown"
    )
    await callback.answer()

@dp.callback_query(lambda c: c.data == "show_favs")
async def cb_show_favs(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    favs = USER_FAVORITES.get(user_id, [])
    
    if not favs:
        await callback.message.answer("⭐ У вас поки немає збережених улюблених рецептів.")
    else:
        text = "⭐ **Ваші улюблені рецепти:**

"
        for idx, recipe in enumerate(favs, 1):
            text += f"{idx}. {recipe}
"
        await callback.message.answer(text, parse_mode="Markdown")
    await callback.answer()

@dp.message()
async def handle_message(message: types.Message):
    user_text = (message.text or "").strip()
    if not user_text:
        return

    if not ai_client:
        await message.answer("⚠️ Штучний інтелект ще не налаштовано на серверах. Додайте ключ Gemini API!")
        return

    is_url = user_text.startswith("http://") or user_text.startswith("https://") or "instagram.com" in user_text or "tiktok.com" in user_text or "youtu" in user_text

    if is_url:
        status_msg = await message.answer("📥 Збираю дані за посиланням, зачекайте кілька секунд...")
        with tempfile.TemporaryDirectory() as temp_dir:
            loop = asyncio.get_running_loop()
            title, description, video_path = await loop.run_in_executor(
                None, fetch_social_media_data, user_text, temp_dir
            )

            if not description and not video_path:
                description = f"Пряме посилання на рецепт: {user_text}"

            await status_msg.edit_text("🍳 Створюю яскравий рецепт і рахую КБЖВ...")

            prompt = (
                "Ти професійний шеф-кухар та нутриціолог. Користувач надіслав посилання на рецепт у соцмережах.
"
                f"Заголовок сторінки/відео: {title}
"
                f"Текстовий опис або посилання: {description}

"
                "Сформуй супер-гарний, структурований рецепт українською мовою, використовуючи багато емодзі, "
                "чіткі списки та візуальні розділювачі:
"
                "🍽️ **НАЗВА СТРАВИ** (зроби гарну назву жирним шрифтом)

"
                "📝 **Порада від шефа** (1-2 речення)

"
                "🛒 **Інгредієнти:**
"
                "(список інгредієнтів з точним грамуванням у вигляді маркованого списку з емодзі)

"
                "👩‍🍳 **Покрокове приготування:**
"
                "(нумерований список кроків з емодзі для кожного кроку)

"
                "🔥 **Харчова цінність (КБЖВ):**
"
                "• На 100 г: 💧 Калорії — ... ккал | 🥩 Білки — ... г | 🥑 Жири — ... г | 🍞 Вуглеводи — ... г
"
                "• На всю порцію: ...
"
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
                
                keyboard = InlineKeyboardBuilder()
                keyboard.button(text="⭐ Зберегти в улюблені", callback_data="save_fav")
                
                await message.answer(response.text, reply_markup=keyboard.as_markup(), parse_mode="Markdown")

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
        status_msg = await message.answer("🍳 Створюю яскравий рецепт і рахую КБЖВ...")
        try:
            prompt = (
                f"Користувач надіслав запит: '{user_text}'. "
                "Запропонуй найкращий популярний рецепт із цим продуктом або розпиши вказану страву українською мовою, "
                "використовуючи багато емодзі, стильні списки та гарне форматування:
"
                "🍽️ **НАЗВА СТРАВИ**

"
                "📝 **Порада від шефа**

"
                "🛒 **Інгредієнти:**
"
                "(з грамуванням, списком з емодзі)

"
                "👩‍🍳 **Покрокове приготування:**
"
                "(нумеровані кроки)

"
                "🔥 **Харчова цінність (КБЖВ):**
"
                "• На 100 г: 💧 Калорії — ... ккал | 🥩 Білки — ... г | 🥑 Жири — ... г | 🍞 Вуглеводи — ... г
"
                "• На всю порцію: ...
"
            )

            response = ai_client.models.generate_content(
                model='gemini-3.5-flash-lite',
                contents=prompt,
            )
            await status_msg.delete()
            
            keyboard = InlineKeyboardBuilder()
            keyboard.button(text="⭐ Зберегти в улюблені", callback_data="save_fav")
            
            await message.answer(response.text, reply_markup=keyboard.as_markup(), parse_mode="Markdown")

        except Exception as e:
            logging.error(f"Помилка при запиті до AI: {e}")
            await status_msg.edit_text("⚠️ Виникла помилка під час обробки рецепта. Спробуйте ще раз трохи пізніше!")

@dp.callback_query(lambda c: c.data == "save_fav")
async def process_save_favorite(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    recipe_text = callback.message.text or callback.message.caption or "Рецепт"
    recipe_title = recipe_text.split('
')[0].replace("🍽️", "").strip()
    
    if user_id not in USER_FAVORITES:
        USER_FAVORITES[user_id] = []
    
    if recipe_title not in USER_FAVORITES[user_id]:
        USER_FAVORITES[user_id].append(recipe_title)
        await callback.answer("✅ Рецепт успішно збережено в улюблені!", show_alert=True)
    else:
        await callback.answer("ℹ️ Цей рецепт уже є у вашому списку улюблених!", show_exit=True)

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
