import os
import re
import hmac
import hashlib
import json
import asyncio
import logging
import sqlite3
from pathlib import Path
from datetime import datetime, timedelta
from urllib.parse import quote, urlparse, unquote, parse_qsl
from aiohttp import web
import aiohttp
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.types import (
    ReplyKeyboardMarkup,
    KeyboardButton,
    LabeledPrice,
    WebAppInfo,
    MenuButtonWebApp,
    PreCheckoutQuery,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from google import genai
from google.genai import types as genai_types

TOKEN = (os.getenv("TOKEN") or os.getenv("BOT_TOKEN") or "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
SECRET_PASSWORD = os.getenv("SECRET_PASSWORD", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "0") or "0")

RAILWAY_DOMAIN = (os.getenv("RAILWAY_PUBLIC_DOMAIN") or os.getenv("RAILWAY_STATIC_URL") or "").strip()
DEFAULT_WEBAPP_URL = f"https://{RAILWAY_DOMAIN}/webapp" if RAILWAY_DOMAIN else ""
WEBAPP_URL = os.getenv("WEBAPP_URL", DEFAULT_WEBAPP_URL).strip()
PORT = int(os.getenv("PORT", "8080") or "8080")

logging.basicConfig(level=logging.INFO)

if not TOKEN:
    raise RuntimeError("TOKEN / BOT_TOKEN is missing in environment variables.")

bot = Bot(token=TOKEN)
dp = Dispatcher()

ai_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

WAITING_FOR_AIRFRYER = set()
WAITING_FOR_COLLECTION_NAME = set()
WAITING_FOR_ONBOARDING_NAME = set()
WAITING_FOR_ONBOARDING_CITY = set()
WAITING_FOR_CITY_UPDATE = set()
LAST_RECIPES_BY_USER = {}
PENDING_RECIPE_BY_TOKEN = {}

ALLOWED_LANGS = {"uk", "en"}
ALLOWED_THEMES = {
    "terracotta",
    "dark",
    "spring",
    "summer",
    "autumn",
    "halloween",
    "christmas",
    "winter",
}

BASE_DIR = Path(__file__).resolve().parent
DB_DIR = "/data" if os.path.isdir("/data") else str(BASE_DIR)
DB_FILE = os.path.join(DB_DIR, "recipes_lab.db")
WEBAPP_HTML_FILE = BASE_DIR / "webapp_index.html"


def _connect_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_FILE, timeout=15.0)
    conn.execute("PRAGMA busy_timeout=15000;")
    return conn


I18N = {
    "uk": {
        "btn_fav": "⭐ Улюблені рецепти",
        "btn_col": "📁 Колекції",
        "btn_af": "🍟 Мої аерогрилі",
        "btn_prof": "👤 Профіль / Місто",
        "btn_prem_active": "👑 Преміум Активно",
        "btn_prem_buy": "💎 ЇжLab Преміум",
        "btn_lang": "🌐 Мова / Language",
        "btn_help": "📖 Допомога",
        "placeholder": "Надішли посилання на рецепт або назву страви...",
        "cancel": "❌ Скасувати",
        "action_cancelled": "Дію скасовано.",
        "start_msg": (
            "Вітаю у *ЇжLab*! 🍽️\n"
            "Ваш ID: `{user_id}`\n"
            "Мова інтерфейсу: *Українська 🇺🇦*\n"
            "Статус: {status}"
        ),
        "status_prem": "👑 Преміум активний",
        "status_free": "Базовий тариф (10 рецептів/тиждень)",
        "lang_choose": "🌐 *Оберіть мову інтерфейсу / Choose interface language:*\nПоточна мова: *Українська 🇺🇦*\n\nЗміна синхронізується між ботом і Mini App автоматично.",
        "lang_updated": "✅ Мову змінено на *Українську 🇺🇦*! Кнопки бота та інтерфейс Mini App синхронізовано.",
        "help_text": (
            "📖 *Довідка та можливості ЇжLab* 🍽️\n\n"
            "🤖 *Чим займається бот:*\n"
            "• Розпізнає рецепти з посилань (*Instagram Reels, YouTube Shorts, кулінарні сайти*) або створює покроковий рецепт за назвою страви чи набором продуктів.\n"
            "• Автоматично рахує *КБЖВ* (калорії, білки, жири, вуглеводи) на *1 порцію* та на *100 г* готової страви.\n"
            "• У *Mini App (кнопка «ЇжLab App» біля поля вводу)* перераховує грамовки інгредієнтів та нутрієнти під потрібну кількість порцій у реальному часі.\n"
            "• Формує зручний *список покупок* із пошуковими посиланнями в українських магазинах (*Сільпо, VARUS, АТБ*) з урахуванням вашого міста.\n\n"
            "🆓 *Що входить у Базову версію (безкоштовно):*\n"
            "• 🧾 До *10 генерацій/розборів рецептів* на тиждень.\n"
            "• ⭐ Збереження улюблених рецептів із повним описом та КБЖВ.\n"
            "• 📁 Створення до *3 персональних колекцій* (папок) для сортування страв.\n"
            "• 🛒 Списки покупок із переходом у *Сільпо, VARUS та АТБ*.\n"
            "• 🎨 Доступ до *Mini App* із калькулятором порцій та сезонними темами оформлення.\n\n"
            "💡 *Як почати:* просто надішліть у чат посилання на відео/рецепт або напишіть назву страви (наприклад: *«Том Ям з креветками»* або *«Сирники в аерогрилі»*)."
        ),
        "prem_active_msg": (
            "👑 *ЇжLab Преміум активний* для вашого акаунту `{user_id}`!\n"
            "📅 Діє до: `{exp}`\n\n"
            "✨ *Ваші активні переваги:*\n"
            "• ♾️ Безлімітна генерація та розбір рецептів без тижневих обмежень.\n"
            "• 🛒 *Покупки та розумні списки:* швидкий пошук інгредієнтів у *Сільпо, VARUS та АТБ* під ваше місто та кількість порцій.\n"
            "• 📁 Необмежена кількість власних колекцій рецептів.\n"
            "• 🍟 Персональні профілі ваших аерогрилів з адаптацією температури й часу.\n"
            "• ⚡ Пріоритетна обробка запитів та повна синхронізація з Mini App."
        ),
        "prem_offer_msg": (
            "💎 *ЇжLab Преміум — максимум можливостей для вашої кухні!* 🚀\n\n"
            "✨ *Усі переваги Преміум-підписки:*\n"
            "• ♾️ *Безлімітні рецепти:* жодних обмежень у 10 рецептів на тиждень — генеруйте та розбирайте скільки завгодно посилань і страв.\n"
            "• 🛒 *Покупки та списки продуктів:* миттєве формування списку покупок під обрані порції з прямими посиланнями на пошук у *Сільпо, VARUS та АТБ* з урахуванням вашого міста.\n"
            "• 🍟 *Профілі ваших аерогрилів (мультипечей):* додавайте свої моделі (наприклад, *Tefal, Philips, Cosori*) та в один клік адаптуйте будь-який рецепт під температуру й таймер вашого пристрою.\n"
            "• 📁 *Необмежені колекції:* створюйте будь-яку кількість тематичних папок (*Сніданки, ПП, Святкове, Аерогриль*).\n"
            "• 🔄 *Миттєва синхронізація:* усі рецепти, покупки, адаптації та налаштування одразу доступні як у чаті бота, так і в Mini App.\n"
            "• 🔒 *Персональна прив'язка:* підписка закріплюється за вашим Telegram ID `{user_id}`.\n\n"
            "💳 *Тарифи Telegram Stars:*\n"
            "• *150 ⭐️* — на *30 днів* (місяць)\n"
            "• *1299 ⭐️* — на *365 днів (1 рік)* — *вигідніше!* Економите *501 ⭐️* (~28%) порівняно з помісячною оплатою."
        ),
        "prem_buy_month_btn": "⭐ 30 днів — 150 Stars",
        "prem_buy_year_btn": "🔥 1 рік (365 днів) — 1299 Stars · Вигідніше!",
        "inv_month_title": "ЇжLab Преміум (30 днів)",
        "inv_month_desc": "Персональна підписка ЇжLab (рецепти, покупки, аерогрилі) на 30 днів для ID {user_id}",
        "inv_month_label": "ЇжLab Преміум 30 днів",
        "inv_year_title": "ЇжLab Преміум (1 рік — 365 днів)",
        "inv_year_desc": "Вигідна річна підписка ЇжLab (рецепти, покупки, аерогрилі) на 365 днів для ID {user_id}",
        "inv_year_label": "ЇжLab Преміум 1 рік (365 днів)",
        "pay_mismatch": "Невідповідність акаунту платника. Спробуйте створити рахунок заново.",
        "pay_success_month": "🎉 Оплата успішна! Преміум активовано персонально для акаунту `{user_id}` на *30 днів*.",
        "pay_success_year": "🎉 Оплата успішна! Річний Преміум активовано персонально для акаунту `{user_id}` на *365 днів*.",
        "rec_save_btn": "⭐ Зберегти в колекцію",
        "rec_shop_btn": "🛍 Список покупок (магазини)",
        "rec_af_btn": "🍟 Адаптувати під аерогриль",
        "rec_orig_btn": "🔗 Дивитися оригінал",
        "rec_not_found": "Рецепт не знайдено або сесія спливла.",
        "rec_choose_col": "⭐ Оберіть колекцію для *{title}*:",
        "rec_saved_toast": "Збережено!",
        "rec_saved_msg": "⭐ Рецепт *{title}* збережено в улюблені!",
        "general_favs": "⭐ Загальні улюблені",
        "general_favs_title": "⭐ Загальні улюблені рецепти",
        "col_prefix": "📁 Колекція: {name}",
        "col_empty": "У цій папці поки немає збережених рецептів.\n",
        "open_rec_btn": "💬 Рецепт #{idx}",
        "move_col_btn": "📂 В колекцію #{idx}",
        "del_btn": "🗑 Видалити #{idx}",
        "new_col_btn": "➕ Створити нову колекцію",
        "move_col_prompt": "📂 Оберіть колекцію для рецепта:",
        "back_btn": "⬅️ Назад",
        "moved_toast": "✅ Переміщено!",
        "deleted_toast": "🗑 Видалено",
        "fav_no_details": "Деталі рецепта не знайдено.",
        "af_adapting": "🍟 Адаптую рецепт під аерогриль...",
        "af_err": "Не вдалося адаптувати під аерогриль: {err}",
        "your_cols": "📁 *Ваші колекції рецептів:*",
        "col_limit_alert": "На базовому тарифі доступно до 3 колекцій. Потрібен Преміум.",
        "col_enter_name": "📁 Введіть назву нової колекції:",
        "col_created": "✅ Колекцію «{name}» створено!",
        "col_create_err": "Не вдалося створити колекцію (перевірте ліміт або унікальність назви).",
        "af_prem_only": "🍟 Керування профілями аерогрилів доступне лише з підпискою *ЇжLab Преміум*.",
        "af_list_title": "🍟 *Ваші аерогрилі:*",
        "af_list_empty": "Поки що не додано жодного пристрою.",
        "af_enter_model": "\nНадішліть назву моделі аерогриля, щоб додати її, або натисніть Скасувати:",
        "af_need_prem": "Потрібна активна підписка Преміум.",
        "af_added": "✅ Аерогриль «{model}» додано!",
        "prof_msg": (
            "👤 *Профіль*\n"
            "ID: `{user_id}`\n"
            "Ім'я: {name}\n"
            "Місто: {city}\n"
            "Мова: Українська 🇺🇦\n"
            "Тариф: {tier}\n\n"
            "Надішліть нову назву міста для оновлення або натисніть Скасувати:"
        ),
        "tier_prem": "👑 Преміум",
        "tier_free": "Базовий",
        "city_updated": "✅ Місто оновлено: {city}",
        "limit_reached": "Ви вичерпали тижневий ліміт (10 рецептів). Оформіть *💎 ЇжLab Преміум* для безлімітного доступу.",
        "generating_msg": "⏳ Готую яскравий рецепт із КБЖВ...\n\n{fact}",
        "gen_err": "Не вдалося згенерувати рецепт ({err}). Перевірте GEMINI_API_KEY або спробуйте ще раз.",
        "shop_header": "🛍 *Список покупок — {title}* ({servings} порц.):",
        "shop_city_hint": "\n📍 Місто: *{city}* (оберіть адресну доставку або магазин у місті)",
        "shop_no_city_hint": "\n📍 Місто не вказано — натисніть *👤 Профіль / Місто*, щоб зберегти ваше місто",
        "shop_stores_title": "\n\n🏪 *Швидкий пошук інгредієнтів у магазинах:*",
        "shop_general_links": (
            "• [Сільпо](https://silpo.ua/) · [VARUS](https://varus.ua/) · [АТБ](https://www.atbmarket.com/)"
        ),
        "webapp_btn_label": "ЇжLab App",
    },
    "en": {
        "btn_fav": "⭐ Favorite Recipes",
        "btn_col": "📁 Collections",
        "btn_af": "🍟 My Air Fryers",
        "btn_prof": "👤 Profile / City",
        "btn_prem_active": "👑 Premium Active",
        "btn_prem_buy": "💎 ЇжLab Premium",
        "btn_lang": "🌐 Language / Мова",
        "btn_help": "📖 Help",
        "placeholder": "Send a recipe link or dish name...",
        "cancel": "❌ Cancel",
        "action_cancelled": "Action cancelled.",
        "start_msg": (
            "Welcome to *ЇжLab*! 🍽️\n"
            "Your ID: `{user_id}`\n"
            "Interface language: *English 🇬🇧*\n"
            "Status: {status}"
        ),
        "status_prem": "👑 Premium active",
        "status_free": "Basic plan (10 recipes/week)",
        "lang_choose": "🌐 *Choose interface language / Оберіть мову інтерфейсу:*\nCurrent language: *English 🇬🇧*\n\nYour choice syncs automatically between the bot and Mini App.",
        "lang_updated": "✅ Language switched to *English 🇬🇧*! Bot buttons and Mini App UI are now synchronized.",
        "help_text": (
            "📖 *ЇжLab Guide & Features* 🍽️\n\n"
            "🤖 *What this bot does:*\n"
            "• Extracts structured recipes from links (*Instagram Reels, YouTube Shorts, cooking blogs*) or creates step-by-step recipes from any dish name or ingredient list.\n"
            "• Automatically calculates *calories & macros (Protein, Fat, Carbs)* both *per serving* and *per 100 g*.\n"
            "• Inside the *Mini App («ЇжLab App» button next to the input field)*, scales ingredient weights and nutrition facts dynamically for any number of servings.\n"
            "• Builds a smart *shopping list* with direct product search links for *Silpo, VARUS, and ATB* tailored to your saved city.\n\n"
            "🆓 *Included in the Basic Plan (Free):*\n"
            "• 🧾 Up to *10 recipe generations/parses* per week.\n"
            "• ⭐ Save favorite recipes with full ingredients, steps, and macros.\n"
            "• 📁 Create up to *3 custom collections* (folders) to organize dishes.\n"
            "• 🛒 Shopping lists with quick product search links for *Silpo, VARUS, and ATB*.\n"
            "• 🎨 Full access to the *Mini App* with serving calculator and seasonal visual themes.\n\n"
            "💡 *How to start:* simply paste a recipe link or type a dish name (e.g., *\"Tom Yum with shrimp\"* or *\"Crispy air fryer salmon\"*)."
        ),
        "prem_active_msg": (
            "👑 *ЇжLab Premium is active* for your account `{user_id}`!\n"
            "📅 Valid until: `{exp}`\n\n"
            "✨ *Your active benefits:*\n"
            "• ♾️ Unlimited recipe generation and link parsing with zero weekly caps.\n"
            "• 🛒 *Shopping lists:* quick ingredient search in *Silpo, VARUS, and ATB* tailored to your city and serving count.\n"
            "• 📁 Unlimited custom recipe collections.\n"
            "• 🍟 Custom Air Fryer profiles with tailored temperature and cooking time adaptation.\n"
            "• ⚡ Priority processing and instant sync with the Mini App."
        ),
        "prem_offer_msg": (
            "💎 *ЇжLab Premium — Unlock the Full Kitchen Experience!* 🚀\n\n"
            "✨ *All Premium Benefits:*\n"
            "• ♾️ *Unlimited Recipes:* remove the 10-recipes/week limit — generate and parse as many dishes and links as you want.\n"
            "• 🛒 *Shopping Lists:* instant shopping lists for your chosen servings with quick search links for *Silpo, VARUS, and ATB* tailored to your city.\n"
            "• 🍟 *Custom Air Fryer Profiles:* save your exact air fryer models (e.g., *Tefal, Philips, Cosori*) and adapt any recipe's temperature and timer in one tap.\n"
            "• 📁 *Unlimited Collections:* create as many folders as you need (*Breakfast, High-Protein, Holiday, Air Fryer*).\n"
            "• 🔄 *Instant Sync:* all recipes, shopping lists, air fryer adaptations, and settings stay synced between the Telegram chat and Mini App.\n"
            "• 🔒 *Personal Account Binding:* tied directly to your Telegram ID `{user_id}`.\n\n"
            "💳 *Telegram Stars Plans:*\n"
            "• *150 ⭐️* — for *30 days* (1 month)\n"
            "• *1299 ⭐️* — for *365 days (1 year)* — *Best Value!* Save *501 ⭐️* (~28%) vs monthly billing."
        ),
        "prem_buy_month_btn": "⭐ 30 days — 150 Stars",
        "prem_buy_year_btn": "🔥 1 year (365 days) — 1299 Stars · Best Value!",
        "inv_month_title": "ЇжLab Premium (30 days)",
        "inv_month_desc": "Personal ЇжLab subscription (recipes, shopping lists, air fryers) for 30 days, ID {user_id}",
        "inv_month_label": "ЇжLab Premium 30 days",
        "inv_year_title": "ЇжLab Premium (1 year — 365 days)",
        "inv_year_desc": "Best-value annual ЇжLab subscription (recipes, shopping lists, air fryers) for 365 days, ID {user_id}",
        "inv_year_label": "ЇжLab Premium 1 year (365 days)",
        "pay_mismatch": "Payer account mismatch. Please create a new invoice.",
        "pay_success_month": "🎉 Payment successful! Premium has been activated personally for account `{user_id}` for *30 days*.",
        "pay_success_year": "🎉 Payment successful! Annual Premium has been activated personally for account `{user_id}` for *365 days*.",
        "rec_save_btn": "⭐ Save to collection",
        "rec_shop_btn": "🛍 Shopping list (stores)",
        "rec_af_btn": "🍟 Adapt for air fryer",
        "rec_orig_btn": "🔗 View original",
        "rec_not_found": "Recipe not found or session expired.",
        "rec_choose_col": "⭐ Choose a collection for *{title}*:",
        "rec_saved_toast": "Saved!",
        "rec_saved_msg": "⭐ Recipe *{title}* saved to favorites!",
        "general_favs": "⭐ General Favorites",
        "general_favs_title": "⭐ General Favorite Recipes",
        "col_prefix": "📁 Collection: {name}",
        "col_empty": "There are no saved recipes in this folder yet.\n",
        "open_rec_btn": "💬 Recipe #{idx}",
        "move_col_btn": "📂 Move #{idx}",
        "del_btn": "🗑 Delete #{idx}",
        "new_col_btn": "➕ Create new collection",
        "move_col_prompt": "📂 Choose a collection for this recipe:",
        "back_btn": "⬅️ Back",
        "moved_toast": "✅ Moved!",
        "deleted_toast": "🗑 Deleted",
        "fav_no_details": "Recipe details not found.",
        "af_adapting": "🍟 Adapting recipe for air fryer...",
        "af_err": "Failed to adapt for air fryer: {err}",
        "your_cols": "📁 *Your Recipe Collections:*",
        "col_limit_alert": "Basic plan allows up to 3 collections. Upgrade to Premium for unlimited.",
        "col_enter_name": "📁 Enter a name for your new collection:",
        "col_created": "✅ Collection \"{name}\" created!",
        "col_create_err": "Could not create collection (check limit or duplicate name).",
        "af_prem_only": "🍟 Air fryer profiles are available exclusively with *ЇжLab Premium*.",
        "af_list_title": "🍟 *Your Air Fryers:*",
        "af_list_empty": "No air fryers added yet.",
        "af_enter_model": "\nSend your air fryer model name to add it, or tap Cancel:",
        "af_need_prem": "Active Premium subscription required.",
        "af_added": "✅ Air fryer \"{model}\" added!",
        "prof_msg": (
            "👤 *Profile*\n"
            "ID: `{user_id}`\n"
            "Name: {name}\n"
            "City: {city}\n"
            "Language: English 🇬🇧\n"
            "Plan: {tier}\n\n"
            "Send a new city name to update it, or tap Cancel:"
        ),
        "tier_prem": "👑 Premium",
        "tier_free": "Basic",
        "city_updated": "✅ City updated: {city}",
        "limit_reached": "You have reached your weekly limit (10 recipes). Upgrade to *💎 ЇжLab Premium* for unlimited access.",
        "generating_msg": "⏳ Preparing a detailed recipe with macros...\n\n{fact}",
        "gen_err": "Failed to generate recipe ({err}). Check GEMINI_API_KEY or try again.",
        "shop_header": "🛍 *Shopping List — {title}* ({servings} serv.):",
        "shop_city_hint": "\n📍 City: *{city}* (select delivery or local store in your city)",
        "shop_no_city_hint": "\n📍 City not set — tap *👤 Profile / City* to save your city",
        "shop_stores_title": "\n\n🏪 *Quick ingredient search in stores:*",
        "shop_general_links": (
            "• [Silpo](https://silpo.ua/) · [VARUS](https://varus.ua/) · [ATB](https://www.atbmarket.com/)"
        ),
        "webapp_btn_label": "ЇжLab App",
    },
}

