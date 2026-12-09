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
    PENDING_RECIPE_BY_TOKEN[token] = {"recipe": recipe, "url": source_url}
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
            (token, int(user_id or 0), json.dumps(recipe, ensure_ascii=False), source_url or "")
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
        return PENDING_RECIPE_BY_TOKEN[token]
    try:
        conn = _connect_db()
        cursor = conn.cursor()
        cursor.execute("SELECT recipe_json, source_url FROM recipe_tokens WHERE token = ?", (token,))
        row = cursor.fetchone()
        if row and row[0]:
            conn.close()
            entry = {"recipe": json.loads(row[0]), "url": row[1] or ""}
            PENDING_RECIPE_BY_TOKEN[token] = entry
            return entry

        parts = token.split("_", 1)
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            uid_part, fav_part = int(parts[0]), int(parts[1])
            cursor.execute(
                "SELECT title, url, recipe_data FROM favorites WHERE user_id = ? AND rowid = ?",
                (uid_part, fav_part)
            )
            frow = cursor.fetchone()
            if frow and frow[2]:
                conn.close()
                entry = {"recipe": json.loads(frow[2]), "url": frow[1] or ""}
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
                (uid_lookup, title_hint)
            )
            trow = cursor.fetchone()
            if trow and trow[1]:
                conn.close()
                entry = {"recipe": json.loads(trow[1]), "url": trow[0] or ""}
                save_recipe_token(token, entry["recipe"], source_url=entry["url"], user_id=uid_lookup)
                return entry
        conn.close()
    except Exception as e:
        logging.warning("Не вдалося прочитати токен рецепта з БД: %s", e)

    parsed_from_msg = _parse_recipe_from_message_text(fallback_msg_text)
    if parsed_from_msg:
        entry = {"recipe": parsed_from_msg, "url": ""}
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
        (user_id, safe_lang)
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
        (user_id, name.strip())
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
        (user_id, city.strip())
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
        (user_id, safe_theme, 1 if auto_season else 0)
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
            (charge_id, user_id, amount, currency, datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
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
        (user_id, new_exp_str)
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
            (user_id, title.strip(), url, collection_id, recipe_data)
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
            (target_collection_id, user_id, fav_id)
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
            (user_id,)
        )
    else:
        cursor.execute(
            "SELECT rowid, title, url, collection_id, recipe_data FROM favorites WHERE user_id = ? AND collection_id = ? ORDER BY rowid DESC",
            (user_id, collection_id)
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
            "data": parsed_data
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
                    title_tag = re.search(r'<title[^>]*>([^<]+)</title>', raw, re.I)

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
            cleaned = cleaned[start:end + 1]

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


WEBAPP_HTML = """<!DOCTYPE html>
<html lang="uk">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>ЇжLab App</title>
  <script src="https://telegram.org/js/telegram-web-app.js"></script>
  <style>
    :root {
      --bg: #f6efe6; --card: #fffaf4; --card-soft: #ede2d4;
      --text: #2a211b; --muted: #6f6257; --accent: #b84a27; --accent-2: #4f6f3a;
      --accent-text: #ffffff; --border: #e2d5c5;
      --hero-grad: linear-gradient(135deg, rgba(184,74,39,0.14), rgba(79,111,58,0.10));
    }
    body[data-theme="terracotta"] {
      --bg: #f6efe6; --card: #fffaf4; --card-soft: #ede2d4;
      --text: #2a211b; --muted: #6f6257; --accent: #b84a27; --accent-2: #4f6f3a;
      --accent-text: #ffffff; --border: #e2d5c5;
      --hero-grad: linear-gradient(135deg, rgba(184,74,39,0.14), rgba(79,111,58,0.10));
    }
    body[data-theme="dark"] {
      --bg: #141413; --card: #1f1e1c; --card-soft: #2b2926;
      --text: #f3efe9; --muted: #a89f94; --accent: #d97736; --accent-2: #6b8e4e;
      --accent-text: #ffffff; --border: #33302c;
      --hero-grad: linear-gradient(135deg, rgba(217,119,54,0.18), rgba(107,142,78,0.12));
    }
    body[data-theme="spring"] {
      --bg: #f8f2f4; --card: #ffffff; --card-soft: #f0e3e7;
      --text: #2b1e23; --muted: #766169; --accent: #c95d7d; --accent-2: #5b8c5a;
      --accent-text: #ffffff; --border: #e7d4da;
      --hero-grad: linear-gradient(135deg, rgba(201,93,125,0.16), rgba(91,140,90,0.12));
    }
    body[data-theme="summer"] {
      --bg: #f1f7f6; --card: #ffffff; --card-soft: #e1efec;
      --text: #1b2c2b; --muted: #5b7270; --accent: #1d8a8a; --accent-2: #d9a420;
      --accent-text: #ffffff; --border: #cde2df;
      --hero-grad: linear-gradient(135deg, rgba(29,138,138,0.16), rgba(217,164,32,0.14));
    }
    body[data-theme="autumn"] {
      --bg: #f7efe5; --card: #fffaf3; --card-soft: #eedec9;
      --text: #2f2014; --muted: #7b6450; --accent: #c45d1e; --accent-2: #b88b1e;
      --accent-text: #ffffff; --border: #e4cfb6;
      --hero-grad: linear-gradient(135deg, rgba(196,93,30,0.17), rgba(184,139,30,0.13));
    }
    body[data-theme="halloween"] {
      --bg: #181322; --card: #231c31; --card-soft: #312744;
      --text: #f5effc; --muted: #a99bc2; --accent: #f26b1d; --accent-2: #7e3ff2;
      --accent-text: #ffffff; --border: #3a2e52;
      --hero-grad: linear-gradient(135deg, rgba(242,107,29,0.22), rgba(126,63,242,0.18));
    }
    body[data-theme="christmas"] {
      --bg: #f6efe6; --card: #fffaf4; --card-soft: #ebe0d3;
      --text: #241916; --muted: #6c5d56; --accent: #9e1b24; --accent-2: #1f5c3a;
      --accent-text: #ffffff; --border: #e0d2c3;
      --hero-grad: linear-gradient(135deg, rgba(158,27,36,0.16), rgba(31,92,58,0.14));
    }
    body[data-theme="winter"] {
      --bg: #eff5f9; --card: #ffffff; --card-soft: #dfeaf2;
      --text: #182633; --muted: #5a6f82; --accent: #2b7bb9; --accent-2: #6ea8d8;
      --accent-text: #ffffff; --border: #cbe0ee;
      --hero-grad: linear-gradient(135deg, rgba(43,123,185,0.16), rgba(110,168,216,0.14));
    }

    * { box-sizing: border-box; }
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      margin: 0; padding: 14px 16px 24px;
      background: var(--bg); color: var(--text);
      transition: background 0.25s ease, color 0.25s ease;
      position: relative;
      overflow-x: hidden;
    }

    .theme-decor-layer {
      position: relative;
      width: 100%;
      height: 52px;
      margin-bottom: 6px;
      border-radius: 16px;
      background: var(--hero-grad);
      border: 1px solid var(--border);
      overflow: hidden;
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 0 12px;
    }
    .decor-caption {
      font-size: 12px;
      font-weight: 700;
      color: var(--text);
      opacity: 0.88;
      z-index: 2;
      display: flex;
      align-items: center;
      gap: 6px;
    }
    .decor-svg-wrap {
      display: flex;
      align-items: center;
      gap: 6px;
      z-index: 2;
    }
    @keyframes gentleSwing {
      0%, 100% { transform: rotate(-4deg); }
      50% { transform: rotate(4deg); }
    }
    @keyframes gentleFloat {
      0%, 100% { transform: translateY(0px); }
      50% { transform: translateY(-3px); }
    }
    @keyframes twinkleGlow {
      0%, 100% { opacity: 0.55; transform: scale(0.95); }
      50% { opacity: 1; transform: scale(1.08); }
    }
    .anim-swing { transform-origin: top center; animation: gentleSwing 3.4s ease-in-out infinite; }
    .anim-float { animation: gentleFloat 3.2s ease-in-out infinite; }
    .anim-twinkle { animation: twinkleGlow 2.6s ease-in-out infinite; }

    .topbar { display: flex; align-items: center; justify-content: space-between; margin-bottom: 12px; gap: 8px; }
    .topbar h1 { margin: 0; font-size: 22px; }
    .topbar-actions { display: flex; align-items: center; gap: 6px; }
    .icon-btn {
      width: auto; margin: 0; padding: 7px 11px; border-radius: 999px;
      background: var(--card); color: var(--text); border: 1px solid var(--border);
      font-size: 12px; font-weight: 700; cursor: pointer;
    }
    .card {
      background: var(--card); border: 1px solid var(--border);
      border-radius: 16px; padding: 16px; margin-bottom: 14px;
      position: relative;
    }
    .section-label {
      font-size: 12px; font-weight: 700; letter-spacing: 0.05em;
      color: var(--muted); text-transform: uppercase; margin: 12px 0 8px;
    }
    .badge { display: inline-block; padding: 4px 10px; border-radius: 999px; font-size: 12px; font-weight: 700; }
    .prem { background: var(--accent); color: var(--accent-text); }
    .free { background: var(--card-soft); color: var(--text); }
    .muted { color: var(--muted); font-size: 13px; }
    button.primary {
      width: 100%; padding: 12px; border: none; border-radius: 12px;
      font-size: 15px; font-weight: 600; cursor: pointer;
      background: var(--accent); color: var(--accent-text); margin-top: 10px;
    }
    button.outline-btn {
      width: 100%; padding: 11px; border-radius: 12px;
      border: 1px solid var(--accent); background: transparent;
      color: var(--accent); font-size: 14px; font-weight: 600; cursor: pointer; margin-top: 10px;
    }
    .tabs { display: flex; gap: 6px; margin-bottom: 14px; flex-wrap: wrap; }
    .tab-btn {
      flex: 1; min-width: 72px; padding: 9px 8px; border-radius: 12px; border: 1px solid var(--border);
      background: var(--card); color: var(--text); font-weight: 600; font-size: 13px; cursor: pointer;
    }
    .tab-btn.active { background: var(--accent); color: var(--accent-text); border-color: var(--accent); }
    .hidden { display: none !important; }

    .theme-list { display: flex; flex-direction: column; gap: 8px; }
    .theme-item {
      display: flex; align-items: center; justify-content: space-between;
      padding: 12px; border-radius: 14px; background: var(--card);
      border: 1px solid var(--border); cursor: pointer;
    }
    .theme-left { display: flex; align-items: center; gap: 12px; }
    .swatch-box {
      width: 40px; height: 40px; border-radius: 10px;
      display: flex; align-items: center; justify-content: center; gap: 3px;
      border: 1px solid rgba(0,0,0,0.08); font-size: 15px;
    }
    .theme-title { font-weight: 700; font-size: 15px; }
    .theme-desc { font-size: 12px; color: var(--muted); margin-top: 2px; }
    .radio {
      width: 20px; height: 20px; border-radius: 50%;
      border: 2px solid var(--muted); display: flex; align-items: center; justify-content: center;
    }
    .theme-item.selected .radio { border-color: var(--accent); }
    .theme-item.selected .radio::after {
      content: ""; width: 10px; height: 10px; border-radius: 50%; background: var(--accent);
    }
    .switch-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
    input[type="checkbox"].toggle {
      appearance: none; width: 44px; height: 26px; border-radius: 999px;
      background: var(--card-soft); position: relative; cursor: pointer; flex-shrink: 0;
      border: 1px solid var(--border);
    }
    input[type="checkbox"].toggle:checked { background: var(--accent-2); border-color: var(--accent-2); }
    input[type="checkbox"].toggle::after {
      content: ""; position: absolute; top: 2px; left: 2px; width: 20px; height: 20px;
      border-radius: 50%; background: #fff; transition: transform 0.2s;
    }
    input[type="checkbox"].toggle:checked::after { transform: translateX(18px); }

    .servings-bar { display: flex; align-items: center; justify-content: space-between; margin-bottom: 12px; }
    .stepper {
      display: inline-flex; align-items: center; gap: 12px;
      background: var(--card-soft); padding: 6px 12px; border-radius: 999px;
    }
    .stepper button {
      width: 28px; height: 28px; border-radius: 50%; border: none;
      background: var(--card); color: var(--text); font-size: 18px; font-weight: 700;
      cursor: pointer; display: flex; align-items: center; justify-content: center;
    }
    .ing-row {
      display: flex; align-items: center; justify-content: space-between;
      padding: 10px 0; border-bottom: 1px solid var(--border); font-size: 15px;
    }
    .ing-row:last-child { border-bottom: none; }
    .ing-amount { font-weight: 700; color: var(--text); }
    select.recipe-select, input.text-input {
      width: 100%; padding: 10px 12px; border-radius: 12px;
      border: 1px solid var(--border); background: var(--card-soft);
      color: var(--text); font-size: 14px; margin-bottom: 10px;
    }
    .list-chip {
      display: inline-flex; align-items: center; gap: 6px; padding: 6px 10px;
      border-radius: 999px; background: var(--card-soft); border: 1px solid var(--border);
      font-size: 13px; margin: 4px 4px 0 0; cursor: pointer;
    }
    .list-chip.active {
      background: var(--accent); color: var(--accent-text); border-color: var(--accent);
    }
    .prem-perks-box {
      margin-top: 12px; padding: 12px; border-radius: 12px;
      background: var(--card-soft); border: 1px solid var(--border);
      font-size: 13px; line-height: 1.5;
    }

    .nutrition-header-btn {
      width: 100%; background: transparent; border: none; padding: 6px 0;
      color: var(--text); display: flex; align-items: center; justify-content: space-between;
      cursor: pointer; text-align: left;
    }
    .nutrition-summary-top {
      display: flex; align-items: baseline; justify-content: space-between; gap: 10px; margin: 4px 0 8px;
    }
    .kcal-big { font-size: 24px; font-weight: 800; }
    .macro-bar {
      display: flex; height: 6px; border-radius: 999px; overflow: hidden; gap: 2px; margin-bottom: 10px;
      background: var(--card-soft);
    }
    .macro-bar-p { background: #2d8a68; }
    .macro-bar-f { background: #d49b27; }
    .macro-bar-c { background: var(--accent); }
    .macro-legend {
      display: flex; flex-wrap: wrap; gap: 12px; font-size: 13px; margin-bottom: 8px;
    }
    .nutrition-breakdown {
      margin-top: 8px; border-top: 1px solid var(--border); padding-top: 8px;
    }
    .nutr-cols-head {
      display: grid; grid-template-columns: 1.5fr 0.8fr 0.8fr;
      font-size: 12px; color: var(--muted); padding: 4px 0 8px; border-bottom: 1px solid var(--border);
    }
    .nutr-cols-head span:not(:first-child) { text-align: right; }
    .nutr-table-row {
      display: grid; grid-template-columns: 1.5fr 0.8fr 0.8fr;
      padding: 9px 0; border-bottom: 1px solid var(--border); font-size: 14px; align-items: center;
    }
    .nutr-table-row:last-child { border-bottom: none; }
    .nutr-table-row span:not(:first-child) { text-align: right; font-weight: 600; }
    .nutr-sub-row {
      color: var(--muted); font-size: 13px; padding: 6px 0 6px 12px;
    }
    .nutr-sub-row span:not(:first-child) { font-weight: 500; }
  </style>
</head>
<body data-theme="terracotta">
  <div id="themeDecorBanner" class="theme-decor-layer"></div>

  <div class="topbar">
    <h1>ЇжLab</h1>
    <div class="topbar-actions">
      <button id="langToggleBtn" class="icon-btn" onclick="toggleAppLanguage()">🌐 UA</button>
      <button id="themeTopBtn" class="icon-btn" onclick="switchTab('themes')">🎨 Тема</button>
    </div>
  </div>

  <div class="tabs">
    <button id="tabBtnRecipes" class="tab-btn active" onclick="switchTab('recipes')">🍲 Рецепти</button>
    <button id="tabBtnCollections" class="tab-btn" onclick="switchTab('collections')">📁 Колекції</button>
    <button id="tabBtnAirfryers" class="tab-btn" onclick="switchTab('airfryers')">🍟 Аерогрилі</button>
    <button id="tabBtnProfile" class="tab-btn" onclick="switchTab('profile')">👤 Акаунт</button>
  </div>

  <div id="viewRecipes">
    <div class="card">
      <div id="lblGenerate" class="section-label" style="margin-top:0;">Згенерувати рецепт за посиланням або пошуком</div>
      <input id="recipeSearchInput" class="text-input" type="text" placeholder="Вставте посилання (Instagram/YouTube/сайт) або назву страви..." />
      <button type="button" id="generateRecipeBtn" class="primary" style="margin-top:0;" onclick="generateRecipeInApp()">✨ Знайти / згенерувати рецепт</button>
      <div id="recipeSearchStatus" class="muted" style="margin-top:8px;"></div>
    </div>

    <div class="card">
      <div id="lblChooseRecipe" class="section-label" style="margin-top:0;">Оберіть рецепт</div>
      <select id="recipeSelect" class="recipe-select" onchange="selectRecipe(this.value)"></select>

      <div class="servings-bar">
        <div>
          <strong id="lblServingsTitle" style="font-size:17px;">Порції</strong>
          <div class="muted" id="baseServingsHint">База: 2 порц.</div>
        </div>
        <div class="stepper">
          <button type="button" onclick="changeServings(-1)">−</button>
          <strong id="servingsCount" style="min-width:24px; text-align:center;">2</strong>
          <button type="button" onclick="changeServings(1)">+</button>
        </div>
      </div>

      <div class="section-label"><span id="lblIngredientsWord">Інгредієнти</span> (<span id="ingCount">0</span>)</div>
      <div id="ingredientsList"></div>

      <div id="chefTipBox" class="muted" style="margin-top:10px; padding:10px; border-radius:10px; background:var(--card-soft);"></div>

      <div id="lblPrepSection" class="section-label">👨‍🍳 Приготування</div>
      <div id="stepsList" style="font-size:14px; line-height:1.45;"></div>

      <div class="switch-row" style="margin-top:12px; padding-top:10px; border-top:1px solid var(--border);">
        <div>
          <strong id="lblAfToggleTitle" style="font-size:15px;">🍟 Адаптувати для аерогриля</strong>
          <div id="airfryerAdaptStatus" class="muted">Перерахує кроки та температуру під ваш аерогриль</div>
        </div>
        <input type="checkbox" id="adaptAirfryerCheck" class="toggle" onchange="toggleAdaptAirfryer(this.checked)" />
      </div>

      <button id="btnAddShoppingList" type="button" class="outline-btn" onclick="sendShoppingListToBot()">🛒 Додати до списку покупок</button>
    </div>

    <div class="card">
      <button type="button" class="nutrition-header-btn" onclick="toggleNutritionBreakdown()">
        <strong id="lblNutritionTitle" style="font-size:17px;">Харчова цінність</strong>
        <span id="nutritionChevron" style="font-size:16px; font-weight:700;">⌃</span>
      </button>

      <div class="nutrition-summary-top">
        <div>
          <span id="kcalServingBig" class="kcal-big">340</span>
          <span id="lblKcalPerServing" class="muted">ккал на порцію</span>
        </div>
        <span id="gramsServingHint" class="muted">~260 г</span>
      </div>

      <div class="macro-bar">
        <div id="barProtein" class="macro-bar-p" style="width:33%;"></div>
        <div id="barFat" class="macro-bar-f" style="width:33%;"></div>
        <div id="barCarbs" class="macro-bar-c" style="width:34%;"></div>
      </div>

      <div id="macroLegend" class="macro-legend"></div>

      <div id="nutritionBreakdown" class="nutrition-breakdown">
        <div class="nutr-cols-head">
          <span id="lblColMetric">Показник</span>
          <span id="lblCol100g">На 100 г</span>
          <span id="lblColServing">Порція</span>
        </div>
        <div id="nutritionBreakdownRows"></div>
      </div>
    </div>
  </div>

  <div id="viewCollections" class="hidden">
    <div class="card">
      <h3 id="lblMyColsHeading" style="margin-top:0;">📁 Мої колекції</h3>
      <div id="collectionsChips" style="margin-bottom:10px;">Завантаження...</div>
      <div id="collectionRecipesBox" style="margin-bottom:12px;"></div>
      <input id="newCollectionInput" class="text-input" type="text" placeholder="Назва нової колекції..." />
      <button id="btnCreateCollection" class="primary" onclick="createCollection()">➕ Створити колекцію</button>
      <div id="collectionStatus" class="muted" style="margin-top:8px;"></div>
    </div>
  </div>

  <div id="viewAirfryers" class="hidden">
    <div class="card">
      <h3 id="lblMyAfHeading" style="margin-top:0;">🍟 Мої аерогрилі</h3>
      <div id="airfryersChips" style="margin-bottom:10px;">Завантаження...</div>
      <input id="newAirfryerInput" class="text-input" type="text" placeholder="Наприклад: Tefal Easy Fry Silence XXL EY8428E0" />
      <button id="btnAddAirfryer" class="primary" onclick="addAirfryer()">➕ Додати аерогриль</button>
      <div id="airfryerStatus" class="muted" style="margin-top:8px;"></div>
    </div>
  </div>

  <div id="viewThemes" class="hidden">
    <div id="lblThemesSection" class="section-label">Теми</div>
    <div class="theme-list" id="themeList"></div>

    <div class="card" style="margin-top:14px;">
      <div class="switch-row">
        <div>
          <div id="lblAutoSeasonTitle" class="theme-title">Змінювати за сезоном</div>
          <div id="lblAutoSeasonDesc" class="theme-desc">
            Весна з березня до травня, Літо з червня до серпня, Осінь у вересні та листопаді,
            Гелловін у жовтні, Різдво у грудні, Зима в січні та лютому.
          </div>
        </div>
        <input type="checkbox" id="autoSeasonToggle" class="toggle" onchange="toggleAutoSeason(this.checked)" />
      </div>
    </div>
  </div>

  <div id="viewProfile" class="hidden">
    <div class="card">
      <h2 id="userTitle" style="margin-top:0;">Завантаження профілю...</h2>
      <div id="userIdLine" class="muted"></div>
      <p><span id="premBadge" class="badge free">Базовий тариф</span></p>
      <div id="premExpiry" class="muted"></div>
      <div id="statsInfo" style="margin-top:12px;"></div>
      <div id="premPerksBox" class="prem-perks-box"></div>
      <div class="switch-row" style="margin-top:14px; padding-top:12px; border-top:1px solid var(--border);">
        <div>
          <strong id="lblProfileLangTitle" style="font-size:15px;">🌐 Мова додатку та бота</strong>
          <div id="lblProfileLangDesc" class="muted">Синхронізується з ботом автоматично</div>
        </div>
        <button id="profileLangBtn" type="button" class="icon-btn" onclick="toggleAppLanguage()">🇺🇦 Українська</button>
      </div>
      <button id="btnRefreshProfile" class="primary" onclick="loadUserState()">🔄 Оновити дані акаунту</button>
    </div>
  </div>

  <script>
    const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
    if (tg) {
      tg.ready();
      tg.expand();
    }

    const UI_STRINGS = {
      uk: {
        themeBtn: "🎨 Тема",
        tabRecipes: "🍲 Рецепти",
        tabCollections: "📁 Колекції",
        tabAirfryers: "🍟 Аерогрилі",
        tabProfile: "👤 Акаунт",
        lblGenerate: "Згенерувати рецепт за посиланням або пошуком",
        searchPlaceholder: "Вставте посилання (Instagram/YouTube/сайт) або назву страви...",
        btnGenerate: "✨ Знайти / згенерувати рецепт",
        enterQueryHint: "Введіть назву страви або вставте посилання.",
        generatingStatus: "⏳ Шукаю та генерую рецепт...",
        generatedOk: "✅ Рецепт готовий та збережений у колекцію!",
        genFail: "Не вдалося згенерувати рецепт",
        lblChooseRecipe: "Оберіть рецепт",
        lblServings: "Порції",
        baseServings: "База: {n} порц.",
        lblIngredients: "Інгредієнти",
        chefTipPrefix: "💡 Порада від шефа: ",
        lblPrep: "👨‍🍳 Приготування",
        defaultStep: "Підготуйте інгредієнти та приготуйте страву згідно з рецептом.",
        lblAfToggle: "🍟 Адаптувати для аерогриля",
        afDefaultStatus: "Перерахує кроки та температуру під ваш аерогриль",
        afAdapting: "⏳ Адаптую рецепт для аерогриля...",
        afAdaptedOk: "✅ Адаптовано для аерогриля!",
        afAdaptErr: "Помилка адаптації",
        btnShoppingList: "🛒 Додати до списку покупок",
        lblNutrition: "Харчова цінність",
        lblKcalServing: "ккал на порцію",
        gramsHint: "~{g} г ({s} порц.)",
        lblMetric: "Показник",
        lbl100g: "На 100 г",
        lblServing: "Порція",
        macroP: "Білки",
        macroF: "Жири",
        macroC: "Вуглеводи",
        rowEnergy: "Енергія",
        rowFat: "Жири",
        rowSatFat: "з них насичені",
        rowCarbs: "Вуглеводи",
        rowSugars: "з них цукри",
        rowFiber: "Клітковина",
        rowProtein: "Білки",
        rowSodium: "Натрій",
        unitKcal: "ккал",
        unitG: "г",
        unitMg: "мг",
        lblMyCols: "📁 Мої колекції",
        colPlaceholder: "Назва нової колекції...",
        btnCreateCol: "➕ Створити колекцію",
        colCreated: "✅ Колекцію створено",
        generalChip: "⭐ Загальні",
        colEmpty: "У цій колекції поки немає рецептів.",
        inChatBtn: "💬 В чат",
        lblMyAf: "🍟 Мої аерогрилі",
        afPlaceholder: "Наприклад: Tefal Easy Fry Silence XXL EY8428E0",
        btnAddAf: "➕ Додати аерогриль",
        afAdded: "✅ Аерогриль додано",
        afEmpty: "Аерогрилів поки немає.",
        lblThemes: "Теми",
        lblAutoSeason: "Змінювати за сезоном",
        lblAutoSeasonDesc: "Весна з березня до травня, Літо з червня до серпня, Осінь у вересні та листопаді, Гелловін у жовтні, Різдво у грудні, Зима в січні та лютому.",
        helloUser: "Привіт, {name}!",
        userNum: "Користувач #{id}",
        premBadge: "👑 Преміум Активно",
        freeBadge: "Базовий тариф",
        validUntil: "Діє до: {dt}",
        weeklyUsed: "Використано рецептів цього тижня: {used}/10",
        statsFmt: "Улюблених: {fav} | Колекцій: {col} | Аерогрилів: {af}",
        premPerksHtml: "<b>💎 Преміум (150 ⭐️ / міс · 1299 ⭐️ / рік — вигідніше на 501 ⭐️):</b><br>• ♾️ Безлімітні рецепти<br>• 🛒 Списки покупок у Сільпо, VARUS та АТБ<br>• 🍟 Профілі аерогрилів та безлімітні колекції",
        lblProfLang: "🌐 Мова додатку та бота",
        lblProfLangDesc: "Синхронізується з ботом автоматично",
        profLangBtn: "🇺🇦 Українська",
        btnRefresh: "🔄 Оновити дані акаунту",
        accessErr: "Помилка доступу",
        openInsideTg: "Відкрийте додаток лише всередині Telegram.",
        sampleTitle: "Голубці з м'ясом та рисом",
        sampleIngs: [
          { name: "Капуста білокачанна", amount: 600, unit: "г" },
          { name: "Фарш свинячо-яловичий", amount: 300, unit: "г" },
          { name: "Рис", amount: 100, unit: "г" },
          { name: "Цибуля ріпчаста", amount: 100, unit: "г" },
          { name: "Томатна паста", amount: 50, unit: "г" }
        ]
      },
      en: {
        themeBtn: "🎨 Theme",
        tabRecipes: "🍲 Recipes",
        tabCollections: "📁 Collections",
        tabAirfryers: "🍟 Air Fryers",
        tabProfile: "👤 Account",
        lblGenerate: "Generate recipe from a link or search",
        searchPlaceholder: "Paste a link (Instagram/YouTube/site) or dish name...",
        btnGenerate: "✨ Find / generate recipe",
        enterQueryHint: "Enter a dish name or paste a link.",
        generatingStatus: "⏳ Finding and generating recipe...",
        generatedOk: "✅ Recipe ready and saved to your collection!",
        genFail: "Failed to generate recipe",
        lblChooseRecipe: "Select recipe",
        lblServings: "Servings",
        baseServings: "Base: {n} serv.",
        lblIngredients: "Ingredients",
        chefTipPrefix: "💡 Chef's tip: ",
        lblPrep: "👨‍🍳 Preparation",
        defaultStep: "Prepare the ingredients and cook the dish according to the recipe.",
        lblAfToggle: "🍟 Adapt for air fryer",
        afDefaultStatus: "Recalculates steps and temperature for your air fryer",
        afAdapting: "⏳ Adapting recipe for air fryer...",
        afAdaptedOk: "✅ Adapted for air fryer!",
        afAdaptErr: "Adaptation error",
        btnShoppingList: "🛒 Add to shopping list",
        lblNutrition: "Nutrition Facts",
        lblKcalServing: "kcal per serving",
        gramsHint: "~{g} g ({s} serv.)",
        lblMetric: "Nutrient",
        lbl100g: "Per 100 g",
        lblServing: "Serving",
        macroP: "Protein",
        macroF: "Fat",
        macroC: "Carbs",
        rowEnergy: "Energy",
        rowFat: "Fat",
        rowSatFat: "of which saturates",
        rowCarbs: "Carbohydrates",
        rowSugars: "of which sugars",
        rowFiber: "Fiber",
        rowProtein: "Protein",
        rowSodium: "Sodium",
        unitKcal: "kcal",
        unitG: "g",
        unitMg: "mg",
        lblMyCols: "📁 My Collections",
        colPlaceholder: "New collection name...",
        btnCreateCol: "➕ Create collection",
        colCreated: "✅ Collection created",
        generalChip: "⭐ General",
        colEmpty: "No recipes in this collection yet.",
        inChatBtn: "💬 To chat",
        lblMyAf: "🍟 My Air Fryers",
        afPlaceholder: "E.g.: Tefal Easy Fry Silence XXL EY8428E0",
        btnAddAf: "➕ Add air fryer",
        afAdded: "✅ Air fryer added",
        afEmpty: "No air fryers added yet.",
        lblThemes: "Themes",
        lblAutoSeason: "Change by season",
        lblAutoSeasonDesc: "Spring Mar–May, Summer Jun–Aug, Autumn Sep & Nov, Halloween in Oct, Christmas in Dec, Winter Jan–Feb.",
        helloUser: "Hello, {name}!",
        userNum: "User #{id}",
        premBadge: "👑 Premium Active",
        freeBadge: "Basic Plan",
        validUntil: "Valid until: {dt}",
        weeklyUsed: "Recipes used this week: {used}/10",
        statsFmt: "Favorites: {fav} | Collections: {col} | Air Fryers: {af}",
        premPerksHtml: "<b>💎 Premium (150 ⭐️ / mo · 1299 ⭐️ / yr — save 501 ⭐️):</b><br>• ♾️ Unlimited recipes<br>• 🛒 Shopping lists for Silpo, VARUS & ATB<br>• 🍟 Air fryer profiles & unlimited collections",
        lblProfLang: "🌐 App & Bot Language",
        lblProfLangDesc: "Syncs automatically with the bot",
        profLangBtn: "🇬🇧 English",
        btnRefresh: "🔄 Refresh account data",
        accessErr: "Access Error",
        openInsideTg: "Please open this app inside Telegram only.",
        sampleTitle: "Stuffed Cabbage Rolls with Meat & Rice",
        sampleIngs: [
          { name: "White cabbage", amount: 600, unit: "g" },
          { name: "Ground pork & beef", amount: 300, unit: "g" },
          { name: "Rice", amount: 100, unit: "g" },
          { name: "Yellow onion", amount: 100, unit: "g" },
          { name: "Tomato paste", amount: 50, unit: "g" }
        ]
      }
    };

    const THEMES = [
      {
        id: "terracotta",
        name: { uk: "Теракота", en: "Terracotta" },
        desc: { uk: "Звичний кухонний вигляд із глиняним посудом", en: "Warm artisan kitchen palette with clay pots" },
        badge: { uk: "Кухонна класика", en: "Kitchen Classic" },
        icon: "🏺", box: "#f6efe6",
        svg: `<svg width="96" height="44" viewBox="0 0 96 44" fill="none">
          <path d="M16 26C16 20 22 17 28 17C34 17 40 20 40 26V31C40 34 36 36 28 36C20 36 16 34 16 31V26Z" fill="#B84A27"/>
          <ellipse cx="28" cy="17" rx="12" ry="3.5" fill="#D46A46"/>
          <path d="M24 12C24 9 26 8 26 6M31 12C31 9 33 8 33 6" stroke="#8C5A3C" stroke-width="1.8" stroke-linecap="round" class="anim-float"/>
          <path d="M56 34C61 25 71 21 81 24C76 32 66 36 56 34Z" fill="#4F6F3A"/>
          <path d="M68 29L82 17" stroke="#4F6F3A" stroke-width="2" stroke-linecap="round"/>
        </svg>`
      },
      {
        id: "dark",
        name: { uk: "Темна", en: "Dark Night" },
        desc: { uk: "Вечірня кухня з півмісяцем і зорями", en: "Cozy evening kitchen with crescent moon & stars" },
        badge: { uk: "Вечірній режим", en: "Evening Mode" },
        icon: "🌙", box: "#141413",
        svg: `<svg width="96" height="44" viewBox="0 0 96 44" fill="none">
          <path d="M30 10C23 11 18 17 19 24C20 31 26 36 33 35C28 33 25 28 25 22C25 16 27 12 30 10Z" fill="#F2B84B"/>
          <circle cx="52" cy="14" r="2.2" fill="#FFD97D" class="anim-twinkle"/>
          <circle cx="68" cy="24" r="2.8" fill="#D97736" class="anim-twinkle"/>
          <circle cx="80" cy="12" r="1.8" fill="#FFF3C4" class="anim-twinkle"/>
        </svg>`
      },
      {
        id: "spring",
        name: { uk: "Весна", en: "Spring Blossom" },
        desc: { uk: "Гілочка квітучої сакури та перші листки", en: "Blooming cherry blossom branch & fresh sprouts" },
        badge: { uk: "Весняний цвіт", en: "Spring Bloom" },
        icon: "🌸", box: "#f8f2f4",
        svg: `<svg width="106" height="44" viewBox="0 0 106 44" fill="none">
          <path d="M6 12C32 14 58 22 94 16" stroke="#7A5248" stroke-width="2.4" stroke-linecap="round"/>
          <path d="M44 17C50 24 58 28 68 29" stroke="#7A5248" stroke-width="1.8" stroke-linecap="round"/>
          <g class="anim-float">
            <circle cx="32" cy="14" r="6" fill="#F7A8BE"/>
            <circle cx="32" cy="14" r="2.2" fill="#C95D7D"/>
            <circle cx="68" cy="28" r="6.5" fill="#F497B6"/>
            <circle cx="68" cy="28" r="2.3" fill="#B83B62"/>
            <circle cx="84" cy="16" r="5" fill="#FAD0DC"/>
          </g>
          <path d="M50 15C53 10 59 10 61 14C57 16 53 16 50 15Z" fill="#5B8C5A"/>
        </svg>`
      },
      {
        id: "summer",
        name: { uk: "Літо", en: "Summer Citrus" },
        desc: { uk: "Сонячні промені та соковита скибка лимона", en: "Warm sunbeams & fresh juicy lemon slice" },
        badge: { uk: "Сонячне літо", en: "Sunny Citrus" },
        icon: "🍋", box: "#f1f7f6",
        svg: `<svg width="104" height="44" viewBox="0 0 104 44" fill="none">
          <circle cx="26" cy="22" r="9" fill="#F4B41A" class="anim-twinkle"/>
          <path d="M26 7V10M26 34V37M11 22H14M38 22H41M16 12L18 14M34 30L36 32M36 12L34 14M18 30L16 32" stroke="#F4B41A" stroke-width="2" stroke-linecap="round"/>
          <g class="anim-float">
            <path d="M56 26C56 18 64 13 74 13C84 13 92 18 92 26H56Z" fill="#E8B923"/>
            <path d="M60 25C60 20 66 16 74 16C82 16 88 20 88 25H60Z" fill="#FFF3B0"/>
            <path d="M74 16V25M67 18L74 25M81 18L74 25" stroke="#E8B923" stroke-width="1.5"/>
          </g>
        </svg>`
      },
      {
        id: "autumn",
        name: { uk: "Осінь", en: "Golden Autumn" },
        desc: { uk: "Золотий кленовий лист і пряний врожай", en: "Golden maple leaves & warm harvest vibes" },
        badge: { uk: "Золота осінь", en: "Autumn Harvest" },
        icon: "🍁", box: "#f7efe5",
        svg: `<svg width="104" height="44" viewBox="0 0 104 44" fill="none">
          <g class="anim-swing">
            <path d="M30 8L34 16L42 15L37 22L41 29L32 27L30 35L28 27L19 29L23 22L18 15L26 16L30 8Z" fill="#C45D1E"/>
            <path d="M30 27V38" stroke="#7A3E14" stroke-width="2" stroke-linecap="round"/>
          </g>
          <ellipse cx="70" cy="24" rx="10" ry="7" fill="#D98A2B" class="anim-float"/>
          <path d="M66 17C66 14 70 12 73 13" stroke="#5B4628" stroke-width="2.2" stroke-linecap="round"/>
        </svg>`
      },
      {
        id: "halloween",
        name: { uk: "Гелловін", en: "Halloween" },
        desc: { uk: "Ліхтар-гарбуз і нічний кажан", en: "Glowing Jack-o'-lantern & midnight bat" },
        badge: { uk: "Містична ніч", en: "Spooky Night" },
        icon: "🎃", box: "#181322",
        svg: `<svg width="108" height="44" viewBox="0 0 108 44" fill="none">
          <g class="anim-float">
            <ellipse cx="30" cy="24" rx="12" ry="9.5" fill="#F26B1D"/>
            <path d="M30 14C30 11 32 9 34 9" stroke="#5E8C31" stroke-width="2.4" stroke-linecap="round"/>
            <polygon points="25,21 27,18 29,21" fill="#FFE066"/>
            <polygon points="31,21 33,18 35,21" fill="#FFE066"/>
            <path d="M24 27Q30 31 36 27" stroke="#FFE066" stroke-width="1.8" stroke-linecap="round"/>
          </g>
          <path d="M62 20C66 15 71 16 74 20C77 16 82 15 86 20C82 21 79 23 74 25C69 23 66 21 62 20Z" fill="#9D6BFF" class="anim-swing"/>
        </svg>`
      },
      {
        id: "christmas",
        name: { uk: "Різдво", en: "Christmas" },
        desc: { uk: "Хвойна гілочка з висячою новорічною кулькою", en: "Pine branch with a hanging Christmas ornament" },
        badge: { uk: "Святковий настрій", en: "Festive Spirit" },
        icon: "🎄", box: "#f6efe6",
        svg: `<svg width="116" height="46" viewBox="0 0 116 46" fill="none">
          <path d="M6 10C34 12 68 11 108 7" stroke="#1F5C3A" stroke-width="3.2" stroke-linecap="round"/>
          <path d="M20 11L14 18M28 11L24 19M38 11L34 19M50 11L46 19M64 10L60 18M78 10L74 18M92 9L88 17" stroke="#2B7A4B" stroke-width="2" stroke-linecap="round"/>
          <g class="anim-swing" style="transform-origin: 56px 10px;">
            <line x1="56" y1="10" x2="56" y2="18" stroke="#D4A237" stroke-width="1.6"/>
            <rect x="53.5" y="17" width="5" height="3" rx="1" fill="#D4A237"/>
            <circle cx="56" cy="29" r="9.5" fill="#B91C26"/>
            <circle cx="53" cy="26" r="2.5" fill="#F28B92" opacity="0.75"/>
          </g>
          <circle cx="84" cy="14" r="2.6" fill="#D92B3A" class="anim-twinkle"/>
          <circle cx="89" cy="13" r="2.6" fill="#F2B84B" class="anim-twinkle"/>
        </svg>`
      },
      {
        id: "winter",
        name: { uk: "Зима", en: "Winter Frost" },
        desc: { uk: "Крижані візерунки та мерехтливі сніжинки", en: "Frosty patterns & shimmering snowflakes" },
        badge: { uk: "Зимова свіжість", en: "Winter Frost" },
        icon: "❄️", box: "#eff5f9",
        svg: `<svg width="106" height="44" viewBox="0 0 106 44" fill="none">
          <g class="anim-float" stroke="#2B7BB9" stroke-width="2" stroke-linecap="round">
            <path d="M28 10V34M16 22H40M20 14L36 30M36 14L20 30"/>
          </g>
          <g class="anim-twinkle" stroke="#5EA3D6" stroke-width="1.8" stroke-linecap="round">
            <path d="M72 12V28M64 20H80M66 14L78 26M78 14L66 26"/>
          </g>
          <circle cx="52" cy="15" r="2" fill="#88C1EA"/>
          <circle cx="92" cy="27" r="2.2" fill="#88C1EA"/>
        </svg>`
      }
    ];

    let currentLang = "uk";
    let allRecipes = [];
    let currentRecipe = null;
    let currentServings = 2;
    let selectedTheme = "terracotta";
    let autoSeasonEnabled = false;
    let userCollections = [];
    let selectedCollectionId = 0;
    let nutritionExpanded = true;
    let lastProfilePayload = null;

    function t(key, vars = {}) {
      const dict = UI_STRINGS[currentLang] || UI_STRINGS.uk;
      let str = dict[key] !== undefined ? dict[key] : (UI_STRINGS.uk[key] || key);
      Object.keys(vars).forEach((k) => {
        str = str.replaceAll(`{${k}}`, vars[k]);
      });
      return str;
    }

    function getSampleRecipes() {
      return [
        {
          id: "golubtsi",
          title: t("sampleTitle"),
          collectionId: 0,
          baseServings: 2,
          kcalPerServing: 340,
          proteinG: 21.0,
          fatG: 14.5,
          carbsG: 29.0,
          gramsPerServing: 260,
          kcalPer100g: 131,
          proteinPer100g: 8.1,
          fatPer100g: 5.6,
          carbsPer100g: 11.2,
          saturatedFatG: 3.8,
          sugarsG: 4.2,
          fiberG: 3.6,
          sodiumMg: 480,
          ingredients: t("sampleIngs"),
          steps: []
        }
      ];
    }

    function applyLanguageToStaticUI() {
      document.documentElement.lang = currentLang;
      document.getElementById("langToggleBtn").textContent = currentLang === "en" ? "🌐 EN" : "🌐 UA";
      document.getElementById("themeTopBtn").textContent = t("themeBtn");

      document.getElementById("tabBtnRecipes").textContent = t("tabRecipes");
      document.getElementById("tabBtnCollections").textContent = t("tabCollections");
      document.getElementById("tabBtnAirfryers").textContent = t("tabAirfryers");
      document.getElementById("tabBtnProfile").textContent = t("tabProfile");

      document.getElementById("lblGenerate").textContent = t("lblGenerate");
      document.getElementById("recipeSearchInput").placeholder = t("searchPlaceholder");
      document.getElementById("generateRecipeBtn").textContent = t("btnGenerate");

      document.getElementById("lblChooseRecipe").textContent = t("lblChooseRecipe");
      document.getElementById("lblServingsTitle").textContent = t("lblServings");
      document.getElementById("lblIngredientsWord").textContent = t("lblIngredients");
      document.getElementById("lblPrepSection").textContent = t("lblPrep");
      document.getElementById("lblAfToggleTitle").textContent = t("lblAfToggle");
      document.getElementById("airfryerAdaptStatus").textContent = t("afDefaultStatus");
      document.getElementById("btnAddShoppingList").textContent = t("btnShoppingList");

      document.getElementById("lblNutritionTitle").textContent = t("lblNutrition");
      document.getElementById("lblKcalPerServing").textContent = t("lblKcalServing");
      document.getElementById("lblColMetric").textContent = t("lblMetric");
      document.getElementById("lblCol100g").textContent = t("lbl100g");
      document.getElementById("lblColServing").textContent = t("lblServing");

      document.getElementById("lblMyColsHeading").textContent = t("lblMyCols");
      document.getElementById("newCollectionInput").placeholder = t("colPlaceholder");
      document.getElementById("btnCreateCollection").textContent = t("btnCreateCol");

      document.getElementById("lblMyAfHeading").textContent = t("lblMyAf");
      document.getElementById("newAirfryerInput").placeholder = t("afPlaceholder");
      document.getElementById("btnAddAirfryer").textContent = t("btnAddAf");

      document.getElementById("lblThemesSection").textContent = t("lblThemes");
      document.getElementById("lblAutoSeasonTitle").textContent = t("lblAutoSeason");
      document.getElementById("lblAutoSeasonDesc").textContent = t("lblAutoSeasonDesc");

      document.getElementById("premPerksBox").innerHTML = t("premPerksHtml");
      document.getElementById("lblProfileLangTitle").textContent = t("lblProfLang");
      document.getElementById("lblProfileLangDesc").textContent = t("lblProfLangDesc");
      document.getElementById("profileLangBtn").textContent = t("profLangBtn");
      document.getElementById("btnRefreshProfile").textContent = t("btnRefresh");

      if (allRecipes.length === 1 && allRecipes[0].id === "golubtsi") {
        allRecipes = getSampleRecipes();
        currentRecipe = allRecipes[0];
        renderRecipeSelector();
      }
      renderThemeBanner();
      renderThemeList();
      renderRecipe();
      renderCollectionsView();
      if (lastProfilePayload) {
        renderProfileData(lastProfilePayload);
      }
    }

    async function toggleAppLanguage() {
      currentLang = currentLang === "uk" ? "en" : "uk";
      const uid = getActiveUserId();
      if (uid) {
        localStorage.setItem(`iizhlab_u_${uid}_lang`, currentLang);
      }
      applyLanguageToStaticUI();
      try {
        await apiRequest("/api/language", {
          method: "POST",
          body: JSON.stringify({ lang: currentLang })
        });
      } catch (_) {}
    }

    function toggleNutritionBreakdown() {
      nutritionExpanded = !nutritionExpanded;
      const box = document.getElementById("nutritionBreakdown");
      const chev = document.getElementById("nutritionChevron");
      if (box) box.classList.toggle("hidden", !nutritionExpanded);
      if (chev) chev.textContent = nutritionExpanded ? "⌃" : "⌄";
    }

    function getSeasonalThemeId(date = new Date()) {
      const m = date.getMonth() + 1;
      if (m >= 3 && m <= 5) return "spring";
      if (m >= 6 && m <= 8) return "summer";
      if (m === 10) return "halloween";
      if (m === 9 || m === 11) return "autumn";
      if (m === 12) return "christmas";
      return "winter";
    }

    function renderThemeBanner() {
      const banner = document.getElementById("themeDecorBanner");
      if (!banner) return;
      const effectiveTheme = autoSeasonEnabled ? getSeasonalThemeId() : selectedTheme;
      const themeObj = THEMES.find((x) => x.id === effectiveTheme) || THEMES[0];
      const themeName = themeObj.name[currentLang] || themeObj.name.uk;
      const badgeTxt = themeObj.badge[currentLang] || themeObj.badge.uk;
      banner.innerHTML = `
        <div class="decor-caption">
          <span style="font-size:18px;">${themeObj.icon}</span>
          <div>
            <div>${themeName}</div>
            <div style="font-size:11px; opacity:0.75; font-weight:500;">${badgeTxt}</div>
          </div>
        </div>
        <div class="decor-svg-wrap">${themeObj.svg}</div>
      `;
    }

    function applyThemeToDocument() {
      const effectiveTheme = autoSeasonEnabled ? getSeasonalThemeId() : selectedTheme;
      document.body.setAttribute("data-theme", effectiveTheme);
      renderThemeBanner();
      renderThemeList();
      const toggle = document.getElementById("autoSeasonToggle");
      if (toggle) toggle.checked = autoSeasonEnabled;
    }

    function renderThemeList() {
      const container = document.getElementById("themeList");
      if (!container) return;
      const effectiveTheme = autoSeasonEnabled ? getSeasonalThemeId() : selectedTheme;
      container.innerHTML = "";
      THEMES.forEach((th) => {
        const div = document.createElement("div");
        div.className = "theme-item" + (effectiveTheme === th.id ? " selected" : "");
        div.onclick = () => selectTheme(th.id);
        const titleTxt = th.name[currentLang] || th.name.uk;
        const descTxt = th.desc[currentLang] || th.desc.uk;
        div.innerHTML = `
          <div class="theme-left">
            <div class="swatch-box" style="background:${th.box};">
              <span>${th.icon}</span>
            </div>
            <div>
              <div class="theme-title">${titleTxt}</div>
              <div class="theme-desc">${descTxt}</div>
            </div>
          </div>
          <div class="radio"></div>
        `;
        container.appendChild(div);
      });
    }

    async function saveThemePrefs() {
      const uid = getActiveUserId();
      if (uid) {
        localStorage.setItem(`iizhlab_u_${uid}_theme`, selectedTheme);
        localStorage.setItem(`iizhlab_u_${uid}_auto_season`, autoSeasonEnabled ? "1" : "0");
      }
      try {
        await apiRequest("/api/theme", {
          method: "POST",
          body: JSON.stringify({ theme: selectedTheme, auto_season: autoSeasonEnabled })
        });
      } catch (_) {}
    }

    function selectTheme(themeId) {
      selectedTheme = themeId;
      autoSeasonEnabled = false;
      applyThemeToDocument();
      saveThemePrefs();
    }

    function toggleAutoSeason(checked) {
      autoSeasonEnabled = Boolean(checked);
      applyThemeToDocument();
      saveThemePrefs();
    }

    function formatScaledAmount(baseAmount, unit, ratio) {
      if (baseAmount === null || baseAmount === undefined || baseAmount === "") return "";
      const scaled = baseAmount * ratio;
      let formatted;
      if (unit === "г" || unit === "мл" || unit === "g" || unit === "ml") {
        formatted = scaled >= 10 ? Math.round(scaled) : Math.round(scaled * 10) / 10;
      } else {
        formatted = Number.isInteger(scaled) ? scaled : Math.round(scaled * 10) / 10;
      }
      return unit ? `${formatted} ${unit}` : `${formatted}`;
    }

    function renderNutritionCard(recipe, servingsCount) {
      const baseServings = recipe.baseServings || 2;
      const mult = servingsCount / baseServings;
      const gramsPerServing = recipe.gramsPerServing || 250;

      const kcalServing = Math.round((recipe.kcalPerServing || 0) * mult);
      const proteinServing = Math.round((recipe.proteinG || 0) * mult * 10) / 10;
      const fatServing = Math.round((recipe.fatG || 0) * mult * 10) / 10;
      const carbsServing = Math.round((recipe.carbsG || 0) * mult * 10) / 10;
      const satFatServing = Math.round((recipe.saturatedFatG || 0) * mult * 10) / 10;
      const sugarsServing = Math.round((recipe.sugarsG || 0) * mult * 10) / 10;
      const fiberServing = Math.round((recipe.fiberG || 0) * mult * 10) / 10;
      const sodiumServing = Math.round((recipe.sodiumMg || 0) * mult);

      const kcal100 = recipe.kcalPer100g || Math.round((recipe.kcalPerServing || 0) * 100 / Math.max(gramsPerServing, 1));
      const p100 = recipe.proteinPer100g || Math.round((recipe.proteinG || 0) * 100 / Math.max(gramsPerServing, 1) * 10) / 10;
      const f100 = recipe.fatPer100g || Math.round((recipe.fatG || 0) * 100 / Math.max(gramsPerServing, 1) * 10) / 10;
      const c100 = recipe.carbsPer100g || Math.round((recipe.carbsG || 0) * 100 / Math.max(gramsPerServing, 1) * 10) / 10;
      const sat100 = Math.round((recipe.saturatedFatG || 0) * 100 / Math.max(gramsPerServing, 1) * 10) / 10;
      const sug100 = Math.round((recipe.sugarsG || 0) * 100 / Math.max(gramsPerServing, 1) * 10) / 10;
      const fib100 = Math.round((recipe.fiberG || 0) * 100 / Math.max(gramsPerServing, 1) * 10) / 10;
      const sod100 = Math.round((recipe.sodiumMg || 0) * 100 / Math.max(gramsPerServing, 1));

      document.getElementById("kcalServingBig").textContent = kcalServing;
      document.getElementById("gramsServingHint").textContent = t("gramsHint", {
        g: Math.round(gramsPerServing * mult),
        s: servingsCount
      });

      const totalMacros = Math.max(proteinServing + fatServing + carbsServing, 1);
      document.getElementById("barProtein").style.width = `${(proteinServing / totalMacros) * 100}%`;
      document.getElementById("barFat").style.width = `${(fatServing / totalMacros) * 100}%`;
      document.getElementById("barCarbs").style.width = `${(carbsServing / totalMacros) * 100}%`;

      const uG = t("unitG");
      const uK = t("unitKcal");
      const uMg = t("unitMg");

      document.getElementById("macroLegend").innerHTML = `
        <span>🟢 ${t("macroP")} <b>${proteinServing} ${uG}</b></span>
        <span>🟡 ${t("macroF")} <b>${fatServing} ${uG}</b></span>
        <span>🟠 ${t("macroC")} <b>${carbsServing} ${uG}</b></span>
      `;

      const rowsEl = document.getElementById("nutritionBreakdownRows");
      rowsEl.innerHTML = `
        <div class="nutr-table-row"><span>${t("rowEnergy")}</span><span>${kcal100} ${uK}</span><span>${kcalServing} ${uK}</span></div>
        <div class="nutr-table-row"><span>${t("rowFat")}</span><span>${f100} ${uG}</span><span>${fatServing} ${uG}</span></div>
        <div class="nutr-table-row nutr-sub-row"><span>${t("rowSatFat")}</span><span>${sat100} ${uG}</span><span>${satFatServing} ${uG}</span></div>
        <div class="nutr-table-row"><span>${t("rowCarbs")}</span><span>${c100} ${uG}</span><span>${carbsServing} ${uG}</span></div>
        <div class="nutr-table-row nutr-sub-row"><span>${t("rowSugars")}</span><span>${sug100} ${uG}</span><span>${sugarsServing} ${uG}</span></div>
        <div class="nutr-table-row"><span>${t("rowFiber")}</span><span>${fib100} ${uG}</span><span>${fiberServing} ${uG}</span></div>
        <div class="nutr-table-row"><span>${t("rowProtein")}</span><span>${p100} ${uG}</span><span>${proteinServing} ${uG}</span></div>
        <div class="nutr-table-row"><span>${t("rowSodium")}</span><span>${sod100} ${uMg}</span><span>${sodiumServing} ${uMg}</span></div>
      `;
    }

    function renderRecipe() {
      if (!currentRecipe) return;
      document.getElementById("servingsCount").textContent = currentServings;
      document.getElementById("baseServingsHint").textContent = t("baseServings", { n: currentRecipe.baseServings });
      const ratio = currentServings / (currentRecipe.baseServings || 1);

      const list = document.getElementById("ingredientsList");
      list.innerHTML = "";
      const items = currentRecipe.ingredients || [];
      document.getElementById("ingCount").textContent = items.length;

      items.forEach((ing) => {
        const row = document.createElement("div");
        row.className = "ing-row";
        const amountText = formatScaledAmount(ing.amount, ing.unit || "", ratio);
        row.innerHTML = `
          <span>${ing.name}</span>
          <span class="ing-amount">${amountText}</span>
        `;
        list.appendChild(row);
      });

      const tipEl = document.getElementById("chefTipBox");
      if (tipEl) {
        tipEl.textContent = currentRecipe.chefTip ? `${t("chefTipPrefix")}${currentRecipe.chefTip}` : "";
        tipEl.classList.toggle("hidden", !currentRecipe.chefTip);
      }

      const stepsEl = document.getElementById("stepsList");
      if (stepsEl) {
        const steps = Array.isArray(currentRecipe.steps) && currentRecipe.steps.length
          ? currentRecipe.steps
          : [t("defaultStep")];
        stepsEl.innerHTML = steps.map((s, idx) => `<div style="padding:6px 0; border-bottom:1px solid var(--border);"><b>${idx + 1}.</b> ${s}</div>`).join("");
      }

      const chk = document.getElementById("adaptAirfryerCheck");
      const isAf = Boolean(currentRecipe.isAirfryer || /аерогриль|мультипіч|air fryer/i.test(currentRecipe.title || ""));
      if (chk) chk.checked = isAf;

      renderNutritionCard(currentRecipe, currentServings);
    }

    async function generateRecipeInApp() {
      const inp = document.getElementById("recipeSearchInput");
      const statusEl = document.getElementById("recipeSearchStatus");
      const btn = document.getElementById("generateRecipeBtn");
      const query = (inp ? inp.value : "").trim();
      if (!query) {
        if (statusEl) statusEl.textContent = t("enterQueryHint");
        return;
      }
      if (btn) btn.disabled = true;
      if (statusEl) statusEl.textContent = t("generatingStatus");
      try {
        const res = await apiRequest("/api/generate-recipe", {
          method: "POST",
          body: JSON.stringify({ query })
        });
        if (res && res.recipe) {
          allRecipes = [res.recipe, ...allRecipes.filter((r) => String(r.id) !== String(res.recipe.id))];
          renderRecipeSelector();
          const sel = document.getElementById("recipeSelect");
          if (sel) sel.value = res.recipe.id;
          selectRecipe(res.recipe.id);
          if (inp) inp.value = "";
          if (statusEl) statusEl.textContent = t("generatedOk");
        }
      } catch (e) {
        if (statusEl) statusEl.textContent = "❌ " + (e.message || t("genFail"));
      } finally {
        if (btn) btn.disabled = false;
      }
    }

    async function toggleAdaptAirfryer(checked) {
      const statusEl = document.getElementById("airfryerAdaptStatus");
      if (!checked || !currentRecipe) {
        if (statusEl) statusEl.textContent = t("afDefaultStatus");
        return;
      }
      if (statusEl) statusEl.textContent = t("afAdapting");
      try {
        const res = await apiRequest("/api/adapt-airfryer", {
          method: "POST",
          body: JSON.stringify({ recipe: currentRecipe })
        });
        if (res && res.recipe) {
          currentRecipe = res.recipe;
          allRecipes = [res.recipe, ...allRecipes.filter((r) => String(r.id) !== String(res.recipe.id))];
          renderRecipeSelector();
          const sel = document.getElementById("recipeSelect");
          if (sel) sel.value = res.recipe.id;
          renderRecipe();
          if (statusEl) statusEl.textContent = t("afAdaptedOk");
        }
      } catch (e) {
        if (statusEl) statusEl.textContent = "❌ " + (e.message || t("afAdaptErr"));
        const chk = document.getElementById("adaptAirfryerCheck");
        if (chk) chk.checked = false;
      }
    }

    function changeServings(delta) {
      const next = Math.max(1, Math.min(100, currentServings + delta));
      if (next === currentServings) return;
      currentServings = next;
      renderRecipe();
    }

    function renderRecipeSelector() {
      const sel = document.getElementById("recipeSelect");
      if (!sel) return;
      sel.innerHTML = "";
      allRecipes.forEach((r) => {
        const opt = document.createElement("option");
        opt.value = r.id;
        opt.textContent = r.title;
        sel.appendChild(opt);
      });
    }

    function selectRecipe(recipeId) {
      const found = allRecipes.find((r) => String(r.id) === String(recipeId));
      if (!found) return;
      currentRecipe = found;
      currentServings = found.baseServings || 2;
      renderRecipe();
    }

    async function sendShoppingListToBot() {
      if (!currentRecipe) return;
      const ratio = currentServings / (currentRecipe.baseServings || 1);
      const lines = (currentRecipe.ingredients || []).map((ing) => {
        const amt = formatScaledAmount(ing.amount, ing.unit || "", ratio);
        return `• ${ing.name}${amt ? ` — ${amt}` : ""}`;
      });
      try {
        await apiRequest("/api/shopping-list", {
          method: "POST",
          body: JSON.stringify({
            title: currentRecipe.title,
            servings: currentServings,
            items: lines
          })
        });
        if (tg && tg.close) {
          tg.close();
        }
      } catch (e) {
        if (tg && tg.showAlert) {
          tg.showAlert(e.message || "Error");
        }
      }
    }

    function renderCollectionsView() {
      const colsEl = document.getElementById("collectionsChips");
      const boxEl = document.getElementById("collectionRecipesBox");
      if (!colsEl || !boxEl) return;

      const chips = [
        `<span class="list-chip ${selectedCollectionId === 0 ? 'active' : ''}" onclick="openCollectionInApp(0)">${t("generalChip")}</span>`
      ];
      userCollections.forEach((c) => {
        chips.push(
          `<span class="list-chip ${selectedCollectionId === c.id ? 'active' : ''}" onclick="openCollectionInApp(${c.id})">📁 ${c.name}</span>`
        );
      });
      colsEl.innerHTML = chips.join("");

      const filtered = allRecipes.filter((r) => r.id !== "golubtsi" && Number(r.collectionId || 0) === Number(selectedCollectionId));
      if (filtered.length === 0) {
        boxEl.innerHTML = `<div class="muted" style="padding:8px 0;">${t("colEmpty")}</div>`;
      } else {
        boxEl.innerHTML = filtered.map((r) => `
          <div class="ing-row" style="gap:8px;">
            <span style="cursor:pointer; flex:1;" onclick="openRecipeFromCollection('${r.id}')">🍽️ ${r.title}</span>
            <button type="button" class="icon-btn" onclick="openRecipeInBotChat('${r.id}')">${t("inChatBtn")}</button>
          </div>
        `).join("");
      }
    }

    async function openRecipeInBotChat(recipeId) {
      const found = allRecipes.find((r) => String(r.id) === String(recipeId)) || currentRecipe;
      if (!found) return;
      try {
        await apiRequest("/api/open-in-chat", {
          method: "POST",
          body: JSON.stringify({
            recipe: {
              title: found.title,
              servings: found.baseServings || 2,
              chef_tip: found.chefTip || "",
              kcal_per_serving: found.kcalPerServing || 0,
              protein_g: found.proteinG || 0,
              fat_g: found.fatG || 0,
              carbs_g: found.carbsG || 0,
              grams_per_serving: found.gramsPerServing || 250,
              kcal_per_100g: found.kcalPer100g || 0,
              protein_per_100g: found.proteinPer100g || 0,
              fat_per_100g: found.fatPer100g || 0,
              carbs_per_100g: found.carbsPer100g || 0,
              ingredients: found.ingredients || [],
              steps: found.steps || []
            }
          })
        });
        if (tg && tg.close) {
          tg.close();
        }
      } catch (e) {
        if (tg && tg.showAlert) {
          tg.showAlert(e.message || "Error");
        }
      }
    }

    function openCollectionInApp(colId) {
      selectedCollectionId = Number(colId);
      renderCollectionsView();
    }

    function openRecipeFromCollection(recipeId) {
      selectRecipe(recipeId);
      const sel = document.getElementById("recipeSelect");
      if (sel) sel.value = recipeId;
      switchTab("recipes");
    }

    function switchTab(tab) {
      document.getElementById("viewRecipes").classList.toggle("hidden", tab !== "recipes");
      document.getElementById("viewCollections").classList.toggle("hidden", tab !== "collections");
      document.getElementById("viewAirfryers").classList.toggle("hidden", tab !== "airfryers");
      document.getElementById("viewThemes").classList.toggle("hidden", tab !== "themes");
      document.getElementById("viewProfile").classList.toggle("hidden", tab !== "profile");

      document.getElementById("tabBtnRecipes").classList.toggle("active", tab === "recipes");
      document.getElementById("tabBtnCollections").classList.toggle("active", tab === "collections");
      document.getElementById("tabBtnAirfryers").classList.toggle("active", tab === "airfryers");
      document.getElementById("tabBtnProfile").classList.toggle("active", tab === "profile");
    }

    function getActiveUserId() {
      return tg && tg.initDataUnsafe && tg.initDataUnsafe.user ? String(tg.initDataUnsafe.user.id) : "";
    }

    function enforceAccountIsolation() {
      const currentId = getActiveUserId();
      const prevId = sessionStorage.getItem("iizhlab_active_uid");
      if (prevId && currentId && prevId !== currentId) {
        localStorage.clear();
        sessionStorage.clear();
      }
      if (currentId) {
        sessionStorage.setItem("iizhlab_active_uid", currentId);
      }
    }

    async function apiRequest(url, options = {}) {
      enforceAccountIsolation();
      const initData = tg ? (tg.initData || "") : "";
      if (!initData) {
        throw new Error(t("openInsideTg"));
      }
      const controller = new AbortController();
      const timerId = setTimeout(() => controller.abort(), 6000);
      try {
        const headers = Object.assign({}, options.headers || {}, {
          "Content-Type": "application/json",
          "X-Telegram-Init-Data": initData
        });
        const response = await fetch(url, Object.assign({}, options, {
          headers,
          cache: "no-store",
          signal: controller.signal
        }));
        const rawText = await response.text();
        let data = {};
        try {
          data = rawText ? JSON.parse(rawText) : {};
        } catch (_) {
          if (!response.ok) {
            throw new Error(`Server error (${response.status})`);
          }
          throw new Error("Invalid server response");
        }
        if (!response.ok) {
          throw new Error(data.error || `Request error (${response.status})`);
        }
        return data;
      } catch (e) {
        if (e && e.name === "AbortError") {
          throw new Error("Timeout");
        }
        throw e;
      } finally {
        clearTimeout(timerId);
      }
    }

    async function createCollection() {
      const inp = document.getElementById("newCollectionInput");
      const statusEl = document.getElementById("collectionStatus");
      const name = (inp.value || "").trim();
      if (!name) return;
      try {
        await apiRequest("/api/collections", { method: "POST", body: JSON.stringify({ name }) });
        inp.value = "";
        statusEl.textContent = t("colCreated");
        await loadUserState();
      } catch (e) {
        statusEl.textContent = e.message;
      }
    }

    async function addAirfryer() {
      const inp = document.getElementById("newAirfryerInput");
      const statusEl = document.getElementById("airfryerStatus");
      const model = (inp.value || "").trim();
      if (!model) return;
      try {
        await apiRequest("/api/airfryers", { method: "POST", body: JSON.stringify({ model }) });
        inp.value = "";
        statusEl.textContent = t("afAdded");
        await loadUserState();
      } catch (e) {
        statusEl.textContent = e.message;
      }
    }

    function renderProfileData(data) {
      document.getElementById("userTitle").textContent = data.name
        ? t("helloUser", { name: data.name })
        : t("userNum", { id: data.user_id });
      document.getElementById("userIdLine").textContent = `Telegram ID: ${data.user_id}`;
      const badge = document.getElementById("premBadge");
      if (data.is_premium) {
        badge.textContent = t("premBadge");
        badge.className = "badge prem";
        document.getElementById("premExpiry").textContent = data.expires_at
          ? t("validUntil", { dt: data.expires_at })
          : "";
      } else {
        badge.textContent = t("freeBadge");
        badge.className = "badge free";
        document.getElementById("premExpiry").textContent = t("weeklyUsed", { used: data.weekly_used });
      }
      document.getElementById("statsInfo").textContent = t("statsFmt", {
        fav: data.favorites_count,
        col: data.collections_count,
        af: data.airfryers_count
      });
    }

    let isLoadingUserState = false;
    async function loadUserState() {
      if (isLoadingUserState) return;
      isLoadingUserState = true;
      try {
        const data = await apiRequest("/api/me");
        lastProfilePayload = data;
        if (data.lang === "uk" || data.lang === "en") {
          currentLang = data.lang;
        }
        selectedTheme = data.theme || "terracotta";
        autoSeasonEnabled = Boolean(data.auto_season);
        applyLanguageToStaticUI();
        applyThemeToDocument();

        const params = new URLSearchParams(window.location.search);
        const targetToken = params.get("recipe") || "";
        let activeRecipeObj = null;

        if (targetToken) {
          try {
            const recResp = await apiRequest(`/api/recipe-token/${encodeURIComponent(targetToken)}`);
            if (recResp && recResp.recipe) {
              activeRecipeObj = recResp.recipe;
            }
          } catch (_) {}
        }

        const saved = Array.isArray(data.saved_recipes) ? data.saved_recipes : [];
        const samples = getSampleRecipes();
        allRecipes = activeRecipeObj ? [activeRecipeObj, ...saved, ...samples] : [...saved, ...samples];
        renderRecipeSelector();
        selectRecipe(allRecipes[0].id);

        userCollections = Array.isArray(data.collections) ? data.collections : [];
        renderCollectionsView();

        const afEl = document.getElementById("airfryersChips");
        if (Array.isArray(data.airfryers) && data.airfryers.length > 0) {
          afEl.innerHTML = data.airfryers.map((a) => `<span class="list-chip">🍟 ${a.model}</span>`).join("");
        } else {
          afEl.innerHTML = `<span class="muted">${t("afEmpty")}</span>`;
        }

        renderProfileData(data);
      } catch (err) {
        const uid = getActiveUserId();
        document.getElementById("userTitle").textContent = uid ? t("userNum", { id: uid }) : t("accessErr");
        document.getElementById("premBadge").textContent = t("freeBadge");
        document.getElementById("premBadge").className = "badge free";
        document.getElementById("statsInfo").textContent = err.message || "";
      } finally {
        isLoadingUserState = false;
      }
    }

    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") {
        loadUserState();
      }
    });
    window.addEventListener("pageshow", () => {
      loadUserState();
    });
    window.addEventListener("focus", () => {
      loadUserState();
    });

    allRecipes = getSampleRecipes();
    currentRecipe = allRecipes[0];
    applyLanguageToStaticUI();
    applyThemeToDocument();
    renderRecipeSelector();
    renderRecipe();
    (async () => {
      for (let i = 0; i < 4; i++) {
        if (tg && tg.initData) break;
        await new Promise((r) => setTimeout(r, 100));
      }
      await loadUserState();
    })();
  </script>
</body>
</html>
"""


def get_verified_user_from_request(request: web.Request) -> dict | None:
    init_data = request.headers.get("X-Telegram-Init-Data", "").strip()
    return verify_and_extract_tg_user(init_data, TOKEN)


async def webapp_index(request: web.Request) -> web.Response:
    return web.Response(
        text=WEBAPP_HTML,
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


# ===================== TELEGRAM BOT HANDLERS =====================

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
