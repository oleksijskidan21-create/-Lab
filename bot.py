import os
import asyncio
import logging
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

@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    await message.answer(
        "Привіт! Я 🥙ЇжLab🔎\n"
        "Надішли мені посилання на відео з рецептом, текст або перелік інгредієнтів, "
        "і я розпишу покроковий рецепт та порахую КБЖВ (калорії, білки, жири, вуглеводи)!"
    )

@dp.message()
async def handle_message(message: types.Message):
    user_text = message.text
    
    if not ai_client:
        await message.answer("⚠️ Штучний інтелект ще не налаштовано на серверах. Додайте ключ Gemini API!")
        return

    await message.answer("🍳 Готую рецепт і рахую калорії, зачекайте хвилиночку...")

    try:
        prompt = (
            f"Користувач надіслав запит або посилання: '{user_text}'. "
            "Якщо це рецепт або посилання на нього, сформуй структурований рецепт українською мовою: "
            "1. Назва страви. "
            "2. Інгредієнти з грамуванням. "
            "3. Покрокова інструкція приготування. "
            "4. Приблизний розрахунок КБЖВ (на 100 г або на всю порцію: калорії, білки, жири, вуглеводи). "
            "Якщо текст не стосується кулінарії чи рецептів, вічливо поясни, що ти допомагаєш тільки з рецептами та КБЖВ."
        )
        
        response = ai_client.models.generate_content(
            model='gemini-3.5-flash-lite',
            contents=prompt,
        )
        
        await message.answer(response.text)
        
    except Exception as e:
        logging.error(f"Помилка при запиті до AI: {e}")
        await message.answer("⚠️ Виникла помилка під час обробки рецепта. Спробуйте ще раз трохи пізніше!")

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