ALL_FAV_BUTTONS = {I18N["uk"]["btn_fav"], I18N["en"]["btn_fav"]}
ALL_COL_BUTTONS = {I18N["uk"]["btn_col"], I18N["en"]["btn_col"]}
ALL_AF_BUTTONS = {I18N["uk"]["btn_af"], I18N["en"]["btn_af"]}
ALL_PROF_BUTTONS = {I18N["uk"]["btn_prof"], I18N["en"]["btn_prof"]}
ALL_PREM_BUTTONS = {
    I18N["uk"]["btn_prem_active"],
    I18N["uk"]["btn_prem_buy"],
    I18N["en"]["btn_prem_active"],
    I18N["en"]["btn_prem_buy"],
}
ALL_LANG_BUTTONS = {I18N["uk"]["btn_lang"], I18N["en"]["btn_lang"]}
ALL_HELP_BUTTONS = {I18N["uk"]["btn_help"], I18N["en"]["btn_help"]}


def tr(lang: str, key: str, **kwargs) -> str:
    safe_lang = lang if lang in ALLOWED_LANGS else "uk"
    template = I18N.get(safe_lang, I18N["uk"]).get(key, I18N["uk"].get(key, key))
    if kwargs:
        try:
            return template.format(**kwargs)
        except Exception:
            return template
    return template


