import hashlib
import hmac
import html as html_lib
import json
import os
import random
import re
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qsl

from flask import Flask, Response, jsonify, request
import requests
import telebot
from telebot import types

# ==============================================================================
# Конфігурація ЇжLab
# ==============================================================================
BOT_TOKEN = (os.getenv("BOT_TOKEN") or os.getenv("TOKEN") or "").strip()
WEBAPP_BASE_URL = (os.getenv("WEBAPP_URL") or "https://lab-production-6e012614.up.railway.app").strip().rstrip("/")
if WEBAPP_BASE_URL.endswith("/webapp"):
    WEBAPP_BASE_URL = WEBAPP_BASE_URL[:-7].rstrip("/")
WEBAPP_FULL_URL = f"{WEBAPP_BASE_URL}/webapp"

GEMINI_API_KEY = (
    os.getenv("GEMINI_API_KEY")
    or os.getenv("GOOGLE_API_KEY")
    or os.getenv("API_KEY")
    or ""
).strip()
DB_PATH = os.getenv("DB_PATH", "/data/ijlab.db" if os.path.exists("/data") else "ijlab.db")

PRICE_30_DAYS_STARS = 150
PRICE_365_DAYS_STARS = 1299
FREE_WEEKLY_LIMIT = int(os.getenv("FREE_WEEKLY_LIMIT", "10"))
WEEK_SECONDS = 7 * 86400
DEFAULT_LANG = "uk"
DEFAULT_CITY = "Запоріжжя"

def _extract_id_from_token(raw_item: str) -> Optional[int]:
    part = (raw_item or "").strip()
    if not part:
        return None
    if ":" in part:
        part = part.split(":", 1)[0].strip()
    return int(part) if part.isdigit() else None

def parse_premium_duration_seconds(spec: str) -> Optional[int]:
    clean = (spec or "").strip().lower()
    if not clean:
        return None
    if clean.isdigit():
        return int(clean) * 86400
    m = re.fullmatch(r"(\d+)\s*([hdwmy])", clean)
    if not m:
        return None
    val, unit = int(m.group(1)), m.group(2)
    mult = {"h": 3600, "d": 86400, "w": 7 * 86400, "m": 30 * 86400, "y": 365 * 86400}
    return val * mult[unit]

ADMIN_IDS = set()
RESTORE_GRANTS: Dict[int, int] = {}
for raw_item in (os.getenv("ADMIN_ID", "") + "," + os.getenv("PREMIUM_RESTORE_IDS", "")).split(","):
    part = raw_item.strip()
    if not part:
        continue
    uid = _extract_id_from_token(part)
    if uid is not None:
        ADMIN_IDS.add(uid)
        if ":" in part:
            dur = parse_premium_duration_seconds(part.split(":", 1)[1])
            if dur:
                RESTORE_GRANTS[uid] = dur

bot = telebot.TeleBot(BOT_TOKEN or "000000:INVALID_TOKEN", parse_mode="HTML", threaded=False)
app = Flask(__name__)

# ==============================================================================
# База даних SQLite (персистентний /data/ijlab.db)
# ==============================================================================
def get_conn() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

