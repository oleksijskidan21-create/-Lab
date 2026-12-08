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
from urllib.parse import quote, urlparse, unquote, parse_qsl, urlencode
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

TOKEN = os.getenv("TOKEN", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
SECRET_PASSWORD = os.getenv("SECRET_PASSWORD", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "0") or "0")

RAILWAY_DOMAIN = os.getenv("RAILWAY_PUBLIC_DOMAIN", "").strip()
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

def save_recipe_token(token: str, recipe: dict, source_url: str = "", user_id: int = 0):
    PENDING_RECIPE_BY_TOKEN[token] = {"recipe": recipe, "url": source_url}
    try:
        conn = sqlite3.connect(DB_FILE)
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
    title = re.sub(r"\s*\(на\s+\d+\s+порц\.?\)\s*$", "", first).strip()
    if not title:
        return None

    ingredients = []
    steps = []
    chef_tip = ""
    mode = ""
    for ln in lines[1:]:
        if ln.startswith("💡"):
            chef_tip = re.sub(r"^💡\s*Порада від шефа:\s*", "", ln).strip()
            continue
        if "Інгредієнти:" in ln:
            mode = "ing"
            continue
        if "Приготування:" in ln:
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
        conn = sqlite3.connect(DB_FILE)
        cursor = conn.cursor()
        cursor.execute("SELECT recipe_json, source_url FROM recipe_tokens WHERE token = ?", (token,))
        row = cursor.fetchone()
        if row and row[0]:
            conn.close()
            entry = {"recipe": json.loads(row[0]), "url": row[1] or ""}
            PENDING_RECIPE_BY_TOKEN[token] = entry
            return entry

        # Fallback 1: token formatted as "{user_id}_{fav_id}" from favorites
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

        # Fallback 2: match recipe title from the Telegram message against user's saved favorites
        uid_lookup = int(user_id or (int(parts[0]) if parts and parts[0].isdigit() else 0))
        title_hint = ""
        if fallback_msg_text:
            first_ln = fallback_msg_text.splitlines()[0].strip()
            first_ln = re.sub(r"^🍽️\s*", "", first_ln).strip()
            title_hint = re.sub(r"\s*\(на\s+\d+\s+порц\.?\)\s*$", "", first_ln).strip()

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

    # Fallback 3: parse directly from the message text on old messages
    parsed_from_msg = _parse_recipe_from_message_text(fallback_msg_text)
    if parsed_from_msg:
        entry = {"recipe": parsed_from_msg, "url": ""}
        save_recipe_token(token, parsed_from_msg, source_url="", user_id=user_id)
        return entry
    return None


CULINARY_FACTS_AND_HISTORY = [
    "📜 *Історичний факт:* У 1810 році Ніколя Аппер отримав премію від уряду Наполеона за винахід консервування їжі в скляних банках — це врятувало армію та мореплавців від цинги.",
    "🫒 *Кулінарна історія:* Перші згадки про оливкову олію датуються понад 4500 років тому на території сучасної Сирії та Леванту — її використовували не лише в їжі, а й для освітлення та косметики.",
    "🌶️ *Цікавий факт:* Коли чилі вперше потрапив до Європи після експедицій Колумба, його оцінили швидше як екзотичну приправу й ліки, а гостроту вимірюють за шкалою Сковілла (1912 рік).",
    "🍞 *Історія кухні:* Дріжджовий хліб з'явився ще в Стародавньому Єгипті — випадкове бродіння тіста біля теплої печі подарувало світові м'яку пористу випічку.",
    "🧂 *Факт про смак:* У 1908 році японський хімік Кікунае Ікеда виділив глутамат натрію з водоростей комбу й описав п'ятий базовий смак — *умамі* («приємний м'ясний/насичений смак»).",
    "🍝 *Кулінарна подія:* Томатний соус став класикою італійської пасти лише у XVIII столітті — до цього помідори довго вважали декоративними рослинами.",
    "🧊 *Цікаво знати:* Сучасний холодильник із компресорним циклом з'явився лише наприкінці XIX — початку XX століття, а до цього головними помічниками були льодовні, сіль і маринування.",
    "🍫 *Історична деталь:* У цивілізаціях мая та ацтеків какао пили переважно як гіркуватий пряний напій, а твердий шоколад у плитках з'явився вже у XIX столітті.",
]