def save_recipe_token(token: str, recipe: dict, source_url: str = "", user_id: int = 0):
    PENDING_RECIPE_BY_TOKEN[token] = {"recipe": recipe, "url": source_url, "user_id": int(user_id or 0)}
    try:
        conn = _connect_db()
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO recipe_tokens (token, user_id, recipe_json, source_url)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(token) DO UPDATE SET
                recipe_json=excluded.recipe_json,
                source_url=CASE WHEN excluded.source_url != '' THEN excluded.source_url ELSE recipe_tokens.source_url END
            """,
            (token, int(user_id or 0), json.dumps(recipe, ensure_ascii=False), source_url or ""),
        )
        conn.commit()
        conn.close()
    except Exception as e:
        logging.warning("Не вдалося зберегти токен рецепта в БД: %s", e)


def _parse_recipe_from_message_text(msg_text: str) -> dict | None:
    if not msg_text:
        return None
    lines = [ln.strip() for ln in msg_text.splitlines() if ln.strip()]
    if not lines:
        return None
    first = re.sub(r"^🍽️\s*", "", lines[0]).strip()
    title = re.sub(r"\s*\((?:на\s+)?\d+\s+(?:порц\.?|serv\.?)\)\s*$", "", first).strip()
    if not title:
        return None

    ingredients = []
    steps = []
    chef_tip = ""
    mode = ""
    for ln in lines[1:]:
        if ln.startswith("💡"):
            chef_tip = re.sub(r"^💡\s*(?:Порада від шефа|Chef's tip):\s*", "", ln).strip()
            continue
        if "Інгредієнти:" in ln or "Ingredients:" in ln:
            mode = "ing"
            continue
        if "Приготування:" in ln or "Preparation:" in ln:
            mode = "steps"
            continue
        if ln.startswith(("🔥", "⚖️", "🔗")):
            mode = ""
            continue
        if mode == "ing" and ln.startswith("•"):
            body = ln.lstrip("•").strip()
            if "—" in body:
                name_part, qty_part = [p.strip() for p in body.split("—", 1)]
                m_qty = re.match(r"^(\d+(?:[.,]\d+)?)\s*(.*)$", qty_part)
                if m_qty:
                    num = float(m_qty.group(1).replace(",", "."))
                    amt = int(num) if num.is_integer() else num
                    ingredients.append({"name": name_part, "amount": amt, "unit": m_qty.group(2).strip()})
                else:
                    ingredients.append({"name": name_part, "amount": None, "unit": qty_part})
            else:
                ingredients.append({"name": body, "amount": None, "unit": ""})
        elif mode == "steps":
            step_clean = re.sub(r"^\d+\.\s*", "", ln).strip()
            if step_clean:
                steps.append(step_clean)

    if not ingredients and not steps:
        return None

    return {
        "title": title,
        "servings": 2,
        "kcal_per_serving": 320,
        "protein_g": 20.0,
        "fat_g": 12.0,
        "carbs_g": 25.0,
        "grams_per_serving": 250,
        "kcal_per_100g": 128,
        "protein_per_100g": 8.0,
        "fat_per_100g": 4.8,
        "carbs_per_100g": 10.0,
        "saturated_fat_g": 3.0,
        "sugars_g": 3.5,
        "fiber_g": 3.0,
        "sodium_mg": 450,
        "chef_tip": chef_tip,
        "ingredients": ingredients,
        "steps": steps,
    }


def get_recipe_token(token: str, user_id: int = 0, fallback_msg_text: str = "") -> dict | None:
    if token in PENDING_RECIPE_BY_TOKEN:
        cached = PENDING_RECIPE_BY_TOKEN[token]
        if not user_id or not cached.get("user_id") or int(cached["user_id"]) == int(user_id):
            return cached
    try:
        conn = _connect_db()
        cursor = conn.cursor()
        cursor.execute("SELECT user_id, recipe_json, source_url FROM recipe_tokens WHERE token = ?", (token,))
        row = cursor.fetchone()
        if row and row[1]:
            owner_id = int(row[0] or 0)
            if not user_id or not owner_id or owner_id == int(user_id):
                conn.close()
                entry = {"recipe": json.loads(row[1]), "url": row[2] or "", "user_id": owner_id}
                PENDING_RECIPE_BY_TOKEN[token] = entry
                return entry

        parts = token.split("_", 1)
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            uid_part, fav_part = int(parts[0]), int(parts[1])
            if not user_id or uid_part == int(user_id):
                cursor.execute(
                    "SELECT title, url, recipe_data FROM favorites WHERE user_id = ? AND rowid = ?",
                    (uid_part, fav_part),
                )
                frow = cursor.fetchone()
                if frow and frow[2]:
                    conn.close()
                    entry = {"recipe": json.loads(frow[2]), "url": frow[1] or "", "user_id": uid_part}
                    save_recipe_token(token, entry["recipe"], source_url=entry["url"], user_id=uid_part)
                    return entry

        uid_lookup = int(user_id or (int(parts[0]) if parts and parts[0].isdigit() else 0))
        title_hint = ""
        if fallback_msg_text:
            first_ln = fallback_msg_text.splitlines()[0].strip()
            first_ln = re.sub(r"^🍽️\s*", "", first_ln).strip()
            title_hint = re.sub(r"\s*\((?:на\s+)?\d+\s+(?:порц\.?|serv\.?)\)\s*$", "", first_ln).strip()

        if uid_lookup and title_hint:
            cursor.execute(
                "SELECT url, recipe_data FROM favorites WHERE user_id = ? AND lower(trim(title)) = lower(trim(?)) LIMIT 1",
                (uid_lookup, title_hint),
            )
            trow = cursor.fetchone()
            if trow and trow[1]:
                conn.close()
                entry = {"recipe": json.loads(trow[1]), "url": trow[0] or "", "user_id": uid_lookup}
                save_recipe_token(token, entry["recipe"], source_url=entry["url"], user_id=uid_lookup)
                return entry
        conn.close()
    except Exception as e:
        logging.warning("Не вдалося прочитати токен рецепта з БД: %s", e)

    parsed_from_msg = _parse_recipe_from_message_text(fallback_msg_text)
    if parsed_from_msg:
        entry = {"recipe": parsed_from_msg, "url": "", "user_id": int(user_id or 0)}
        save_recipe_token(token, parsed_from_msg, source_url="", user_id=user_id)
        return entry
    return None


CULINARY_FACTS_BY_LANG = {
    "uk": [
        "📜 *Історичний факт:* У 1810 році Ніколя Аппер отримав премію від уряду Наполеона за винахід консервування їжі в скляних банках — це врятувало армію та мореплавців від цинги.",
        "🫒 *Кулінарна історія:* Перші згадки про оливкову олію датуються понад 4500 років тому на території сучасної Сирії та Леванту — її використовували не лише в їжі, а й для освітлення та косметики.",
        "🌶️ *Цікавий факт:* Коли чилі вперше потрапив до Європи після експедицій Колумба, його оцінили швидше як екзотичну приправу й ліки, а гостроту вимірюють за шкалою Сковілла (1912 рік).",
        "🍞 *Історія кухні:* Дріжджовий хліб з'явився ще в Стародавньому Єгипті — випадкове бродіння тіста біля теплої печі подарувало світові м'яку пористу випічку.",
        "🧂 *Факт про смак:* У 1908 році японський хімік Кікунае Ікеда виділив глутамат натрію з водоростей комбу й описав п'ятий базовий смак — *умамі* («приємний м'ясний/насичений смак»).",
        "🍝 *Кулінарна подія:* Томатний соус став класикою італійської пасти лише у XVIII столітті — до цього помідори довго вважали декоративними рослинами.",
        "🧊 *Цікаво знати:* Сучасний холодильник із компресорним циклом з'явився лише наприкінці XIX — початку XX століття, а до цього головними помічниками були льодовні, сіль і маринування.",
        "🍫 *Історична деталь:* У цивілізаціях мая та ацтеків какао пили переважно як гіркуватий пряний напій, а твердий шоколад у плитках з'явився вже у XIX столітті.",
    ],
    "en": [
        "📜 *Food History:* In 1810, Nicolas Appert won a prize from Napoleon's government for inventing food preservation in sealed glass jars — saving sailors and troops from scurvy.",
        "🫒 *Culinary Fact:* The earliest records of olive oil date back over 4,500 years to ancient Syria and the Levant, where it was prized for cooking, lighting, and skincare.",
        "🌶️ *Did You Know?* When chili peppers reached Europe after Columbus's voyages, they were initially used as an exotic spice and medicine; heat is measured on the Scoville scale (1912).",
        "🍞 *Baking Origins:* Leavened bread originated in Ancient Egypt when wild yeast fermented dough near a warm hearth, creating soft, airy loaves.",
        "🧂 *Science of Taste:* In 1908, Japanese chemist Kikunae Ikeda isolated monosodium glutamate from kombu kelp and identified the fifth basic taste — *umami*.",
        "🍝 *Culinary Milestone:* Tomato sauce only became a classic Italian pasta pairing in the 18th century — before that, tomatoes were long grown as ornamental plants.",
        "🧊 *Kitchen Evolution:* Electric compressor refrigerators only appeared in the late 19th to early 20th century; before that, cooks relied on icehouses, salting, and pickling.",
        "🍫 *Sweet History:* The Maya and Aztecs drank cacao primarily as a bitter spiced beverage, while solid chocolate bars were invented in the 19th century.",
    ],
}


def get_main_keyboard(is_prem: bool = False, lang: str = "uk"):
    safe_lang = lang if lang in ALLOWED_LANGS else "uk"
    prem_badge = tr(safe_lang, "btn_prem_active") if is_prem else tr(safe_lang, "btn_prem_buy")
    rows = [
        [
            KeyboardButton(text=tr(safe_lang, "btn_fav")),
            KeyboardButton(text=tr(safe_lang, "btn_col")),
        ],
        [
            KeyboardButton(text=tr(safe_lang, "btn_af")),
            KeyboardButton(text=tr(safe_lang, "btn_prof")),
        ],
        [
            KeyboardButton(text=prem_badge),
            KeyboardButton(text=tr(safe_lang, "btn_lang")),
        ],
        [
            KeyboardButton(text=tr(safe_lang, "btn_help")),
        ],
    ]
    return ReplyKeyboardMarkup(
        keyboard=rows,
        resize_keyboard=True,
        input_field_placeholder=tr(safe_lang, "placeholder"),
    )


def get_cancel_keyboard(callback_data: str = "cancel_any_input", lang: str = "uk"):
    builder = InlineKeyboardBuilder()
    builder.button(text=tr(lang, "cancel"), callback_data=callback_data)
    builder.adjust(1)
    return builder.as_markup()


def clear_all_waiting_states(user_id: int):
    WAITING_FOR_AIRFRYER.discard(user_id)
    WAITING_FOR_COLLECTION_NAME.discard(user_id)
    WAITING_FOR_ONBOARDING_NAME.discard(user_id)
    WAITING_FOR_ONBOARDING_CITY.discard(user_id)
    WAITING_FOR_CITY_UPDATE.discard(user_id)


def init_db():
    conn = _connect_db()
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS favorites (
            user_id INTEGER,
            title TEXT,
            url TEXT,
            collection_id INTEGER DEFAULT 0,
            recipe_data TEXT DEFAULT '',
            UNIQUE(user_id, title)
        )
    """)
    try:
        cursor.execute("ALTER TABLE favorites ADD COLUMN recipe_data TEXT DEFAULT ''")
    except Exception:
        pass

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS authorized_users (
            user_id INTEGER PRIMARY KEY
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS user_profiles (
            user_id INTEGER PRIMARY KEY,
            name TEXT,
            city TEXT,
            theme TEXT DEFAULT 'terracotta',
            auto_season INTEGER DEFAULT 0,
            lang TEXT DEFAULT 'uk'
        )
    """)
    for col_def in (
        "theme TEXT DEFAULT 'terracotta'",
        "auto_season INTEGER DEFAULT 0",
        "lang TEXT DEFAULT 'uk'",
    ):
        try:
            cursor.execute(f"ALTER TABLE user_profiles ADD COLUMN {col_def}")
        except Exception:
            pass

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS user_appliances (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            airfryer_model TEXT
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS user_subscriptions (
            user_id INTEGER PRIMARY KEY,
            expires_at TEXT,
            is_active INTEGER DEFAULT 0
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS user_collections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            name TEXT,
            UNIQUE(user_id, name)
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS recipe_usage (
            user_id INTEGER,
            week_str TEXT,
            count INTEGER,
            PRIMARY KEY (user_id, week_str)
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS payment_transactions (
            charge_id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            currency TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS recipe_tokens (
            token TEXT PRIMARY KEY,
            user_id INTEGER DEFAULT 0,
            recipe_json TEXT NOT NULL,
            source_url TEXT DEFAULT ''
        )
    """)
    conn.commit()
    conn.close()


init_db()


def verify_and_extract_tg_user(init_data: str, bot_token: str, max_age_sec: int = 86400) -> dict | None:
    if not init_data or not bot_token:
        return None
    try:
        parsed = dict(parse_qsl(init_data, keep_blank_values=True))
    except Exception:
        return None

    received_hash = parsed.pop("hash", None)
    if not received_hash:
        return None

    try:
        auth_date = int(parsed.get("auth_date", "0"))
        now_ts = int(datetime.now().timestamp())
        if max_age_sec and (now_ts - auth_date > max_age_sec or auth_date > now_ts + 60):
            return None
    except Exception:
        return None

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    calculated_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(calculated_hash, received_hash):
        return None

    raw_user = parsed.get("user")
    if not raw_user:
        return None

    try:
        user_obj = json.loads(raw_user)
        user_id = int(user_obj.get("id", 0))
        if user_id <= 0:
            return None
        user_obj["id"] = user_id
        return user_obj
    except Exception:
        return None


def get_user_profile(user_id: int):
    conn = _connect_db()
    cursor = conn.cursor()
    cursor.execute("SELECT name, city, theme, auto_season, lang FROM user_profiles WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()
    conn.close()
    if row:
        theme = row[2] if row[2] in ALLOWED_THEMES else "terracotta"
        lang = row[4] if row[4] in ALLOWED_LANGS else "uk"
        return {
            "name": row[0] or "",
            "city": row[1] or "",
            "theme": theme,
            "auto_season": bool(row[3]),
            "lang": lang,
        }
    return {"name": "", "city": "", "theme": "terracotta", "auto_season": False, "lang": "uk"}


def get_user_lang(user_id: int) -> str:
    return get_user_profile(user_id).get("lang", "uk")


def set_user_lang(user_id: int, lang: str) -> str:
    safe_lang = lang if lang in ALLOWED_LANGS else "uk"
    conn = _connect_db()
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO user_profiles (user_id, name, city, theme, auto_season, lang)
        VALUES (?, '', '', 'terracotta', 0, ?)
        ON CONFLICT(user_id) DO UPDATE SET lang=excluded.lang
        """,
        (user_id, safe_lang),
    )
    conn.commit()
    conn.close()
    return safe_lang


def set_user_name(user_id: int, name: str):
    conn = _connect_db()
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO user_profiles (user_id, name, city)
        VALUES (?, ?, '')
        ON CONFLICT(user_id) DO UPDATE SET name=excluded.name
        """,
        (user_id, name.strip()),
    )
    conn.commit()
    conn.close()


def set_user_city(user_id: int, city: str):
    conn = _connect_db()
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO user_profiles (user_id, name, city)
        VALUES (?, '', ?)
        ON CONFLICT(user_id) DO UPDATE SET city=excluded.city
        """,
        (user_id, city.strip()),
    )
    conn.commit()
    conn.close()


def set_user_theme_prefs(user_id: int, theme: str, auto_season: bool):
    safe_theme = theme if theme in ALLOWED_THEMES else "terracotta"
    conn = _connect_db()
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO user_profiles (user_id, name, city, theme, auto_season)
        VALUES (?, '', '', ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET theme=excluded.theme, auto_season=excluded.auto_season
        """,
        (user_id, safe_theme, 1 if auto_season else 0),
    )
    conn.commit()
    conn.close()


