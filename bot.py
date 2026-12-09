import hashlib
import hmac
import json
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional
from urllib.parse import parse_qsl, quote

from flask import Flask, Response, jsonify, request
import telebot
from telebot import types

# ==============================================================================
# Конфігурація ЇжLab (Bot + Mini App + API)
# ==============================================================================
BOT_TOKEN = os.getenv("BOT_TOKEN", "YOUR_BOT_TOKEN_HERE")
DB_PATH = os.getenv("DB_PATH", "/data/ijlab.db" if os.path.exists("/data") else "ijlab.db")

PRICE_30_DAYS_STARS = 150
PRICE_365_DAYS_STARS = 1299

DEFAULT_LANG = "uk"
DEFAULT_CITY = "Запоріжжя"

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")
app = Flask(__name__)


# ==============================================================================
# База даних (SQLite)
# ==============================================================================
def get_conn() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                telegram_id INTEGER PRIMARY KEY,
                tg_first_name TEXT DEFAULT '',
                custom_name TEXT DEFAULT '',
                city TEXT DEFAULT 'Запоріжжя',
                lang TEXT DEFAULT 'uk',
                premium_until INTEGER DEFAULT 0,
                weekly_recipes_used INTEGER DEFAULT 0,
                week_start INTEGER DEFAULT 0,
                pending_action TEXT DEFAULT NULL,
                updated_at INTEGER DEFAULT 0
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS star_payments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id INTEGER NOT NULL,
                plan_days INTEGER NOT NULL,
                stars_amount INTEGER NOT NULL,
                telegram_payment_charge_id TEXT UNIQUE,
                created_at INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS airfryers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id INTEGER NOT NULL,
                model TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS collections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id INTEGER NOT NULL,
                name TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS favorites (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id INTEGER NOT NULL,
                collection_id INTEGER DEFAULT 0,
                title TEXT NOT NULL,
                url TEXT DEFAULT '',
                data_json TEXT DEFAULT '{}'
            )
            """
        )
        conn.commit()


def normalize_lang(raw_lang: Optional[str]) -> str:
    if not raw_lang:
        return DEFAULT_LANG
    low = str(raw_lang).strip().lower()
    if low in ("ua", "uk", "uk-ua", "українська"):
        return "uk"
    if low in ("en", "en-us", "en-gb", "english"):
        return "en"
    if low in ("ru", "ru-ru", "русский"):
        return "ru"
    return DEFAULT_LANG


def build_city_stores(city: str) -> list[dict[str, str]]:
    c = quote((city or DEFAULT_CITY).strip())
    return [
        {"name": "Сільпо", "url": f"https://silpo.ua/search?find={c}"},
        {"name": "VARUS", "url": f"https://varus.ua/search?q={c}"},
        {"name": "АТБ", "url": f"https://www.atbmarket.com/sch?query={c}"},
    ]


def get_or_create_user(telegram_id: int, tg_first_name: str = "", tg_lang: Optional[str] = None) -> Dict[str, Any]:
    now = int(time.time())
    norm_lang = normalize_lang(tg_lang)
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)).fetchone()
        if not row:
            conn.execute(
                """
                INSERT INTO users (
                    telegram_id, tg_first_name, custom_name, city, lang,
                    premium_until, weekly_recipes_used, week_start, pending_action, updated_at
                ) VALUES (?, ?, ?, ?, ?, 0, 0, ?, NULL, ?)
                """,
                (telegram_id, tg_first_name or "", "", DEFAULT_CITY, norm_lang, now, now),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)).fetchone()
        else:
            if tg_first_name and tg_first_name != row["tg_first_name"]:
                conn.execute(
                    "UPDATE users SET tg_first_name = ?, updated_at = ? WHERE telegram_id = ?",
                    (tg_first_name, now, telegram_id),
                )
                conn.commit()
                row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)).fetchone()

        data = dict(row)
        display_name = (
            (data.get("custom_name") or "").strip()
            or (data.get("tg_first_name") or "").strip()
            or f"User {telegram_id}"
        )
        is_premium = int(data.get("premium_until") or 0) > now
        data["display_name"] = display_name
        data["is_premium"] = is_premium
        data["plan_label"] = "Преміум" if is_premium else "Базовий"
        data["premium_until_iso"] = (
            datetime.fromtimestamp(int(data["premium_until"]), tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            if is_premium
            else None
        )
        return data


def update_user_fields(telegram_id: int, **fields: Any) -> Dict[str, Any]:
    allowed = {"custom_name", "city", "lang", "premium_until", "weekly_recipes_used", "week_start", "pending_action"}
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return get_or_create_user(telegram_id)
    updates["updated_at"] = int(time.time())
    set_clause = ", ".join(f"{k} = ?" for k in updates.keys())
    params = list(updates.values()) + [telegram_id]
    with get_conn() as conn:
        conn.execute(f"UPDATE users SET {set_clause} WHERE telegram_id = ?", params)
        conn.commit()
    return get_or_create_user(telegram_id)


def activate_premium(telegram_id: int, days: int, stars_amount: int, charge_id: str) -> Dict[str, Any]:
    now = int(time.time())
    user = get_or_create_user(telegram_id)
    current_until = max(int(user.get("premium_until") or 0), now)
    new_until = current_until + days * 86400
    with get_conn() as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO star_payments (telegram_id, plan_days, stars_amount, telegram_payment_charge_id, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (telegram_id, days, stars_amount, charge_id, now),
        )
        conn.commit()
    return update_user_fields(telegram_id, premium_until=new_until)


# ==============================================================================
# Перевірка Telegram initData (без глобального кешу між профілями)
# ==============================================================================
def verify_and_parse_init_data(init_data: str, bot_token: str, max_age_seconds: int = 86400) -> Optional[Dict[str, Any]]:
    if not init_data or not bot_token or bot_token == "YOUR_BOT_TOKEN_HERE":
        return None
    parsed = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = parsed.pop("hash", None)
    if not received_hash:
        return None

    try:
        auth_date = int(parsed.get("auth_date", "0"))
    except ValueError:
        return None

    if auth_date <= 0 or (int(time.time()) - auth_date) > max_age_seconds:
        return None

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    computed_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(computed_hash, received_hash):
        return None

    user_raw = parsed.get("user")
    if not user_raw:
        return None
    try:
        user_obj = json.loads(user_raw)
    except json.JSONDecodeError:
        return None

    if not isinstance(user_obj, dict) or "id" not in user_obj:
        return None

    return {"user": user_obj, "auth_date": auth_date}


def extract_authed_user() -> tuple[Optional[Dict[str, Any]], Optional[tuple]]:
    body = request.get_json(silent=True) or {} if request.is_json else {}
    init_data = request.headers.get("X-Telegram-Init-Data", "").strip()
    if not init_data:
        init_data = request.args.get("initData", "").strip() or request.args.get("init_data", "").strip()
    if not init_data and body:
        init_data = str(body.get("initData") or body.get("init_data") or "").strip()

    if init_data:
        verified = verify_and_parse_init_data(init_data, BOT_TOKEN)
        if verified:
            tg_user = verified["user"]
            tg_id = int(tg_user["id"])
            first_name = str(tg_user.get("first_name") or "")
            tg_lang = tg_user.get("language_code")
            db_user = get_or_create_user(tg_id, tg_first_name=first_name, tg_lang=tg_lang)
            return db_user, None

    raw_uid = request.args.get("user_id") or body.get("user_id")
    if raw_uid:
        try:
            uid = int(raw_uid)
            if uid > 0:
                return get_or_create_user(uid), None
        except (TypeError, ValueError):
            pass

    return None, (jsonify({"ok": False, "error": "Відкрийте Mini App через Telegram"}), 401)


# ==============================================================================
# Клавіатури та тексти бота
# ==============================================================================
LANG_LABELS = {
    "uk": "Українська 🇺🇦",
    "en": "English 🇬🇧",
    "ru": "Русский 🇷🇺",
}


def main_menu_keyboard(lang: str) -> types.ReplyKeyboardMarkup:
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    if lang == "en":
        kb.row("⭐ Favorite recipes", "📁 Collections")
        kb.row("🍟 My air fryers", "👤 Profile / Name / City")
        kb.row("💎 ЇжLab Premium", "🌐 Language / Мова")
        kb.row("ℹ️ Help")
    elif lang == "ru":
        kb.row("⭐ Избранные рецепты", "📁 Коллекции")
        kb.row("🍟 Мои аэрогрили", "👤 Профиль / Имя / Город")
        kb.row("💎 ЇжLab Премиум", "🌐 Язык / Language")
        kb.row("ℹ️ Помощь")
    else:
        kb.row("⭐ Улюблені рецепти", "📁 Колекції")
        kb.row("🍟 Мої аерогрилі", "👤 Профіль / Ім'я / Місто")
        kb.row("💎 ЇжLab Преміум", "🌐 Мова / Language")
        kb.row("ℹ️ Допомога")
    return kb


def profile_edit_keyboard(lang: str) -> types.InlineKeyboardMarkup:
    kb = types.InlineKeyboardMarkup()
    if lang == "en":
        kb.row(
            types.InlineKeyboardButton("✏️ Change Name", callback_data="edit_name"),
            types.InlineKeyboardButton("🏙 Change City", callback_data="edit_city"),
        )
        kb.row(types.InlineKeyboardButton("❌ Cancel", callback_data="cancel_edit"))
    elif lang == "ru":
        kb.row(
            types.InlineKeyboardButton("✏️ Изменить имя", callback_data="edit_name"),
            types.InlineKeyboardButton("🏙 Изменить город", callback_data="edit_city"),
        )
        kb.row(types.InlineKeyboardButton("❌ Отмена", callback_data="cancel_edit"))
    else:
        kb.row(
            types.InlineKeyboardButton("✏️ Змінити ім'я", callback_data="edit_name"),
            types.InlineKeyboardButton("🏙 Змінити місто", callback_data="edit_city"),
        )
        kb.row(types.InlineKeyboardButton("❌ Скасувати", callback_data="cancel_edit"))
    return kb


def premium_keyboard(lang: str) -> types.InlineKeyboardMarkup:
    kb = types.InlineKeyboardMarkup()
    if lang == "en":
        kb.row(types.InlineKeyboardButton(f"⭐ 30 days ({PRICE_30_DAYS_STARS} Stars)", callback_data="buy_prem_30"))
        kb.row(types.InlineKeyboardButton(f"👑 1 year / 365 days ({PRICE_365_DAYS_STARS} Stars)", callback_data="buy_prem_365"))
    elif lang == "ru":
        kb.row(types.InlineKeyboardButton(f"⭐ 30 дней ({PRICE_30_DAYS_STARS} Stars)", callback_data="buy_prem_30"))
        kb.row(types.InlineKeyboardButton(f"👑 1 год / 365 дней ({PRICE_365_DAYS_STARS} Stars)", callback_data="buy_prem_365"))
    else:
        kb.row(types.InlineKeyboardButton(f"⭐ 30 днів ({PRICE_30_DAYS_STARS} Stars)", callback_data="buy_prem_30"))
        kb.row(types.InlineKeyboardButton(f"👑 1 рік / 365 днів ({PRICE_365_DAYS_STARS} Stars)", callback_data="buy_prem_365"))
    return kb


def language_keyboard() -> types.InlineKeyboardMarkup:
    kb = types.InlineKeyboardMarkup()
    kb.row(
        types.InlineKeyboardButton("🇺🇦 Українська", callback_data="set_lang_uk"),
        types.InlineKeyboardButton("🇬🇧 English", callback_data="set_lang_en"),
        types.InlineKeyboardButton("🇷🇺 Русский", callback_data="set_lang_ru"),
    )
    return kb


def format_profile_text(user: Dict[str, Any]) -> str:
    lang = user.get("lang", DEFAULT_LANG)
    if lang == "en":
        prem = f"Premium (until {user['premium_until_iso']})" if user.get("is_premium") else "Basic"
        return (
            f"👤 <b>Profile</b>\n"
            f"ID: <code>{user['telegram_id']}</code>\n"
            f"Name: <b>{user['display_name']}</b>\n"
            f"City: <b>{user['city']}</b>\n"
            f"Language: <b>{LANG_LABELS.get(lang, 'English 🇬🇧')}</b>\n"
            f"Plan: <b>{prem}</b>\n\n"
            f"Choose what you want to change:"
        )
    if lang == "ru":
        prem = f"Премиум (до {user['premium_until_iso']})" if user.get("is_premium") else "Базовый"
        return (
            f"👤 <b>Профиль</b>\n"
            f"ID: <code>{user['telegram_id']}</code>\n"
            f"Имя: <b>{user['display_name']}</b>\n"
            f"Город: <b>{user['city']}</b>\n"
            f"Язык: <b>{LANG_LABELS.get(lang, 'Русский 🇷🇺')}</b>\n"
            f"Тариф: <b>{prem}</b>\n\n"
            f"Выберите, что хотите изменить:"
        )
    prem = f"Преміум (до {user['premium_until_iso']})" if user.get("is_premium") else "Базовий"
    return (
        f"👤 <b>Профіль</b>\n"
        f"ID: <code>{user['telegram_id']}</code>\n"
        f"Ім'я: <b>{user['display_name']}</b>\n"
        f"Місто: <b>{user['city']}</b>\n"
        f"Мова: <b>{LANG_LABELS.get(lang, 'Українська 🇺🇦')}</b>\n"
        f"Тариф: <b>{prem}</b>\n\n"
        f"Оберіть, що хочете змінити:"
    )


def format_premium_text(user: Dict[str, Any]) -> str:
    lang = user.get("lang", DEFAULT_LANG)
    if lang == "en":
        return (
            f"💎 <b>ЇжLab Premium</b> 🚀\n\n"
            f"• ♾️ Unlimited recipes\n"
            f"• 🍟 Air fryer profiles & adaptation\n"
            f"• 🛒 Smart grocery lists for your city\n"
            f"• 🔄 Sync between bot & Mini App\n\n"
            f"• 30 days — <b>{PRICE_30_DAYS_STARS} Stars</b>\n"
            f"• 1 year (365 days) — <b>{PRICE_365_DAYS_STARS} Stars</b>"
        )
    if lang == "ru":
        return (
            f"💎 <b>ЇжLab Премиум</b> 🚀\n\n"
            f"• ♾️ Безлимитные рецепты\n"
            f"• 🍟 Профили аэрогрилей и адаптация\n"
            f"• 🛒 Списки покупок под ваш город\n"
            f"• 🔄 Синхронизация бота и Mini App\n\n"
            f"• 30 дней — <b>{PRICE_30_DAYS_STARS} Stars</b>\n"
            f"• 1 год (365 дней) — <b>{PRICE_365_DAYS_STARS} Stars</b>"
        )
    return (
        f"💎 <b>ЇжLab Преміум</b> 🚀\n\n"
        f"• ♾️ Безлімітні рецепти\n"
        f"• 🍟 Профілі аерогрилів та адаптація\n"
        f"• 🛒 Списки покупок під ваше місто\n"
        f"• 🔄 Синхронізація бота та Mini App\n\n"
        f"• 30 днів — <b>{PRICE_30_DAYS_STARS} Stars</b>\n"
        f"• 1 рік (365 днів) — <b>{PRICE_365_DAYS_STARS} Stars</b>"
    )


# ==============================================================================
# Обробники Telegram Bot
# ==============================================================================
@bot.message_handler(commands=["start"])
def handle_start(message: types.Message) -> None:
    user = get_or_create_user(
        message.from_user.id,
        tg_first_name=message.from_user.first_name or "",
        tg_lang=message.from_user.language_code,
    )
    update_user_fields(user["telegram_id"], pending_action=None)
    lang = user["lang"]
    text = {
        "en": f"Welcome to <b>ЇжLab</b>, {user['display_name']}! 🍳",
        "ru": f"Добро пожаловать в <b>ЇжLab</b>, {user['display_name']}! 🍳",
        "uk": f"Вітаємо у <b>ЇжLab</b>, {user['display_name']}! 🍳",
    }[lang]
    bot.send_message(message.chat.id, text, reply_markup=main_menu_keyboard(lang))


@bot.message_handler(func=lambda m: m.text in (
    "👤 Профіль / Ім'я / Місто", "👤 Профіль / Місто",
    "👤 Profile / Name / City", "👤 Профиль / Имя / Город"
))
def handle_profile_menu(message: types.Message) -> None:
    user = get_or_create_user(message.from_user.id, message.from_user.first_name or "", message.from_user.language_code)
    update_user_fields(user["telegram_id"], pending_action=None)
    bot.send_message(
        message.chat.id,
        format_profile_text(user),
        reply_markup=profile_edit_keyboard(user["lang"]),
    )


@bot.message_handler(func=lambda m: m.text in (
    "💎 ЇжLab Преміум", "💎 ЇжLab Premium"
))
def handle_premium_menu(message: types.Message) -> None:
    user = get_or_create_user(message.from_user.id, message.from_user.first_name or "", message.from_user.language_code)
    bot.send_message(
        message.chat.id,
        format_premium_text(user),
        reply_markup=premium_keyboard(user["lang"]),
    )


@bot.message_handler(func=lambda m: m.text in (
    "🌐 Мова / Language", "🌐 Language / Мова", "🌐 Язык / Language"
))
def handle_language_menu(message: types.Message) -> None:
    user = get_or_create_user(message.from_user.id, message.from_user.first_name or "", message.from_user.language_code)
    prompt = {
        "en": f"Current language: <b>{LANG_LABELS[user['lang']]}</b>. Choose a language (syncs with Mini App):",
        "ru": f"Текущий язык: <b>{LANG_LABELS[user['lang']]}</b>. Выберите язык (синхронизируется с Mini App):",
        "uk": f"Поточна мова: <b>{LANG_LABELS[user['lang']]}</b>. Оберіть мову (синхронізується з Mini App):",
    }[user["lang"]]
    bot.send_message(message.chat.id, prompt, reply_markup=language_keyboard())


@bot.callback_query_handler(func=lambda c: c.data in ("edit_name", "edit_city", "cancel_edit"))
def handle_profile_callbacks(call: types.CallbackQuery) -> None:
    user = get_or_create_user(call.from_user.id, call.from_user.first_name or "", call.from_user.language_code)
    lang = user["lang"]
    if call.data == "cancel_edit":
        update_user_fields(user["telegram_id"], pending_action=None)
        bot.answer_callback_query(call.id)
        bot.send_message(call.message.chat.id, "✅ Скасовано." if lang == "uk" else "✅ Cancelled.")
        return

    if call.data == "edit_name":
        update_user_fields(user["telegram_id"], pending_action="awaiting_name")
        msg = {
            "en": "✍️ Send your new <b>Name</b>:",
            "ru": "✍️ Отправьте новое <b>Имя</b>:",
            "uk": "✍️ Надішліть нове <b>Ім'я</b>:",
        }[lang]
    else:
        update_user_fields(user["telegram_id"], pending_action="awaiting_city")
        msg = {
            "en": "🏙 Send your new <b>City</b>:",
            "ru": "🏙 Отправьте новый <b>Город</b>:",
            "uk": "🏙 Надішліть нову назву <b>Міста</b>:",
        }[lang]

    bot.answer_callback_query(call.id)
    bot.send_message(call.message.chat.id, msg)


@bot.callback_query_handler(func=lambda c: c.data.startswith("set_lang_"))
def handle_set_lang_callback(call: types.CallbackQuery) -> None:
    chosen = normalize_lang(call.data.replace("set_lang_", "", 1))
    update_user_fields(call.from_user.id, lang=chosen)
    bot.answer_callback_query(call.id, text="OK")
    done_text = {
        "en": f"✅ Language updated to <b>{LANG_LABELS['en']}</b> and synced with Mini App.",
        "ru": f"✅ Язык обновлён на <b>{LANG_LABELS['ru']}</b> и синхронизирован с Mini App.",
        "uk": f"✅ Мову оновлено на <b>{LANG_LABELS['uk']}</b> та синхронізовано з Mini App.",
    }[chosen]
    bot.send_message(call.message.chat.id, done_text, reply_markup=main_menu_keyboard(chosen))


def send_stars_invoice(chat_id: int, telegram_id: int, days: int, stars_price: int, lang: str) -> None:
    if lang == "en":
        title = f"ЇжLab Premium ({days} days)"
        desc = f"Unlimited recipes, air fryer profiles, collections & Mini App sync for {days} days."
        label = f"ЇжLab Premium ({days}d)"
    elif lang == "ru":
        title = f"ЇжLab Премиум ({days} дней)"
        desc = f"Безлимитные рецепты, профили аэрогрилей, коллекции и синхронизация с Mini App на {days} дней."
        label = f"ЇжLab Премиум ({days}д)"
    else:
        title = f"ЇжLab Преміум ({days} днів)"
        desc = f"Безлімітні рецепти, профілі аерогрилів, колекції та синхронізація з Mini App на {days} днів."
        label = f"ЇжLab Преміум ({days}д)"

    payload = json.dumps({"telegram_id": telegram_id, "days": days, "stars": stars_price})
    bot.send_invoice(
        chat_id=chat_id,
        title=title,
        description=desc,
        invoice_payload=payload,
        provider_token="",
        currency="XTR",
        prices=[types.LabeledPrice(label=label, amount=stars_price)],
    )


@bot.callback_query_handler(func=lambda c: c.data in ("buy_prem_30", "buy_prem_365"))
def handle_buy_prem_callback(call: types.CallbackQuery) -> None:
    user = get_or_create_user(call.from_user.id, call.from_user.first_name or "", call.from_user.language_code)
    bot.answer_callback_query(call.id)
    if call.data == "buy_prem_365":
        send_stars_invoice(call.message.chat.id, user["telegram_id"], 365, PRICE_365_DAYS_STARS, user["lang"])
    else:
        send_stars_invoice(call.message.chat.id, user["telegram_id"], 30, PRICE_30_DAYS_STARS, user["lang"])


@bot.pre_checkout_query_handler(func=lambda query: True)
def handle_pre_checkout(pre_checkout_query: types.PreCheckoutQuery) -> None:
    bot.answer_pre_checkout_query(pre_checkout_query.id, ok=True)


@bot.message_handler(content_types=["successful_payment"])
def handle_successful_payment(message: types.Message) -> None:
    sp = message.successful_payment
    try:
        payload = json.loads(sp.invoice_payload or "{}")
    except json.JSONDecodeError:
        payload = {}

    days = int(payload.get("days") or (365 if sp.total_amount >= PRICE_365_DAYS_STARS else 30))
    user = activate_premium(
        telegram_id=message.from_user.id,
        days=days,
        stars_amount=int(sp.total_amount),
        charge_id=sp.telegram_payment_charge_id,
    )
    lang = user["lang"]
    text = {
        "en": f"🎉 <b>ЇжLab Premium activated for {days} days!</b> Active until <b>{user['premium_until_iso']}</b>.",
        "ru": f"🎉 <b>ЇжLab Премиум активирован на {days} дней!</b> Активен до <b>{user['premium_until_iso']}</b>.",
        "uk": f"🎉 <b>ЇжLab Преміум активовано на {days} днів!</b> Діє до <b>{user['premium_until_iso']}</b>.",
    }[lang]
    bot.send_message(message.chat.id, text, reply_markup=main_menu_keyboard(lang))


@bot.message_handler(func=lambda m: bool(m.text) and not m.text.startswith("/"))
def handle_pending_input_or_text(message: types.Message) -> None:
    user = get_or_create_user(message.from_user.id, message.from_user.first_name or "", message.from_user.language_code)
    pending = user.get("pending_action")
    text_val = (message.text or "").strip()
    lang = user["lang"]

    if pending == "awaiting_name":
        clean_name = text_val[:60].strip()
        if not clean_name:
            bot.send_message(message.chat.id, "❌ Ім'я не може бути порожнім.")
            return
        updated = update_user_fields(user["telegram_id"], custom_name=clean_name, pending_action=None)
        reply = {
            "en": f"✅ Name updated: <b>{updated['display_name']}</b>",
            "ru": f"✅ Имя обновлено: <b>{updated['display_name']}</b>",
            "uk": f"✅ Ім'я оновлено: <b>{updated['display_name']}</b>",
        }[lang]
        bot.send_message(message.chat.id, reply, reply_markup=main_menu_keyboard(lang))
        return

    if pending == "awaiting_city":
        clean_city = text_val[:80].strip()
        if not clean_city:
            bot.send_message(message.chat.id, "❌ Назва міста не може бути порожньою.")
            return
        updated = update_user_fields(user["telegram_id"], city=clean_city, pending_action=None)
        reply = {
            "en": f"✅ City updated: <b>{updated['city']}</b>",
            "ru": f"✅ Город обновлён: <b>{updated['city']}</b>",
            "uk": f"✅ Місто оновлено: <b>{updated['city']}</b>",
        }[lang]
        bot.send_message(message.chat.id, reply, reply_markup=main_menu_keyboard(lang))
        return

    bot.send_message(
        message.chat.id,
        f"🍳 Запит отримано ({user['display_name']}, {user['city']}).",
        reply_markup=main_menu_keyboard(lang),
    )


# ==============================================================================
# Вбудований стабільний Mini App HTML + API (без 'Cannot set properties of null')
# ==============================================================================
MINI_APP_HTML = """<!DOCTYPE html>
<html lang="uk">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no" />
  <title>ЇжLab</title>
  <script src="https://telegram.org/js/telegram-web-app.js"></script>
  <style>
    * { box-sizing: border-box; }
    body {
      margin: 0;
      padding: 14px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: #f6f2ec;
      color: #1c2026;
    }
    .top-bar {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      margin-bottom: 12px;
      flex-wrap: wrap;
    }
    .brand { font-size: 20px; font-weight: 800; }
    .lang-group { display: flex; gap: 6px; }
    .card {
      background: #ffffff;
      border-radius: 14px;
      padding: 14px;
      margin-bottom: 12px;
      border: 1px solid #e6e0d6;
    }
    .row { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 8px; }
    .col { flex: 1; min-width: 140px; }
    label { display: block; font-size: 12px; color: #5b6370; margin-bottom: 4px; font-weight: 600; }
    input {
      width: 100%;
      padding: 10px 12px;
      border-radius: 10px;
      border: 1px solid #cfd6df;
      font-size: 14px;
      background: #fff;
      color: #1c2026;
    }
    button {
      padding: 10px 14px;
      border-radius: 10px;
      border: none;
      background: #c85a32;
      color: #fff;
      font-weight: 700;
      font-size: 13px;
      cursor: pointer;
    }
    button.sec { background: #eceff3; color: #1c2026; }
    button.active-lang { background: #1c2026; color: #fff; }
    .info-line { margin: 5px 0; font-size: 14px; }
    .status-box { font-size: 13px; color: #4b5563; margin-top: 4px; }
  </style>
</head>
<body>
  <div class="top-bar">
    <div class="brand">🥙 ЇжLab</div>
    <div class="lang-group">
      <button id="btn-lang-uk" class="sec" onclick="changeLang('uk')">🇺🇦 UA</button>
      <button id="btn-lang-en" class="sec" onclick="changeLang('en')">🇬🇧 EN</button>
      <button id="btn-lang-ru" class="sec" onclick="changeLang('ru')">🇷🇺 RU</button>
    </div>
  </div>

  <div class="card">
    <div id="status-text" class="status-box">Завантаження даних акаунту...</div>
    <div class="info-line"><strong>ID:</strong> <span id="val-id">—</span></div>
    <div class="info-line"><strong>Ім'я / Name:</strong> <span id="val-name">—</span></div>
    <div class="info-line"><strong>Місто / City:</strong> <span id="val-city">—</span></div>
    <div class="info-line"><strong>Мова / Lang:</strong> <span id="val-lang">—</span></div>
    <div class="info-line"><strong>Тариф / Plan:</strong> <span id="val-plan">—</span></div>
  </div>

  <div class="card">
    <div class="row">
      <div class="col">
        <label for="inp-name">Змінити ім'я / Change Name</label>
        <input id="inp-name" type="text" placeholder="Нове ім'я" />
      </div>
      <div class="col">
        <label for="inp-city">Змінити місто / Change City</label>
        <input id="inp-city" type="text" placeholder="Нове місто" />
      </div>
    </div>
    <div class="row">
      <button onclick="saveProfile()">💾 Зберегти ім'я та місто</button>
      <button class="sec" onclick="refreshAccount()">🔄 Оновити дані акаунту</button>
    </div>
  </div>

  <div class="card">
    <div style="font-weight:700; margin-bottom:6px;">💎 ЇжLab Преміум (Telegram Stars)</div>
    <div class="row">
      <button class="sec" onclick="requestInvoice('30')">⭐ 30 днів — 150 Stars</button>
      <button onclick="requestInvoice('365')">👑 1 рік (365 днів) — 1299 Stars</button>
    </div>
  </div>

  <script>
    const tg = (window.Telegram && window.Telegram.WebApp) ? window.Telegram.WebApp : null;
    if (tg) {
      tg.ready();
      tg.expand();
    }

    function setTxt(id, txt) {
      const el = document.getElementById(id);
      if (el) el.textContent = String(txt ?? "");
    }

    function getInitData() {
      return (tg && tg.initData) ? String(tg.initData) : "";
    }

    function getUnsafeUserId() {
      if (tg && tg.initDataUnsafe && tg.initDataUnsafe.user && tg.initDataUnsafe.user.id) {
        return Number(tg.initDataUnsafe.user.id);
      }
      return 0;
    }

    function markActiveLang(lang) {
      const code = (lang || "uk").toLowerCase();
      ["uk", "en", "ru"].forEach(l => {
        const b = document.getElementById("btn-lang-" + l);
        if (b) {
          b.classList.toggle("active-lang", l === code);
          b.classList.toggle("sec", l !== code);
        }
      });
    }

    function renderProfile(user) {
      if (!user) return;
      setTxt("val-id", user.telegram_id ?? "—");
      setTxt("val-name", user.name ?? "—");
      setTxt("val-city", user.city ?? "—");
      setTxt("val-lang", (user.lang || "uk").toUpperCase());
      setTxt("val-plan", user.is_premium ? `Преміум (до ${user.premium_until_iso || ""})` : "Базовий");
      markActiveLang(user.lang || "uk");

      const nameInp = document.getElementById("inp-name");
      const cityInp = document.getElementById("inp-city");
      if (nameInp && !nameInp.value) nameInp.value = user.custom_name || user.name || "";
      if (cityInp && !cityInp.value) cityInp.value = user.city || "";
      setTxt("status-text", "✅ Синхронізовано з ботом");
    }

    async function callApi(url, method, payload) {
      const initData = getInitData();
      const uid = getUnsafeUserId();
      const headers = { "Content-Type": "application/json" };
      if (initData) headers["X-Telegram-Init-Data"] = initData;

      let fullUrl = url;
      if (method === "GET") {
        const q = [];
        if (initData) q.push("initData=" + encodeURIComponent(initData));
        if (uid) q.push("user_id=" + encodeURIComponent(String(uid)));
        if (q.length) fullUrl += (url.includes("?") ? "&" : "?") + q.join("&");
      }

      const opts = { method, headers, cache: "no-store" };
      if (method !== "GET") {
        opts.body = JSON.stringify({
          ...(payload || {}),
          initData,
          user_id: uid || undefined
        });
      }

      const resp = await fetch(fullUrl, opts);
      return await resp.json();
    }

    async function refreshAccount() {
      setTxt("status-text", "Оновлення даних...");
      try {
        const data = await callApi("/api/user/profile", "GET", null);
        if (data && data.ok && data.user) {
          renderProfile(data.user);
        } else {
          setTxt("status-text", (data && data.error) || "Не вдалося завантажити профіль");
        }
      } catch (e) {
        setTxt("status-text", "Помилка мережі при завантаженні профілю");
      }
    }

    async function saveProfile() {
      const nameEl = document.getElementById("inp-name");
      const cityEl = document.getElementById("inp-city");
      const payload = {};
      if (nameEl && nameEl.value.trim()) payload.name = nameEl.value.trim();
      if (cityEl && cityEl.value.trim()) payload.city = cityEl.value.trim();
      try {
        const data = await callApi("/api/user/profile", "POST", payload);
        if (data && data.ok && data.user) {
          renderProfile(data.user);
          setTxt("status-text", "✅ Профіль збережено");
        } else {
          setTxt("status-text", (data && data.error) || "Помилка збереження");
        }
      } catch (e) {
        setTxt("status-text", "Помилка мережі при збереженні");
      }
    }

    async function changeLang(lang) {
      markActiveLang(lang);
      try {
        const data = await callApi("/api/user/lang", "POST", { lang });
        if (data && data.ok && data.user) {
          renderProfile(data.user);
          setTxt("status-text", `✅ Мову змінено на ${lang.toUpperCase()} та синхронізовано`);
        }
      } catch (e) {
        setTxt("status-text", "Помилка зміни мови");
      }
    }

    async function requestInvoice(planDays) {
      try {
        const data = await callApi("/api/premium/invoice", "POST", { plan: planDays });
        if (data && data.ok) {
          setTxt("status-text", `💳 Рахунок на ${data.stars} Stars надіслано у чат із ботом`);
        }
      } catch (e) {
        setTxt("status-text", "Помилка створення рахунку");
      }
    }

    refreshAccount();
  </script>
</body>
</html>
"""


@app.after_request
def add_no_cache_headers(resp: Response) -> Response:
    if resp.mimetype == "text/html":
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        resp.headers["Pragma"] = "no-cache"
        resp.headers["Expires"] = "0"
    return resp


@app.route("/miniapp", methods=["GET"])
@app.route("/webapp", methods=["GET"])
@app.route("/", methods=["GET"])
def serve_miniapp():
    return Response(MINI_APP_HTML, mimetype="text/html; charset=utf-8")


@app.route("/api/bootstrap", methods=["GET"])
def api_bootstrap():
    user, err = extract_authed_user()
    if err:
        return err
    return jsonify({
        "ok": True,
        "is_premium": user["is_premium"],
        "lang": user["lang"],
        "profile": {
            "name": user["display_name"],
            "city": user["city"],
            "lang": user["lang"],
        },
        "city_stores": build_city_stores(user["city"]),
    })


@app.route("/api/auth/telegram", methods=["POST"])
@app.route("/api/user/profile", methods=["GET"])
def api_get_profile():
    user, err = extract_authed_user()
    if err:
        return err
    return jsonify({
        "ok": True,
        "user": {
            "telegram_id": user["telegram_id"],
            "name": user["display_name"],
            "custom_name": user["custom_name"],
            "city": user["city"],
            "lang": user["lang"],
            "is_premium": user["is_premium"],
            "plan": user["plan_label"],
            "premium_until": user["premium_until"],
            "premium_until_iso": user["premium_until_iso"],
        },
    })


@app.route("/api/profile", methods=["POST"])
@app.route("/api/user/profile", methods=["POST", "PATCH"])
@app.route("/api/user/lang", methods=["POST"])
def api_update_profile():
    user, err = extract_authed_user()
    if err:
        return err

    body = request.get_json(silent=True) or {}
    updates: Dict[str, Any] = {}

    if "lang" in body or "language" in body:
        updates["lang"] = normalize_lang(str(body.get("lang") or body.get("language") or ""))

    if "name" in body or "custom_name" in body:
        raw_name = str(body.get("name") if "name" in body else body.get("custom_name") or "").strip()[:60]
        if raw_name:
            updates["custom_name"] = raw_name

    if "city" in body:
        raw_city = str(body.get("city") or "").strip()[:80]
        if raw_city:
            updates["city"] = raw_city

    updated = update_user_fields(user["telegram_id"], **updates)

    if "lang" in updates:
        try:
            bot.send_message(
                updated["telegram_id"],
                f"🌐 Мову синхронізовано з Mini App: <b>{LANG_LABELS[updated['lang']]}</b>",
                reply_markup=main_menu_keyboard(updated["lang"]),
            )
        except Exception:
            pass

    return jsonify({
        "ok": True,
        "profile": {
            "name": updated["display_name"],
            "city": updated["city"],
            "lang": updated["lang"],
        },
        "city_stores": build_city_stores(updated["city"]),
        "user": {
            "telegram_id": updated["telegram_id"],
            "name": updated["display_name"],
            "custom_name": updated["custom_name"],
            "city": updated["city"],
            "lang": updated["lang"],
            "is_premium": updated["is_premium"],
            "plan": updated["plan_label"],
            "premium_until": updated["premium_until"],
            "premium_until_iso": updated["premium_until_iso"],
        },
    })


@app.route("/api/premium/invoice", methods=["POST"])
def api_create_premium_invoice():
    user, err = extract_authed_user()
    if err:
        return err

    body = request.get_json(silent=True) or {}
    plan = str(body.get("plan") or "365").strip()
    if plan in ("365", "1299", "year", "1y", "annual"):
        days, stars = 365, PRICE_365_DAYS_STARS
    else:
        days, stars = 30, PRICE_30_DAYS_STARS

    send_stars_invoice(user["telegram_id"], user["telegram_id"], days, stars, user["lang"])
    return jsonify({"ok": True, "days": days, "stars": stars, "sent_to_chat": True})


def start_bot_polling() -> None:
    if not BOT_TOKEN or BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
        return
    try:
        bot.remove_webhook()
    except Exception:
        pass
    bot.infinity_polling(timeout=30, long_polling_timeout=30, skip_pending=True)


init_db()
threading.Thread(target=start_bot_polling, daemon=True).start()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "8080")), debug=False)