I18N = {
    "uk": {
        "choose_lang": "🌐 Оберіть мову інтерфейсу / Choose language / Выберите язык:",
        "lang_set": "✅ Мову змінено на: <b>{lang_label}</b>",
        "start_msg": "Вітаю у <b>ЇжLab</b>!\nВаш ID: <code>{user_id}</code>\nСтатус: <b>{status_text}</b>\nМова: <b>{lang_label}</b>",
        "prem_active": "👑 Преміум активний",
        "free_tier": "Базовий тариф (10 рецептів/тиждень)",
        "webapp_btn": "📱 Відкрити ЇжLab App",
        "fav_btn": "⭐ Улюблені рецепти",
        "col_btn": "📁 Колекції",
        "af_btn": "🍟 Мої аерогрилі",
        "prof_btn": "👤 Профіль / Місто",
        "lang_btn": "🌐 Мова",
        "prem_buy_btn": "💎 ЇжLab Преміум",
        "prem_act_btn": "👑 Преміум Активно",
        "help_btn": "📖 Допомога",
        "help_text": "🍽️ Надішліть назву страви або посилання на рецепт, щоб отримати яскравий рецепт із КБЖВ, інгредієнтами та кроками приготування.",
        "gen_wait": "⏳ Готую яскравий рецепт із КБЖВ...",
        "gen_err": "Не вдалося згенерувати рецепт ({err}). Перевірте GEMINI_API_KEY або спробуйте ще раз.",
        "limit_reached": "Ви вичерпали тижневий ліміт (10 рецептів). Оформіть <b>💎 ЇжLab Преміум</b> для безлімітного доступу.",
        "cancel_btn": "❌ Скасувати",
        "cancelled": "Дію скасовано.",
        "save_btn": "⭐ Зберегти в колекцію",
        "shop_btn": "🛍 Список покупок (магазини)",
        "af_adapt_btn": "🍟 Адаптувати під аерогриль",
        "app_scale_btn": "📱 Змінити кількість продуктів в App",
        "orig_btn": "🔗 Дивитися оригінал",
        "shopping_header": "🛍 <b>Список покупок — {title}</b> ({servings} порц.):",
        "stores_title": "🏪 <b>Де купити{city_part} (сайти та додатки):</b>",
        "in_city": " у місті <b>{city}</b>",
        "stores_list": "• <a href=\"https://silpo.ua/\">Сільпо</a> — <a href=\"https://silpo.ua/mobile-app\">додаток Сільпо</a>\n• <a href=\"https://www.atbmarket.com/\">АТБ-Маркет</a> — <a href=\"https://www.atbmarket.com/app\">додаток АТБ</a>\n• <a href=\"https://varus.ua/\">VARUS</a> — <a href=\"https://varus.ua/uk/mobile-app\">додаток VARUS</a>\n• <a href=\"https://fozzyshop.ua/\">FOZZY / Доставка</a> — онлайн-замовлення та доставка",
        "prem_info_active": "👑 <b>Преміум підписка активна</b> для акаунту <code>{user_id}</code>.\nДіє до: <code>{exp}</code>",
        "prem_info_buy": "💎 <b>ЇжLab Преміум</b> прив'язується персонально до вашого Telegram-акаунту:\n• Безлімітна генерація рецептів\n• Необмежена кількість колекцій\n• Профілі ваших аерогрилів\n\nНатисніть кнопку нижче для оплати через Telegram Stars:",
        "buy_stars_btn": "⭐ Оформити на 30 днів (150 Stars)",
        "prem_invoice_title": "ЇжLab Преміум (30 днів)",
        "prem_invoice_desc": "Персональна підписка ЇжLab для Telegram ID {user_id}",
        "prem_invoice_label": "ЇжLab Преміум 30 днів",
        "prem_paid_ok": "🎉 Оплата успішна! Преміум активовано персонально для акаунту <code>{user_id}</code> на 30 днів.",
        "chef_tip": "Порада від шефа",
        "ingredients_hdr": "🛒 <b>Інгредієнти:</b>",
        "steps_hdr": "👨‍🍳 <b>Приготування:</b>",
        "kcal_per_serving": "🔥 <b>КБЖВ на порцію:</b> <b>{kcal} ккал</b> (~{grams} г) (🥩 Б: <b>{p} г</b>, 🧈 Ж: <b>{f} г</b>, 🌾 В: <b>{c} г</b>)",
        "kcal_per_100g": "⚖️ <b>КБЖВ на 100 г:</b> <b>{kcal100} ккал</b> (🥩 Б: <b>{p100} г</b>, 🧈 Ж: <b>{f100} г</b>, 🌾 В: <b>{c100} г</b>)",
        "source_line": "🔗 Джерело: {url}",
        "servings_short": "порц.",
        "af_label": "🍟 Аерогриль: <i>{models}</i>",
        "fav_general_title": "⭐ Загальні улюблені рецепти",
        "fav_col_title": "📁 Колекція: {name}",
        "fav_empty": "У цій папці поки немає збережених рецептів.\n",
        "fav_open_btn": "💬 Рецепт #{idx}",
        "fav_move_btn": "📂 В колекцію #{idx}",
        "fav_del_btn": "🗑 Видалити #{idx}",
        "fav_general_btn": "⭐ Загальні",
        "fav_new_col_btn": "➕ Створити нову колекцію",
        "col_list_title": "📁 <b>Ваші колекції рецептів:</b>",
        "col_limit_alert": "На базовому тарифі доступно до 3 колекцій. Потрібен Преміум.",
        "col_enter_name": "📁 Введіть назву нової колекції:",
        "col_created": "✅ Колекцію «{name}» створено!",
        "col_create_err": "Не вдалося створити колекцію (перевірте ліміт або унікальність назви).",
        "af_prem_only": "🍟 Керування профілями аерогрилів доступне лише з підпискою <b>ЇжLab Преміум</b>.",
        "af_list_title": "🍟 <b>Ваші аерогрилі:</b>",
        "af_empty": "Поки що не додано жодного пристрою.",
        "af_enter_model": "Надішліть назву моделі аерогриля, щоб додати її, або натисніть Скасувати:",
        "af_added": "✅ Аерогриль «{model}» додано!",
        "af_adapting": "🍟 Адаптую рецепт під аерогриль...",
        "af_adapt_err": "Не вдалося адаптувати під аерогриль: {err}",
        "prof_title": "👤 <b>Профіль</b>",
        "prof_name": "Ім'я",
        "prof_city": "Місто",
        "prof_plan": "Тариф",
        "prof_plan_prem": "👑 Преміум",
        "prof_plan_free": "Базовий",
        "prof_enter_city": "Надішліть нову назву міста для оновлення або натисніть Скасувати:",
        "city_updated": "✅ Місто оновлено: <b>{city}</b>",
        "rec_not_found": "Рецепт не знайдено або сесія спливла.",
        "rec_choose_col": "⭐ Оберіть колекцію для <b>{title}</b>:",
        "rec_saved": "⭐ Рецепт <b>{title}</b> збережено в улюблені!",
        "rec_saved_toast": "Збережено!",
        "move_choose_col": "📂 Оберіть колекцію для рецепта:",
        "back_btn": "⬅️ Назад",
        "moved_toast": "✅ Переміщено!",
        "deleted_toast": "🗑 Видалено",
        "start_explain_bot": "🤖 <b>Що робить ЇжLab:</b>\n• Генерує рецепти за назвою страви або посиланням (Instagram, YouTube, сайти)\n• Рахує КБЖВ на порцію та на 100 г\n• Масштабує інгредієнти під потрібну кількість порцій у Mini App та формує список покупок",
        "start_explain_prem": "💎 <b>Навіщо потрібен ЇжLab Преміум:</b>\n• Безлімітна генерація рецептів (на базовому тарифі — 10 рецептів/тиждень)\n• Необмежена кількість колекцій рецептів (на базовому — до 3)\n• Додавання та адаптація рецептів під моделі ваших аерогрилів",
        "quota_after_gen_free": "📊 <b>Ліміт базового тарифу:</b> використано <code>{used}/10</code> рецептів цього тижня. Залишилось завантажити: <b>{rem}</b>.\n⏳ Таймер ліміту скинеться: <b>{reset_str}</b>.",
        "quota_after_gen_prem": "👑 <b>ЇжLab Преміум:</b> ліміт генерації безлімітний.",
    },
    "en": {
        "choose_lang": "🌐 Оберіть мову інтерфейсу / Choose language / Выберите язык:",
        "lang_set": "✅ Language changed to: <b>{lang_label}</b>",
        "start_msg": "Welcome to <b>ЇжLab</b>!\nYour ID: <code>{user_id}</code>\nStatus: <b>{status_text}</b>\nLanguage: <b>{lang_label}</b>",
        "prem_active": "👑 Premium Active",
        "free_tier": "Free Tier (10 recipes/week)",
        "webapp_btn": "📱 Open ЇжLab App",
        "fav_btn": "⭐ Favorite Recipes",
        "col_btn": "📁 Collections",
        "af_btn": "🍟 My Air Fryers",
        "prof_btn": "👤 Profile / City",
        "lang_btn": "🌐 Language",
        "prem_buy_btn": "💎 ЇжLab Premium",
        "prem_act_btn": "👑 Premium Active",
        "help_btn": "📖 Help",
        "help_text": "🍽️ Send a dish name or a recipe link to get a clear recipe with macros, ingredients, and cooking steps.",
        "gen_wait": "⏳ Generating recipe with macros...",
        "gen_err": "Failed to generate recipe ({err}). Check GEMINI_API_KEY or try again.",
        "limit_reached": "You have reached your weekly limit (10 recipes). Upgrade to <b>💎 ЇжLab Premium</b> for unlimited access.",
        "cancel_btn": "❌ Cancel",
        "cancelled": "Action cancelled.",
        "save_btn": "⭐ Save to Collection",
        "shop_btn": "🛍 Shopping List (Stores)",
        "af_adapt_btn": "🍟 Adapt for Air Fryer",
        "app_scale_btn": "📱 Adjust Portions in App",
        "orig_btn": "🔗 View Original",
        "shopping_header": "🛍 <b>Shopping List — {title}</b> ({servings} serv.):",
        "stores_title": "🏪 <b>Where to buy{city_part} (websites & apps):</b>",
        "in_city": " in <b>{city}</b>",
        "stores_list": "• <a href=\"https://www.tesco.com/groceries/\">Tesco Groceries</a> — <a href=\"https://www.tesco.com/groceries/en-GB/shop\">online &amp; app</a>\n• <a href=\"https://www.sainsburys.co.uk/shop/gb/groceries\">Sainsbury's</a> — delivery &amp; Click+Collect\n• <a href=\"https://groceries.asda.com/\">Asda Groceries</a> — online store &amp; app\n• <a href=\"https://www.ocado.com/\">Ocado</a> — online grocery delivery",
        "prem_info_active": "👑 <b>Premium is active</b> for account <code>{user_id}</code>.\nValid until: <code>{exp}</code>",
        "prem_info_buy": "💎 <b>ЇжLab Premium</b> is linked personally to your Telegram account:\n• Unlimited recipe generation\n• Unlimited collections\n• Air fryer profiles\n\nTap below to pay with Telegram Stars:",
        "buy_stars_btn": "⭐ Get 30 Days (150 Stars)",
        "prem_invoice_title": "ЇжLab Premium (30 days)",
        "prem_invoice_desc": "Personal ЇжLab subscription for Telegram ID {user_id}",
        "prem_invoice_label": "ЇжLab Premium 30 days",
        "prem_paid_ok": "🎉 Payment successful! Premium activated for account <code>{user_id}</code> for 30 days.",
        "chef_tip": "Chef tip",
        "ingredients_hdr": "🛒 <b>Ingredients:</b>",
        "steps_hdr": "👨‍🍳 <b>Steps:</b>",
        "kcal_per_serving": "🔥 <b>Macros per serving:</b> <b>{kcal} kcal</b> (~{grams} g) (🥩 P: <b>{p} g</b>, 🧈 F: <b>{f} g</b>, 🌾 C: <b>{c} g</b>)",
        "kcal_per_100g": "⚖️ <b>Macros per 100 g:</b> <b>{kcal100} kcal</b> (🥩 P: <b>{p100} g</b>, 🧈 F: <b>{f100} g</b>, 🌾 C: <b>{c100} g</b>)",
        "source_line": "🔗 Source: {url}",
        "servings_short": "serv.",
        "af_label": "🍟 Air Fryer: <i>{models}</i>",
        "fav_general_title": "⭐ General Favorite Recipes",
        "fav_col_title": "📁 Collection: {name}",
        "fav_empty": "There are no saved recipes in this folder yet.\n",
        "fav_open_btn": "💬 Recipe #{idx}",
        "fav_move_btn": "📂 Move #{idx}",
        "fav_del_btn": "🗑 Delete #{idx}",
        "fav_general_btn": "⭐ General",
        "fav_new_col_btn": "➕ Create New Collection",
        "col_list_title": "📁 <b>Your Recipe Collections:</b>",
        "col_limit_alert": "Free tier supports up to 3 collections. Upgrade to Premium.",
        "col_enter_name": "📁 Enter a name for the new collection:",
        "col_created": "✅ Collection «{name}» created!",
        "col_create_err": "Could not create collection (check limit or duplicate name).",
        "af_prem_only": "🍟 Managing air fryer profiles is available with <b>ЇжLab Premium</b>.",
        "af_list_title": "🍟 <b>Your Air Fryers:</b>",
        "af_empty": "No devices added yet.",
        "af_enter_model": "Send your air fryer model name to add it, or tap Cancel:",
        "af_added": "✅ Air fryer «{model}» added!",
        "af_adapting": "🍟 Adapting recipe for air fryer...",
        "af_adapt_err": "Failed to adapt for air fryer: {err}",
        "prof_title": "👤 <b>Profile</b>",
        "prof_name": "Name",
        "prof_city": "City",
        "prof_plan": "Plan",
        "prof_plan_prem": "👑 Premium",
        "prof_plan_free": "Free",
        "prof_enter_city": "Send a new city name to update it, or tap Cancel:",
        "city_updated": "✅ City updated: <b>{city}</b>",
        "rec_not_found": "Recipe not found or session expired.",
        "rec_choose_col": "⭐ Choose a collection for <b>{title}</b>:",
        "rec_saved": "⭐ Recipe <b>{title}</b> saved to favorites!",
        "rec_saved_toast": "Saved!",
        "move_choose_col": "📂 Choose a collection for the recipe:",
        "back_btn": "⬅️ Back",
        "moved_toast": "✅ Moved!",
        "deleted_toast": "🗑 Deleted",
        "start_explain_bot": "🤖 <b>What ЇжLab does:</b>\n• Generates recipes from a dish name or link (Instagram, YouTube, websites)\n• Calculates macros (calories, protein, fat, carbs) per serving and per 100 g\n• Scales ingredients by servings in the Mini App and creates shopping lists",
        "start_explain_prem": "💎 <b>Why get ЇжLab Premium:</b>\n• Unlimited recipe generation (Free tier: 10 recipes/week)\n• Unlimited recipe collections (Free tier: up to 3)\n• Air fryer profiles and tailored air fryer recipe adaptation",
        "quota_after_gen_free": "📊 <b>Free tier limit:</b> <code>{used}/10</code> recipes used this week. Remaining: <b>{rem}</b>.\n⏳ Limit timer resets: <b>{reset_str}</b>.",
        "quota_after_gen_prem": "👑 <b>ЇжLab Premium:</b> unlimited recipe generation.",
    },
    "ru": {
        "choose_lang": "🌐 Оберіть мову інтерфейсу / Choose language / Выберите язык:",
        "lang_set": "✅ Язык изменён на: <b>{lang_label}</b>",
        "start_msg": "Добро пожаловать в <b>ЇжLab</b>!\nВаш ID: <code>{user_id}</code>\nСтатус: <b>{status_text}</b>\nЯзык: <b>{lang_label}</b>",
        "prem_active": "👑 Премиум активен",
        "free_tier": "Базовый тариф (10 рецептов/неделю)",
        "webapp_btn": "📱 Открыть ЇжLab App",
        "fav_btn": "⭐ Избранные рецепты",
        "col_btn": "📁 Коллекции",
        "af_btn": "🍟 Мои аэрогрили",
        "prof_btn": "👤 Профиль / Город",
        "lang_btn": "🌐 Язык",
        "prem_buy_btn": "💎 ЇжLab Премиум",
        "prem_act_btn": "👑 Премиум Активен",
        "help_btn": "📖 Помощь",
        "help_text": "🍽️ Отправьте название блюда или ссылку на рецепт, чтобы получить рецепт с КБЖУ, ингредиентами и шагами приготовления.",
        "gen_wait": "⏳ Готовлю рецепт с КБЖУ...",
        "gen_err": "Не удалось сгенерировать рецепт ({err}). Проверьте GEMINI_API_KEY или попробуйте снова.",
        "limit_reached": "Вы исчерпали недельный лимит (10 рецептов). Оформите <b>💎 ЇжLab Премиум</b> для безлимитного доступа.",
        "cancel_btn": "❌ Отмена",
        "cancelled": "Действие отменено.",
        "save_btn": "⭐ Сохранить в коллекцию",
        "shop_btn": "🛍 Список покупок (магазины)",
        "af_adapt_btn": "🍟 Адаптировать под аэрогриль",
        "app_scale_btn": "📱 Изменить порции в App",
        "orig_btn": "🔗 Открыть оригинал",
        "shopping_header": "🛍 <b>Список покупок — {title}</b> ({servings} порц.):",
        "stores_title": "🏪 <b>Где купить{city_part} (сайты и приложения):</b>",
        "in_city": " в городе <b>{city}</b>",
        "stores_list": "• <a href=\"https://instacart.com/\">Instacart</a> — доставка продуктов и маркетплейсы\n• <a href=\"https://www.carrefour.com/\">Carrefour</a> — гипермаркеты и онлайн-заказ\n• <a href=\"https://www.lidl.com/\">Lidl</a> — супермаркеты и еженедельные акции",
        "prem_info_active": "👑 <b>Премиум подписка активна</b> для аккаунта <code>{user_id}</code>.\nДействует до: <code>{exp}</code>",
        "prem_info_buy": "💎 <b>ЇжLab Премиум</b> привязывается персонально к вашему Telegram-аккаунту:\n• Безлимитная генерация рецептов\n• Неограниченное количество коллекций\n• Профили ваших аэрогрилей\n\nНажмите кнопку ниже для оплаты через Telegram Stars:",
        "buy_stars_btn": "⭐ Оформить на 30 дней (150 Stars)",
        "prem_invoice_title": "ЇжLab Премиум (30 дней)",
        "prem_invoice_desc": "Персональная подписка ЇжLab для Telegram ID {user_id}",
        "prem_invoice_label": "ЇжLab Премиум 30 дней",
        "prem_paid_ok": "🎉 Оплата прошла! Премиум активирован персонально для аккаунта <code>{user_id}</code> на 30 дней.",
        "chef_tip": "Совет от шефа",
        "ingredients_hdr": "🛒 <b>Ингредиенты:</b>",
        "steps_hdr": "👨‍🍳 <b>Приготовление:</b>",
        "kcal_per_serving": "🔥 <b>КБЖУ на порцию:</b> <b>{kcal} ккал</b> (~{grams} г) (🥩 Б: <b>{p} г</b>, 🧈 Ж: <b>{f} г</b>, 🌾 У: <b>{c} г</b>)",
        "kcal_per_100g": "⚖️ <b>КБЖУ на 100 г:</b> <b>{kcal100} ккал</b> (🥩 Б: <b>{p100} г</b>, 🧈 Ж: <b>{f100} г</b>, 🌾 У: <b>{c100} г</b>)",
        "source_line": "🔗 Источник: {url}",
        "servings_short": "порц.",
        "af_label": "🍟 Аэрогриль: <i>{models}</i>",
        "fav_general_title": "⭐ Общие избранные рецепты",
        "fav_col_title": "📁 Коллекция: {name}",
        "fav_empty": "В этой папке пока нет сохранённых рецептов.\n",
        "fav_open_btn": "💬 Рецепт #{idx}",
        "fav_move_btn": "📂 В коллекцию #{idx}",
        "fav_del_btn": "🗑 Удалить #{idx}",
        "fav_general_btn": "⭐ Общие",
        "fav_new_col_btn": "➕ Создать новую коллекцию",
        "col_list_title": "📁 <b>Ваши коллекции рецептов:</b>",
        "col_limit_alert": "На базовом тарифе доступно до 3 коллекций. Нужен Премиум.",
        "col_enter_name": "📁 Введите название новой коллекции:",
        "col_created": "✅ Коллекция «{name}» создана!",
        "col_create_err": "Не удалось создать коллекцию (проверьте лимит или уникальность названия).",
        "af_prem_only": "🍟 Управление профилями аэрогрилей доступно только с подпиской <b>ЇжLab Премиум</b>.",
        "af_list_title": "🍟 <b>Ваши аэрогрили:</b>",
        "af_empty": "Пока не добавлено ни одного устройства.",
        "af_enter_model": "Отправьте название модели аэрогриля, чтобы добавить её, или нажмите Отмена:",
        "af_added": "✅ Аэрогриль «{model}» добавлен!",
        "af_adapting": "🍟 Адаптирую рецепт под аэрогриль...",
        "af_adapt_err": "Не удалось адаптировать под аэрогриль: {err}",
        "prof_title": "👤 <b>Профиль</b>",
        "prof_name": "Имя",
        "prof_city": "Город",
        "prof_plan": "Тариф",
        "prof_plan_prem": "👑 Премиум",
        "prof_plan_free": "Базовый",
        "prof_enter_city": "Отправьте новое название города для обновления или нажмите Отмена:",
        "city_updated": "✅ Город обновлён: <b>{city}</b>",
        "rec_not_found": "Рецепт не найден или сессия истекла.",
        "rec_choose_col": "⭐ Выберите коллекцию для <b>{title}</b>:",
        "rec_saved": "⭐ Рецепт <b>{title}</b> сохранён в избранное!",
        "rec_saved_toast": "Сохранено!",
        "move_choose_col": "📂 Выберите коллекцию для рецепта:",
        "back_btn": "⬅️ Назад",
        "moved_toast": "✅ Перемещено!",
        "deleted_toast": "🗑 Удалено",
        "start_explain_bot": "🤖 <b>Что умеет ЇжLab:</b>\n• Генерирует рецепты по названию блюда или ссылке (Instagram, YouTube, сайты)\n• Считает КБЖУ на порцию и на 100 г\n• Масштабирует ингредиенты под порции в Mini App и формирует список покупок",
        "start_explain_prem": "💎 <b>Зачем нужен ЇжLab Премиум:</b>\n• Безлимитная генерация рецептов (на базовом тарифе — 10 рецептов/неделю)\n• Неограниченное количество коллекций (на базовом — до 3)\n• Профили аэрогрилей и адаптация рецептов под ваши модели",
        "quota_after_gen_free": "📊 <b>Лимит базового тарифа:</b> использовано <code>{used}/10</code> рецептов на этой неделе. Осталось загрузить: <b>{rem}</b>.\n⏳ Таймер лимита сбросится: <b>{reset_str}</b>.",
        "quota_after_gen_prem": "👑 <b>ЇжLab Премиум:</b> безлимитная генерация рецептов.",
    },
}