def is_user_premium(user_id: int) -> bool:
    if not user_id or int(user_id) <= 0:
        return False
    user_id = int(user_id)
    if user_id == ADMIN_ID and ADMIN_ID != 0:
        return True
    conn = _connect_db()
    cursor = conn.cursor()
    cursor.execute("SELECT expires_at, is_active FROM user_subscriptions WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()
    conn.close()
    if not row or not row[1]:
        return False
    try:
        exp_date = datetime.strptime(row[0], "%Y-%m-%d %H:%M:%S")
        if datetime.now() < exp_date:
            return True
    except Exception:
        pass
    return False


def get_premium_expires_at(user_id: int, lang: str = "uk") -> str:
    if user_id == ADMIN_ID and ADMIN_ID != 0:
        return "Unlimited (Admin)" if lang == "en" else "Безстроково (Admin)"
    conn = _connect_db()
    cursor = conn.cursor()
    cursor.execute("SELECT expires_at, is_active FROM user_subscriptions WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()
    conn.close()
    if row and row[1] and row[0]:
        return row[0]
    return ""


def activate_user_premium(user_id: int, days: int = 30, charge_id: str = "", amount: int = 0, currency: str = "XTR"):
    user_id = int(user_id)
    conn = _connect_db()
    cursor = conn.cursor()

    if charge_id:
        cursor.execute("SELECT charge_id FROM payment_transactions WHERE charge_id = ?", (charge_id,))
        if cursor.fetchone():
            conn.close()
            return False
        cursor.execute(
            "INSERT INTO payment_transactions (charge_id, user_id, amount, currency, created_at) VALUES (?, ?, ?, ?, ?)",
            (charge_id, user_id, amount, currency, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )

    cursor.execute("SELECT expires_at FROM user_subscriptions WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()

    current_time = datetime.now()
    if row and row[0]:
        try:
            exp_date = datetime.strptime(row[0], "%Y-%m-%d %H:%M:%S")
            if exp_date > current_time:
                current_time = exp_date
        except Exception:
            pass

    new_exp = current_time + timedelta(days=days)
    new_exp_str = new_exp.strftime("%Y-%m-%d %H:%M:%S")

    cursor.execute(
        """
        INSERT INTO user_subscriptions (user_id, expires_at, is_active)
        VALUES (?, ?, 1)
        ON CONFLICT(user_id) DO UPDATE SET expires_at=excluded.expires_at, is_active=1
        """,
        (user_id, new_exp_str),
    )
    conn.commit()
    conn.close()
    return True


def db_add_airfryer(user_id: int, model_name: str):
    if not is_user_premium(user_id):
        return None
    conn = _connect_db()
    cursor = conn.cursor()
    cursor.execute("INSERT INTO user_appliances (user_id, airfryer_model) VALUES (?, ?)", (user_id, model_name.strip()))
    af_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return af_id


def db_get_airfryers(user_id: int):
    conn = _connect_db()
    cursor = conn.cursor()
    cursor.execute("SELECT id, airfryer_model FROM user_appliances WHERE user_id = ?", (user_id,))
    rows = cursor.fetchall()
    conn.close()
    return [{"id": r[0], "model": r[1]} for r in rows]


def get_weekly_usage(user_id: int) -> int:
    week_str = datetime.now().strftime("%Y-%W")
    conn = _connect_db()
    cursor = conn.cursor()
    cursor.execute("SELECT count FROM recipe_usage WHERE user_id = ? AND week_str = ?", (user_id, week_str))
    row = cursor.fetchone()
    conn.close()
    return row[0] if row else 0


def check_and_increment_recipe_limit(user_id: int) -> bool:
    if is_user_premium(user_id):
        return True
    week_str = datetime.now().strftime("%Y-%W")
    conn = _connect_db()
    cursor = conn.cursor()
    cursor.execute("SELECT count FROM recipe_usage WHERE user_id = ? AND week_str = ?", (user_id, week_str))
    row = cursor.fetchone()
    current_count = row[0] if row else 0
    if current_count >= 10:
        conn.close()
        return False

    if row:
        cursor.execute("UPDATE recipe_usage SET count = count + 1 WHERE user_id = ? AND week_str = ?", (user_id, week_str))
    else:
        cursor.execute("INSERT INTO recipe_usage (user_id, week_str, count) VALUES (?, ?, 1)", (user_id, week_str))
    conn.commit()
    conn.close()
    return True


def db_add_favorite(user_id: int, title: str, url: str = "", collection_id: int = 0, recipe_data: str = ""):
    conn = _connect_db()
    cursor = conn.cursor()
    fav_id = None
    try:
        cursor.execute(
            """
            INSERT INTO favorites (user_id, title, url, collection_id, recipe_data)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id, title) DO UPDATE SET
                url=CASE WHEN excluded.url != '' THEN excluded.url ELSE favorites.url END,
                collection_id=CASE WHEN excluded.collection_id != 0 THEN excluded.collection_id ELSE favorites.collection_id END,
                recipe_data=CASE WHEN excluded.recipe_data != '' THEN excluded.recipe_data ELSE favorites.recipe_data END
            """,
            (user_id, title.strip(), url, collection_id, recipe_data),
        )
        conn.commit()
        cursor.execute("SELECT rowid FROM favorites WHERE user_id = ? AND title = ?", (user_id, title.strip()))
        r = cursor.fetchone()
        if r:
            fav_id = r[0]
    except Exception as e:
        logging.error("Помилка БД: %s", e)
    conn.close()
    return fav_id


def db_move_favorite(user_id: int, fav_id: int, target_collection_id: int) -> bool:
    conn = _connect_db()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "UPDATE favorites SET collection_id = ? WHERE user_id = ? AND rowid = ?",
            (target_collection_id, user_id, fav_id),
        )
        conn.commit()
        moved = cursor.rowcount > 0
    except Exception as e:
        logging.error("Помилка перенесення рецепта: %s", e)
        moved = False
    conn.close()
    return moved


def db_get_favorites(user_id: int, collection_id: int = None):
    conn = _connect_db()
    cursor = conn.cursor()
    if collection_id is None:
        cursor.execute(
            "SELECT rowid, title, url, collection_id, recipe_data FROM favorites WHERE user_id = ? ORDER BY rowid DESC",
            (user_id,),
        )
    else:
        cursor.execute(
            "SELECT rowid, title, url, collection_id, recipe_data FROM favorites WHERE user_id = ? AND collection_id = ? ORDER BY rowid DESC",
            (user_id, collection_id),
        )
    rows = cursor.fetchall()
    conn.close()
    res = []
    for row in rows:
        parsed_data = {}
        if row[4]:
            try:
                parsed_data = json.loads(row[4])
            except Exception:
                pass
        res.append({
            "id": row[0],
            "title": row[1],
            "url": row[2] or "",
            "collection_id": row[3] or 0,
            "data": parsed_data,
        })
    return res


def db_delete_favorite(user_id: int, fav_id: int) -> bool:
    conn = _connect_db()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM favorites WHERE user_id = ? AND rowid = ?", (user_id, fav_id))
    conn.commit()
    deleted = cursor.rowcount > 0
    conn.close()
    return deleted


def db_get_collections(user_id: int):
    conn = _connect_db()
    cursor = conn.cursor()
    cursor.execute("SELECT id, name FROM user_collections WHERE user_id = ? ORDER BY id ASC", (user_id,))
    rows = cursor.fetchall()
    conn.close()
    return [{"id": row[0], "name": row[1]} for row in rows]


def db_add_collection(user_id: int, name: str):
    cols = db_get_collections(user_id)
    if not is_user_premium(user_id) and len(cols) >= 3:
        return None
    conn = _connect_db()
    cursor = conn.cursor()
    try:
        cursor.execute("INSERT INTO user_collections (user_id, name) VALUES (?, ?)", (user_id, name.strip()))
        col_id = cursor.lastrowid
        conn.commit()
    except Exception:
        col_id = None
    conn.close()
    return col_id


def _strip_md_for_plain(text: str) -> str:
    return re.sub(r"[*_`]", "", str(text or ""))


def build_favorites_message(user_id: int, collection_id: int = 0, lang: str = "uk"):
    favs = db_get_favorites(user_id, collection_id)
    cols = db_get_collections(user_id)

    col_name = tr(lang, "general_favs_title")
    if collection_id != 0:
        found_col = next((c for c in cols if c["id"] == collection_id), None)
        if found_col:
            col_name = tr(lang, "col_prefix", name=_strip_md_for_plain(found_col["name"]))

    text = f"{col_name}\n\n"
    if not favs:
        text += tr(lang, "col_empty")

    builder = InlineKeyboardBuilder()
    row_sizes = []

    for idx, item in enumerate(favs, 1):
        fav_id = item["id"]
        title = _strip_md_for_plain(item["title"])
        url = item["url"]
        text += f"{idx}. *{title}*\n"
        if url and url.startswith(("http://", "https://")):
            builder.button(text=f"▶️ {idx}. {title[:14]}...", url=url)
            if item.get("data"):
                builder.button(text=tr(lang, "open_rec_btn", idx=idx), callback_data=f"open_fav:{fav_id}")
                row_sizes.append(2)
            else:
                row_sizes.append(1)
        elif item.get("data"):
            builder.button(text=f"💬 {idx}. {title[:14]}...", callback_data=f"open_fav:{fav_id}")
            row_sizes.append(1)

        if cols:
            builder.button(text=tr(lang, "move_col_btn", idx=idx), callback_data=f"move_fav_menu:{fav_id}:{collection_id}")
            builder.button(text=tr(lang, "del_btn", idx=idx), callback_data=f"del_fav:{fav_id}:{collection_id}")
            row_sizes.append(2)
        else:
            del_lbl = tr(lang, "del_btn", idx=idx)
            builder.button(text=f"{del_lbl}. {title[:14]}", callback_data=f"del_fav:{fav_id}:{collection_id}")
            row_sizes.append(1)

    if cols:
        if collection_id != 0:
            builder.button(text=tr(lang, "general_favs"), callback_data="show_col:0")
            row_sizes.append(1)
        for c in cols:
            if c["id"] != collection_id:
                builder.button(text=f"📁 {c['name']}", callback_data=f"show_col:{c['id']}")
                row_sizes.append(1)

    builder.button(text=tr(lang, "new_col_btn"), callback_data="new_collection_prompt")
    row_sizes.append(1)

    builder.adjust(*row_sizes)
    return text, builder.as_markup()


def build_recipe_action_keyboard(token: str, source_url: str = "", lang: str = "uk"):
    builder = InlineKeyboardBuilder()
    builder.button(text=tr(lang, "rec_save_btn"), callback_data=f"rec_save:{token}")
    builder.button(text=tr(lang, "rec_shop_btn"), callback_data=f"rec_shop:{token}")
    builder.button(text=tr(lang, "rec_af_btn"), callback_data=f"rec_af:{token}")
    if source_url and source_url.startswith(("http://", "https://")):
        builder.button(text=tr(lang, "rec_orig_btn"), url=source_url)
    builder.adjust(1)
    return builder.as_markup()


def normalize_ingredient_for_search(raw_line: str) -> str:
    cleaned = _strip_md_for_plain(str(raw_line or "")).lstrip("☐•").strip()
    if "—" in cleaned:
        cleaned = cleaned.split("—", 1)[0].strip()
    cleaned = re.sub(r"\([^)]*\)", " ", cleaned)
    cleaned = re.sub(
        r"\b(свіжий|свіжа|свіжі|на смак|за бажанням|дрібка|fresh|to taste|optional|pinch)\b",
        " ",
        cleaned,
        flags=re.I,
    )
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.-")
    return cleaned


def format_shopping_list_with_stores(user_id: int, title: str, servings: int, items: list[str], lang: str = "uk") -> str:
    profile = get_user_profile(user_id)
    city = _strip_md_for_plain(profile.get("city", "")).strip()
    header = tr(lang, "shop_header", title=_strip_md_for_plain(title), servings=servings)
    if city:
        header += tr(lang, "shop_city_hint", city=city)
    else:
        header += tr(lang, "shop_no_city_hint")

    lines = [header, ""]
    silpo_lbl = "Silpo" if lang == "en" else "Сільпо"
    atb_lbl = "ATB" if lang == "en" else "АТБ"

    for raw_item in items or []:
        clean_item = _strip_md_for_plain(str(raw_item)).lstrip("☐•").strip()
        if not clean_item:
            continue
        lines.append(f"☐ {clean_item}")
        q_text = normalize_ingredient_for_search(clean_item)
        if q_text:
            q = quote(q_text)
            lines.append(
                f"  ↳ [{silpo_lbl}](https://silpo.ua/search?query={q}) · "
                f"[VARUS](https://varus.ua/uk/search?query={q}) · "
                f"[{atb_lbl}](https://www.atbmarket.com/search?query={q})"
            )

    lines.append(tr(lang, "shop_stores_title"))
    lines.append(tr(lang, "shop_general_links"))
    full_text = "\n".join(lines)
    if len(full_text) <= 4090:
        return full_text

    compact = [header, ""]
    for raw_item in items or []:
        clean_item = _strip_md_for_plain(str(raw_item)).lstrip("☐•").strip()
        if clean_item:
            compact.append(f"☐ {clean_item}")
    compact.append(tr(lang, "shop_stores_title"))
    compact.append(tr(lang, "shop_general_links"))
    return "\n".join(compact)[:4090]


def extract_slug_hint(url: str) -> str:
    try:
        parsed = urlparse(url)
        path = unquote(parsed.path).strip("/")
        parts = [p for p in path.split("/") if p and p not in ("reel", "reels", "p", "watch", "shorts", "video", "share")]
        if parts:
            slug = re.sub(r"[-_]+", " ", parts[-1]).strip()
            if len(slug) > 3 and not re.fullmatch(r"[A-Za-z0-9_-]{8,16}", slug):
                return slug
    except Exception:
        pass
    return ""


async def fetch_link_context(url: str) -> dict:
    headers = {
        "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
        "Accept-Language": "uk-UA,uk;q=0.9,en-US;q=0.8,en;q=0.7",
    }
    meta = {
        "url": url,
        "title": extract_slug_hint(url),
        "description": "",
        "author": "",
    }
    timeout = aiohttp.ClientTimeout(total=8)
    try:
        async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
            lower_u = url.lower()
            oembed_url = ""
            if "instagram.com" in lower_u:
                oembed_url = f"https://api.instagram.com/oembed/?url={quote(url, safe='')}"
            elif "youtube.com" in lower_u or "youtu.be" in lower_u:
                oembed_url = f"https://www.youtube.com/oembed?url={quote(url, safe='')}&format=json"

            if oembed_url:
                try:
                    async with session.get(oembed_url) as oresp:
                        if oresp.status == 200:
                            odata = await oresp.json(content_type=None)
                            if isinstance(odata, dict):
                                if odata.get("title"):
                                    meta["title"] = str(odata["title"]).strip()
                                if odata.get("author_name"):
                                    meta["author"] = str(odata["author_name"]).strip()
                except Exception:
                    pass

            async with session.get(url, allow_redirects=True) as resp:
                ct = resp.headers.get("Content-Type", "").lower()
                if resp.status == 200 and ("text/html" in ct or "application/xhtml" in ct):
                    raw = await resp.text(errors="ignore")
                    og_title = re.search(r"""<meta[^>]+property=["']og:title["'][^>]+content=["']([^"']+)["']""", raw, re.I)
                    og_desc = re.search(r"""<meta[^>]+property=["']og:description["'][^>]+content=["']([^"']+)["']""", raw, re.I)
                    name_desc = re.search(r"""<meta[^>]+name=["']description["'][^>]+content=["']([^"']+)["']""", raw, re.I)
                    title_tag = re.search(r"<title[^>]*>([^<]+)</title>", raw, re.I)

                    if og_title and not meta["title"]:
                        meta["title"] = og_title.group(1).strip()
                    elif title_tag and not meta["title"]:
                        t_clean = title_tag.group(1).strip()
                        if t_clean.lower() not in ("instagram", "login • instagram"):
                            meta["title"] = t_clean

                    desc_cand = ""
                    if og_desc:
                        desc_cand = og_desc.group(1).strip()
                    elif name_desc:
                        desc_cand = name_desc.group(1).strip()
                    if desc_cand:
                        meta["description"] = desc_cand
    except Exception as e:
        logging.warning("Не вдалося прочитати метадані посилання %s: %s", url, e)
    return meta


def _extract_text_from_genai_response(response) -> str:
    if not response:
        return ""
    txt = getattr(response, "text", None)
    if txt and str(txt).strip():
        return str(txt).strip()
    candidates = getattr(response, "candidates", None) or []
    parts_out = []
    for cand in candidates:
        content = getattr(cand, "content", None)
        parts = getattr(content, "parts", None) or []
        for p in parts:
            t = getattr(p, "text", None)
            if t:
                parts_out.append(str(t))
    return "\n".join(parts_out).strip()


def generate_with_fallback(contents, use_search: bool = False) -> str:
    if not ai_client:
        raise RuntimeError("GEMINI_API_KEY is missing in Railway environment variables.")

    preferred_models = [
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
        "gemini-2.0-flash",
        "gemini-2.5-pro",
    ]
    errors = []

    for model_name in preferred_models:
        try:
            cfg = genai_types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.35,
            )
            response = ai_client.models.generate_content(
                model=model_name,
                contents=contents,
                config=cfg,
            )
            out = _extract_text_from_genai_response(response)
            if out:
                return out
        except Exception as e1:
            errors.append(f"{model_name}(json): {e1}")

        try:
            response = ai_client.models.generate_content(
                model=model_name,
                contents=contents,
            )
            out = _extract_text_from_genai_response(response)
            if out:
                return out
        except Exception as e2:
            errors.append(f"{model_name}(plain): {e2}")

    try:
        for m in ai_client.models.list():
            m_name = (getattr(m, "name", "") or "").replace("models/", "")
            methods = getattr(m, "supported_generation_methods", None) or getattr(m, "supported_actions", None) or []
            if "gemini" in m_name and "embed" not in m_name and "imagen" not in m_name and "veo" not in m_name:
                if methods and "generateContent" not in methods:
                    continue
                try:
                    response = ai_client.models.generate_content(model=m_name, contents=contents)
                    out = _extract_text_from_genai_response(response)
                    if out:
                        return out
                except Exception as e3:
                    errors.append(f"{m_name}: {e3}")
    except Exception as list_err:
        errors.append(f"list_models: {list_err}")

    raise RuntimeError(" | ".join(errors[-3:]) if errors else "Empty response from Gemini")


def _safe_float(val, default=0.0):
    if val is None or val == "":
        return default
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).replace(",", ".").strip()
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    if not m:
        return default
    try:
        return float(m.group(0))
    except Exception:
        return default


def _safe_int(val, default=0):
    if val is None or val == "":
        return default
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        return int(round(val))
    s = str(val).replace(",", ".").strip()
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    if not m:
        return default
    try:
        return int(round(float(m.group(0))))
    except Exception:
        return default


def parse_structured_recipe_json(raw_text: str, fallback_title: str) -> dict:
    cleaned = (raw_text or "").strip()
    match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.S)
    if match:
        cleaned = match.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start : end + 1]

    try:
        data = json.loads(cleaned)
    except Exception:
        fixed = re.sub(r",\s*([}\]])", r"\1", cleaned)
        data = json.loads(fixed)

    if not isinstance(data, dict):
        raise ValueError("JSON is not an object")

    title = str(data.get("title") or fallback_title or "Delicious Recipe").strip()
    servings = max(1, min(50, _safe_int(data.get("servings"), 2) or 2))
    kcal = _safe_int(data.get("kcal_per_serving"), 320)
    protein = round(_safe_float(data.get("protein_g"), 20.0), 1)
    fat = round(_safe_float(data.get("fat_g"), 12.0), 1)
    carbs = round(_safe_float(data.get("carbs_g"), 25.0), 1)
    grams = _safe_int(data.get("grams_per_serving"), 250) or 250

    kcal_100g = _safe_int(data.get("kcal_per_100g"), round(kcal * 100 / max(grams, 1)))
    protein_100g = round(_safe_float(data.get("protein_per_100g"), protein * 100 / max(grams, 1)), 1)
    fat_100g = round(_safe_float(data.get("fat_per_100g"), fat * 100 / max(grams, 1)), 1)
    carbs_100g = round(_safe_float(data.get("carbs_per_100g"), carbs * 100 / max(grams, 1)), 1)

    saturated_fat_g = round(_safe_float(data.get("saturated_fat_g"), round(fat * 0.25, 1)), 1)
    sugars_g = round(_safe_float(data.get("sugars_g"), round(carbs * 0.15, 1)), 1)
    fiber_g = round(_safe_float(data.get("fiber_g"), round(carbs * 0.12, 1)), 1)
    sodium_mg = _safe_int(data.get("sodium_mg"), 450)

    chef_tip = str(data.get("chef_tip") or "Cook over medium heat and let the dish rest for a few minutes before serving.").strip()

    ingredients = []
    for item in (data.get("ingredients") or []):
        if isinstance(item, dict):
            name = str(item.get("name") or item.get("ingredient") or "").strip()
            if not name:
                continue
            raw_amt = item.get("amount") if "amount" in item else item.get("quantity")
            amt = None
            if raw_amt is not None and str(raw_amt).strip() != "":
                num = _safe_float(raw_amt, None)
                if num is not None:
                    amt = int(num) if float(num).is_integer() else round(num, 1)
            unit = str(item.get("unit") or "").strip()
            ingredients.append({"name": name, "amount": amt, "unit": unit})
        elif isinstance(item, str) and item.strip():
            ingredients.append({"name": item.strip(), "amount": None, "unit": ""})

    steps = []
    for s in (data.get("steps") or []):
        if isinstance(s, dict):
            s_txt = str(s.get("text") or s.get("step") or s.get("description") or "").strip()
        else:
            s_txt = str(s or "").strip()
        if s_txt:
            steps.append(s_txt)

    if not ingredients and not steps:
        raise ValueError("Empty recipe returned by model")

    return {
        "title": title,
        "servings": servings,
        "kcal_per_serving": kcal,
        "protein_g": protein,
        "fat_g": fat,
        "carbs_g": carbs,
        "grams_per_serving": grams,
        "kcal_per_100g": kcal_100g,
        "protein_per_100g": protein_100g,
        "fat_per_100g": fat_100g,
        "carbs_per_100g": carbs_100g,
        "saturated_fat_g": saturated_fat_g,
        "sugars_g": sugars_g,
        "fiber_g": fiber_g,
        "sodium_mg": sodium_mg,
        "chef_tip": chef_tip,
        "ingredients": ingredients,
        "steps": steps,
    }


