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
    """Надійно витягує метадані, опис та пробує завантажити відео."""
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

    # Спроба 1: Отримати повну інформацію разом із завантаженням медіа
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            title = info.get('title', '')
            description = info.get('description', '')
            filename = ydl.prepare_filename(info)
            if os.path.exists(filename):
                video_path = filename
    except Exception as e:
        logging.warning(f"Не вдалося завантажити відеофайл напряму (можливо, захист соцмережі): {e}")

    # Спроба 2: Якщо опис не знайшовся, робимо спеціальний запит тільки на витягнення тексту/опису без скачування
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
    await message.answer(
        "Привіт! Я 🥙ЇжLab🔎\n"
        "Надішли мені посилання на рецепт з Instagram, TikTok або YouTube, "
        "або просто назву страви — і я розпишу покроковий рецепт з КБЖВ!"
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
        status_msg = await message.answer("📥 Збираю дані за посиланням, зачекайте кілька секунд...")
        with tempfile.TemporaryDirectory() as temp_dir:
            loop = asyncio.get_running_loop()
            title, description, video_path = await loop.run_in_executor(
                None, fetch_social_media_data, user_text, temp_dir
            )

            # Якщо навіть через блокування немає опису, передаємо саме посилання для прямого аналізу AI
            if not description and not video_path:
                description = f"Пряме посилання на рецепт: {user_text}"

            await status_msg.edit_text("🍳 Аналізую рецепт і рахую КБЖВ...")

            prompt = (
                "Ти професійний шеф-кухар та нутриціолог. Користувач надідав посилання на рецепт у соцмережах.\n"
                f"Заголовок сторінки/відео: {title}\n"
                f"Текстовий опис або посилання: {description}\n\n"
                "Сформуй чіткий структурований рецепт українською мовою на основі цих даних:\n"
                "1. Назва страви.\n"
                "2. Інгредієнти з грамуванням (якщо в описі є точні пропорції — використай їх, якщо ні — оціни класичну кількість для цієї страви).\n"
                "3. Покрокова інструкція приготування.\n"
                "4. Розрахунок КБЖВ (на 100 г та на всю порцію: калорії, білки, жири, вуглеводи).\n"
                "Якщо за цим посиланням немає жодної інформації про їжу чи кулінарію, ввічливо повідом про це."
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
                await message.answer(response.text)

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
