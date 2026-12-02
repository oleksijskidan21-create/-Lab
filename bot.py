import asyncio
import logging
from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command

# Вставте сюди токен вашого бота від BotFather
TOKEN = "9071984070:AAFspnvOhVf6Pc2DayzJyQvdweW-IBIIigM"

# Налаштовуємо логування для відстеження роботи бота
logging.basicConfig(level=logging.INFO)

# Ініціалізуємо бота та диспетчер
bot = Bot(token=TOKEN)
dp = Dispatcher()

# Команда /start
@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    await message.answer(
        "Привіт! Я **Харчібот** 🍳\n"
        "Я допоможу перетворити посилання на рецепт у зручний текст і порахую КБЖВ.\n"
        "Надішли мені деталі або інгредієнти, і я все розпишу!"
    )

# Головна асинхронна функція для запуску бота
async def main():
    print("Харчібот запущено!")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