def format_bright_recipe_message(
    recipe: dict,
    airfryers: list[dict],
    source_url: str = "",
    show_airfryer: bool = False,
    lang: str = "uk",
) -> str:
    safe_title = _strip_md_for_plain(recipe["title"])
    if lang == "en":
        lines = [f"🍽️ *{safe_title}* (*{recipe['servings']}* serv.)"]
        if show_airfryer and airfryers:
            af_names = ", ".join(_strip_md_for_plain(a["model"]) for a in airfryers)
            lines.append(f"🍟 Air Fryer: _{af_names}_")
        if recipe.get("chef_tip"):
            lines.append("")
            lines.append(f"💡 *Chef's tip:* {_strip_md_for_plain(recipe['chef_tip'])}")
        lines.append("")
        lines.append("🛒 *Ingredients:*")
    else:
        lines = [f"🍽️ *{safe_title}* (на *{recipe['servings']}* порц.)"]
        if show_airfryer and airfryers:
            af_names = ", ".join(_strip_md_for_plain(a["model"]) for a in airfryers)
            lines.append(f"🍟 Аерогриль: _{af_names}_")
        if recipe.get("chef_tip"):
            lines.append("")
            lines.append(f"💡 *Порада від шефа:* {_strip_md_for_plain(recipe['chef_tip'])}")
        lines.append("")
        lines.append("🛒 *Інгредієнти:*")

    for ing in recipe["ingredients"]:
        ing_name = _strip_md_for_plain(ing["name"])
        amt = ing.get("amount")
        unit = _strip_md_for_plain(ing.get("unit") or "")
        if amt is not None and amt != "":
            qty = f" — *{amt} {unit}".strip() + "*"
        elif unit:
            qty = f" — _{unit}_"
        else:
            qty = ""
        lines.append(f"• {ing_name}{qty}")

    if recipe["steps"]:
        lines.append("")
        lines.append("👨‍🍳 *Preparation:*" if lang == "en" else "👨‍🍳 *Приготування:*")
        for idx, step in enumerate(recipe["steps"], 1):
            clean_step = _strip_md_for_plain(step)
            lines.append(f"{idx}. {clean_step}")

    lines.append("")
    if lang == "en":
        lines.append(
            f"🔥 *Nutrition per serving:* *{recipe['kcal_per_serving']} kcal* (~{recipe['grams_per_serving']} g) "
            f"(🥩 P: *{recipe['protein_g']} g*, 🧈 F: *{recipe['fat_g']} g*, 🌾 C: *{recipe['carbs_g']} g*)"
        )
        lines.append(
            f"⚖️ *Nutrition per 100 g:* *{recipe.get('kcal_per_100g', 0)} kcal* "
            f"(🥩 P: *{recipe.get('protein_per_100g', 0)} g*, 🧈 F: *{recipe.get('fat_per_100g', 0)} g*, 🌾 C: *{recipe.get('carbs_per_100g', 0)} g*)"
        )
        if source_url:
            lines.append("")
            lines.append(f"🔗 Source: {source_url}")
    else:
        lines.append(
            f"🔥 *КБЖВ на порцію:* *{recipe['kcal_per_serving']} ккал* (~{recipe['grams_per_serving']} г) "
            f"(🥩 Б: *{recipe['protein_g']} г*, 🧈 Ж: *{recipe['fat_g']} г*, 🌾 В: *{recipe['carbs_g']} г*)"
        )
        lines.append(
            f"⚖️ *КБЖВ на 100 г:* *{recipe.get('kcal_per_100g', 0)} ккал* "
            f"(🥩 Б: *{recipe.get('protein_per_100g', 0)} г*, 🧈 Ж: *{recipe.get('fat_per_100g', 0)} г*, 🌾 В: *{recipe.get('carbs_per_100g', 0)} г*)"
        )
        if source_url:
            lines.append("")
            lines.append(f"🔗 Джерело: {source_url}")

    return "\n".join(lines)


async def generate_recipe_payload(query_text: str, user_id: int) -> tuple[dict, str, str]:
    lang = get_user_lang(user_id)
    source_url = ""
    link_meta = None
    if query_text.startswith("http://") or query_text.startswith("https://"):
        source_url = query_text.strip()
        link_meta = await fetch_link_context(source_url)

    airfryers = db_get_airfryers(user_id)

    context_block = f"User request: {query_text}"
    if link_meta:
        context_block += (
            f"\nLink: {source_url}"
            f"\nTitle/caption: {link_meta.get('title', '')}"
            f"\nAuthor: {link_meta.get('author', '')}"
            f"\nPage description: {link_meta.get('description', '')}"
        )

    target_lang_rule = (
        "Fill ALL text fields (title, chef_tip, ingredient names, units, steps) in natural English."
        if lang == "en"
        else "Усі текстові поля (title, chef_tip, назви інгредієнтів, одиниці виміру, кроки) заповни природною українською мовою."
    )

    prompt = (
        f"{context_block}\n"
        "Return ONLY valid JSON (no extra text before or after JSON) with the following structure:\n"
        "{\n"
        '  "title": "Exact dish name",\n'
        '  "chef_tip": "Short practical tip from the chef",\n'
        '  "servings": 2,\n'
        '  "kcal_per_serving": 320,\n'
        '  "protein_g": 22.5,\n'
        '  "fat_g": 12.0,\n'
        '  "carbs_g": 28.0,\n'
        '  "grams_per_serving": 250,\n'
        '  "kcal_per_100g": 128,\n'
        '  "protein_per_100g": 9.0,\n'
        '  "fat_per_100g": 4.8,\n'
        '  "carbs_per_100g": 11.2,\n'
        '  "saturated_fat_g": 3.1,\n'
        '  "sugars_g": 4.0,\n'
        '  "fiber_g": 3.5,\n'
        '  "sodium_mg": 520,\n'
        '  "ingredients": [\n'
        '    {"name": "Ingredient name", "amount": 200, "unit": "g"}\n'
        '  ],\n'
        '  "steps": ["Step 1", "Step 2"]\n'
        "}\n"
        f"Rules: if the link title or description specifies a particular dish, generate the authentic recipe for THAT exact dish. {target_lang_rule}"
    )

    raw_response = await asyncio.to_thread(generate_with_fallback, prompt, bool(source_url))
    fallback_title = (link_meta.get("title") if link_meta else "") or ("Recipe" if lang == "en" else "Рецепт за запитом")
    recipe_dict = parse_structured_recipe_json(raw_response, fallback_title)
    formatted_msg = format_bright_recipe_message(recipe_dict, airfryers, source_url=source_url, show_airfryer=False, lang=lang)
    return recipe_dict, formatted_msg, source_url