LANG_TARGET_NAME = {
    "uk": "українською мовою",
    "en": "in English",
    "ru": "на русском языке",
}

def tr(lang: str, key: str, **kwargs) -> str:
    safe_lang = lang if lang in I18N else "uk"
    template = I18N[safe_lang].get(key) or I18N["uk"].get(key) or key
    return template.format(**kwargs) if kwargs else template

def build_language_keyboard():
    builder = InlineKeyboardBuilder()
    builder.button(text="🇺🇦 Українська", callback_data="set_lang:uk")
    builder.button(text="🇬🇧 English", callback_data="set_lang:en")
    builder.button(text="🇷🇺 Русский", callback_data="set_lang:ru")
    builder.adjust(3)
    return builder.as_markup()

BASE_DIR = Path(__file__).resolve().parent
DB_DIR = "/data" if os.path.isdir("/data") else str(BASE_DIR)
DB_FILE = os.path.join(DB_DIR, "recipes_lab.db")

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


def get_main_keyboard(is_prem: bool = False, lang: str = "uk"):
    prem_badge = tr(lang, "prem_act_btn") if is_prem else tr(lang, "prem_buy_btn")
    rows = []
    if WEBAPP_URL and WEBAPP_URL.startswith("https://"):
        rows.append([KeyboardButton(text=tr(lang, "webapp_btn"), web_app=WebAppInfo(url=WEBAPP_URL))])
    rows.extend([
        [
            KeyboardButton(text=tr(lang, "fav_btn")),
            KeyboardButton(text=tr(lang, "col_btn"))
        ],
        [
            KeyboardButton(text=tr(lang, "af_btn")),
            KeyboardButton(text=tr(lang, "prof_btn"))
        ],
        [
            KeyboardButton(text=prem_badge),
            KeyboardButton(text=tr(lang, "lang_btn"))
        ],
        [
            KeyboardButton(text=tr(lang, "help_btn"))
        ]
    ])
    placeholder_map = {
        "uk": "Надішли посилання на рецепт або назву страви...",
        "en": "Send a dish name or recipe link...",
        "ru": "Отправьте название блюда или ссылку на рецепт...",
    }
    return ReplyKeyboardMarkup(
        keyboard=rows,
        resize_keyboard=True,
        input_field_placeholder=placeholder_map.get(lang, placeholder_map["uk"])
    )


def get_cancel_keyboard(callback_data: str = "cancel_any_input", lang: str = "uk"):
    builder = InlineKeyboardBuilder()
    builder.button(text=tr(lang, "cancel_btn"), callback_data=callback_data)
    builder.adjust(1)
    return builder.as_markup()


def clear_all_waiting_states(user_id: int):
    WAITING_FOR_AIRFRYER.discard(user_id)
    WAITING_FOR_COLLECTION_NAME.discard(user_id)
    WAITING_FOR_ONBOARDING_NAME.discard(user_id)
    WAITING_FOR_ONBOARDING_CITY.discard(user_id)
    WAITING_FOR_CITY_UPDATE.discard(user_id)


def init_db():
    conn = sqlite3.connect(DB_FILE)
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
    for col_def in ("theme TEXT DEFAULT 'terracotta'", "auto_season INTEGER DEFAULT 0", "lang TEXT DEFAULT 'uk'"):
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

# Користувачі з підтвердженою оплатою / тестуванням після очистки бази:
# Можна задати через env PREMIUM_RESTORE_IDS="123456789,987654321" (через кому)
_RESTORE_IDS_RAW = os.getenv("PREMIUM_RESTORE_IDS", "").strip()
RESTORED_PREMIUM_USER_IDS = {
    int(x.strip()) for x in _RESTORE_IDS_RAW.split(",") if x.strip().isdigit()
}


def restore_premium_if_needed(user_id: int, days: int = 30) -> bool:
    """Автоматично відновлює 30-денний Преміум для ID зі списку відновлення, якщо запис у БД відсутній або вичерпаний."""
    if not user_id or int(user_id) not in RESTORED_PREMIUM_USER_IDS:
        return False
    uid = int(user_id)
    try:
        conn = sqlite3.connect(DB_FILE)
        cursor = conn.cursor()
        cursor.execute("SELECT expires_at, is_active FROM user_subscriptions WHERE user_id = ?", (uid,))
        row = cursor.fetchone()
        conn.close()
        if row and row[1] and row[0]:
            exp_date = datetime.strptime(row[0], "%Y-%m-%d %H:%M:%S")
            if datetime.now() < exp_date:
                return True
        return activate_user_premium(
            uid,
            days=days,
            charge_id=f"restore_{uid}_{datetime.now().strftime('%Y%m%d')}",
            amount=150,
            currency="XTR",
        )
    except Exception as e:
        logging.warning("Помилка автовідновлення преміум для %s: %s", uid, e)
        return False