def init_db() -> None:
    with get_conn() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                telegram_id INTEGER PRIMARY KEY,
                tg_first_name TEXT DEFAULT '',
                custom_name TEXT DEFAULT '',
                city TEXT DEFAULT 'Запоріжжя',
                lang TEXT DEFAULT 'uk',
                premium_until INTEGER DEFAULT 0,
                weekly_recipes_used INTEGER DEFAULT 0,
                week_start INTEGER DEFAULT 0,
                active_recipe_uid TEXT DEFAULT '',
                pending_action TEXT DEFAULT NULL,
                updated_at INTEGER DEFAULT 0
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS recipes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                recipe_uid TEXT UNIQUE,
                telegram_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                servings INTEGER DEFAULT 2,
                source_url TEXT DEFAULT '',
                ingredients_json TEXT NOT NULL,
                steps_json TEXT NOT NULL,
                nutrition_json TEXT NOT NULL,
                is_favorite INTEGER DEFAULT 0,
                collection_name TEXT DEFAULT '',
                created_at INTEGER NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS airfryers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id INTEGER NOT NULL,
                model_name TEXT NOT NULL,
                volume_l REAL DEFAULT 5.0,
                power_w INTEGER DEFAULT 1700,
                is_active INTEGER DEFAULT 1
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS user_collections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                UNIQUE(telegram_id, name)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS star_payments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id INTEGER NOT NULL,
                plan_days INTEGER NOT NULL,
                stars_amount INTEGER NOT NULL,
                telegram_payment_charge_id TEXT UNIQUE,
                created_at INTEGER NOT NULL
            )
        """)
        conn.commit()
    print(f"[INIT] DB ready: {os.path.abspath(DB_PATH)}", flush=True)

def ensure_user(telegram_id: int, tg_first_name: str = "") -> Dict[str, Any]:
    now = int(time.time())
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)).fetchone()
        if not row:
            prem = now + RESTORE_GRANTS[telegram_id] if telegram_id in RESTORE_GRANTS else 0
            if telegram_id in ADMIN_IDS and prem == 0:
                prem = now + 3650 * 86400
            conn.execute(
                """INSERT INTO users (telegram_id, tg_first_name, custom_name, city, lang, premium_until, weekly_recipes_used, week_start, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)""",
                (telegram_id, tg_first_name or "", "", DEFAULT_CITY, DEFAULT_LANG, prem, now, now),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)).fetchone()
        else:
            updates: List[str] = []
            params: List[Any] = []
            if tg_first_name and row["tg_first_name"] != tg_first_name:
                updates.append("tg_first_name = ?")
                params.append(tg_first_name)
            if (now - int(row["week_start"] or 0)) >= WEEK_SECONDS:
                updates.append("weekly_recipes_used = 0")
                updates.append("week_start = ?")
                params.append(now)
            if telegram_id in RESTORE_GRANTS and int(row["premium_until"] or 0) <= now:
                updates.append("premium_until = ?")
                params.append(now + RESTORE_GRANTS[telegram_id])
            if updates:
                updates.append("updated_at = ?")
                params.append(now)
                params.append(telegram_id)
                conn.execute(f"UPDATE users SET {', '.join(updates)} WHERE telegram_id = ?", params)
                conn.commit()
                row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)).fetchone()
        return dict(row)

def is_premium_user(user: Dict[str, Any]) -> bool:
    uid = int(user["telegram_id"])
    if uid in ADMIN_IDS:
        return True
    return int(user.get("premium_until") or 0) > int(time.time())

# ==============================================================================
# Перевірка initData (ізоляція акаунтів без перезапису між профілями)
# ==============================================================================
def verify_telegram_init_data(init_data: str) -> Optional[Dict[str, Any]]:
    if not init_data or not BOT_TOKEN:
        return None
    try:
        parsed = dict(parse_qsl(init_data, keep_blank_values=True))
        received_hash = parsed.pop("hash", None)
        if not received_hash:
            return None
        data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
        secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode("utf-8"), hashlib.sha256).digest()
        calculated_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calculated_hash, received_hash):
            return None
        user_raw = parsed.get("user")
        if not user_raw:
            return None
        user_obj = json.loads(user_raw)
        if not isinstance(user_obj, dict) or not user_obj.get("id"):
            return None
        return user_obj
    except Exception:
        return None

def get_authenticated_user(req) -> Optional[Dict[str, Any]]:
    init_data = (
        req.headers.get("X-Telegram-Init-Data")
        or req.args.get("initData")
        or ((req.get_json(silent=True) or {}).get("initData") if req.is_json else None)
        or ""
    ).strip()
    tg_user = verify_telegram_init_data(init_data)
    if not tg_user:
        return None
    return ensure_user(int(tg_user["id"]), str(tg_user.get("first_name") or "").strip())

# ==============================================================================
# Нормалізація кроків, інгредієнтів та КБЖВ
# ==============================================================================
def normalize_ingredients_list(raw_ings: Any) -> List[Dict[str, str]]:
    if not isinstance(raw_ings, list):
        return []
    out: List[Dict[str, str]] = []
    for item in raw_ings:
        if isinstance(item, dict):
            n = item.get("name") or item.get("ingredient") or item.get("title") or ""
            a = item.get("amount") or item.get("quantity") or item.get("weight") or ""
            if isinstance(n, dict):
                n = next(iter(n.values()), "")
            if isinstance(a, dict):
                a = next(iter(a.values()), "")
            ns = re.sub(r"\s+", " ", str(n)).strip()
            as_ = re.sub(r"\s+", " ", str(a)).strip()
            if ns:
                out.append({"name": ns, "amount": as_})
        elif isinstance(item, str):
            s = re.sub(r"\s+", " ", item).strip("•- ")
            if s:
                out.append({"name": s, "amount": ""})
    return out

def normalize_steps_list(raw_steps: Any) -> List[str]:
    if not isinstance(raw_steps, list):
        if isinstance(raw_steps, str) and raw_steps.strip():
            return [ln.strip() for ln in raw_steps.splitlines() if ln.strip()]
        return []
    out: List[str] = []
    for st in raw_steps:
        if isinstance(st, dict):
            val = st.get("step") or st.get("text") or st.get("description") or st.get("instruction") or ""
            if isinstance(val, dict):
                val = next(iter(val.values()), "")
            s = re.sub(r"\s+", " ", str(val)).strip()
            if s:
                out.append(s)
        elif isinstance(st, (str, int, float)):
            s = re.sub(r"\s+", " ", str(st)).strip()
            if s:
                out.append(s)
    return out

def _sanitize_nutrition(raw: Any, defaults: Dict[str, Any]) -> Dict[str, Any]:
    d = raw if isinstance(raw, dict) else {}
    res = dict(defaults)
    for k, dv in defaults.items():
        if k in d and d[k] is not None and d[k] != "":
            try:
                v = float(d[k])
                res[k] = int(round(v)) if isinstance(dv, int) else round(v, 1)
            except (TypeError, ValueError):
                pass
    return res

def normalize_recipe_dict(recipe: Dict[str, Any], source_url: str = "") -> Dict[str, Any]:
    rec = dict(recipe or {})
    raw_title = rec.get("title") or rec.get("name") or rec.get("dish") or "Рецепт"
    if isinstance(raw_title, dict):
        raw_title = next(iter(raw_title.values()), "Рецепт")
    title = re.sub(r"\s+", " ", str(raw_title)).strip() or "Рецепт"
    try:
        servings = max(1, min(50, int(rec.get("servings") or rec.get("portions") or 2)))
    except (TypeError, ValueError):
        servings = 2
    raw_tip = rec.get("airfryer_tip") or ""
    if isinstance(raw_tip, dict):
        raw_tip = next(iter(raw_tip.values()), "")
    return {
        **rec,
        "title": title,
        "servings": servings,
        "source_url": (rec.get("source_url") or source_url or "").strip(),
        "ingredients": normalize_ingredients_list(rec.get("ingredients")),
        "steps": normalize_steps_list(rec.get("steps") or rec.get("instructions")),
        "airfryer_steps": normalize_steps_list(rec.get("airfryer_steps")),
        "nutrition_per_serving": _sanitize_nutrition(rec.get("nutrition_per_serving"), {"kcal": 350, "weight_g": 250, "p": 25.0, "f": 15.0, "c": 18.0}),
        "nutrition_per_100g": _sanitize_nutrition(rec.get("nutrition_per_100g"), {"kcal": 140, "p": 10.0, "f": 6.0, "c": 7.2}),
        "airfryer_tip": str(raw_tip).strip(),
    }

# ==============================================================================
# Генерація через Gemini API (використовуємо актуальні моделі без 404)
# ==============================================================================
GEMINI_MODEL_ENV = os.getenv("GEMINI_MODEL", "").strip()
DEFAULT_GEMINI_MODELS = (
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
    "gemini-2.0-flash-lite",
)

def _discover_gemini_models() -> List[str]:
    models: List[str] = []
    if GEMINI_MODEL_ENV:
        models.append(GEMINI_MODEL_ENV)
    for m in DEFAULT_GEMINI_MODELS:
        if m not in models:
            models.append(m)
    if GEMINI_API_KEY:
        try:
            r = requests.get(
                f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}",
                timeout=8,
            )
            if r.ok:
                for item in r.json().get("models") or []:
                    methods = item.get("supportedGenerationMethods") or []
                    if "generateContent" not in methods:
                        continue
                    name = (item.get("name") or "").replace("models/", "").strip()
                    if name and "flash" in name and "tts" not in name and "image" not in name and name not in models:
                        models.append(name)
        except Exception:
            pass
    return models

def fetch_url_preview(url: str) -> str:
    try:
        resp = requests.get(url, headers={"User-Agent": "Mozilla/5.0 (compatible; IjLabBot/1.0)"}, timeout=8)
        text = resp.text[:18000]
        title_m = re.search(r"<title[^>]*>(.*?)</title>", text, re.IGNORECASE | re.DOTALL)
        desc_m = re.search(r'<meta[^>]+(?:name|property)=["\'](?:description|og:description|og:title)["\'][^>]+content=["\'](.*?)["\']', text, re.IGNORECASE | re.DOTALL)
        clean_body = re.sub(r"<script.*?</script>|<style.*?</style>|<[^>]+>", " ", text, flags=re.DOTALL)
        clean_body = re.sub(r"\s+", " ", clean_body).strip()[:3000]
        parts = []
        if title_m:
            parts.append("Title: " + html_lib.unescape(title_m.group(1)).strip())
        if desc_m:
            parts.append("Meta: " + html_lib.unescape(desc_m.group(1)).strip())
        if clean_body:
            parts.append("Text: " + clean_body)
        return "\n".join(parts)
    except Exception:
        return ""

def generate_recipe_with_ai(prompt_text: str, lang: str = "uk", airfryer_info: str = "") -> Dict[str, Any]:
    url_match = re.search(r"https?://\S+", prompt_text)
    source_url = url_match.group(0) if url_match else ""
    context_blob = fetch_url_preview(source_url) if source_url else ""

    if not GEMINI_API_KEY:
        raise RuntimeError("Не задано GEMINI_API_KEY у змінних оточення")

    lang_name = {"uk": "українською", "ru": "російською", "en": "англійською"}.get(lang, "українською")
    af_clause = f" Врахуй модель аерогрилю: {airfryer_info}." if airfryer_info else ""
    sys_prompt = (
        f"Ти шеф-кухар та нутриціолог додатку ЇжLab. Відповідай виключно чистим JSON без markdown. "
        f"Мова відповіді: {lang_name}.{af_clause} "
        f'{{"title": "Назва страви", "servings": 2, '
        f'"ingredients": [{{"name": "Продукт", "amount": "200 г"}}], '
        f'"steps": ["Крок 1", "Крок 2"], '
        f'"airfryer_steps": ["Крок для аерогрилю"], '
        f'"airfryer_tip": "Порада для аерогрилю", '
        f'"nutrition_per_serving": {{"kcal": 350, "weight_g": 250, "p": 25.0, "f": 15.0, "c": 18.0}}, '
        f'"nutrition_per_100g": {{"kcal": 140, "p": 10.0, "f": 6.0, "c": 7.2}}}}'
    )
    user_content = f"Запит користувача: {prompt_text}"
    if context_blob:
        user_content += f"\n\nКонтекст зі сторінки:\n{context_blob}"

    last_err: Optional[Exception] = None
    for model_name in _discover_gemini_models():
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
            payload = {
                "contents": [{"parts": [{"text": sys_prompt + "\n\n" + user_content}]}],
                "generationConfig": {"temperature": 0.4, "responseMimeType": "application/json"},
            }
            resp = requests.post(url, json=payload, timeout=35)
            resp.raise_for_status()
            raw_text = resp.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
            raw_text = re.sub(r"^```(?:json)?|```$", "", raw_text, flags=re.MULTILINE).strip()
            parsed = json.loads(raw_text)
            return normalize_recipe_dict(parsed, source_url=source_url)
        except Exception as exc:
            last_err = exc
            continue
    raise last_err or RuntimeError("Помилка звернення до Gemini API")

def save_recipe_for_user(telegram_id: int, rec: Dict[str, Any]) -> Dict[str, Any]:
    uid = f"rec_{telegram_id}_{int(time.time())}_{random.randint(100, 999)}"
    now = int(time.time())
    norm = normalize_recipe_dict(rec)
    nut_bundle = {
        "per_serving": norm["nutrition_per_serving"],
        "per_100g": norm["nutrition_per_100g"],
        "airfryer_steps": norm["airfryer_steps"],
        "airfryer_tip": norm["airfryer_tip"],
    }
    with get_conn() as conn:
        conn.execute(
            """INSERT INTO recipes (recipe_uid, telegram_id, title, servings, source_url, ingredients_json, steps_json, nutrition_json, is_favorite, collection_name, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, '', ?)""",
            (
                uid,
                telegram_id,
                norm["title"],
                norm["servings"],
                norm["source_url"],
                json.dumps(norm["ingredients"], ensure_ascii=False),
                json.dumps(norm["steps"], ensure_ascii=False),
                json.dumps(nut_bundle, ensure_ascii=False),
                now,
            ),
        )
        conn.execute("UPDATE users SET active_recipe_uid = ?, weekly_recipes_used = weekly_recipes_used + 1, updated_at = ? WHERE telegram_id = ?", (uid, now, telegram_id))
        conn.commit()
    norm["recipe_uid"] = uid
    norm["is_favorite"] = 0
    norm["collection_name"] = ""
    return norm

def serialize_recipe_row(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    nut = json.loads(d.get("nutrition_json") or "{}")
    rec = normalize_recipe_dict({
        "title": d["title"],
        "servings": d["servings"],
        "source_url": d["source_url"],
        "ingredients": json.loads(d.get("ingredients_json") or "[]"),
        "steps": json.loads(d.get("steps_json") or "[]"),
        "airfryer_steps": nut.get("airfryer_steps") or [],
        "airfryer_tip": nut.get("airfryer_tip") or "",
        "nutrition_per_serving": nut.get("per_serving") or {},
        "nutrition_per_100g": nut.get("per_100g") or {},
    })
    rec["recipe_uid"] = d["recipe_uid"]
    rec["is_favorite"] = int(d.get("is_favorite") or 0)
    rec["collection_name"] = d.get("collection_name") or ""
    rec["created_at"] = d.get("created_at") or 0
    return rec

# ==============================================================================
# Звичний формат повідомлень і інлайн-кнопок бота
# ==============================================================================
def main_keyboard() -> types.ReplyKeyboardMarkup:
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.row(types.KeyboardButton("🥗 Відкрити ЇжLab", web_app=types.WebAppInfo(url=WEBAPP_FULL_URL)))
    kb.row(types.KeyboardButton("📚 Мої рецепти"), types.KeyboardButton("⭐ Premium"))
    kb.row(types.KeyboardButton("🏙 Змінити місто"), types.KeyboardButton("ℹ️ Профіль"))
    return kb

def recipe_inline_keyboard(rec: Dict[str, Any]) -> types.InlineKeyboardMarkup:
    uid = rec.get("recipe_uid") or ""
    fav_label = "★ В улюбленому" if rec.get("is_favorite") else "☆ В улюблене"
    col_label = f"🗂 {rec['collection_name']}" if rec.get("collection_name") else "🗂 У колекцію"
    ikb = types.InlineKeyboardMarkup(row_width=2)
    ikb.row(
        types.InlineKeyboardButton(fav_label, callback_data=f"fav:{uid}"),
        types.InlineKeyboardButton(col_label, callback_data=f"col:{uid}"),
    )
    ikb.row(types.InlineKeyboardButton("🛍 Список покупок", callback_data=f"shop:{uid}"))
    ikb.row(types.InlineKeyboardButton("🔥 Під мій аерогриль", callback_data=f"af:{uid}"))
    if rec.get("source_url"):
        ikb.row(types.InlineKeyboardButton("🔗 Перейти на джерело", url=rec["source_url"]))
    return ikb

def format_recipe_message(rec: Dict[str, Any], city: str) -> str:
    nps = rec.get("nutrition_per_serving") or {}
    n100 = rec.get("nutrition_per_100g") or {}
    lines = [
        f"🍽 <b>{html_lib.escape(rec['title'])}</b>",
        f"👥 Порцій: <b>{rec['servings']}</b>",
        "",
        "🛒 <b>Інгредієнти:</b>",
    ]
    for ing in rec.get("ingredients") or []:
        amt = f" — {html_lib.escape(ing['amount'])}" if ing.get("amount") else ""
        lines.append(f"• {html_lib.escape(ing['name'])}{amt}")
    lines.append("")
    lines.append("👨‍🍳 <b>Приготування:</b>")
    for idx, st in enumerate(rec.get("steps") or [], 1):
        lines.append(f"{idx}. {html_lib.escape(str(st))}")
    if rec.get("airfryer_steps"):
        lines.append("")
        lines.append("🔥 <b>Для аерогрилю:</b>")
        for idx, st in enumerate(rec["airfryer_steps"], 1):
            lines.append(f"{idx}. {html_lib.escape(str(st))}")
    lines.append("")
    lines.append(
        f"🔥 КБЖВ на порцію: <b>{nps.get('kcal', 0)} ккал</b> (~{nps.get('weight_g', 250)} г) "
        f"(🥩 Б: {nps.get('p', 0)} г, 🧈 Ж: {nps.get('f', 0)} г, 🌾 В: {nps.get('c', 0)} г)"
    )
    lines.append(
        f"⚖️ КБЖВ на 100 г: <b>{n100.get('kcal', 0)} ккал</b> "
        f"(🥩 Б: {n100.get('p', 0)} г, 🧈 Ж: {n100.get('f', 0)} г, 🌾 В: {n100.get('c', 0)} г)"
    )
    lines.append(f"\n📍 Місто для магазинів: <b>{html_lib.escape(city)}</b>")
    return "\n".join(lines)

def format_shopping_list(rec: Dict[str, Any], city: str) -> str:
    lines = [f"🛍 <b>Список покупок — {html_lib.escape(rec['title'])}</b>", f"📍 Місто: <b>{html_lib.escape(city)}</b>", ""]
    for ing in rec.get("ingredients") or []:
        amt = f" ({html_lib.escape(ing['amount'])})" if ing.get("amount") else ""
        lines.append(f"• {html_lib.escape(ing['name'])}{amt}")
    return "\n".join(lines)

# ==============================================================================
# Обробники команд та кнопок бота
# ==============================================================================
@bot.message_handler(commands=["start"])
def handle_start(message: types.Message):
    user = ensure_user(message.from_user.id, message.from_user.first_name or "")
    try:
        bot.set_chat_menu_button(
            chat_id=message.chat.id,
            menu_button=types.MenuButtonWebApp(text="🥗 ЇжLab", web_app=types.WebAppInfo(url=WEBAPP_FULL_URL)),
        )
    except Exception:
        pass
    name = user.get("custom_name") or user.get("tg_first_name") or "друже"
    bot.send_message(
        message.chat.id,
        f"Привіт, <b>{html_lib.escape(name)}</b>! 👋\n\n"
        f"Надішли посилання на відео/рецепт або напиши назву страви чи продукти — я підготую рецепт, КБЖВ, адаптацію під аерогриль та список покупок для міста <b>{html_lib.escape(user['city'])}</b>.",
        reply_markup=main_keyboard(),
    )

@bot.message_handler(func=lambda m: m.text == "📚 Мої рецепти")
def handle_my_recipes(message: types.Message):
    user = ensure_user(message.from_user.id, message.from_user.first_name or "")
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM recipes WHERE telegram_id = ? ORDER BY created_at DESC LIMIT 10", (user["telegram_id"],)).fetchall()
    if not rows:
        bot.send_message(message.chat.id, "Поки що немає збережених рецептів. Надішли посилання або назву страви!", reply_markup=main_keyboard())
        return
    for r in rows[:3]:
        rec = serialize_recipe_row(r)
        bot.send_message(message.chat.id, format_recipe_message(rec, user["city"]), reply_markup=recipe_inline_keyboard(rec))

@bot.message_handler(func=lambda m: m.text == "ℹ️ Профіль")
def handle_profile_btn(message: types.Message):
    user = ensure_user(message.from_user.id, message.from_user.first_name or "")
    prem = is_premium_user(user)
    status = "⭐ Premium активний" if prem else f"Free ({user['weekly_recipes_used']}/{FREE_WEEKLY_LIMIT} на тиждень)"
    bot.send_message(
        message.chat.id,
        f"👤 <b>Профіль ЇжLab</b>\nID: <code>{user['telegram_id']}</code>\nМісто: <b>{html_lib.escape(user['city'])}</b>\nСтатус: <b>{status}</b>",
        reply_markup=main_keyboard(),
    )

@bot.message_handler(func=lambda m: m.text == "🏙 Змінити місто")
def handle_city_prompt(message: types.Message):
    ensure_user(message.from_user.id, message.from_user.first_name or "")
    with get_conn() as conn:
        conn.execute("UPDATE users SET pending_action = 'set_city' WHERE telegram_id = ?", (message.from_user.id,))
        conn.commit()
    bot.send_message(message.chat.id, "Введи назву свого міста (наприклад: <b>Запоріжжя</b>, <b>Київ</b>, <b>Львів</b>):")

@bot.message_handler(func=lambda m: m.text == "⭐ Premium")
def handle_premium_menu(message: types.Message):
    ensure_user(message.from_user.id, message.from_user.first_name or "")
    ikb = types.InlineKeyboardMarkup()
    ikb.add(types.InlineKeyboardButton(f"⭐ 30 днів — {PRICE_30_DAYS_STARS} Stars", callback_data="buy_stars_30"))
    ikb.add(types.InlineKeyboardButton(f"👑 365 днів — {PRICE_365_DAYS_STARS} Stars", callback_data="buy_stars_365"))
    bot.send_message(message.chat.id, "⭐ <b>ЇжLab Premium</b> — безлімітна генерація рецептів та розбір відео:", reply_markup=ikb)

@bot.callback_query_handler(func=lambda c: c.data in ("buy_stars_30", "buy_stars_365"))
def handle_stars_invoice(call: types.CallbackQuery):
    days = 30 if call.data == "buy_stars_30" else 365
    stars = PRICE_30_DAYS_STARS if days == 30 else PRICE_365_DAYS_STARS
    bot.answer_callback_query(call.id)
    bot.send_invoice(
        chat_id=call.message.chat.id,
        title=f"ЇжLab Premium ({days} днів)",
        description="Безлімітні рецепти, розбір відео та колекції в ЇжLab",
        invoice_payload=f"ijlab_prem_{call.from_user.id}_{days}",
        provider_token="",
        currency="XTR",
        prices=[types.LabeledPrice(label=f"Premium {days} днів", amount=stars)],
    )

@bot.pre_checkout_query_handler(func=lambda q: True)
def handle_pre_checkout(query: types.PreCheckoutQuery):
    bot.answer_pre_checkout_query(query.id, ok=True)

@bot.message_handler(content_types=["successful_payment"])
def handle_successful_payment(message: types.Message):
    sp = message.successful_payment
    uid = message.from_user.id
    user = ensure_user(uid, message.from_user.first_name or "")
    days = 365 if sp.total_amount >= PRICE_365_DAYS_STARS else 30
    now = int(time.time())
    new_until = max(now, int(user.get("premium_until") or 0)) + days * 86400
    with get_conn() as conn:
        conn.execute("UPDATE users SET premium_until = ?, updated_at = ? WHERE telegram_id = ?", (new_until, now, uid))
        conn.execute(
            "INSERT OR IGNORE INTO star_payments (telegram_id, plan_days, stars_amount, telegram_payment_charge_id, created_at) VALUES (?, ?, ?, ?, ?)",
            (uid, days, sp.total_amount, sp.telegram_payment_charge_id, now),
        )
        conn.commit()
    bot.send_message(message.chat.id, f"🎉 <b>ЇжLab Premium</b> активовано на <b>{days} днів</b>!", reply_markup=main_keyboard())

@bot.callback_query_handler(func=lambda c: c.data.startswith(("fav:", "col:", "shop:", "af:")))
def handle_recipe_callbacks(call: types.CallbackQuery):
    uid = call.from_user.id
    user = ensure_user(uid, call.from_user.first_name or "")
    action, recipe_uid = call.data.split(":", 1)
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM recipes WHERE recipe_uid = ? AND telegram_id = ?", (recipe_uid, uid)).fetchone()
        if not row:
            bot.answer_callback_query(call.id, "Рецепт не знайдено", show_alert=True)
            return
        rec = serialize_recipe_row(row)
        if action == "fav":
            new_fav = 0 if rec.get("is_favorite") else 1
            conn.execute("UPDATE recipes SET is_favorite = ? WHERE recipe_uid = ? AND telegram_id = ?", (new_fav, recipe_uid, uid))
            conn.commit()
            rec["is_favorite"] = new_fav
            bot.answer_callback_query(call.id, "Додано в улюблене" if new_fav else "Прибрано з улюбленого")
            try:
                bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=recipe_inline_keyboard(rec))
            except Exception:
                pass
        elif action == "col":
            conn.execute("UPDATE users SET pending_action = ? WHERE telegram_id = ?", (f"set_col:{recipe_uid}", uid))
            conn.commit()
            bot.answer_callback_query(call.id)
            bot.send_message(call.message.chat.id, f"Введи назву колекції для рецепта <b>{html_lib.escape(rec['title'])}</b>:")
        elif action == "shop":
            bot.answer_callback_query(call.id)
            bot.send_message(call.message.chat.id, format_shopping_list(rec, user["city"]))
        elif action == "af":
            bot.answer_callback_query(call.id)
            if rec.get("airfryer_steps"):
                txt = f"🔥 <b>Аерогриль — {html_lib.escape(rec['title'])}</b>\n\n" + "\n".join(
                    f"{i}. {html_lib.escape(str(s))}" for i, s in enumerate(rec["airfryer_steps"], 1)
                )
                if rec.get("airfryer_tip"):
                    txt += f"\n\n💡 {html_lib.escape(rec['airfryer_tip'])}"
                bot.send_message(call.message.chat.id, txt)
            else:
                bot.send_message(call.message.chat.id, "Для цього рецепта ще немає окремих кроків аерогрилю.")

@bot.message_handler(content_types=["text"])
def handle_text_recipe(message: types.Message):
    uid = message.from_user.id
    user = ensure_user(uid, message.from_user.first_name or "")
    text = (message.text or "").strip()
    if not text:
        return

    pending = user.get("pending_action") or ""
    if pending == "set_city":
        with get_conn() as conn:
            conn.execute("UPDATE users SET city = ?, pending_action = NULL, updated_at = ? WHERE telegram_id = ?", (text[:60], int(time.time()), uid))
            conn.commit()
        bot.send_message(message.chat.id, f"✅ Місто змінено на <b>{html_lib.escape(text[:60])}</b>.", reply_markup=main_keyboard())
        return

    if pending.startswith("set_col:"):
        recipe_uid = pending.split(":", 1)[1]
        col_name = text[:50]
        now = int(time.time())
        with get_conn() as conn:
            conn.execute("INSERT OR IGNORE INTO user_collections (telegram_id, name, created_at) VALUES (?, ?, ?)", (uid, col_name, now))
            conn.execute("UPDATE recipes SET collection_name = ? WHERE recipe_uid = ? AND telegram_id = ?", (col_name, recipe_uid, uid))
            conn.execute("UPDATE users SET pending_action = NULL, updated_at = ? WHERE telegram_id = ?", (now, uid))
            conn.commit()
        bot.send_message(message.chat.id, f"🗂 Рецепт додано до колекції <b>{html_lib.escape(col_name)}</b>.", reply_markup=main_keyboard())
        return

    if not is_premium_user(user) and int(user.get("weekly_recipes_used") or 0) >= FREE_WEEKLY_LIMIT:
        bot.send_message(message.chat.id, f"Тижневий ліміт ({FREE_WEEKLY_LIMIT} рецептів) вичерпано. Натисни <b>⭐ Premium</b>.", reply_markup=main_keyboard())
        return

    wait_msg = bot.send_message(message.chat.id, "⏳ Обробляю запит...")
    try:
        with get_conn() as conn:
            af_row = conn.execute("SELECT * FROM airfryers WHERE telegram_id = ? AND is_active = 1 ORDER BY id DESC LIMIT 1", (uid,)).fetchone()
        af_info = f"{af_row['model_name']}, {af_row['volume_l']} л, {af_row['power_w']} Вт" if af_row else ""
        rec = generate_recipe_with_ai(text, lang=user.get("lang") or "uk", airfryer_info=af_info)
        saved = save_recipe_for_user(uid, rec)
        bot.edit_message_text(
            format_recipe_message(saved, user["city"]),
            chat_id=message.chat.id,
            message_id=wait_msg.message_id,
            reply_markup=recipe_inline_keyboard(saved),
        )
    except Exception as exc:
        bot.edit_message_text(f"❌ Не вдалося обробити запит: {html_lib.escape(str(exc))}", chat_id=message.chat.id, message_id=wait_msg.message_id)

# ==============================================================================
# HTML Mini App (/ та /webapp) + API
# ==============================================================================
WEBAPP_HTML = """<!DOCTYPE html>
<html lang="uk">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no" />
  <title>ЇжLab</title>
  <script src="https://telegram.org/js/telegram-web-app.js"></script>
  <style>
    :root { --bg:#0f1318; --card:#181f27; --card2:#202934; --text:#f3f6fa; --muted:#9aa7b8; --accent:#ff7a1a; --border:#2a3544; }
    * { box-sizing:border-box; margin:0; padding:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; }
    body { background:var(--bg); color:var(--text); padding:14px 14px 80px; }
    .header { display:flex; justify-content:space-between; align-items:center; margin-bottom:12px; }
    .brand { font-size:20px; font-weight:800; }
    .badge { font-size:11px; padding:4px 9px; border-radius:999px; font-weight:700; background:#263140; color:var(--muted); }
    .badge.pro { background:linear-gradient(135deg,#ff7a1a,#ffb347); color:#111; }
    .card { background:var(--card); border:1px solid var(--border); border-radius:16px; padding:14px; margin-bottom:12px; }
    .row { display:flex; gap:8px; align-items:center; }
    input, select, textarea { width:100%; background:var(--card2); border:1px solid var(--border); color:var(--text); border-radius:12px; padding:10px 12px; font-size:14px; outline:none; }
    textarea { min-height:72px; resize:vertical; }
    button { background:var(--accent); color:#fff; border:none; border-radius:12px; padding:10px 14px; font-weight:700; font-size:14px; cursor:pointer; }
    button.sec { background:var(--card2); color:var(--text); border:1px solid var(--border); }
    .kpi-grid { display:grid; grid-template-columns:repeat(4,1fr); gap:6px; margin:10px 0; }
    .kpi { background:var(--card2); border-radius:10px; padding:8px 4px; text-align:center; }
    .kpi b { display:block; font-size:14px; color:var(--accent); }
    .kpi span { font-size:11px; color:var(--muted); }
    .ing-item { padding:8px 0; border-bottom:1px solid var(--border); }
    .ing-item:last-child { border-bottom:none; }
    .shop-links { display:flex; gap:5px; flex-wrap:wrap; margin-top:4px; }
    .shop-links a { font-size:11px; text-decoration:none; padding:4px 7px; border-radius:8px; background:#273242; color:#dbe7f5; font-weight:600; }
    ol.steps { padding-left:18px; display:flex; flex-direction:column; gap:7px; margin-top:8px; font-size:14px; line-height:1.45; }
    .muted { color:var(--muted); font-size:13px; }
    .title-md { font-size:16px; font-weight:700; margin-bottom:8px; }
  </style>
</head>
<body>
  <div class="header">
    <div class="brand">🥗 ЇжLab</div>
    <div id="planBadge" class="badge">Завантаження...</div>
  </div>

  <div class="card">
    <div class="title-md">Новий рецепт з тексту або посилання</div>
    <textarea id="recipePrompt" placeholder="Вставте посилання на відео/рецепт або напишіть назву страви чи продукти..."></textarea>
    <div class="row" style="margin-top:10px;">
      <button id="genBtn" style="flex:1;" onclick="generateRecipe()">✨ Створити рецепт</button>
    </div>
    <div id="genStatus" class="muted" style="margin-top:8px;"></div>
  </div>

  <div id="activeRecipeCard" class="card" style="display:none;">
    <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:8px;">
      <div id="recTitle" class="title-md"></div>
      <button class="sec" onclick="toggleFav()" id="favBtn">☆</button>
    </div>
    <div class="row" style="margin-top:8px;">
      <span class="muted">Порцій:</span>
      <button class="sec" style="padding:5px 11px;" onclick="changeServings(-1)">−</button>
      <b id="servVal">2</b>
      <button class="sec" style="padding:5px 11px;" onclick="changeServings(1)">+</button>
      <select id="colSelect" style="margin-left:auto; max-width:150px;" onchange="assignCollection()">
        <option value="">Без колекції</option>
      </select>
    </div>
    <div class="kpi-grid" id="nutGrid"></div>
    <div class="title-md" style="margin-top:12px;">🛒 Інгредієнти (<span id="cityLabel">Запоріжжя</span>)</div>
    <div id="ingList"></div>
    <div class="title-md" style="margin-top:14px;">👨‍🍳 Приготування</div>
    <ol class="steps" id="stepsList"></ol>
    <div id="afBlock" style="margin-top:14px; display:none;">
      <div class="title-md">🔥 Для аерогрилю</div>
      <ol class="steps" id="afStepsList"></ol>
      <div id="afTip" class="muted" style="margin-top:6px;"></div>
    </div>
  </div>

  <script>
    const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
    if (tg) { tg.ready(); tg.expand(); }
    const initData = tg ? tg.initData : "";
    let state = { user:null, recipes:[], collections:[], activeRecipe:null, baseServings:2, currentServings:2 };

    async function api(path, method="GET", body=null) {
      const opts = { method, headers: { "Content-Type":"application/json", "X-Telegram-Init-Data": initData } };
      if (body) opts.body = JSON.stringify({ ...body, initData });
      const res = await fetch(path, opts);
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Помилка сервера");
      return data;
    }

    function stepText(st) {
      if (typeof st === "string") return st;
      if (st && typeof st === "object") return st.step || st.text || st.description || JSON.stringify(st);
      return String(st || "");
    }

    function scaleAmt(amt, ratio) {
      if (!amt || ratio === 1) return amt || "";
      return amt.replace(/(\d+(?:[.,]\d+)?)/g, (m) => {
        const n = parseFloat(m.replace(",", "."));
        if (isNaN(n)) return m;
        return String(Math.round(n * ratio * 10) / 10).replace(/\.0$/, "");
      });
    }

    function renderRecipe() {
      const r = state.activeRecipe;
      const card = document.getElementById("activeRecipeCard");
      if (!r) { card.style.display = "none"; return; }
      card.style.display = "block";
      document.getElementById("recTitle").textContent = r.title;
      document.getElementById("favBtn").textContent = r.is_favorite ? "★" : "☆";
      document.getElementById("servVal").textContent = state.currentServings;
      document.getElementById("cityLabel").textContent = (state.user && state.user.city) || "Запоріжжя";

      const colSel = document.getElementById("colSelect");
      colSel.innerHTML = '<option value="">Без колекції</option>' +
        state.collections.map(c => `<option value="${c}" ${r.collection_name === c ? "selected" : ""}>${c}</option>`).join("");

      const ratio = state.currentServings / (state.baseServings || 1);
      const nps = r.nutrition_per_serving || {};
      document.getElementById("nutGrid").innerHTML = `
        <div class="kpi"><b>${Math.round((nps.kcal || 0) * ratio)}</b><span>ккал</span></div>
        <div class="kpi"><b>${Math.round((nps.p || 0) * ratio)} г</b><span>білки</span></div>
        <div class="kpi"><b>${Math.round((nps.f || 0) * ratio)} г</b><span>жири</span></div>
        <div class="kpi"><b>${Math.round((nps.c || 0) * ratio)} г</b><span>вуглеводи</span></div>
      `;

      const city = encodeURIComponent((state.user && state.user.city) || "Запоріжжя");
      document.getElementById("ingList").innerHTML = (r.ingredients || []).map(ing => {
        const q = encodeURIComponent(ing.name);
        const amt = scaleAmt(ing.amount, ratio);
        return `<div class="ing-item">
          <div><b>${ing.name}</b> <span class="muted">${amt}</span></div>
          <div class="shop-links">
            <a href="https://silpo.ua/search?find=${q}" target="_blank">Сільпо</a>
            <a href="https://varus.ua/search?q=${q}" target="_blank">VARUS</a>
            <a href="https://www.atbmarket.com/sch?query=${q}" target="_blank">АТБ</a>
            <a href="https://www.google.com/maps/search/${q}+${city}" target="_blank">Карти</a>
          </div>
        </div>`;
      }).join("");

      document.getElementById("stepsList").innerHTML = (r.steps || []).map(s => `<li>${stepText(s)}</li>`).join("");
      const afBlock = document.getElementById("afBlock");
      if (r.airfryer_steps && r.airfryer_steps.length) {
        afBlock.style.display = "block";
        document.getElementById("afStepsList").innerHTML = r.airfryer_steps.map(s => `<li>${stepText(s)}</li>`).join("");
        document.getElementById("afTip").textContent = r.airfryer_tip ? "💡 " + r.airfryer_tip : "";
      } else {
        afBlock.style.display = "none";
      }
    }

    function changeServings(d) {
      state.currentServings = Math.max(1, Math.min(30, state.currentServings + d));
      renderRecipe();
    }

    async function loadBootstrap() {
      try {
        const data = await api("/api/bootstrap");
        state.user = data.user;
        state.recipes = data.recipes || [];
        state.collections = data.collections || [];
        const badge = document.getElementById("planBadge");
        if (data.is_premium) { badge.textContent = "⭐ PREMIUM"; badge.classList.add("pro"); }
        else { badge.textContent = `Free: ${data.user.weekly_recipes_used}/${data.free_limit}`; }
        if (state.recipes.length) {
          state.activeRecipe = state.recipes[0];
          state.baseServings = state.activeRecipe.servings || 2;
          state.currentServings = state.baseServings;
          renderRecipe();
        }
      } catch (e) {
        document.getElementById("planBadge").textContent = "Telegram";
        document.getElementById("genStatus").textContent = e.message;
      }
    }

    async function generateRecipe() {
      const prompt = document.getElementById("recipePrompt").value.trim();
      if (!prompt) return;
      const btn = document.getElementById("genBtn");
      const st = document.getElementById("genStatus");
      btn.disabled = true;
      st.textContent = "⏳ Готую рецепт...";
      try {
        const data = await api("/api/generate", "POST", { prompt });
        state.activeRecipe = data.recipe;
        state.baseServings = data.recipe.servings || 2;
        state.currentServings = state.baseServings;
        renderRecipe();
        st.textContent = "✅ Готово!";
      } catch (e) {
        st.textContent = "❌ " + e.message;
      } finally {
        btn.disabled = false;
      }
    }

    async function toggleFav() {
      if (!state.activeRecipe) return;
      const nv = state.activeRecipe.is_favorite ? 0 : 1;
      await api("/api/recipe/update", "POST", { recipe_uid: state.activeRecipe.recipe_uid, is_favorite: nv });
      state.activeRecipe.is_favorite = nv;
      renderRecipe();
    }

    async function assignCollection() {
      if (!state.activeRecipe) return;
      const col = document.getElementById("colSelect").value;
      await api("/api/recipe/update", "POST", { recipe_uid: state.activeRecipe.recipe_uid, collection_name: col });
      state.activeRecipe.collection_name = col;
    }

    loadBootstrap();
  </script>
</body>
</html>
"""

@app.route("/", methods=["GET"])
@app.route("/webapp", methods=["GET"])
def serve_webapp():
    return Response(WEBAPP_HTML, mimetype="text/html", headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"})

@app.route("/health", methods=["GET"])
def health_check():
    return jsonify({"status": "ok", "db": os.path.abspath(DB_PATH)})

@app.route("/api/bootstrap", methods=["GET"])
def api_bootstrap():
    user = get_authenticated_user(request)
    if not user:
        return jsonify({"error": "Відкрийте додаток через Telegram"}), 401
    uid = int(user["telegram_id"])
    with get_conn() as conn:
        rec_rows = conn.execute("SELECT * FROM recipes WHERE telegram_id = ? ORDER BY created_at DESC LIMIT 50", (uid,)).fetchall()
        col_rows = conn.execute("SELECT name FROM user_collections WHERE telegram_id = ? ORDER BY name ASC", (uid,)).fetchall()
    return jsonify({
        "user": user,
        "is_premium": is_premium_user(user),
        "free_limit": FREE_WEEKLY_LIMIT,
        "recipes": [serialize_recipe_row(r) for r in rec_rows],
        "collections": [r["name"] for r in col_rows],
    })

@app.route("/api/generate", methods=["POST"])
def api_generate():
    user = get_authenticated_user(request)
    if not user:
        return jsonify({"error": "Відкрийте додаток через Telegram"}), 401
    uid = int(user["telegram_id"])
    if not is_premium_user(user) and int(user.get("weekly_recipes_used") or 0) >= FREE_WEEKLY_LIMIT:
        return jsonify({"error": f"Ліміт {FREE_WEEKLY_LIMIT} рецептів на тиждень вичерпано"}), 403
    body = request.get_json(silent=True) or {}
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        return jsonify({"error": "Порожній запит"}), 400
    with get_conn() as conn:
        af_row = conn.execute("SELECT * FROM airfryers WHERE telegram_id = ? AND is_active = 1 ORDER BY id DESC LIMIT 1", (uid,)).fetchone()
    af_info = f"{af_row['model_name']}, {af_row['volume_l']} л, {af_row['power_w']} Вт" if af_row else ""
    try:
        rec = generate_recipe_with_ai(prompt, lang=user.get("lang") or "uk", airfryer_info=af_info)
        saved = save_recipe_for_user(uid, rec)
        return jsonify({"recipe": saved})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500

@app.route("/api/recipe/update", methods=["POST"])
def api_recipe_update():
    user = get_authenticated_user(request)
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    uid = int(user["telegram_id"])
    body = request.get_json(silent=True) or {}
    recipe_uid = str(body.get("recipe_uid") or "").strip()
    with get_conn() as conn:
        if "is_favorite" in body:
            conn.execute("UPDATE recipes SET is_favorite = ? WHERE recipe_uid = ? AND telegram_id = ?", (int(bool(body["is_favorite"])), recipe_uid, uid))
        if "collection_name" in body:
            conn.execute("UPDATE recipes SET collection_name = ? WHERE recipe_uid = ? AND telegram_id = ?", (str(body["collection_name"] or "").strip(), recipe_uid, uid))
        conn.commit()
    return jsonify({"ok": True})

# ==============================================================================
# Запуск polling та Flask
# ==============================================================================
def run_bot_polling() -> None:
    if not BOT_TOKEN:
        print("[BOT ERROR] BOT_TOKEN is empty", flush=True)
        return
    print(f"[BOT] Polling started ({BOT_TOKEN[:8]}...)", flush=True)
    while True:
        try:
            bot.remove_webhook()
            bot.infinity_polling(skip_pending=True, timeout=30, long_polling_timeout=25)
        except Exception as exc:
            print(f"[BOT POLLING ERROR] {exc}", flush=True)
            time.sleep(3)

init_db()
threading.Thread(target=run_bot_polling, daemon=True).start()

if __name__ == "__main__":
    port = int(os.getenv("PORT", "10000"))
    print(f"[FLASK] Listening on 0.0.0.0:{port}", flush=True)
    app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False, threaded=True)