async def adapt_recipe_for_airfryer(recipe: dict, airfryer_models: list[str], lang: str = "uk") -> dict:
    if lang == "en":
        af_str = ", ".join(airfryer_models) if airfryer_models else "an air fryer"
        prompt = (
            f"Adapt this recipe for {af_str}. Return ONLY valid JSON in the exact same schema, "
            f"specifying exact air fryer temperature (°C) and cooking time in the steps, in English:\n{json.dumps(recipe, ensure_ascii=False)}"
        )
        raw = await asyncio.to_thread(generate_with_fallback, prompt, False)
        adapted = parse_structured_recipe_json(raw, f"{recipe['title']} (Air Fryer)")
        if "air fryer" not in adapted["title"].lower():
            adapted["title"] = f"{adapted['title']} (Air Fryer)"
        return adapted

    af_str = ", ".join(airfryer_models) if airfryer_models else "аерогриль (мультипіч)"
    prompt = (
        f"Адаптуй цей рецепт під {af_str}. Поверни ВИКЛЮЧНО валідний JSON у тій самій структурі, що й вхідний рецепт, "
        f"із зазначенням температури та часу приготування в аерогрилі в кроках українською мовою:\n{json.dumps(recipe, ensure_ascii=False)}"
    )
    raw = await asyncio.to_thread(generate_with_fallback, prompt, False)
    adapted = parse_structured_recipe_json(raw, f"{recipe['title']} в аерогрилі")
    if "аерогриль" not in adapted["title"].lower() and "мультипіч" not in adapted["title"].lower():
        adapted["title"] = f"{adapted['title']} в аерогрилі"
    return adapted


def _load_webapp_html() -> str:
    if WEBAPP_HTML_FILE.exists():
        return WEBAPP_HTML_FILE.read_text(encoding="utf-8")
    raise RuntimeError(f"webapp_index.html not found at {WEBAPP_HTML_FILE}")


def get_verified_user_from_request(request: web.Request) -> dict | None:
    init_data = request.headers.get("X-Telegram-Init-Data", "").strip()
    return verify_and_extract_tg_user(init_data, TOKEN)


async def webapp_index(request: web.Request) -> web.Response:
    html = _load_webapp_html()
    return web.Response(
        text=html,
        content_type="text/html",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
        },
    )


async def api_recipe_token(request: web.Request) -> web.Response:
    tg_user = get_verified_user_from_request(request)
    if not tg_user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    user_id = int(tg_user["id"])
    token = request.match_info.get("token", "")
    entry = get_recipe_token(token, user_id=user_id)
    if not entry:
        return web.json_response({"error": "Recipe not found"}, status=404)
    r = entry["recipe"]
    return web.json_response({
        "recipe": {
            "id": f"tok_{token}",
            "title": r["title"],
            "collectionId": 0,
            "baseServings": int(r.get("servings") or 2),
            "kcalPerServing": r.get("kcal_per_serving") or 0,
            "proteinG": r.get("protein_g") or 0,
            "fatG": r.get("fat_g") or 0,
            "carbsG": r.get("carbs_g") or 0,
            "gramsPerServing": r.get("grams_per_serving") or 250,
            "kcalPer100g": r.get("kcal_per_100g") or 0,
            "proteinPer100g": r.get("protein_per_100g") or 0,
            "fatPer100g": r.get("fat_per_100g") or 0,
            "carbsPer100g": r.get("carbs_per_100g") or 0,
            "saturatedFatG": r.get("saturated_fat_g") or 0,
            "sugarsG": r.get("sugars_g") or 0,
            "fiberG": r.get("fiber_g") or 0,
            "sodiumMg": r.get("sodium_mg") or 0,
            "chefTip": r.get("chef_tip") or "",
            "steps": r.get("steps") or [],
            "ingredients": r.get("ingredients") or [],
        }
    })


async def api_me(request: web.Request) -> web.Response:
    tg_user = get_verified_user_from_request(request)
    if not tg_user:
        return web.json_response({"error": "Invalid Telegram initData signature"}, status=401)

    user_id = int(tg_user["id"])
    week_str = datetime.now().strftime("%Y-%W")
    now_dt = datetime.now()

    conn = _connect_db()
    cursor = conn.cursor()

    cursor.execute("SELECT name, city, theme, auto_season, lang FROM user_profiles WHERE user_id = ?", (user_id,))
    prow = cursor.fetchone()
    if prow:
        theme = prow[2] if prow[2] in ALLOWED_THEMES else "terracotta"
        lang = prow[4] if prow[4] in ALLOWED_LANGS else "uk"
        profile = {"name": prow[0] or "", "city": prow[1] or "", "theme": theme, "auto_season": bool(prow[3]), "lang": lang}
    else:
        profile = {"name": "", "city": "", "theme": "terracotta", "auto_season": False, "lang": "uk"}
        lang = "uk"

    is_prem = bool(user_id == ADMIN_ID and ADMIN_ID != 0)
    expires_at = "Безстроково (Admin)" if (is_prem and lang != "en") else ("Unlimited (Admin)" if is_prem else "")
    if not is_prem:
        cursor.execute("SELECT expires_at, is_active FROM user_subscriptions WHERE user_id = ?", (user_id,))
        srow = cursor.fetchone()
        if srow and srow[1] and srow[0]:
            try:
                exp_dt = datetime.strptime(srow[0], "%Y-%m-%d %H:%M:%S")
                if now_dt < exp_dt:
                    is_prem = True
                    expires_at = srow[0]
            except Exception:
                pass

    cursor.execute("SELECT count FROM recipe_usage WHERE user_id = ? AND week_str = ?", (user_id, week_str))
    urow = cursor.fetchone()
    weekly_used = urow[0] if urow else 0

    cursor.execute("SELECT rowid, title, url, collection_id, recipe_data FROM favorites WHERE user_id = ? ORDER BY rowid DESC", (user_id,))
    frows = cursor.fetchall()

    cursor.execute("SELECT id, name FROM user_collections WHERE user_id = ? ORDER BY id ASC", (user_id,))
    cols = [{"id": r[0], "name": r[1]} for r in cursor.fetchall()]

    cursor.execute("SELECT id, airfryer_model FROM user_appliances WHERE user_id = ?", (user_id,))
    afs = [{"id": r[0], "model": r[1]} for r in cursor.fetchall()]

    conn.close()

    saved_recipes = []
    for row in frows:
        parsed_data = {}
        if row[4]:
            try:
                parsed_data = json.loads(row[4])
            except Exception:
                pass
        if isinstance(parsed_data.get("ingredients"), list) and parsed_data["ingredients"]:
            saved_recipes.append({
                "id": f"fav_{row[0]}",
                "title": row[1],
                "collectionId": row[3] or 0,
                "baseServings": int(parsed_data.get("servings") or 2),
                "kcalPerServing": parsed_data.get("kcal_per_serving") or 0,
                "proteinG": parsed_data.get("protein_g") or 0,
                "fatG": parsed_data.get("fat_g") or 0,
                "carbsG": parsed_data.get("carbs_g") or 0,
                "gramsPerServing": parsed_data.get("grams_per_serving") or 250,
                "kcalPer100g": parsed_data.get("kcal_per_100g") or 0,
                "proteinPer100g": parsed_data.get("protein_per_100g") or 0,
                "fatPer100g": parsed_data.get("fat_per_100g") or 0,
                "carbsPer100g": parsed_data.get("carbs_per_100g") or 0,
                "saturatedFatG": parsed_data.get("saturated_fat_g") or 0,
                "sugarsG": parsed_data.get("sugars_g") or 0,
                "fiberG": parsed_data.get("fiber_g") or 0,
                "sodiumMg": parsed_data.get("sodium_mg") or 0,
                "chefTip": parsed_data.get("chef_tip") or "",
                "steps": parsed_data.get("steps") or [],
                "ingredients": parsed_data["ingredients"],
            })

    return web.json_response(
        {
            "user_id": user_id,
            "name": profile["name"] or tg_user.get("first_name", ""),
            "city": profile["city"],
            "lang": lang,
            "theme": profile["theme"],
            "auto_season": profile["auto_season"],
            "is_premium": is_prem,
            "expires_at": expires_at if is_prem else "",
            "weekly_used": weekly_used,
            "favorites_count": len(frows),
            "collections_count": len(cols),
            "collections": cols,
            "airfryers_count": len(afs),
            "airfryers": afs,
            "saved_recipes": saved_recipes,
        },
        headers={"Cache-Control": "no-store"},
    )


async def api_language(request: web.Request) -> web.Response:
    tg_user = get_verified_user_from_request(request)
    if not tg_user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    user_id = int(tg_user["id"])
    body = await request.json()
    new_lang = set_user_lang(user_id, str(body.get("lang", "uk")).strip().lower())
    is_prem = is_user_premium(user_id)
    try:
        await bot.send_message(
            chat_id=user_id,
            text=tr(new_lang, "lang_updated"),
            parse_mode="Markdown",
            reply_markup=get_main_keyboard(is_prem=is_prem, lang=new_lang),
        )
    except Exception as e:
        logging.warning("Не вдалося оновити клавіатуру після зміни мови в Mini App: %s", e)
    return web.json_response({"ok": True, "lang": new_lang})


async def api_generate_recipe(request: web.Request) -> web.Response:
    tg_user = get_verified_user_from_request(request)
    if not tg_user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    user_id = int(tg_user["id"])
    lang = get_user_lang(user_id)
    body = await request.json()
    query_text = str(body.get("query") or "").strip()
    if not query_text:
        return web.json_response({"error": "Enter a dish name or link" if lang == "en" else "Вкажіть назву страви або посилання"}, status=400)
    if not check_and_increment_recipe_limit(user_id):
        return web.json_response(
            {"error": "Weekly limit (10 recipes) reached. Premium required." if lang == "en" else "Вичерпано тижневий ліміт (10 рецептів). Потрібен Преміум."},
            status=403,
        )
    try:
        recipe_dict, _, source_url = await generate_recipe_payload(query_text, user_id)
        fav_id = db_add_favorite(
            user_id=user_id,
            title=recipe_dict["title"],
            url=source_url,
            collection_id=0,
            recipe_data=json.dumps(recipe_dict, ensure_ascii=False),
        )
        token = f"{user_id}_{abs(hash(recipe_dict['title'] + str(asyncio.get_event_loop().time()))) % 100000000}"
        save_recipe_token(token, recipe_dict, source_url=source_url, user_id=user_id)
        rec_id = f"fav_{fav_id}" if fav_id else f"tok_{token}"
        return web.json_response({
            "recipe": {
                "id": rec_id,
                "title": recipe_dict["title"],
                "collectionId": 0,
                "baseServings": int(recipe_dict.get("servings") or 2),
                "kcalPerServing": recipe_dict.get("kcal_per_serving") or 0,
                "proteinG": recipe_dict.get("protein_g") or 0,
                "fatG": recipe_dict.get("fat_g") or 0,
                "carbsG": recipe_dict.get("carbs_g") or 0,
                "gramsPerServing": recipe_dict.get("grams_per_serving") or 250,
                "kcalPer100g": recipe_dict.get("kcal_per_100g") or 0,
                "proteinPer100g": recipe_dict.get("protein_per_100g") or 0,
                "fatPer100g": recipe_dict.get("fat_per_100g") or 0,
                "carbsPer100g": recipe_dict.get("carbs_per_100g") or 0,
                "saturatedFatG": recipe_dict.get("saturated_fat_g") or 0,
                "sugarsG": recipe_dict.get("sugars_g") or 0,
                "fiberG": recipe_dict.get("fiber_g") or 0,
                "sodiumMg": recipe_dict.get("sodium_mg") or 0,
                "chefTip": recipe_dict.get("chef_tip") or "",
                "steps": recipe_dict.get("steps") or [],
                "ingredients": recipe_dict.get("ingredients") or [],
            }
        })
    except Exception as e:
        return web.json_response({"error": f"{str(e)[:140]}"}, status=500)


async def api_adapt_airfryer(request: web.Request) -> web.Response:
    tg_user = get_verified_user_from_request(request)
    if not tg_user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    user_id = int(tg_user["id"])
    lang = get_user_lang(user_id)
    body = await request.json()
    rec_in = body.get("recipe") or {}
    if not rec_in:
        return web.json_response({"error": "Missing recipe data"}, status=400)
    try:
        base_dict = {
            "title": rec_in.get("title") or "Recipe",
            "servings": int(rec_in.get("baseServings") or rec_in.get("servings") or 2),
            "chef_tip": rec_in.get("chefTip") or rec_in.get("chef_tip") or "",
            "kcal_per_serving": rec_in.get("kcalPerServing") or rec_in.get("kcal_per_serving") or 320,
            "protein_g": rec_in.get("proteinG") or rec_in.get("protein_g") or 20,
            "fat_g": rec_in.get("fatG") or rec_in.get("fat_g") or 12,
            "carbs_g": rec_in.get("carbsG") or rec_in.get("carbs_g") or 25,
            "grams_per_serving": rec_in.get("gramsPerServing") or rec_in.get("grams_per_serving") or 250,
            "kcal_per_100g": rec_in.get("kcalPer100g") or rec_in.get("kcal_per_100g") or 128,
            "protein_per_100g": rec_in.get("proteinPer100g") or rec_in.get("protein_per_100g") or 8,
            "fat_per_100g": rec_in.get("fatPer100g") or rec_in.get("fat_per_100g") or 5,
            "carbs_per_100g": rec_in.get("carbsPer100g") or rec_in.get("carbs_per_100g") or 10,
            "ingredients": rec_in.get("ingredients") or [],
            "steps": rec_in.get("steps") or [],
        }
        afs = [a["model"] for a in db_get_airfryers(user_id)]
        adapted = await adapt_recipe_for_airfryer(base_dict, afs, lang=lang)
        token = f"{user_id}_{abs(hash(adapted['title'] + str(asyncio.get_event_loop().time()))) % 100000000}"
        save_recipe_token(token, adapted, source_url="", user_id=user_id)
        return web.json_response({
            "recipe": {
                "id": f"tok_{token}",
                "title": adapted["title"],
                "collectionId": 0,
                "isAirfryer": True,
                "baseServings": int(adapted.get("servings") or 2),
                "kcalPerServing": adapted.get("kcal_per_serving") or 0,
                "proteinG": adapted.get("protein_g") or 0,
                "fatG": adapted.get("fat_g") or 0,
                "carbsG": adapted.get("carbs_g") or 0,
                "gramsPerServing": adapted.get("grams_per_serving") or 250,
                "kcalPer100g": adapted.get("kcal_per_100g") or 0,
                "proteinPer100g": adapted.get("protein_per_100g") or 0,
                "fatPer100g": adapted.get("fat_per_100g") or 0,
                "carbsPer100g": adapted.get("carbs_per_100g") or 0,
                "chefTip": adapted.get("chef_tip") or "",
                "steps": adapted.get("steps") or [],
                "ingredients": adapted.get("ingredients") or [],
            }
        })
    except Exception as e:
        return web.json_response({"error": f"{str(e)[:140]}"}, status=500)