def get_weekly_reset_info(user_id: int, lang: str = "uk") -> dict:
    used = get_weekly_usage(user_id)
    limit_total = 10
    rem = max(0, limit_total - used)
    now = datetime.now()
    days_until_monday = (7 - now.weekday()) % 7
    if days_until_monday == 0:
        days_until_monday = 7
    next_reset = (now + timedelta(days=days_until_monday)).replace(hour=0, minute=0, second=0, microsecond=0)
    delta = next_reset - now
    total_hours = max(0, int(delta.total_seconds() // 3600))
    days_left = total_hours // 24
    hours_left = total_hours % 24
    date_part = next_reset.strftime("%d.%m.%Y %H:%M")
    if lang == "en":
        reset_str = f"{date_part} (in {days_left}d {hours_left}h)"
    elif lang == "ru":
        reset_str = f"{date_part} (через {days_left}д {hours_left}ч)"
    else:
        reset_str = f"{date_part} (через {days_left}д {hours_left}год)"
    return {
        "used": used,
        "limit": limit_total,
        "remaining": rem,
        "reset_at": next_reset.strftime("%Y-%m-%d %H:%M:%S"),
        "reset_str": reset_str,
    }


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


ALLOWED_LANGS = {"uk", "en", "ru"}

LANG_LABELS = {
    "uk": "🇺🇦 Українська",
    "en": "🇬🇧 English",
    "ru": "🇷🇺 Русский",
}

def get_user_profile(user_id: int):
    conn = sqlite3.connect(DB_FILE)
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


def set_user_lang(user_id: int, lang: str):
    safe_lang = lang if lang in ALLOWED_LANGS else "uk"
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO user_profiles (user_id, name, city, lang)
        VALUES (?, '', '', ?)
        ON CONFLICT(user_id) DO UPDATE SET lang=excluded.lang
        """,
        (user_id, safe_lang)
    )
    conn.commit()
    conn.close()


def set_user_name(user_id: int, name: str):
    conn = sqlite3.connect(DB_FILE)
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
    conn = sqlite3.connect(DB_FILE)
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
    conn = sqlite3.connect(DB_FILE)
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
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT expires_at, is_active FROM user_subscriptions WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()
    conn.close()
    if row and row[1] and row[0]:
        try:
            exp_date = datetime.strptime(row[0], "%Y-%m-%d %H:%M:%S")
            if datetime.now() < exp_date:
                return True
        except Exception:
            pass
    if user_id in RESTORED_PREMIUM_USER_IDS:
        return restore_premium_if_needed(user_id, days=30)
    return False


def get_premium_expires_at(user_id: int) -> str:
    if user_id == ADMIN_ID and ADMIN_ID != 0:
        return "Безстроково (Admin)"
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT expires_at, is_active FROM user_subscriptions WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()
    conn.close()
    if row and row[1] and row[0]:
        return row[0]
    return ""


def activate_user_premium(user_id: int, days: int = 30, charge_id: str = "", amount: int = 0, currency: str = "XTR"):
    user_id = int(user_id)
    conn = sqlite3.connect(DB_FILE)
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
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("INSERT INTO user_appliances (user_id, airfryer_model) VALUES (?, ?)", (user_id, model_name.strip()))
    af_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return af_id


def db_get_airfryers(user_id: int):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT id, airfryer_model FROM user_appliances WHERE user_id = ?", (user_id,))
    rows = cursor.fetchall()
    conn.close()
    return [{"id": r[0], "model": r[1]} for r in rows]


def get_weekly_usage(user_id: int) -> int:
    week_str = datetime.now().strftime("%Y-%W")
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT count FROM recipe_usage WHERE user_id = ? AND week_str = ?", (user_id, week_str))
    row = cursor.fetchone()
    conn.close()
    return row[0] if row else 0


def check_and_increment_recipe_limit(user_id: int) -> bool:
    if is_user_premium(user_id):
        return True
    week_str = datetime.now().strftime("%Y-%W")
    conn = sqlite3.connect(DB_FILE)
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
    conn = sqlite3.connect(DB_FILE)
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
    conn = sqlite3.connect(DB_FILE)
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
    conn = sqlite3.connect(DB_FILE)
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
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM favorites WHERE user_id = ? AND rowid = ?", (user_id, fav_id))
    conn.commit()
    deleted = cursor.rowcount > 0
    conn.close()
    return deleted


def db_get_collections(user_id: int):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT id, name FROM user_collections WHERE user_id = ? ORDER BY id ASC", (user_id,))
    rows = cursor.fetchall()
    conn.close()
    return [{"id": row[0], "name": row[1]} for row in rows]


def db_add_collection(user_id: int, name: str):
    cols = db_get_collections(user_id)
    if not is_user_premium(user_id) and len(cols) >= 3:
        return None
    conn = sqlite3.connect(DB_FILE)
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


def build_favorites_message(user_id: int, collection_id: int = 0, lang: str = None):
    if not lang:
        lang = get_user_profile(user_id).get("lang", "uk")
    favs = db_get_favorites(user_id, collection_id)
    cols = db_get_collections(user_id)

    col_name = tr(lang, "fav_general_title")
    if collection_id != 0:
        found_col = next((c for c in cols if c["id"] == collection_id), None)
        if found_col:
            col_name = tr(lang, "fav_col_title", name=_strip_md_for_plain(found_col['name']))

    text = f"{col_name}\n\n"
    if not favs:
        text += tr(lang, "fav_empty")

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
                builder.button(text=tr(lang, "fav_open_btn", idx=idx), callback_data=f"open_fav:{fav_id}")
                row_sizes.append(2)
            else:
                row_sizes.append(1)
        elif item.get("data"):
            builder.button(text=f"💬 {idx}. {title[:14]}...", callback_data=f"open_fav:{fav_id}")
            row_sizes.append(1)

        if cols:
            builder.button(text=tr(lang, "fav_move_btn", idx=idx), callback_data=f"move_fav_menu:{fav_id}:{collection_id}")
            builder.button(text=tr(lang, "fav_del_btn", idx=idx), callback_data=f"del_fav:{fav_id}:{collection_id}")
            row_sizes.append(2)
        else:
            builder.button(text=f"{tr(lang, 'fav_del_btn', idx=idx)}. {title[:14]}", callback_data=f"del_fav:{fav_id}:{collection_id}")
            row_sizes.append(1)

    if cols:
        if collection_id != 0:
            builder.button(text=tr(lang, "fav_general_btn"), callback_data="show_col:0")
            row_sizes.append(1)
        for c in cols:
            if c["id"] != collection_id:
                builder.button(text=f"📁 {c['name']}", callback_data=f"show_col:{c['id']}")
                row_sizes.append(1)

    builder.button(text=tr(lang, "fav_new_col_btn"), callback_data="new_collection_prompt")
    row_sizes.append(1)

    builder.adjust(*row_sizes)
    return text, builder.as_markup()


def build_recipe_action_keyboard(token: str, source_url: str = "", lang: str = "uk"):
    builder = InlineKeyboardBuilder()
    builder.button(text=tr(lang, "save_btn"), callback_data=f"rec_save:{token}")
    builder.button(text=tr(lang, "shop_btn"), callback_data=f"rec_shop:{token}")
    builder.button(text=tr(lang, "af_adapt_btn"), callback_data=f"rec_af:{token}")
    if WEBAPP_URL and WEBAPP_URL.startswith("https://"):
        builder.button(
            text=tr(lang, "app_scale_btn"),
            web_app=WebAppInfo(url=f"{WEBAPP_URL}?recipe={quote(token)}")
        )
    if source_url and source_url.startswith(("http://", "https://")):
        builder.button(text=tr(lang, "orig_btn"), url=source_url)
    builder.adjust(1)
    return builder.as_markup()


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
    """Збирає метадані сторінки, опис/підпис та підказки зі сторінки або oEmbed."""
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
                    og_title = re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']', raw, re.I)
                    og_desc = re.search(r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']+)["\']', raw, re.I)
                    name_desc = re.search(r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)["\']', raw, re.I)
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
        raise RuntimeError("Не вказано GEMINI_API_KEY у змінних середовища Railway.")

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

    raise RuntimeError(" | ".join(errors[-3:]) if errors else "Порожня відповідь від Gemini")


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
        raise ValueError("JSON не є об'єктом")

    title = str(data.get("title") or fallback_title or "Смачний рецепт").strip()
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

    chef_tip = str(data.get("chef_tip") or "Готуйте на помірному вогні та дайте страві настоятися кілька хвилин перед подачею.").strip()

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
        raise ValueError("Порожній рецепт у відповіді моделі")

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


def format_bright_recipe_message(recipe: dict, airfryers: list[dict], source_url: str = "", show_airfryer: bool = False, lang: str = "uk") -> str:
    safe_title = _strip_md_for_plain(recipe["title"])
    lines = [
        f"🍽️ *{safe_title}* ({tr(lang, 'servings_short')}: *{recipe['servings']}*)",
    ]
    if show_airfryer and airfryers:
        af_names = ", ".join(_strip_md_for_plain(a["model"]) for a in airfryers)
        lines.append(f"🍟 {tr(lang, 'af_btn')}: _{af_names}_")

    if recipe.get("chef_tip"):
        lines.append("")
        lines.append(f"💡 *{tr(lang, 'chef_tip')}:* {_strip_md_for_plain(recipe['chef_tip'])}")

    lines.append("")
    lines.append(f"🛒 *{tr(lang, 'ingredients_hdr').replace('🛒 ', '').replace('<b>', '').replace('</b>', '')}*")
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
        lines.append(f"👨‍🍳 *{tr(lang, 'steps_hdr').replace('👨‍🍳 ', '').replace('<b>', '').replace('</b>', '')}*")
        for idx, step in enumerate(recipe["steps"], 1):
            clean_step = _strip_md_for_plain(step)
            lines.append(f"{idx}. {clean_step}")

    lines.append("")
    lines.append(
        tr(
            lang,
            "kcal_per_serving",
            kcal=recipe["kcal_per_serving"],
            grams=recipe["grams_per_serving"],
            p=recipe["protein_g"],
            f=recipe["fat_g"],
            c=recipe["carbs_g"],
        ).replace("<b>", "*").replace("</b>", "*")
    )
    lines.append(
        tr(
            lang,
            "kcal_per_100g",
            kcal100=recipe.get("kcal_per_100g", 0),
            p100=recipe.get("protein_per_100g", 0),
            f100=recipe.get("fat_per_100g", 0),
            c100=recipe.get("carbs_per_100g", 0),
        ).replace("<b>", "*").replace("</b>", "*")
    )

    if source_url:
        lines.append("")
        lines.append(tr(lang, "source_line", url=source_url))

    return "\n".join(lines)


async def generate_recipe_payload(query_text: str, user_id: int, lang: str = "uk") -> tuple[dict, str, str]:
    source_url = ""
    link_meta = None
    if query_text.startswith("http://") or query_text.startswith("https://"):
        source_url = query_text.strip()
        link_meta = await fetch_link_context(source_url)

    airfryers = db_get_airfryers(user_id)
    lang_desc = LANG_TARGET_NAME.get(lang, LANG_TARGET_NAME["uk"])

    context_block = f"User query: {query_text}"
    if link_meta:
        context_block += (
            f"\nURL: {source_url}"
            f"\nTitle/caption: {link_meta.get('title', '')}"
            f"\nAuthor: {link_meta.get('author', '')}"
            f"\nDescription: {link_meta.get('description', '')}"
        )

    prompt = (
        f"{context_block}\n"
        f"Target language for all text fields: {lang_desc}.\n"
        "Return ONLY valid JSON (no extra text before or after JSON) with this structure:\n"
        "{\n"
        f'  "title": "Exact dish name {lang_desc}",\n'
        f'  "chef_tip": "Short practical chef tip {lang_desc}",\n'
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
        f'    {{"name": "Ingredient name {lang_desc}", "amount": 200, "unit": "g"}}\n'
        "  ],\n"
        f'  "steps": ["Step 1 {lang_desc}", "Step 2 {lang_desc}"]\n'
        "}\n"
        f"Rules: if the title or description specifies a dish, generate THAT exact dish with authentic ingredients and steps. Fill all text fields {lang_desc}."
    )

    raw_response = await asyncio.to_thread(generate_with_fallback, prompt, bool(source_url))
    fallback_title = (link_meta.get("title") if link_meta else "") or "Recipe"
    recipe_dict = parse_structured_recipe_json(raw_response, fallback_title)
    formatted_msg = format_bright_recipe_message(recipe_dict, airfryers, source_url=source_url, show_airfryer=False, lang=lang)
    return recipe_dict, formatted_msg, source_url


async def adapt_recipe_for_airfryer(recipe: dict, airfryer_models: list[str], lang: str = "uk") -> dict:
    af_str = ", ".join(airfryer_models) if airfryer_models else "air fryer"
    lang_desc = LANG_TARGET_NAME.get(lang, LANG_TARGET_NAME["uk"])
    prompt = (
        f"Adapt this recipe for {af_str} {lang_desc}. Return ONLY valid JSON in the exact same structure as input, "
        f"with air fryer temperature and time in steps:\n{json.dumps(recipe, ensure_ascii=False)}"
    )
    raw = await asyncio.to_thread(generate_with_fallback, prompt, False)
    suffix = {"uk": "в аерогрилі", "en": "(Air Fryer)", "ru": "в аэрогриле"}.get(lang, "в аерогрилі")
    adapted = parse_structured_recipe_json(raw, f"{recipe['title']} {suffix}")
    if suffix.lower() not in adapted["title"].lower():
        adapted["title"] = f"{adapted['title']} {suffix}"
    return adapted


# ===================== MINI APP (WEBAPP) API ТА ІЗОЛЯЦІЯ АКАУНТІВ =====================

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
    }
    body[data-theme="terracotta"] {
      --bg: #f6efe6; --card: #fffaf4; --card-soft: #ede2d4;
      --text: #2a211b; --muted: #6f6257; --accent: #b84a27; --accent-2: #4f6f3a;
      --accent-text: #ffffff; --border: #e2d5c5;
    }
    body[data-theme="dark"] {
      --bg: #141413; --card: #1f1e1c; --card-soft: #2b2926;
      --text: #f3efe9; --muted: #a89f94; --accent: #d97736; --accent-2: #6b8e4e;
      --accent-text: #ffffff; --border: #33302c;
    }
    body[data-theme="spring"] {
      --bg: #f8f2f4; --card: #ffffff; --card-soft: #f0e3e7;
      --text: #2b1e23; --muted: #766169; --accent: #c95d7d; --accent-2: #5b8c5a;
      --accent-text: #ffffff; --border: #e7d4da;
    }
    body[data-theme="summer"] {
      --bg: #f1f7f6; --card: #ffffff; --card-soft: #e1efec;
      --text: #1b2c2b; --muted: #5b7270; --accent: #1d8a8a; --accent-2: #d9a420;
      --accent-text: #ffffff; --border: #cde2df;
    }
    body[data-theme="autumn"] {
      --bg: #f7efe5; --card: #fffaf3; --card-soft: #eedec9;
      --text: #2f2014; --muted: #7b6450; --accent: #c45d1e; --accent-2: #b88b1e;
      --accent-text: #ffffff; --border: #e4cfb6;
    }
    body[data-theme="halloween"] {
      --bg: #181322; --card: #231c31; --card-soft: #312744;
      --text: #f5effc; --muted: #a99bc2; --accent: #f26b1d; --accent-2: #7e3ff2;
      --accent-text: #ffffff; --border: #3a2e52;
    }
    body[data-theme="christmas"] {
      --bg: #f6efe6; --card: #fffaf4; --card-soft: #ebe0d3;
      --text: #241916; --muted: #6c5d56; --accent: #9e1b24; --accent-2: #1f5c3a;
      --accent-text: #ffffff; --border: #e0d2c3;
    }
    body[data-theme="winter"] {
      --bg: #eff5f9; --card: #ffffff; --card-soft: #dfeaf2;
      --text: #182633; --muted: #5a6f82; --accent: #2b7bb9; --accent-2: #6ea8d8;
      --accent-text: #ffffff; --border: #cbe0ee;
    }

    * { box-sizing: border-box; }
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      margin: 0; padding: 16px;
      background: var(--bg); color: var(--text);
      transition: background 0.2s ease, color 0.2s ease;
    }
    .topbar { display: flex; align-items: center; justify-content: space-between; margin-bottom: 14px; }
    .topbar h1 { margin: 0; font-size: 22px; }
    .icon-btn {
      width: auto; margin: 0; padding: 8px 12px; border-radius: 999px;
      background: var(--card); color: var(--text); border: 1px solid var(--border);
      font-size: 13px; font-weight: 600; cursor: pointer;
    }
    .card {
      background: var(--card); border: 1px solid var(--border);
      border-radius: 16px; padding: 16px; margin-bottom: 14px;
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
      width: 38px; height: 38px; border-radius: 10px;
      display: flex; align-items: center; justify-content: center; gap: 4px;
      border: 1px solid rgba(0,0,0,0.08);
    }
    .dot { width: 9px; height: 9px; border-radius: 50%; }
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
  <div class="topbar">
    <h1>ЇжLab</h1>
    <div style="display:flex; gap:6px; align-items:center;">
      <select id="appLangSelect" class="icon-btn" onchange="changeAppLang(this.value)">
        <option value="uk">🇺🇦 UK</option>
        <option value="en">🇬🇧 EN</option>
        <option value="ru">🇷🇺 RU</option>
      </select>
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
      <div id="lblGenSection" class="section-label" style="margin-top:0;">Згенерувати рецепт за посиланням або пошуком</div>
      <input id="recipeSearchInput" class="text-input" type="text" placeholder="Вставте посилання (Instagram/YouTube/сайт) або назву страви..." />
      <button type="button" id="generateRecipeBtn" class="primary" style="margin-top:0;" onclick="generateRecipeInApp()">✨ Знайти / згенерувати рецепт</button>
      <div id="recipeSearchStatus" class="muted" style="margin-top:8px;"></div>
    </div>

    <div class="card">
      <div id="lblSelectRecipe" class="section-label" style="margin-top:0;">Оберіть рецепт</div>
      <select id="recipeSelect" class="recipe-select" onchange="selectRecipe(this.value)"></select>

      <div class="servings-bar">
        <div>
          <strong id="lblServings" style="font-size:17px;">Порції</strong>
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

      <div id="lblStepsHeader" class="section-label">👨‍🍳 Приготування</div>
      <div id="stepsList" style="font-size:14px; line-height:1.45;"></div>

      <div class="switch-row" style="margin-top:12px; padding-top:10px; border-top:1px solid var(--border);">
        <div>
          <strong id="lblAfAdaptTitle" style="font-size:15px;">🍟 Адаптувати для аерогриля</strong>
          <div id="airfryerAdaptStatus" class="muted">Перерахує кроки та температуру під ваш аерогриль</div>
        </div>
        <input type="checkbox" id="adaptAirfryerCheck" class="toggle" onchange="toggleAdaptAirfryer(this.checked)" />
      </div>

      <button type="button" id="addToShoppingBtn" class="outline-btn" onclick="sendShoppingListToBot()">🛒 Додати до списку покупок</button>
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
          <span id="colMetric">Показник</span>
          <span id="colPer100">На 100 г</span>
          <span id="colServing">Порція</span>
        </div>
        <div id="nutritionBreakdownRows"></div>
      </div>
    </div>
  </div>

  <div id="viewCollections" class="hidden">
    <div class="card">
      <h3 id="lblMyCollections" style="margin-top:0;">📁 Мої колекції</h3>
      <div id="collectionsChips" style="margin-bottom:10px;">Завантаження...</div>
      <div id="collectionRecipesBox" style="margin-bottom:12px;"></div>
      <input id="newCollectionInput" class="text-input" type="text" placeholder="Назва нової колекції..." />
      <button id="createColBtn" class="primary" onclick="createCollection()">➕ Створити колекцію</button>
      <div id="collectionStatus" class="muted" style="margin-top:8px;"></div>
    </div>
  </div>

  <div id="viewAirfryers" class="hidden">
    <div class="card">
      <h3 id="lblMyAirfryers" style="margin-top:0;">🍟 Мої аерогрилі</h3>
      <div id="airfryersChips" style="margin-bottom:10px;">Завантаження...</div>
      <input id="newAirfryerInput" class="text-input" type="text" placeholder="Наприклад: Tefal Easy Fry Silence XXL EY8428E0" />
      <button id="addAfBtn" class="primary" onclick="addAirfryer()">➕ Додати аерогриль</button>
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
      <p><span id="premBadge" class="badge free">Перевірка статусу...</span></p>
      <div id="premExpiry" class="muted"></div>
      <div id="statsInfo" style="margin-top:12px;">Завантаження...</div>
      <button id="refreshAccountBtn" class="primary" onclick="loadUserState()">🔄 Оновити дані акаунту</button>
    </div>
  </div>

  <script>
    const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
    if (tg) {
      tg.ready();
      tg.expand();
    }

    const THEMES_BASE = [
      { id: "terracotta", box: "#f6efe6", d1: "#b84a27", d2: "#4f6f3a" },
      { id: "dark", box: "#141413", d1: "#d97736", d2: "#6b8e4e" },
      { id: "spring", box: "#f8f2f4", d1: "#c95d7d", d2: "#5b8c5a" },
      { id: "summer", box: "#f1f7f6", d1: "#1d8a8a", d2: "#d9a420" },
      { id: "autumn", box: "#f7efe5", d1: "#c45d1e", d2: "#b88b1e" },
      { id: "halloween", box: "#181322", d1: "#f26b1d", d2: "#7e3ff2" },
      { id: "christmas", box: "#f6efe6", d1: "#9e1b24", d2: "#1f5c3a" },
      { id: "winter", box: "#eff5f9", d1: "#2b7bb9", d2: "#6ea8d8" }
    ];

    const SAMPLE_RECIPES = [
      {
        id: "golubtsi",
        title: "Голубці з м'ясом та рисом",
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
        ingredients: [
          { name: "Капуста білокачанна", amount: 600, unit: "г" },
          { name: "Фарш свинячо-яловичий", amount: 300, unit: "г" },
          { name: "Рис", amount: 100, unit: "г" },
          { name: "Цибуля ріпчаста", amount: 100, unit: "г" },
          { name: "Томатна паста", amount: 50, unit: "г" }
        ]
      }
    ];

    const UI_I18N = {
      uk: {
        themeBtn: "🎨 Тема",
        tabRecipes: "🍲 Рецепти", tabCollections: "📁 Колекції", tabAirfryers: "🍟 Аерогрилі", tabProfile: "👤 Акаунт",
        genSection: "Згенерувати рецепт за посиланням або пошуком",
        searchPlaceholder: "Вставте посилання (Instagram/YouTube/сайт) або назву страви...",
        generateBtn: "✨ Знайти / згенерувати рецепт",
        selectRecipe: "Оберіть рецепт",
        servings: "Порції",
        baseHint: "База: {n} порц.",
        servShort: "порц.",
        ingredientsWord: "Інгредієнти",
        chefTipPrefix: "💡 Порада від шефа: ",
        stepsHeader: "👨‍🍳 Приготування",
        defaultStep: "Підготуйте інгредієнти та приготуйте страву згідно з рецептом.",
        afAdaptTitle: "🍟 Адаптувати для аерогриля",
        afAdaptHint: "Перерахує кроки та температуру під ваш аерогриль",
        afAdapting: "⏳ Адаптую рецепт для аерогриля...",
        afAdaptedOk: "✅ Адаптовано для аерогриля!",
        shoppingBtn: "🛒 Додати до списку покупок",
        nutritionTitle: "Харчова цінність",
        kcalPerServing: "ккал на порцію",
        protein: "Білки", fat: "Жири", carbs: "Вуглеводи",
        colMetric: "Показник", colPer100: "На 100 г", colServing: "Порція",
        rowEnergy: "Енергія", rowFat: "Жири", rowSatFat: "з них насичені",
        rowCarbs: "Вуглеводи", rowSugars: "з них цукри", rowFiber: "Клітковина",
        rowProtein: "Білки", rowSodium: "Натрій",
        unitKcal: "ккал", unitG: "г", unitMg: "мг",
        myCollections: "📁 Мої колекції",
        generalChip: "⭐ Загальні",
        emptyCollection: "У цій колекції поки немає рецептів.",
        newColPlaceholder: "Назва нової колекції...",
        createCol: "➕ Створити колекцію",
        colCreated: "✅ Колекцію створено",
        openInChat: "💬 В чат",
        myAirfryers: "🍟 Мої аерогрилі",
        noAirfryers: "Аерогрилів поки немає.",
        newAfPlaceholder: "Наприклад: Tefal Easy Fry Silence XXL EY8428E0",
        addAf: "➕ Додати аерогриль",
        afAdded: "✅ Аерогриль додано",
        themesSection: "Теми",
        autoSeasonTitle: "Змінювати за сезоном",
        autoSeasonDesc: "Весна з березня до травня, Літо з червня до серпня, Осінь у вересні та листопаді, Гелловін у жовтні, Різдво у грудні, Зима в січні та лютому.",
        helloUser: "Привіт, {name}!",
        userNum: "Користувач #{id}",
        premBadge: "👑 Преміум Активно",
        freeBadge: "Базовий тариф",
        validUntil: "Діє до: {exp}",
        weeklyUsed: "Використано рецептів цього тижня: {used}/10",
        statsFmt: "Улюблених: {favs} | Колекцій: {cols} | Аерогрилів: {afs}",
        refreshAccount: "🔄 Оновити дані акаунту",
        searchingGen: "⏳ Шукаю та генерую рецепт...",
        genSuccess: "✅ Рецепт готовий та збережений у колекцію!",
        themes: {
          terracotta: ["Теракота", "Звичний кухонний вигляд"],
          dark: ["Темна", "Не втомлює очі ввечері"],
          spring: ["Весна", "Цвіт вишні та перші паростки"],
          summer: ["Літо", "Морське скло, лимони й сонце"],
          autumn: ["Осінь", "Клен, гірчичні барви та врожай"],
          halloween: ["Гелловін", "Гарбузове сяйво безмісячної ночі"],
          christmas: ["Різдво", "Журавлина, ялиця і гірлянди"],
          winter: ["Зима", "Морозна блакить і свіжий сніг"]
        }
      },
      en: {
        themeBtn: "🎨 Theme",
        tabRecipes: "🍲 Recipes", tabCollections: "📁 Collections", tabAirfryers: "🍟 Air Fryers", tabProfile: "👤 Account",
        genSection: "Generate recipe from link or search",
        searchPlaceholder: "Paste a link (Instagram/YouTube/website) or dish name...",
        generateBtn: "✨ Find / Generate Recipe",
        selectRecipe: "Select recipe",
        servings: "Servings",
        baseHint: "Base: {n} serv.",
        servShort: "serv.",
        ingredientsWord: "Ingredients",
        chefTipPrefix: "💡 Chef tip: ",
        stepsHeader: "👨‍🍳 Cooking Steps",
        defaultStep: "Prepare the ingredients and cook according to the recipe.",
        afAdaptTitle: "🍟 Adapt for Air Fryer",
        afAdaptHint: "Recalculates steps and temperature for your air fryer",
        afAdapting: "⏳ Adapting recipe for air fryer...",
        afAdaptedOk: "✅ Adapted for air fryer!",
        shoppingBtn: "🛒 Add to Shopping List",
        nutritionTitle: "Nutrition Facts",
        kcalPerServing: "kcal per serving",
        protein: "Protein", fat: "Fat", carbs: "Carbs",
        colMetric: "Nutrient", colPer100: "Per 100 g", colServing: "Serving",
        rowEnergy: "Energy", rowFat: "Fat", rowSatFat: "of which saturates",
        rowCarbs: "Carbohydrates", rowSugars: "of which sugars", rowFiber: "Fiber",
        rowProtein: "Protein", rowSodium: "Sodium",
        unitKcal: "kcal", unitG: "g", unitMg: "mg",
        myCollections: "📁 My Collections",
        generalChip: "⭐ General",
        emptyCollection: "No recipes in this collection yet.",
        newColPlaceholder: "New collection name...",
        createCol: "➕ Create Collection",
        colCreated: "✅ Collection created",
        openInChat: "💬 To Chat",
        myAirfryers: "🍟 My Air Fryers",
        noAirfryers: "No air fryers added yet.",
        newAfPlaceholder: "Example: Tefal Easy Fry Silence XXL EY8428E0",
        addAf: "➕ Add Air Fryer",
        afAdded: "✅ Air fryer added",
        themesSection: "Themes",
        autoSeasonTitle: "Change by season",
        autoSeasonDesc: "Spring Mar–May, Summer Jun–Aug, Autumn Sep & Nov, Halloween Oct, Christmas Dec, Winter Jan–Feb.",
        helloUser: "Hello, {name}!",
        userNum: "User #{id}",
        premBadge: "👑 Premium Active",
        freeBadge: "Free Plan",
        validUntil: "Valid until: {exp}",
        weeklyUsed: "Recipes used this week: {used}/10",
        statsFmt: "Favorites: {favs} | Collections: {cols} | Air Fryers: {afs}",
        refreshAccount: "🔄 Refresh Account Data",
        searchingGen: "⏳ Searching & generating recipe...",
        genSuccess: "✅ Recipe ready and saved to collection!",
        themes: {
          terracotta: ["Terracotta", "Warm classic kitchen look"],
          dark: ["Dark", "Easy on the eyes at night"],
          spring: ["Spring", "Cherry blossoms and fresh greens"],
          summer: ["Summer", "Sea glass, lemons, and sunshine"],
          autumn: ["Autumn", "Maple leaves, mustard tones, and harvest"],
          halloween: ["Halloween", "Pumpkin glow on a moonless night"],
          christmas: ["Christmas", "Cranberry, pine, and festive lights"],
          winter: ["Winter", "Frosty blue and fresh snow"]
        }
      },
      ru: {
        themeBtn: "🎨 Тема",
        tabRecipes: "🍲 Рецепты", tabCollections: "📁 Коллекции", tabAirfryers: "🍟 Аэрогрили", tabProfile: "👤 Аккаунт",
        genSection: "Сгенерировать рецепт по ссылке или поиску",
        searchPlaceholder: "Вставьте ссылку (Instagram/YouTube/сайт) или название блюда...",
        generateBtn: "✨ Найти / сгенерировать рецепт",
        selectRecipe: "Выберите рецепт",
        servings: "Порции",
        baseHint: "База: {n} порц.",
        servShort: "порц.",
        ingredientsWord: "Ингредиенты",
        chefTipPrefix: "💡 Совет от шефа: ",
        stepsHeader: "👨‍🍳 Приготовление",
        defaultStep: "Подготовьте ингредиенты и приготовьте блюдо согласно рецепту.",
        afAdaptTitle: "🍟 Адаптировать под аэрогриль",
        afAdaptHint: "Пересчитает шаги и температуру под ваш аэрогриль",
        afAdapting: "⏳ Адаптирую рецепт под аэрогриль...",
        afAdaptedOk: "✅ Адаптировано под аэрогриль!",
        shoppingBtn: "🛒 Добавить в список покупок",
        nutritionTitle: "Пищевая ценность",
        kcalPerServing: "ккал на порцию",
        protein: "Белки", fat: "Жиры", carbs: "Углеводы",
        colMetric: "Показатель", colPer100: "На 100 г", colServing: "Порция",
        rowEnergy: "Энергия", rowFat: "Жиры", rowSatFat: "из них насыщенные",
        rowCarbs: "Углеводы", rowSugars: "из них сахара", rowFiber: "Клетчатка",
        rowProtein: "Белки", rowSodium: "Натрий",
        unitKcal: "ккал", unitG: "г", unitMg: "мг",
        myCollections: "📁 Мои коллекции",
        generalChip: "⭐ Общие",
        emptyCollection: "В этой коллекции пока нет рецептов.",
        newColPlaceholder: "Название новой коллекции...",
        createCol: "➕ Создать коллекцию",
        colCreated: "✅ Коллекция создана",
        openInChat: "💬 В чат",
        myAirfryers: "🍟 Мои аэрогрили",
        noAirfryers: "Аэрогрилей пока нет.",
        newAfPlaceholder: "Например: Tefal Easy Fry Silence XXL EY8428E0",
        addAf: "➕ Добавить аэрогриль",
        afAdded: "✅ Аэрогриль добавлен",
        themesSection: "Темы",
        autoSeasonTitle: "Менять по сезону",
        autoSeasonDesc: "Весна с марта по май, Лето с июня по август, Осень в сентябре и ноябре, Хэллоуин в октябре, Рождество в декабре, Зима в январе и феврале.",
        helloUser: "Привет, {name}!",
        userNum: "Пользователь #{id}",
        premBadge: "👑 Премиум Активно",
        freeBadge: "Базовый тариф",
        validUntil: "Действует до: {exp}",
        weeklyUsed: "Использовано рецептов на этой неделе: {used}/10",
        statsFmt: "Избранных: {favs} | Коллекций: {cols} | Аэрогрилей: {afs}",
        refreshAccount: "🔄 Обновить данные аккаунта",
        searchingGen: "⏳ Ищу и генерирую рецепт...",
        genSuccess: "✅ Рецепт готов и сохранён в коллекцию!",
        themes: {
          terracotta: ["Терракота", "Привычный кухонный вид"],
          dark: ["Тёмная", "Не утомляет глаза вечером"],
          spring: ["Весна", "Цвет сакуры и первые ростки"],
          summer: ["Лето", "Морское стекло, лимоны и солнце"],
          autumn: ["Осень", "Клён, горчичные тона и урожай"],
          halloween: ["Хэллоуин", "Тыквенное сияние безлунной ночи"],
          christmas: ["Рождество", "Клюква, ель и гирлянды"],
          winter: ["Зима", "Морозная лазурь и свежий снег"]
        }
      }
    };
    let currentLang = "uk";
    let lastUserData = null;

    function t(key, vars = {}) {
      const dict = UI_I18N[currentLang] || UI_I18N.uk;
      let str = dict[key] !== undefined ? dict[key] : (UI_I18N.uk[key] || key);
      Object.keys(vars).forEach((k) => {
        str = str.replace(new RegExp(`\\{${k}\\}`, "g"), String(vars[k]));
      });
      return str;
    }

    function applyAppLanguage(lang) {
      currentLang = UI_I18N[lang] ? lang : "uk";
      document.documentElement.lang = currentLang;
      const sel = document.getElementById("appLangSelect");
      if (sel) sel.value = currentLang;
      document.getElementById("themeTopBtn").textContent = t("themeBtn");
      document.getElementById("tabBtnRecipes").textContent = t("tabRecipes");
      document.getElementById("tabBtnCollections").textContent = t("tabCollections");
      document.getElementById("tabBtnAirfryers").textContent = t("tabAirfryers");
      document.getElementById("tabBtnProfile").textContent = t("tabProfile");
      document.getElementById("lblGenSection").textContent = t("genSection");
      document.getElementById("recipeSearchInput").placeholder = t("searchPlaceholder");
      document.getElementById("generateRecipeBtn").textContent = t("generateBtn");
      document.getElementById("lblSelectRecipe").textContent = t("selectRecipe");
      document.getElementById("lblServings").textContent = t("servings");
      document.getElementById("lblIngredientsWord").textContent = t("ingredientsWord");
      document.getElementById("lblStepsHeader").textContent = t("stepsHeader");
      document.getElementById("lblAfAdaptTitle").textContent = t("afAdaptTitle");
      document.getElementById("airfryerAdaptStatus").textContent = t("afAdaptHint");
      document.getElementById("addToShoppingBtn").textContent = t("shoppingBtn");
      document.getElementById("lblNutritionTitle").textContent = t("nutritionTitle");
      document.getElementById("lblKcalPerServing").textContent = t("kcalPerServing");
      document.getElementById("colMetric").textContent = t("colMetric");
      document.getElementById("colPer100").textContent = t("colPer100");
      document.getElementById("colServing").textContent = t("colServing");
      document.getElementById("lblMyCollections").textContent = t("myCollections");
      document.getElementById("newCollectionInput").placeholder = t("newColPlaceholder");
      document.getElementById("createColBtn").textContent = t("createCol");
      document.getElementById("lblMyAirfryers").textContent = t("myAirfryers");
      document.getElementById("newAirfryerInput").placeholder = t("newAfPlaceholder");
      document.getElementById("addAfBtn").textContent = t("addAf");
      document.getElementById("lblThemesSection").textContent = t("themesSection");
      document.getElementById("lblAutoSeasonTitle").textContent = t("autoSeasonTitle");
      document.getElementById("lblAutoSeasonDesc").textContent = t("autoSeasonDesc");
      document.getElementById("refreshAccountBtn").textContent = t("refreshAccount");
      renderThemeList();
      renderRecipe();
      renderCollectionsView();
      if (lastUserData) renderProfileAndAirfryers(lastUserData);
    }

    async function changeAppLang(newLang) {
      applyAppLanguage(newLang);
      const uid = getActiveUserId();
      if (uid) {
        localStorage.setItem(`iizhlab_u_${uid}_lang`, newLang);
      }
      try {
        await apiRequest("/api/language", { method: "POST", body: JSON.stringify({ lang: newLang, language: newLang }) });
      } catch (_) {}
    }

    let allRecipes = [...SAMPLE_RECIPES];
    let currentRecipe = allRecipes[0];
    let currentServings = currentRecipe.baseServings;
    let selectedTheme = "terracotta";
    let autoSeasonEnabled = false;
    let userCollections = [];
    let selectedCollectionId = 0;
    let nutritionExpanded = true;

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

    function applyThemeToDocument() {
      const effectiveTheme = autoSeasonEnabled ? getSeasonalThemeId() : selectedTheme;
      document.body.setAttribute("data-theme", effectiveTheme);
      renderThemeList();
      const toggle = document.getElementById("autoSeasonToggle");
      if (toggle) toggle.checked = autoSeasonEnabled;
    }

    function renderThemeList() {
      const container = document.getElementById("themeList");
      if (!container) return;
      const effectiveTheme = autoSeasonEnabled ? getSeasonalThemeId() : selectedTheme;
      const tDict = (UI_I18N[currentLang] && UI_I18N[currentLang].themes) || UI_I18N.uk.themes;
      container.innerHTML = "";
      THEMES_BASE.forEach((tb) => {
        const pair = tDict[tb.id] || UI_I18N.uk.themes[tb.id];
        const div = document.createElement("div");
        div.className = "theme-item" + (effectiveTheme === tb.id ? " selected" : "");
        div.onclick = () => selectTheme(tb.id);
        div.innerHTML = `
          <div class="theme-left">
            <div class="swatch-box" style="background:${tb.box};">
              <span class="dot" style="background:${tb.d1};"></span>
              <span class="dot" style="background:${tb.d2};"></span>
            </div>
            <div>
              <div class="theme-title">${pair[0]}</div>
              <div class="theme-desc">${pair[1]}</div>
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

    function localizeUnit(unit) {
      if (!unit) return "";
      if (currentLang === "en") {
        if (unit === "г") return "g";
        if (unit === "мл") return "ml";
        if (unit === "шт" || unit === "шт.") return "pcs";
      }
      return unit;
    }

    function formatScaledAmount(baseAmount, unit, ratio) {
      if (baseAmount === null || baseAmount === undefined || baseAmount === "") return "";
      const scaled = baseAmount * ratio;
      let formatted;
      if (unit === "г" || unit === "g" || unit === "мл" || unit === "ml") {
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

      const uG = t("unitG");
      const uKcal = t("unitKcal");
      const uMg = t("unitMg");

      document.getElementById("kcalServingBig").textContent = kcalServing;
      document.getElementById("gramsServingHint").textContent = `~${Math.round(gramsPerServing * mult)} ${uG} (${servingsCount} ${t("servShort")})`;

      const totalMacros = Math.max(proteinServing + fatServing + carbsServing, 1);
      document.getElementById("barProtein").style.width = `${(proteinServing / totalMacros) * 100}%`;
      document.getElementById("barFat").style.width = `${(fatServing / totalMacros) * 100}%`;
      document.getElementById("barCarbs").style.width = `${(carbsServing / totalMacros) * 100}%`;

      document.getElementById("macroLegend").innerHTML = `
        <span>🟢 ${t("protein")} <b>${proteinServing} ${uG}</b></span>
        <span>🟡 ${t("fat")} <b>${fatServing} ${uG}</b></span>
        <span>🟠 ${t("carbs")} <b>${carbsServing} ${uG}</b></span>
      `;

      const rowsEl = document.getElementById("nutritionBreakdownRows");
      rowsEl.innerHTML = `
        <div class="nutr-table-row"><span>${t("rowEnergy")}</span><span>${kcal100} ${uKcal}</span><span>${kcalServing} ${uKcal}</span></div>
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
      document.getElementById("baseServingsHint").textContent = t("baseHint", { n: currentRecipe.baseServings });
      const ratio = currentServings / (currentRecipe.baseServings || 1);

      const list = document.getElementById("ingredientsList");
      list.innerHTML = "";
      const items = currentRecipe.ingredients || [];
      document.getElementById("ingCount").textContent = items.length;

      items.forEach((ing) => {
        const row = document.createElement("div");
        row.className = "ing-row";
        const amountText = formatScaledAmount(ing.amount, localizeUnit(ing.unit || ""), ratio);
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
      const isAf = Boolean(currentRecipe.isAirfryer || /аерогриль|мультипіч|air fryer|аэрогриль/i.test(currentRecipe.title || ""));
      if (chk) chk.checked = isAf;

      renderNutritionCard(currentRecipe, currentServings);
    }

    async function generateRecipeInApp() {
      const inp = document.getElementById("recipeSearchInput");
      const statusEl = document.getElementById("recipeSearchStatus");
      const btn = document.getElementById("generateRecipeBtn");
      const query = (inp ? inp.value : "").trim();
      if (!query) {
        if (statusEl) statusEl.textContent = t("searchPlaceholder");
        return;
      }
      if (btn) btn.disabled = true;
      if (statusEl) statusEl.textContent = t("searchingGen");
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
          if (lastUserData && res.quota) {
            lastUserData.weekly_used = res.quota.used;
            lastUserData.weekly_remaining = res.quota.remaining;
            lastUserData.weekly_reset_str = res.quota.reset_str;
            renderProfileAndAirfryers(lastUserData);
          }
          let extraQuota = "";
          if (res.is_premium) {
            extraQuota = " (👑 Unlimited)";
          } else if (res.quota) {
            extraQuota = ` | ${res.quota.remaining}/10 left (reset: ${res.quota.reset_str})`;
          }
          if (statusEl) statusEl.textContent = t("genSuccess") + extraQuota;
        }
      } catch (e) {
        if (statusEl) statusEl.textContent = "❌ " + (e.message || "Error");
      } finally {
        if (btn) btn.disabled = false;
      }
    }

    async function toggleAdaptAirfryer(checked) {
      const statusEl = document.getElementById("airfryerAdaptStatus");
      if (!checked || !currentRecipe) {
        if (statusEl) statusEl.textContent = t("afAdaptHint");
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
        if (statusEl) statusEl.textContent = "❌ " + (e.message || "Error");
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
        const amt = formatScaledAmount(ing.amount, localizeUnit(ing.unit || ""), ratio);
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
          tg.showAlert("Error: " + (e.message || "failed"));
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
        boxEl.innerHTML = `<div class="muted" style="padding:8px 0;">${t("emptyCollection")}</div>`;
      } else {
        boxEl.innerHTML = filtered.map((r) => `
          <div class="ing-row" style="gap:8px;">
            <span style="cursor:pointer; flex:1;" onclick="openRecipeFromCollection('${r.id}')">🍽️ ${r.title}</span>
            <button type="button" class="icon-btn" onclick="openRecipeInBotChat('${r.id}')">${t("openInChat")}</button>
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
          tg.showAlert("Error: " + (e.message || "failed"));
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

    function resolveTelegramInitData() {
      if (tg && tg.initData) return tg.initData;
      try {
        const hashParams = new URLSearchParams((window.location.hash || "").replace(/^#/, ""));
        if (hashParams.get("tgWebAppData")) return hashParams.get("tgWebAppData");
        const searchParams = new URLSearchParams(window.location.search || "");
        if (searchParams.get("tgWebAppData")) return searchParams.get("tgWebAppData");
      } catch (_) {}
      return "";
    }

    async function apiRequest(url, options = {}) {
      enforceAccountIsolation();
      let initData = resolveTelegramInitData();
      if (!initData) {
        await new Promise((r) => setTimeout(r, 250));
        initData = resolveTelegramInitData();
      }
      if (!initData) {
        throw new Error("Open app inside Telegram.");
      }
      const headers = Object.assign({}, options.headers || {}, {
        "Content-Type": "application/json",
        "X-Telegram-Init-Data": initData
      });
      const response = await fetch(url, Object.assign({}, options, { headers, cache: "no-store" }));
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
        throw new Error(data.error || `Request failed (${response.status})`);
      }
      return data;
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

    function renderProfileAndAirfryers(data) {
      const afEl = document.getElementById("airfryersChips");
      if (Array.isArray(data.airfryers) && data.airfryers.length > 0) {
        afEl.innerHTML = data.airfryers.map((a) => `<span class="list-chip">🍟 ${a.model}</span>`).join("");
      } else {
        afEl.innerHTML = `<span class="muted">${t("noAirfryers")}</span>`;
      }

      document.getElementById("userTitle").textContent = data.name
        ? t("helloUser", { name: data.name })
        : t("userNum", { id: data.user_id });
      document.getElementById("userIdLine").textContent = `Telegram ID: ${data.user_id}`;
      const badge = document.getElementById("premBadge");
      if (data.is_premium) {
        badge.textContent = t("premBadge");
        badge.className = "badge prem";
        document.getElementById("premExpiry").textContent = data.expires_at ? t("validUntil", { exp: data.expires_at }) : "";
      } else {
        badge.textContent = t("freeBadge");
        badge.className = "badge free";
        const rem = data.weekly_remaining !== undefined ? data.weekly_remaining : Math.max(0, 10 - (data.weekly_used || 0));
        const resetPart = data.weekly_reset_str ? ` • ⏳ ${data.weekly_reset_str}` : "";
        document.getElementById("premExpiry").textContent = `${t("weeklyUsed", { used: data.weekly_used })} (${rem} left)${resetPart}`;
      }
      document.getElementById("statsInfo").textContent = t("statsFmt", {
        favs: data.favorites_count,
        cols: data.collections_count,
        afs: data.airfryers_count
      });
    }

    async function loadUserState() {
      try {
        const data = await apiRequest("/api/me");
        lastUserData = data;
        selectedTheme = data.theme || "terracotta";
        autoSeasonEnabled = Boolean(data.auto_season);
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
        allRecipes = activeRecipeObj ? [activeRecipeObj, ...saved, ...SAMPLE_RECIPES] : [...saved, ...SAMPLE_RECIPES];
        renderRecipeSelector();
        selectRecipe(allRecipes[0].id);

        userCollections = Array.isArray(data.collections) ? data.collections : [];
        const uid = String(data.user_id || getActiveUserId() || "");
        const savedLocalLang = uid ? localStorage.getItem(`iizhlab_u_${uid}_lang`) : "";
        const resolvedLang = data.lang || savedLocalLang || "uk";
        if (uid && data.lang) {
          localStorage.setItem(`iizhlab_u_${uid}_lang`, data.lang);
        }
        applyAppLanguage(resolvedLang);
        renderProfileAndAirfryers(data);
      } catch (err) {
        document.getElementById("userTitle").textContent = "Access Error";
        document.getElementById("statsInfo").textContent = err.message;
      }
    }

    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") {
        loadUserState();
      }
    });

    renderThemeList();
    renderRecipeSelector();
    renderRecipe();
    loadUserState();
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
        return web.json_response({"error": "Рецепт не знайдено"}, status=404)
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
        return web.json_response({"error": "Невалідний підпис Telegram initData"}, status=401)

    user_id = int(tg_user["id"])
    is_prem = is_user_premium(user_id)
    profile = get_user_profile(user_id)
    favs = db_get_favorites(user_id)
    cols = db_get_collections(user_id)
    afs = db_get_airfryers(user_id)

    saved_recipes = []
    for f in favs:
        d = f.get("data") or {}
        if isinstance(d.get("ingredients"), list) and d["ingredients"]:
            saved_recipes.append({
                "id": f"fav_{f['id']}",
                "title": f["title"],
                "collectionId": f.get("collection_id") or 0,
                "baseServings": int(d.get("servings") or 2),
                "kcalPerServing": d.get("kcal_per_serving") or 0,
                "proteinG": d.get("protein_g") or 0,
                "fatG": d.get("fat_g") or 0,
                "carbsG": d.get("carbs_g") or 0,
                "gramsPerServing": d.get("grams_per_serving") or 250,
                "kcalPer100g": d.get("kcal_per_100g") or 0,
                "proteinPer100g": d.get("protein_per_100g") or 0,
                "fatPer100g": d.get("fat_per_100g") or 0,
                "carbsPer100g": d.get("carbs_per_100g") or 0,
                "saturatedFatG": d.get("saturated_fat_g") or 0,
                "sugarsG": d.get("sugars_g") or 0,
                "fiberG": d.get("fiber_g") or 0,
                "sodiumMg": d.get("sodium_mg") or 0,
                "chefTip": d.get("chef_tip") or "",
                "steps": d.get("steps") or [],
                "ingredients": d["ingredients"],
            })

    return web.json_response(
        {
            "user_id": user_id,
            "name": profile["name"] or tg_user.get("first_name", ""),
            "city": profile["city"],
            "lang": profile["lang"],
            "theme": profile["theme"],
            "auto_season": profile["auto_season"],
            "is_premium": is_prem,
            "expires_at": get_premium_expires_at(user_id) if is_prem else "",
            "weekly_used": get_weekly_usage(user_id),
            "weekly_limit": 10,
            "weekly_remaining": max(0, 10 - get_weekly_usage(user_id)),
            "weekly_reset_str": get_weekly_reset_info(user_id, profile["lang"])["reset_str"],
            "favorites_count": len(favs),
            "collections_count": len(cols),
            "collections": cols,
            "airfryers_count": len(afs),
            "airfryers": afs,
            "saved_recipes": saved_recipes,
        },
        headers={"Cache-Control": "no-store"},
    )


async def api_generate_recipe(request: web.Request) -> web.Response:
    tg_user = get_verified_user_from_request(request)
    if not tg_user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    user_id = int(tg_user["id"])
    body = await request.json()
    query_text = str(body.get("query") or "").strip()
    if not query_text:
        return web.json_response({"error": "Вкажіть назву страви або посилання"}, status=400)
    user_lang = get_user_profile(user_id)["lang"]
    if not check_and_increment_recipe_limit(user_id):
        q_info = get_weekly_reset_info(user_id, user_lang)
        return web.json_response({
            "error": f"Ліміт 10/10 вичерпано. Таймер скинеться: {q_info['reset_str']}",
            "quota": q_info
        }, status=403)
    try:
        recipe_dict, _, source_url = await generate_recipe_payload(query_text, user_id, lang=user_lang)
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
        q_info = get_weekly_reset_info(user_id, user_lang)
        return web.json_response({
            "is_premium": is_user_premium(user_id),
            "quota": q_info,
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
        return web.json_response({"error": f"Не вдалося згенерувати: {str(e)[:140]}"}, status=500)


async def api_adapt_airfryer(request: web.Request) -> web.Response:
    tg_user = get_verified_user_from_request(request)
    if not tg_user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    user_id = int(tg_user["id"])
    body = await request.json()
    rec_in = body.get("recipe") or {}
    if not rec_in:
        return web.json_response({"error": "Немає даних рецепта"}, status=400)
    try:
        base_dict = {
            "title": rec_in.get("title") or "Рецепт",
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
        adapted = await adapt_recipe_for_airfryer(base_dict, afs, lang=get_user_profile(user_id)["lang"])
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
        return web.json_response({"error": f"Не вдалося адаптувати: {str(e)[:140]}"}, status=500)


async def api_shopping_list(request: web.Request) -> web.Response:
    tg_user = get_verified_user_from_request(request)
    if not tg_user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    user_id = int(tg_user["id"])
    body = await request.json()
    title = _strip_md_for_plain(body.get("title", "Рецепт"))
    servings = body.get("servings", 2)
    items = body.get("items") or []
    clean_items = []
    for it in items:
        s = _strip_md_for_plain(str(it)).lstrip("•").strip()
        if s:
            clean_items.append(f"☐ {s}")
    lang = get_user_profile(user_id).get("lang", "uk")
    shop_hdr = tr(lang, "shopping_header", title=title, servings=servings).replace("<b>", "*").replace("</b>", "*")
    text = f"{shop_hdr}\n\n" + "\n".join(clean_items) + _city_stores_hint(user_id)
    await bot.send_message(chat_id=user_id, text=text, parse_mode="Markdown")
    return web.json_response({"ok": True})


async def api_open_in_chat(request: web.Request) -> web.Response:
    tg_user = get_verified_user_from_request(request)
    if not tg_user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    user_id = int(tg_user["id"])
    body = await request.json()
    rec_raw = body.get("recipe") or {}
    if not rec_raw or not rec_raw.get("title"):
        return web.json_response({"error": "Немає даних рецепта"}, status=400)
    norm = parse_structured_recipe_json(json.dumps(rec_raw, ensure_ascii=False), rec_raw.get("title"))
    token = f"{user_id}_{abs(hash(norm['title'] + str(asyncio.get_event_loop().time()))) % 100000000}"
    save_recipe_token(token, norm, source_url="", user_id=user_id)
    lang = get_user_profile(user_id)["lang"]
    t_lower = norm["title"].lower()
    is_af = any(w in t_lower for w in ("аерогриль", "мультипіч", "air fryer", "аэрогриль"))
    msg = format_bright_recipe_message(norm, db_get_airfryers(user_id), source_url="", show_airfryer=is_af, lang=lang)
    kb = build_recipe_action_keyboard(token, source_url="", lang=lang)
    await bot.send_message(chat_id=user_id, text=msg[:4090], parse_mode="Markdown", reply_markup=kb)
    return web.json_response({"ok": True})


async def api_language(request: web.Request) -> web.Response:
    tg_user = get_verified_user_from_request(request)
    if not tg_user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    user_id = int(tg_user["id"])
    body = await request.json()
    lang = str(body.get("lang") or body.get("language") or "uk").strip()
    if lang not in ALLOWED_LANGS:
        return web.json_response({"error": "Unsupported language"}, status=400)
    set_user_lang(user_id, lang)
    return web.json_response({"ok": True, "lang": lang})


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
    body = await request.json()
    name = str(body.get("name", "")).strip()
    if not name:
        return web.json_response({"error": "Вкажіть назву колекції"}, status=400)
    col_id = db_add_collection(user_id, name)
    if not col_id:
        return web.json_response({"error": "Ліміт колекцій або дублікат назви"}, status=400)
    return web.json_response({"id": col_id, "name": name})


async def api_add_airfryer(request: web.Request) -> web.Response:
    tg_user = get_verified_user_from_request(request)
    if not tg_user:
        return web.json_response({"error": "Unauthorized"}, status=401)

    user_id = int(tg_user["id"])
    if not is_user_premium(user_id):
        return web.json_response({"error": "Функція доступна лише для Преміум цього акаунту"}, status=403)

    body = await request.json()
    model = str(body.get("model", "")).strip()
    if not model:
        return web.json_response({"error": "Вкажіть модель аерогриля"}, status=400)

    af_id = db_add_airfryer(user_id, model)
    return web.json_response({"id": af_id, "model": model})


# ===================== TELEGRAM BOT HANDLERS =====================

@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    profile = get_user_profile(user_id)
    if not profile["name"] and message.from_user.first_name:
        set_user_name(user_id, message.from_user.first_name)
    lang = profile["lang"]
    await message.answer(
        tr(lang, "choose_lang"),
        reply_markup=build_language_keyboard(),
    )


@dp.message(Command("language"))
@dp.message(F.text.in_({"🌐 Мова", "🌐 Language", "🌐 Язык"}))
async def cmd_language(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    profile = get_user_profile(user_id)
    await message.answer(
        tr(profile["lang"], "choose_lang"),
        reply_markup=build_language_keyboard(),
    )


@dp.callback_query(F.data.startswith("set_lang:"))
async def cb_set_lang(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    lang = callback.data.split(":", 1)[1]
    if lang not in ALLOWED_LANGS:
        lang = "uk"
    set_user_lang(user_id, lang)
    is_prem = is_user_premium(user_id)
    status_text = tr(lang, "prem_active") if is_prem else tr(lang, "free_tier")
    try:
        await callback.message.edit_text(
            tr(lang, "lang_set", lang_label=LANG_LABELS[lang]),
            parse_mode="HTML",
        )
    except Exception:
        pass
    welcome_bundle = (
        f"{tr(lang, 'start_msg', user_id=user_id, status_text=status_text, lang_label=LANG_LABELS[lang])}\n\n"
        f"{tr(lang, 'start_explain_bot')}\n\n"
        f"{tr(lang, 'start_explain_prem')}"
    )
    await callback.message.answer(
        welcome_bundle,
        parse_mode="HTML",
        reply_markup=get_main_keyboard(is_prem=is_prem, lang=lang),
    )
    await callback.answer(LANG_LABELS[lang])


@dp.callback_query(F.data == "cancel_any_input")
async def cb_cancel_any_input(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    clear_all_waiting_states(user_id)
    is_prem = is_user_premium(user_id)
    lang = get_user_profile(user_id)["lang"]
    await callback.message.answer(tr(lang, "cancelled"), reply_markup=get_main_keyboard(is_prem=is_prem, lang=lang))
    await callback.answer()


@dp.callback_query(F.data.startswith("rec_save:"))
async def cb_recipe_save(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    lang = get_user_profile(user_id)["lang"]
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
    safe_t = _strip_md_for_plain(recipe["title"])
    if cols and fav_id:
        builder = InlineKeyboardBuilder()
        builder.button(text=tr(lang, "fav_general_title"), callback_data=f"move_fav_to:{fav_id}:0:0")
        for c in cols:
            builder.button(text=f"📁 {c['name']}", callback_data=f"move_fav_to:{fav_id}:{c['id']}:0")
        builder.adjust(1)
        await callback.message.answer(tr(lang, "rec_choose_col", title=safe_t), parse_mode="HTML", reply_markup=builder.as_markup())
    else:
        await callback.message.answer(tr(lang, "rec_saved", title=safe_t), parse_mode="HTML")
    await callback.answer(tr(lang, "rec_saved_toast"))


def _city_stores_hint(user_id: int) -> str:
    profile = get_user_profile(user_id)
    lang = profile.get("lang", "uk")
    city = _strip_md_for_plain(profile.get("city", "")).strip()
    city_part = tr(lang, "in_city", city=city).replace("<b>", "").replace("</b>", "") if city else ""
    header = tr(lang, "stores_title", city_part=city_part).replace("<b>", "").replace("</b>", "")
    md_stores = re.sub(r'<a href="([^"]+)">([^<]+)</a>', r"[\2](\1)", tr(lang, "stores_list"))
    return f"\n\n{header}\n{md_stores}"


@dp.callback_query(F.data.startswith("rec_shop:"))
async def cb_recipe_shopping_list(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    lang = get_user_profile(user_id)["lang"]
    token = callback.data.split(":", 1)[1]
    entry = get_recipe_token(token, user_id=user_id, fallback_msg_text=callback.message.text or "")
    if not entry:
        await callback.answer(tr(lang, "rec_not_found"), show_alert=True)
        return
    recipe = entry["recipe"]
    shop_hdr = tr(lang, "shopping_header", title=_strip_md_for_plain(recipe["title"]), servings=recipe["servings"]).replace("<b>", "*").replace("</b>", "*")
    lines = [f"{shop_hdr}\n"]
    for ing in recipe.get("ingredients") or []:
        name = _strip_md_for_plain(ing.get("name", ""))
        amt = ing.get("amount")
        unit = _strip_md_for_plain(ing.get("unit", ""))
        qty = f" — {amt} {unit}".strip() if amt is not None and amt != "" else ""
        lines.append(f"☐ {name}{qty}")
    msg_out = "\n".join(lines) + _city_stores_hint(user_id)
    await callback.message.answer(msg_out, parse_mode="Markdown")
    await callback.answer()


@dp.callback_query(F.data.startswith("rec_af:"))
async def cb_recipe_airfryer(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    lang = get_user_profile(user_id)["lang"]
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
        msg = format_bright_recipe_message(adapted, db_get_airfryers(user_id), source_url=entry.get("url", ""), show_airfryer=True, lang=lang)
        kb = build_recipe_action_keyboard(new_token, source_url=entry.get("url", ""), lang=lang)
        try:
            await wait_msg.edit_text(msg[:4090], parse_mode="Markdown", reply_markup=kb)
        except Exception:
            await wait_msg.edit_text(_strip_md_for_plain(msg)[:4090], reply_markup=kb)
    except Exception as e:
        await wait_msg.edit_text(tr(lang, "af_adapt_err", err=str(e)[:150]))
    await callback.answer()


@dp.callback_query(F.data.startswith("show_col:"))
async def cb_show_collection(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    lang = get_user_profile(user_id)["lang"]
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
    lang = get_user_profile(user_id)["lang"]
    parts = callback.data.split(":")
    fav_id = int(parts[1])
    back_col_id = int(parts[2]) if len(parts) > 2 else 0
    cols = db_get_collections(user_id)
    builder = InlineKeyboardBuilder()
    builder.button(text=tr(lang, "fav_general_title"), callback_data=f"move_fav_to:{fav_id}:0:{back_col_id}")
    for c in cols:
        builder.button(text=f"📁 {c['name']}", callback_data=f"move_fav_to:{fav_id}:{c['id']}:{back_col_id}")
    builder.button(text=tr(lang, "back_btn"), callback_data=f"show_col:{back_col_id}")
    builder.adjust(1)
    await callback.message.edit_text(tr(lang, "move_choose_col"), reply_markup=builder.as_markup())
    await callback.answer()


@dp.callback_query(F.data.startswith("move_fav_to:"))
async def cb_move_fav_to(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    lang = get_user_profile(user_id)["lang"]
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
    lang = get_user_profile(user_id)["lang"]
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
    lang = get_user_profile(user_id)["lang"]
    fav_id = int(callback.data.split(":", 1)[1])
    favs = db_get_favorites(user_id)
    found = next((f for f in favs if f["id"] == fav_id), None)
    if not found or not found.get("data"):
        await callback.answer(tr(lang, "rec_not_found"), show_alert=True)
        return
    airfryers = db_get_airfryers(user_id)
    token = f"{user_id}_{fav_id}"
    save_recipe_token(token, found["data"], source_url=found.get("url", ""), user_id=user_id)
    t_lower = str(found["data"].get("title", "")).lower()
    is_af_rec = any(w in t_lower for w in ("аерогриль", "мультипіч", "air fryer", "аэрогриль"))
    msg = format_bright_recipe_message(found["data"], airfryers, source_url=found.get("url", ""), show_airfryer=is_af_rec, lang=lang)
    kb = build_recipe_action_keyboard(token, source_url=found.get("url", ""), lang=lang)
    try:
        await callback.message.answer(msg[:4090], parse_mode="Markdown", reply_markup=kb)
    except Exception:
        await callback.message.answer(_strip_md_for_plain(msg)[:4090], reply_markup=kb)
    await callback.answer()


PREM_BUTTONS = {
    I18N[l]["prem_buy_btn"] for l in ALLOWED_LANGS
} | {
    I18N[l]["prem_act_btn"] for l in ALLOWED_LANGS
}
FAV_BUTTONS = {I18N[l]["fav_btn"] for l in ALLOWED_LANGS}
COL_BUTTONS = {I18N[l]["col_btn"] for l in ALLOWED_LANGS}
AF_BUTTONS = {I18N[l]["af_btn"] for l in ALLOWED_LANGS}
PROF_BUTTONS = {I18N[l]["prof_btn"] for l in ALLOWED_LANGS}
HELP_BUTTONS = {I18N[l]["help_btn"] for l in ALLOWED_LANGS}


@dp.message(F.text.in_(PREM_BUTTONS))
async def handle_premium_menu(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    lang = get_user_profile(user_id)["lang"]
    if is_user_premium(user_id):
        exp = get_premium_expires_at(user_id)
        await message.answer(
            tr(lang, "prem_info_active", user_id=user_id, exp=exp),
            parse_mode="HTML",
            reply_markup=get_main_keyboard(is_prem=True, lang=lang),
        )
        return

    builder = InlineKeyboardBuilder()
    builder.button(text=tr(lang, "buy_stars_btn"), callback_data="buy_premium_stars")
    builder.adjust(1)
    await message.answer(
        tr(lang, "prem_info_buy"),
        parse_mode="HTML",
        reply_markup=builder.as_markup(),
    )


@dp.callback_query(F.data == "buy_premium_stars")
async def cb_buy_premium_stars(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    lang = get_user_profile(user_id)["lang"]
    await bot.send_invoice(
        chat_id=callback.message.chat.id,
        title=tr(lang, "prem_invoice_title"),
        description=tr(lang, "prem_invoice_desc", user_id=user_id),
        payload=f"premium_30d:{user_id}",
        currency="XTR",
        prices=[LabeledPrice(label=tr(lang, "prem_invoice_label"), amount=150)],
    )
    await callback.answer()


@dp.pre_checkout_query()
async def process_pre_checkout(pre_checkout_query: PreCheckoutQuery):
    payload = pre_checkout_query.invoice_payload or ""
    expected_prefix = f"premium_30d:{pre_checkout_query.from_user.id}"
    if payload != expected_prefix:
        await bot.answer_pre_checkout_query(
            pre_checkout_query.id,
            ok=False,
            error_message="Account mismatch. Please create a new invoice.",
        )
        return
    await bot.answer_pre_checkout_query(pre_checkout_query.id, ok=True)


@dp.message(F.successful_payment)
async def process_successful_payment(message: types.Message):
    payment = message.successful_payment
    payer_id = message.from_user.id
    lang = get_user_profile(payer_id)["lang"]
    if payment.invoice_payload != f"premium_30d:{payer_id}":
        logging.warning("Невідповідність payload при оплаті: payer=%s payload=%s", payer_id, payment.invoice_payload)
        return

    activated = activate_user_premium(
        user_id=payer_id,
        days=30,
        charge_id=payment.telegram_payment_charge_id,
        amount=payment.total_amount,
        currency=payment.currency,
    )
    if activated:
        await message.answer(
            tr(lang, "prem_paid_ok", user_id=payer_id),
            parse_mode="HTML",
            reply_markup=get_main_keyboard(is_prem=True, lang=lang),
        )


@dp.message(F.text.in_(FAV_BUTTONS))
async def handle_favorites(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    lang = get_user_profile(user_id)["lang"]
    text, markup = build_favorites_message(user_id, 0, lang=lang)
    await message.answer(text, parse_mode="Markdown", reply_markup=markup)


@dp.message(F.text.in_(COL_BUTTONS))
async def handle_collections(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    lang = get_user_profile(user_id)["lang"]
    cols = db_get_collections(user_id)
    builder = InlineKeyboardBuilder()
    builder.button(text=tr(lang, "fav_general_title"), callback_data="show_col:0")
    for c in cols:
        builder.button(text=f"📁 {c['name']}", callback_data=f"show_col:{c['id']}")
    builder.button(text=tr(lang, "fav_new_col_btn"), callback_data="new_collection_prompt")
    builder.adjust(1)
    await message.answer(tr(lang, "col_list_title"), parse_mode="HTML", reply_markup=builder.as_markup())


@dp.callback_query(F.data == "new_collection_prompt")
async def cb_new_collection_prompt(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    lang = get_user_profile(user_id)["lang"]
    cols = db_get_collections(user_id)
    if not is_user_premium(user_id) and len(cols) >= 3:
        await callback.answer(tr(lang, "col_limit_alert"), show_alert=True)
        return
    clear_all_waiting_states(user_id)
    WAITING_FOR_COLLECTION_NAME.add(user_id)
    await callback.message.answer(tr(lang, "col_enter_name"), reply_markup=get_cancel_keyboard(lang=lang))
    await callback.answer()


@dp.message(F.text.in_(AF_BUTTONS))
async def handle_airfryers(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    lang = get_user_profile(user_id)["lang"]
    if not is_user_premium(user_id):
        await message.answer(
            tr(lang, "af_prem_only"),
            parse_mode="HTML",
            reply_markup=get_main_keyboard(is_prem=False, lang=lang),
        )
        return
    afs = db_get_airfryers(user_id)
    lines = [tr(lang, "af_list_title")]
    if afs:
        for a in afs:
            lines.append(f"• {_strip_md_for_plain(a['model'])}")
    else:
        lines.append(tr(lang, "af_empty"))
    WAITING_FOR_AIRFRYER.add(user_id)
    lines.append("\n" + tr(lang, "af_enter_model"))
    await message.answer("\n".join(lines), parse_mode="HTML", reply_markup=get_cancel_keyboard(lang=lang))


@dp.message(F.text.in_(PROF_BUTTONS))
async def handle_profile(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    profile = get_user_profile(user_id)
    lang = profile["lang"]
    is_prem = is_user_premium(user_id)
    WAITING_FOR_CITY_UPDATE.add(user_id)
    plan_txt = tr(lang, "prof_plan_prem") if is_prem else tr(lang, "prof_plan_free")
    await message.answer(
        f"{tr(lang, 'prof_title')}\nID: <code>{user_id}</code>\n"
        f"{tr(lang, 'prof_name')}: {_strip_md_for_plain(profile['name']) or '—'}\n"
        f"{tr(lang, 'prof_city')}: {_strip_md_for_plain(profile['city']) or '—'}\n"
        f"{tr(lang, 'prof_plan')}: {plan_txt}\n\n{tr(lang, 'prof_enter_city')}",
        parse_mode="HTML",
        reply_markup=get_cancel_keyboard(lang=lang),
    )


@dp.message(F.text.in_(HELP_BUTTONS))
async def handle_help(message: types.Message):
    user_id = message.from_user.id
    clear_all_waiting_states(user_id)
    is_prem = is_user_premium(user_id)
    lang = get_user_profile(user_id)["lang"]
    await message.answer(
        tr(lang, "help_text"),
        reply_markup=get_main_keyboard(is_prem=is_prem, lang=lang),
    )


@dp.message(F.web_app_data)
async def handle_webapp_data(message: types.Message):
    user_id = message.from_user.id
    is_prem = is_user_premium(user_id)
    lang = get_user_profile(user_id)["lang"]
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
            t_lower = norm["title"].lower()
            is_af = any(w in t_lower for w in ("аерогриль", "мультипіч", "air fryer", "аэрогриль"))
            msg = format_bright_recipe_message(norm, db_get_airfryers(user_id), source_url="", show_airfryer=is_af, lang=lang)
            kb = build_recipe_action_keyboard(token, source_url="", lang=lang)
            await message.answer(msg[:4090], parse_mode="Markdown", reply_markup=kb)
        return

    if payload.get("action") == "shopping_list":
        title = _strip_md_for_plain(payload.get("title", "Recipe"))
        servings = payload.get("servings", 2)
        items = payload.get("items") or []
        shop_hdr = tr(lang, "shopping_header", title=title, servings=servings).replace("<b>", "*").replace("</b>", "*")
        text = f"{shop_hdr}\n\n" + "\n".join(items) + _city_stores_hint(user_id)
        await message.answer(text, parse_mode="Markdown", reply_markup=get_main_keyboard(is_prem=is_prem, lang=lang))


@dp.message(F.text)
async def handle_text_message(message: types.Message):
    user_id = message.from_user.id
    text = (message.text or "").strip()
    if not text:
        return

    is_prem = is_user_premium(user_id)
    lang = get_user_profile(user_id)["lang"]

    if text.startswith("http://") or text.startswith("https://"):
        clear_all_waiting_states(user_id)

    if user_id in WAITING_FOR_COLLECTION_NAME:
        WAITING_FOR_COLLECTION_NAME.discard(user_id)
        col_id = db_add_collection(user_id, text)
        if col_id:
            await message.answer(tr(lang, "col_created", name=text), reply_markup=get_main_keyboard(is_prem=is_prem, lang=lang))
        else:
            await message.answer(
                tr(lang, "col_create_err"),
                reply_markup=get_main_keyboard(is_prem=is_prem, lang=lang),
            )
        return

    if user_id in WAITING_FOR_AIRFRYER:
        WAITING_FOR_AIRFRYER.discard(user_id)
        if not is_prem:
            await message.answer(tr(lang, "af_prem_only"), parse_mode="HTML", reply_markup=get_main_keyboard(is_prem=False, lang=lang))
            return
        db_add_airfryer(user_id, text)
        await message.answer(tr(lang, "af_added", model=text), reply_markup=get_main_keyboard(is_prem=True, lang=lang))
        return

    if user_id in WAITING_FOR_CITY_UPDATE:
        WAITING_FOR_CITY_UPDATE.discard(user_id)
        set_user_city(user_id, text)
        await message.answer(tr(lang, "city_updated", city=text), parse_mode="HTML", reply_markup=get_main_keyboard(is_prem=is_prem, lang=lang))
        return

    if not check_and_increment_recipe_limit(user_id):
        await message.answer(
            tr(lang, "limit_reached"),
            parse_mode="HTML",
            reply_markup=get_main_keyboard(is_prem=False, lang=lang),
        )
        return

    wait_header = tr(lang, "gen_wait")
    if lang == "uk":
        fact_idx = (user_id + len(text) + int(asyncio.get_event_loop().time())) % len(CULINARY_FACTS_AND_HISTORY)
        fact_line = CULINARY_FACTS_AND_HISTORY[fact_idx]
        wait_text = f"{wait_header}\n\n{fact_line}"
    else:
        wait_text = wait_header

    wait_msg = await message.answer(wait_text, parse_mode="Markdown")
    try:
        recipe_dict, formatted_msg, source_url = await generate_recipe_payload(text, user_id, lang=lang)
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
        if is_prem:
            quota_note = tr(lang, "quota_after_gen_prem").replace("<b>", "*").replace("</b>", "*")
        else:
            q_info = get_weekly_reset_info(user_id, lang)
            quota_note = tr(
                lang,
                "quota_after_gen_free",
                used=q_info["used"],
                rem=q_info["remaining"],
                reset_str=q_info["reset_str"],
            ).replace("<b>", "*").replace("</b>", "*")
        final_msg = f"{formatted_msg}\n\n{quota_note}"
        kb = build_recipe_action_keyboard(token, source_url=source_url, lang=lang)
        try:
            await wait_msg.edit_text(final_msg[:4090], parse_mode="Markdown", reply_markup=kb)
        except Exception as md_err:
            logging.warning("Markdown edit_text fallback: %s", md_err)
            await wait_msg.edit_text(_strip_md_for_plain(final_msg)[:4090], reply_markup=kb)
    except Exception as e:
        logging.error("Помилка генерації рецепта: %s", e, exc_info=True)
        err_short = str(e)[:180]
        await wait_msg.edit_text(tr(lang, "gen_err", err=err_short))


async def start_web_server():
    app = web.Application()
    app.router.add_get("/webapp", webapp_index)
    app.router.add_get("/api/me", api_me)
    app.router.add_get("/api/recipe-token/{token}", api_recipe_token)
    app.router.add_post("/api/generate-recipe", api_generate_recipe)
    app.router.add_post("/api/adapt-airfryer", api_adapt_airfryer)
    app.router.add_post("/api/shopping-list", api_shopping_list)
    app.router.add_post("/api/open-in-chat", api_open_in_chat)
    app.router.add_post("/api/theme", api_theme)
    app.router.add_post("/api/language", api_language)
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
