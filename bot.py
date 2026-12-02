import os
import asyncio
import logging
import tempfile
import yt_dlp
from aiohttp import web
from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from google import genai

TOKEN = os.getenv("TOKEN")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

logging.basicConfig(level=logging.INFO)

bot = Bot(token=TOKEN)
dp = Dispatcher()

ai_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

def fetch_social_media_data(url: str, temp_dir: str):
    """Витягує опис під відео та завантажує медіафайл для аналізу."""
    ydl_opts = {
        'format': 'worst[ext=mp4]/worst',  # Беремо найлегшу якість для швидкого аналізу ШІ
        'outtmpl': os.path.join(temp_dir, 'video.%(ext)s'),
        'quiet': True,
        'no_warnings': True,
        'max_filesize': 25 * 1024 * 1024,  # Ліміт 25 МБ для швидкої обробки на Render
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
        logging.error(f"Помилка yt-dlp для {url}: {e}")
        # Якщо відео не скачалось (наприклад, закритий профіль або обмеження), пробуємо дістати хоча б опис
        try:
            ydl_opts['skip_download'] = True
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=False)
                title = info.get('title', '')
                description = info.get('description', '')
        except Exception as inner_e:
            logging.error(f"Не вдалося витягнути навіть метадані: {inner_e}")

    return title, description, video_path

@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    await message.answer(
        "Привіт! Я 🥙ЇжLab🔎\n"
        "Надішли мені посилання на відео з рецептом (Instagram, TikTok, YouTube), "
        "назву страви або перелік інгредієнтів — і я розпишу покроковий рецепт та порахую КБЖВ!"
    )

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
        status_msg = await message.answer("📥 Завантажую відео та опис із посилання, зачекайте 10-15 секунд...")
        with tempfile.TemporaryDirectory() as temp_dir:
            loop = asyncio.get_running_loop()
            title, description, video_path = await loop.run_in_executor(
                None, fetch_social_media_data, user_text, temp_dir
            )

            if not description and not video_path:
                await status_msg.edit_text(
                    "⚠️ Не вдалося відкрити це посилання (можливо, акаунт закритий або соцмережа тимчасово блокує доступ). "
                    "Спробуйте скопіювати текст опису під відео та надіслати його сюди!"
                )
                return

            await status_msg.edit_text("🍳 Аналізую рецепт з відео та рахую КБЖВ...")

            prompt = (
                "Ти професійний шеф-кухар та нутриціолог. Проаналізуй це відео та опис до нього, щоб витягнути рецепт.\n"
                f"Заголовок: {title}\n"
                f"Опис під відео: {description}\n\n"
                "Сформуй структурований рецепт українською мовою:\n"
                "1. Назва страви.\n"
                "2. Інгредієнти з точним грамуванням (якщо вказано неточно — оціни стандартну кількість за відео).\n"
                "3. Покрокова інструкція приготування.\n"
                "4. Розрахунок КБЖВ (на 100 г та на всю порцію: калорії, білки, жири, вуглеводи).\n"
                "Якщо у відео чи описі взагалі немає їжі чи рецепта, ввічливо повідом про це."
            )

            uploaded_file = None
            try:
                contents = [prompt]
                if video_path:
                    uploaded_file = ai_client.files.upload(file=video_path)
                    # Чекаємо, поки Gemini обробить відеофайл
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
                await message.answer(response.text)

            except Exception as e:
                logging.error(f"Помилка при аналізі відео AI: {e}")
                await status_msg.edit_text("⚠️ Виникла помилка під час розбору рецепта з відео. Спробуйте ще раз!")
            finally:
                if uploaded_file:
                    try:
                        ai_client.files.delete(name=uploaded_file.name)
                    except Exception:
                        pass
    else:
        status_msg = await message.answer("🍳 Готую рецепт і рахую калорії, зачекайте хвилиночку...")
        try:
            prompt = (
                f"Користувач надіслав запит: '{user_text}'. "
                "Якщо це назва страви, рецепт або набір продуктів (навіть один продукт, як-от 'Авокадо' чи 'Курка'), "
                "запропонуй найкращий популярний рецепт із цим продуктом або розпиши вказану страву українською мовою:\n"
                "1. Назва страви.\n"
                "2. Інгредієнти з грамуванням.\n"
                "3. Покрокова інструкція приготування.\n"
                "4. Приблизний розрахунок КБЖВ (на 100 г та на всю порцію: калорії, білки, жири, вуглеводи).\n"
                "Якщо текст зовсім не стосується кулінарії чи продуктів, ввічливо поясни, що ти допомагаєш тільки з рецептами та КБЖВ."
            )

            response = ai_client.models.generate_content(
                model='gemini-3.5-flash-lite',
                contents=prompt,
            )
            await status_msg.delete()
            await message.answer(response.text)

        except Exception as e:
            logging.error(f"Помилка при запиті до AI: {e}")
            await status_msg.edit_text("⚠️ Виникла помилка під час обробки рецепта. Спробуйте ще раз трохи пізніше!")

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