async def api_shopping_list(request: web.Request) -> web.Response:
    tg_user = get_verified_user_from_request(request)
    if not tg_user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    user_id = int(tg_user["id"])
    lang = get_user_lang(user_id)
    body = await request.json()
    title = _strip_md_for_plain(body.get("title", "Recipe"))
    servings = body.get("servings", 2)
    items = body.get("items") or []
    text = format_shopping_list_with_stores(user_id, title, servings, items, lang=lang)
    await bot.send_message(chat_id=user_id, text=text, parse_mode="Markdown")
    return web.json_response({"ok": True})


async def api_open_in_chat(request: web.Request) -> web.Response:
    tg_user = get_verified_user_from_request(request)
    if not tg_user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    user_id = int(tg_user["id"])
    lang = get_user_lang(user_id)
    body = await request.json()
    rec_raw = body.get("recipe") or {}
    if not rec_raw or not rec_raw.get("title"):
        return web.json_response({"error": "Missing recipe data"}, status=400)
    norm = parse_structured_recipe_json(json.dumps(rec_raw, ensure_ascii=False), rec_raw.get("title"))
    token = f"{user_id}_{abs(hash(norm['title'] + str(asyncio.get_event_loop().time()))) % 100000000}"
    save_recipe_token(token, norm, source_url="", user_id=user_id)
    is_af = any(k in norm["title"].lower() for k in ("аерогриль", "мультипіч", "air fryer"))
    msg = format_bright_recipe_message(norm, db_get_airfryers(user_id), source_url="", show_airfryer=is_af, lang=lang)
    kb = build_recipe_action_keyboard(token, source_url="", lang=lang)
    await bot.send_message(chat_id=user_id, text=msg[:4090], parse_mode="Markdown", reply_markup=kb)
    return web.json_response({"ok": True})


async def api_theme(request: web.Request) -> web.Response:
    tg_user = get_verified_user_from_request(request)
    if not tg_user:
        return web.json_response({"error": "Unauthorized"}, status=401)

    user_id = int(tg_user["id"])
    body = await request.json()
    theme = str(body.get("theme", "terracotta")).strip()
    auto_season = bool(body.get("auto_season", False))
    set_user_theme_prefs(user_id, theme, auto_season)
    return web.json_response({"ok": True, "theme": theme, "auto_season": auto_season})


async def api_collections(request: web.Request) -> web.Response:
    tg_user = get_verified_user_from_request(request)
    if not tg_user:
        return web.json_response({"error": "Unauthorized"}, status=401)

    user_id = int(tg_user["id"])
    lang = get_user_lang(user_id)
    body = await request.json()
    name = str(body.get("name", "")).strip()
    if not name:
        return web.json_response({"error": "Enter collection name" if lang == "en" else "Вкажіть назву колекції"}, status=400)
    col_id = db_add_collection(user_id, name)
    if not col_id:
        return web.json_response({"error": tr(lang, "col_create_err")}, status=400)
    return web.json_response({"id": col_id, "name": name})


async def api_add_airfryer(request: web.Request) -> web.Response:
    tg_user = get_verified_user_from_request(request)
    if not tg_user:
        return web.json_response({"error": "Unauthorized"}, status=401)

    user_id = int(tg_user["id"])
    lang = get_user_lang(user_id)
    if not is_user_premium(user_id):
        return web.json_response({"error": tr(lang, "af_need_prem")}, status=403)

    body = await request.json()
    model = str(body.get("model", "")).strip()
    if not model:
        return web.json_response({"error": "Enter model name" if lang == "en" else "Вкажіть модель аерогриля"}, status=400)

    af_id = db_add_airfryer(user_id, model)
    return web.json_response({"id": af_id, "model": model})


@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    is_prem = is_user_premium(user_id)
    profile = get_user_profile(user_id)
    lang = profile["lang"]
    if not profile["name"] and message.from_user.first_name:
        set_user_name(user_id, message.from_user.first_name)

    await message.answer(
        tr(
            lang,
            "start_msg",
            user_id=user_id,
            status=tr(lang, "status_prem") if is_prem else tr(lang, "status_free"),
        ),
        parse_mode="Markdown",
        reply_markup=get_main_keyboard(is_prem=is_prem, lang=lang),
    )


