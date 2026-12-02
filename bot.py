import os
import asyncio
import logging
from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command

TOKEN = os.getenv("TOKEN")

logging.basicConfig(level=logging.INFO)

bot = Bot(token=TOKEN)
dp = Dispatcher()

@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    await message.answer(
        "Привіт! Я 🥙ЇжLab🔎\n"
        "Я допоможу перетворити посилання на рецепт у зручний текст і порахую КБЖВ.\n"
        "Надішли мені посилання на відео, текст чи інгредієнти, і я все розпишу!"
    )

async def main():
    print("🥙ЇжLab🔎 запущено!")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())