@dp.callback_query(F.data == "cancel_any_input")
async def cb_cancel_any_input(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    clear_all_waiting_states(user_id)
    is_prem = is_user_premium(user_id)
    lang = get_user_lang(user_id)
    await callback.message.answer(
        tr(lang, "action_cancelled"),
        reply_markup=get_main_keyboard(is_prem=is_prem, lang=lang),
    )
    await callback.answer()


@dp.message(F.text.in_(ALL_LANG_BUTTONS))
async def handle_language_menu(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    lang = get_user_lang(user_id)
    builder = InlineKeyboardBuilder()
    builder.button(
        text=("✅ 🇺🇦 Українська" if lang == "uk" else "🇺🇦 Українська"),
        callback_data="set_lang:uk",
    )
    builder.button(
        text=("✅ 🇬🇧 English" if lang == "en" else "🇬🇧 English"),
        callback_data="set_lang:en",
    )
    builder.adjust(2)
    await message.answer(
        tr(lang, "lang_choose"),
        parse_mode="Markdown",
        reply_markup=builder.as_markup(),
    )


@dp.callback_query(F.data.startswith("set_lang:"))
async def cb_set_language(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    chosen = callback.data.split(":", 1)[1].strip().lower()
    new_lang = set_user_lang(user_id, chosen)
    is_prem = is_user_premium(user_id)
    await callback.message.answer(
        tr(new_lang, "lang_updated"),
        parse_mode="Markdown",
        reply_markup=get_main_keyboard(is_prem=is_prem, lang=new_lang),
    )
    await callback.answer("OK")


@dp.callback_query(F.data.startswith("rec_save:"))
async def cb_recipe_save(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    lang = get_user_lang(user_id)
    token = callback.data.split(":", 1)[1]
    entry = get_recipe_token(token, user_id=user_id, fallback_msg_text=callback.message.text or "")
    if not entry:
        await callback.answer(tr(lang, "rec_not_found"), show_alert=True)
        return
    recipe = entry["recipe"]
    fav_id = db_add_favorite(
        user_id=user_id,
        title=recipe["title"],
        url=entry.get("url", ""),
        collection_id=0,
        recipe_data=json.dumps(recipe, ensure_ascii=False),
    )
    cols = db_get_collections(user_id)
    clean_title = _strip_md_for_plain(recipe["title"])
    if cols and fav_id:
        builder = InlineKeyboardBuilder()
        builder.button(text=tr(lang, "general_favs"), callback_data=f"move_fav_to:{fav_id}:0:0")
        for c in cols:
            builder.button(text=f"📁 {c['name']}", callback_data=f"move_fav_to:{fav_id}:{c['id']}:0")
        builder.adjust(1)
        await callback.message.answer(
            tr(lang, "rec_choose_col", title=clean_title),
            parse_mode="Markdown",
            reply_markup=builder.as_markup(),
        )
    else:
        await callback.message.answer(tr(lang, "rec_saved_msg", title=clean_title), parse_mode="Markdown")
    await callback.answer(tr(lang, "rec_saved_toast"))


@dp.callback_query(F.data.startswith("rec_shop:"))
async def cb_recipe_shopping_list(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    lang = get_user_lang(user_id)
    token = callback.data.split(":", 1)[1]
    entry = get_recipe_token(token, user_id=user_id, fallback_msg_text=callback.message.text or "")
    if not entry:
        await callback.answer(tr(lang, "rec_not_found"), show_alert=True)
        return
    recipe = entry["recipe"]
    items = []
    for ing in recipe.get("ingredients") or []:
        name = _strip_md_for_plain(ing.get("name", ""))
        amt = ing.get("amount")
        unit = _strip_md_for_plain(ing.get("unit", ""))
        qty = f" — {amt} {unit}".strip() if amt is not None and amt != "" else ""
        items.append(f"{name}{qty}")
    msg_out = format_shopping_list_with_stores(
        user_id=user_id,
        title=recipe["title"],
        servings=recipe["servings"],
        items=items,
        lang=lang,
    )
    await callback.message.answer(msg_out, parse_mode="Markdown")
    await callback.answer()


@dp.callback_query(F.data.startswith("rec_af:"))
async def cb_recipe_airfryer(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    lang = get_user_lang(user_id)
    token = callback.data.split(":", 1)[1]
    entry = get_recipe_token(token, user_id=user_id, fallback_msg_text=callback.message.text or "")
    if not entry:
        await callback.answer(tr(lang, "rec_not_found"), show_alert=True)
        return
    wait_msg = await callback.message.answer(tr(lang, "af_adapting"))
    try:
        afs = [a["model"] for a in db_get_airfryers(user_id)]
        adapted = await adapt_recipe_for_airfryer(entry["recipe"], afs, lang=lang)
        new_token = f"{user_id}_{abs(hash(adapted['title'] + str(asyncio.get_event_loop().time()))) % 100000000}"
        save_recipe_token(new_token, adapted, source_url=entry.get("url", ""), user_id=user_id)
        msg = format_bright_recipe_message(
            adapted,
            db_get_airfryers(user_id),
            source_url=entry.get("url", ""),
            show_airfryer=True,
            lang=lang,
        )
        kb = build_recipe_action_keyboard(new_token, source_url=entry.get("url", ""), lang=lang)
        try:
            await wait_msg.edit_text(msg[:4090], parse_mode="Markdown", reply_markup=kb)
        except Exception:
            await wait_msg.edit_text(_strip_md_for_plain(msg)[:4090], reply_markup=kb)
    except Exception as e:
        await wait_msg.edit_text(tr(lang, "af_err", err=str(e)[:150]))
    await callback.answer()


@dp.callback_query(F.data.startswith("show_col:"))
async def cb_show_collection(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    lang = get_user_lang(user_id)
    try:
        col_id = int(callback.data.split(":", 1)[1])
    except Exception:
        col_id = 0
    text, markup = build_favorites_message(user_id, col_id, lang=lang)
    try:
        await callback.message.edit_text(text, parse_mode="Markdown", reply_markup=markup)
    except Exception:
        await callback.message.answer(text, parse_mode="Markdown", reply_markup=markup)
    await callback.answer()


@dp.callback_query(F.data.startswith("move_fav_menu:"))
async def cb_move_fav_menu(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    lang = get_user_lang(user_id)
    parts = callback.data.split(":")
    fav_id = int(parts[1])
    back_col_id = int(parts[2]) if len(parts) > 2 else 0
    cols = db_get_collections(user_id)
    builder = InlineKeyboardBuilder()
    builder.button(text=tr(lang, "general_favs"), callback_data=f"move_fav_to:{fav_id}:0:{back_col_id}")
    for c in cols:
        builder.button(text=f"📁 {c['name']}", callback_data=f"move_fav_to:{fav_id}:{c['id']}:{back_col_id}")
    builder.button(text=tr(lang, "back_btn"), callback_data=f"show_col:{back_col_id}")
    builder.adjust(1)
    await callback.message.edit_text(tr(lang, "move_col_prompt"), reply_markup=builder.as_markup())
    await callback.answer()


@dp.callback_query(F.data.startswith("move_fav_to:"))
async def cb_move_fav_to(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    lang = get_user_lang(user_id)
    parts = callback.data.split(":")
    fav_id = int(parts[1])
    target_col_id = int(parts[2])
    back_col_id = int(parts[3]) if len(parts) > 3 else 0
    db_move_favorite(user_id, fav_id, target_col_id)
    text, markup = build_favorites_message(user_id, back_col_id, lang=lang)
    await callback.message.edit_text(text, parse_mode="Markdown", reply_markup=markup)
    await callback.answer(tr(lang, "moved_toast"))


@dp.callback_query(F.data.startswith("del_fav:"))
async def cb_delete_favorite(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    lang = get_user_lang(user_id)
    parts = callback.data.split(":")
    fav_id = int(parts[1])
    col_id = int(parts[2]) if len(parts) > 2 else 0
    db_delete_favorite(user_id, fav_id)
    text, markup = build_favorites_message(user_id, col_id, lang=lang)
    await callback.message.edit_text(text, parse_mode="Markdown", reply_markup=markup)
    await callback.answer(tr(lang, "deleted_toast"))


@dp.callback_query(F.data.startswith("open_fav:"))
async def cb_open_favorite(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    lang = get_user_lang(user_id)
    fav_id = int(callback.data.split(":", 1)[1])
    favs = db_get_favorites(user_id)
    found = next((f for f in favs if f["id"] == fav_id), None)
    if not found or not found.get("data"):
        await callback.answer(tr(lang, "fav_no_details"), show_alert=True)
        return
    airfryers = db_get_airfryers(user_id)
    token = f"{user_id}_{fav_id}"
    save_recipe_token(token, found["data"], source_url=found.get("url", ""), user_id=user_id)
    is_af_rec = any(k in str(found["data"].get("title", "")).lower() for k in ("аерогриль", "мультипіч", "air fryer"))
    msg = format_bright_recipe_message(found["data"], airfryers, source_url=found.get("url", ""), show_airfryer=is_af_rec, lang=lang)
    kb = build_recipe_action_keyboard(token, source_url=found.get("url", ""), lang=lang)
    try:
        await callback.message.answer(msg[:4090], parse_mode="Markdown", reply_markup=kb)
    except Exception:
        await callback.message.answer(_strip_md_for_plain(msg)[:4090], reply_markup=kb)
    await callback.answer()


@dp.message(F.text.in_(ALL_PREM_BUTTONS))
async def handle_premium_menu(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    lang = get_user_lang(user_id)
    if is_user_premium(user_id):
        exp = get_premium_expires_at(user_id, lang=lang)
        await message.answer(
            tr(lang, "prem_active_msg", user_id=user_id, exp=exp),
            parse_mode="Markdown",
            reply_markup=get_main_keyboard(is_prem=True, lang=lang),
        )
        return

    builder = InlineKeyboardBuilder()
    builder.button(text=tr(lang, "prem_buy_year_btn"), callback_data="buy_premium_stars_year")
    builder.button(text=tr(lang, "prem_buy_month_btn"), callback_data="buy_premium_stars")
    builder.adjust(1)
    await message.answer(
        tr(lang, "prem_offer_msg", user_id=user_id),
        parse_mode="Markdown",
        reply_markup=builder.as_markup(),
    )


@dp.callback_query(F.data == "buy_premium_stars")
async def cb_buy_premium_stars(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    lang = get_user_lang(user_id)
    await bot.send_invoice(
        chat_id=callback.message.chat.id,
        title=tr(lang, "inv_month_title"),
        description=tr(lang, "inv_month_desc", user_id=user_id),
        payload=f"premium_30d:{user_id}",
        currency="XTR",
        prices=[LabeledPrice(label=tr(lang, "inv_month_label"), amount=150)],
    )
    await callback.answer()


@dp.callback_query(F.data == "buy_premium_stars_year")
async def cb_buy_premium_stars_year(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    lang = get_user_lang(user_id)
    await bot.send_invoice(
        chat_id=callback.message.chat.id,
        title=tr(lang, "inv_year_title"),
        description=tr(lang, "inv_year_desc", user_id=user_id),
        payload=f"premium_365d:{user_id}",
        currency="XTR",
        prices=[LabeledPrice(label=tr(lang, "inv_year_label"), amount=1299)],
    )
    await callback.answer()


@dp.pre_checkout_query()
async def process_pre_checkout(pre_checkout_query: PreCheckoutQuery):
    user_id = pre_checkout_query.from_user.id
    lang = get_user_lang(user_id)
    payload = pre_checkout_query.invoice_payload or ""
    allowed_payloads = {f"premium_30d:{user_id}", f"premium_365d:{user_id}"}
    if payload not in allowed_payloads:
        await bot.answer_pre_checkout_query(
            pre_checkout_query.id,
            ok=False,
            error_message=tr(lang, "pay_mismatch"),
        )
        return
    await bot.answer_pre_checkout_query(pre_checkout_query.id, ok=True)


@dp.message(F.successful_payment)
async def process_successful_payment(message: types.Message):
    payment = message.successful_payment
    payer_id = message.from_user.id
    lang = get_user_lang(payer_id)
    payload = payment.invoice_payload or ""
    if payload == f"premium_30d:{payer_id}":
        days_count = 30
        success_key = "pay_success_month"
    elif payload == f"premium_365d:{payer_id}":
        days_count = 365
        success_key = "pay_success_year"
    else:
        logging.warning("Невідповідність payload при оплаті: payer=%s payload=%s", payer_id, payload)
        return

    activated = activate_user_premium(
        user_id=payer_id,
        days=days_count,
        charge_id=payment.telegram_payment_charge_id,
        amount=payment.total_amount,
        currency=payment.currency,
    )
    if activated:
        await message.answer(
            tr(lang, success_key, user_id=payer_id),
            parse_mode="Markdown",
            reply_markup=get_main_keyboard(is_prem=True, lang=lang),
        )


@dp.message(F.text.in_(ALL_FAV_BUTTONS))
async def handle_favorites(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    lang = get_user_lang(user_id)
    text, markup = build_favorites_message(user_id, 0, lang=lang)
    await message.answer(text, parse_mode="Markdown", reply_markup=markup)


@dp.message(F.text.in_(ALL_COL_BUTTONS))
async def handle_collections(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    lang = get_user_lang(user_id)
    cols = db_get_collections(user_id)
    builder = InlineKeyboardBuilder()
    builder.button(text=tr(lang, "general_favs"), callback_data="show_col:0")
    for c in cols:
        builder.button(text=f"📁 {c['name']}", callback_data=f"show_col:{c['id']}")
    builder.button(text=tr(lang, "new_col_btn"), callback_data="new_collection_prompt")
    builder.adjust(1)
    await message.answer(tr(lang, "your_cols"), parse_mode="Markdown", reply_markup=builder.as_markup())


@dp.callback_query(F.data == "new_collection_prompt")
async def cb_new_collection_prompt(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    lang = get_user_lang(user_id)
    cols = db_get_collections(user_id)
    if not is_user_premium(user_id) and len(cols) >= 3:
        await callback.answer(tr(lang, "col_limit_alert"), show_alert=True)
        return
    clear_all_waiting_states(user_id)
    WAITING_FOR_COLLECTION_NAME.add(user_id)
    await callback.message.answer(
        tr(lang, "col_enter_name"),
        reply_markup=get_cancel_keyboard(lang=lang),
    )
    await callback.answer()


@dp.message(F.text.in_(ALL_AF_BUTTONS))
async def handle_airfryers(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    lang = get_user_lang(user_id)
    if not is_user_premium(user_id):
        await message.answer(
            tr(lang, "af_prem_only"),
            parse_mode="Markdown",
            reply_markup=get_main_keyboard(is_prem=False, lang=lang),
        )
        return
    afs = db_get_airfryers(user_id)
    lines = [tr(lang, "af_list_title")]
    if afs:
        for a in afs:
            lines.append(f"• {_strip_md_for_plain(a['model'])}")
    else:
        lines.append(tr(lang, "af_list_empty"))
    WAITING_FOR_AIRFRYER.add(user_id)
    lines.append(tr(lang, "af_enter_model"))
    await message.answer("\n".join(lines), parse_mode="Markdown", reply_markup=get_cancel_keyboard(lang=lang))


@dp.message(F.text.in_(ALL_PROF_BUTTONS))
async def handle_profile(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    profile = get_user_profile(user_id)
    lang = profile["lang"]
    is_prem = is_user_premium(user_id)
    WAITING_FOR_CITY_UPDATE.add(user_id)
    await message.answer(
        tr(
            lang,
            "prof_msg",
            user_id=user_id,
            name=_strip_md_for_plain(profile["name"]) or "—",
            city=_strip_md_for_plain(profile["city"]) or "—",
            tier=tr(lang, "tier_prem") if is_prem else tr(lang, "tier_free"),
        ),
        parse_mode="Markdown",
        reply_markup=get_cancel_keyboard(lang=lang),
    )


@dp.message(F.text.in_(ALL_HELP_BUTTONS))
async def handle_help(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    is_prem = is_user_premium(user_id)
    lang = get_user_lang(user_id)
    await message.answer(
        tr(lang, "help_text"),
        parse_mode="Markdown",
        reply_markup=get_main_keyboard(is_prem=is_prem, lang=lang),
    )


@dp.message(F.web_app_data)
async def handle_webapp_data(message: types.Message):
    user_id = message.from_user.id
    is_prem = is_user_premium(user_id)
    lang = get_user_lang(user_id)
    try:
        payload = json.loads(message.web_app_data.data or "{}")
    except Exception:
        payload = {}
    if payload.get("action") == "open_recipe_chat":
        rec_raw = payload.get("recipe") or {}
        if rec_raw and rec_raw.get("title"):
            norm = parse_structured_recipe_json(json.dumps(rec_raw, ensure_ascii=False), rec_raw.get("title"))
            token = f"{user_id}_{abs(hash(norm['title'] + str(asyncio.get_event_loop().time()))) % 100000000}"
            save_recipe_token(token, norm, source_url="", user_id=user_id)
            is_af = any(k in norm["title"].lower() for k in ("аерогриль", "мультипіч", "air fryer"))
            msg = format_bright_recipe_message(norm, db_get_airfryers(user_id), source_url="", show_airfryer=is_af, lang=lang)
            kb = build_recipe_action_keyboard(token, source_url="", lang=lang)
            await message.answer(msg[:4090], parse_mode="Markdown", reply_markup=kb)
        return

    if payload.get("action") == "shopping_list":
        title = _strip_md_for_plain(payload.get("title", "Recipe"))
        servings = payload.get("servings", 2)
        items = payload.get("items") or []
        text = format_shopping_list_with_stores(user_id, title, servings, items, lang=lang)
        await message.answer(text, parse_mode="Markdown", reply_markup=get_main_keyboard(is_prem=is_prem, lang=lang))


@dp.message(F.text)
async def handle_text_message(message: types.Message):
    user_id = message.from_user.id
    text = (message.text or "").strip()
    if not text:
        return

    is_prem = is_user_premium(user_id)
    lang = get_user_lang(user_id)

    if text.startswith("http://") or text.startswith("https://"):
        clear_all_waiting_states(user_id)

    if user_id in WAITING_FOR_COLLECTION_NAME:
        WAITING_FOR_COLLECTION_NAME.discard(user_id)
        col_id = db_add_collection(user_id, text)
        if col_id:
            await message.answer(
                tr(lang, "col_created", name=text),
                reply_markup=get_main_keyboard(is_prem=is_prem, lang=lang),
            )
        else:
            await message.answer(
                tr(lang, "col_create_err"),
                reply_markup=get_main_keyboard(is_prem=is_prem, lang=lang),
            )
        return

    if user_id in WAITING_FOR_AIRFRYER:
        WAITING_FOR_AIRFRYER.discard(user_id)
        if not is_prem:
            await message.answer(
                tr(lang, "af_need_prem"),
                reply_markup=get_main_keyboard(is_prem=False, lang=lang),
            )
            return
        db_add_airfryer(user_id, text)
        await message.answer(
            tr(lang, "af_added", model=text),
            reply_markup=get_main_keyboard(is_prem=True, lang=lang),
        )
        return

    if user_id in WAITING_FOR_CITY_UPDATE:
        WAITING_FOR_CITY_UPDATE.discard(user_id)
        set_user_city(user_id, text)
        await message.answer(
            tr(lang, "city_updated", city=text),
            reply_markup=get_main_keyboard(is_prem=is_prem, lang=lang),
        )
        return

    if not check_and_increment_recipe_limit(user_id):
        await message.answer(
            tr(lang, "limit_reached"),
            parse_mode="Markdown",
            reply_markup=get_main_keyboard(is_prem=False, lang=lang),
        )
        return

    facts_pool = CULINARY_FACTS_BY_LANG.get(lang, CULINARY_FACTS_BY_LANG["uk"])
    fact_idx = (user_id + len(text) + int(asyncio.get_event_loop().time())) % len(facts_pool)
    fact_line = facts_pool[fact_idx]
    wait_msg = await message.answer(
        tr(lang, "generating_msg", fact=fact_line),
        parse_mode="Markdown",
    )
    try:
        recipe_dict, formatted_msg, source_url = await generate_recipe_payload(text, user_id)
        LAST_RECIPES_BY_USER[user_id] = recipe_dict
        db_add_favorite(
            user_id=user_id,
            title=recipe_dict["title"],
            url=source_url,
            collection_id=0,
            recipe_data=json.dumps(recipe_dict, ensure_ascii=False),
        )
        token = f"{user_id}_{abs(hash(recipe_dict['title'] + str(asyncio.get_event_loop().time()))) % 100000000}"
        save_recipe_token(token, recipe_dict, source_url=source_url, user_id=user_id)
        kb = build_recipe_action_keyboard(token, source_url=source_url, lang=lang)
        try:
            await wait_msg.edit_text(formatted_msg[:4090], parse_mode="Markdown", reply_markup=kb)
        except Exception as md_err:
            logging.warning("Markdown edit_text fallback: %s", md_err)
            await wait_msg.edit_text(_strip_md_for_plain(formatted_msg)[:4090], reply_markup=kb)
    except Exception as e:
        logging.error("Помилка генерації рецепта: %s", e, exc_info=True)
        err_short = str(e)[:180]
        await wait_msg.edit_text(tr(lang, "gen_err", err=err_short))


async def start_web_server():
    app = web.Application()
    app.router.add_get("/", webapp_index)
    app.router.add_get("/webapp", webapp_index)
    app.router.add_get("/health", lambda request: web.json_response({"ok": True}))
    app.router.add_get("/api/me", api_me)
    app.router.add_get("/api/recipe-token/{token}", api_recipe_token)
    app.router.add_post("/api/language", api_language)
    app.router.add_post("/api/generate-recipe", api_generate_recipe)
    app.router.add_post("/api/adapt-airfryer", api_adapt_airfryer)
    app.router.add_post("/api/shopping-list", api_shopping_list)
    app.router.add_post("/api/open-in-chat", api_open_in_chat)
    app.router.add_post("/api/theme", api_theme)
    app.router.add_post("/api/collections", api_collections)
    app.router.add_post("/api/airfryers", api_add_airfryer)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    logging.info("WebApp сервер запущено на порту %s", PORT)


async def main():
    if WEBAPP_URL and WEBAPP_URL.startswith("https://"):
        try:
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(text="ЇжLab App", web_app=WebAppInfo(url=WEBAPP_URL))
            )
        except Exception as e:
            logging.warning("Не вдалося оновити кнопку меню WebApp: %s", e)

    await start_web_server()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
