import os
import io
import re
import time
import requests
from datetime import date
from threading import Thread
from keep_alive import keep_alive
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, CommandHandler, MessageHandler, CallbackQueryHandler, filters, ContextTypes

TOKEN = os.environ.get("BOT_TOKEN")
HF_API_KEY = os.environ.get("HF_TOKEN")
HF_MODEL = "black-forest-labs/FLUX.1-schnell"
ADMIN_ID = 7680323592

# ─── Translation ───────────────────────────────────────────────────────────────
def translate_to_english(text):
    if not re.search(r'[а-яёА-ЯЁ]', text):
        return text
    try:
        response = requests.post(
            "https://router.huggingface.co/hf-inference/models/Helsinki-NLP/opus-mt-ru-en",
            headers={"Authorization": f"Bearer {HF_API_KEY}", "Content-Type": "application/json"},
            json={"inputs": text},
            timeout=30
        )
        if response.ok:
            result = response.json()
            if isinstance(result, list) and result:
                return result[0].get("translation_text", text)
    except Exception:
        pass
    return text

# ─── Credits ───────────────────────────────────────────────────────────────────
user_credits = {}

def get_credits(user_id):
    if user_id == ADMIN_ID:
        return float("inf")
    return user_credits.get(str(user_id), 0)

def add_credits(user_id, amount):
    key = str(user_id)
    user_credits[key] = user_credits.get(key, 0) + amount
    return user_credits[key]

def deduct_credit(user_id):
    if user_id == ADMIN_ID:
        return
    key = str(user_id)
    user_credits[key] = max(0, user_credits.get(key, 0) - 1)

# ─── Stats ─────────────────────────────────────────────────────────────────────
stats = {"total": 0, "today": 0, "last_reset": str(date.today()), "by_user": {}}

def check_daily_reset():
    today = str(date.today())
    if stats["last_reset"] != today:
        stats["today"] = 0
        stats["last_reset"] = today
        for uid in stats["by_user"]:
            stats["by_user"][uid]["today"] = 0

def record_generation(user_id, username):
    check_daily_reset()
    stats["total"] += 1
    stats["today"] += 1
    key = str(user_id)
    if key not in stats["by_user"]:
        stats["by_user"][key] = {"total": 0, "today": 0, "username": username}
    stats["by_user"][key]["total"] += 1
    stats["by_user"][key]["today"] += 1
    stats["by_user"][key]["username"] = username

# ─── Admin state ───────────────────────────────────────────────────────────────
admin_state = {"step": "idle", "target_user_id": None}
pending_prompts = {}

# ─── Image generation ──────────────────────────────────────────────────────────
def generate_image(prompt):
    response = requests.post(
        f"https://router.huggingface.co/hf-inference/models/{HF_MODEL}",
        headers={"Authorization": f"Bearer {HF_API_KEY}", "Content-Type": "application/json"},
        json={"inputs": prompt},
        timeout=120
    )
    if not response.ok:
        raise Exception(f"HF API error {response.status_code}: {response.text}")
    return response.content

# ─── Keyboards ─────────────────────────────────────────────────────────────────
def main_menu_keyboard(user_id):
    rows = [[
        InlineKeyboardButton("📊 Мои генерации", callback_data="stats"),
        InlineKeyboardButton("❓ Помощь", callback_data="help"),
    ]]
    if user_id == ADMIN_ID:
        rows.append([InlineKeyboardButton("🛠 Админ панель", callback_data="admin_panel")])
    return InlineKeyboardMarkup(rows)

def provider_keyboard(prompt_id):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🎨 Сгенерировать", callback_data=f"gen:{prompt_id}")],
        [InlineKeyboardButton("❌ Отмена", callback_data=f"cancel:{prompt_id}")],
    ])

def admin_panel_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ Дать генерации пользователю", callback_data="admin_give")],
        [InlineKeyboardButton("👥 Все пользователи", callback_data="admin_users")],
        [InlineKeyboardButton("📊 Общая статистика", callback_data="admin_stats")],
    ])

# ─── Handlers ──────────────────────────────────────────────────────────────────
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    credits = get_credits(user_id)
    credits_text = "У тебя *неограниченные* генерации (Администратор)." if user_id == ADMIN_ID else f"У тебя *{credits}* генераций."
    await update.message.reply_text(
        f"Привет! Я бот для генерации изображений 🎨\n\n{credits_text}\n\nНапиши описание картинки — и я создам её!",
        parse_mode="Markdown", reply_markup=main_menu_keyboard(user_id)
    )

async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ У тебя нет доступа к этой команде.")
        return
    await update.message.reply_text("🛠 *Админ панель*\n\nВыбери действие:", parse_mode="Markdown", reply_markup=admin_panel_keyboard())

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id

    if user_id == ADMIN_ID:
        if admin_state["step"] == "waiting_user_id":
            try:
                target_id = int(text.strip())
            except ValueError:
                await update.message.reply_text("❌ Неверный ID. Введи числовой ID пользователя:")
                return
            admin_state["target_user_id"] = target_id
            admin_state["step"] = "waiting_amount"
            await update.message.reply_text(f"👤 ID: *{target_id}*\n\nСколько генераций дать?", parse_mode="Markdown")
            return

        if admin_state["step"] == "waiting_amount":
            try:
                amount = int(text.strip())
                if amount <= 0:
                    raise ValueError
            except ValueError:
                await update.message.reply_text("❌ Введи положительное число:")
                return
            target_id = admin_state["target_user_id"]
            new_balance = add_credits(target_id, amount)
            admin_state["step"] = "idle"
            admin_state["target_user_id"] = None
            await update.message.reply_text(
                f"✅ Выдано *{amount}* генераций пользователю *{target_id}*\n\nТеперь у него: *{new_balance}* генераций",
                parse_mode="Markdown", reply_markup=admin_panel_keyboard()
            )
            try:
                await context.bot.send_message(
                    target_id,
                    f"🎁 Тебе выдали *{amount}* генераций!\n\nТеперь у тебя: *{new_balance}* генераций. Напиши промт чтобы начать!",
                    parse_mode="Markdown"
                )
            except Exception:
                pass
            return

    credits = get_credits(user_id)
    if credits <= 0:
        await update.message.reply_text(
            "❌ *У тебя закончились генерации.*\n\nОбратись к администратору чтобы получить ещё.",
            parse_mode="Markdown"
        )
        return

    username = update.effective_user.username or update.effective_user.first_name or str(user_id)
    prompt_id = f"{user_id}_{int(time.time() * 1000)}"
    pending_prompts[prompt_id] = {"prompt": text, "user_id": user_id, "username": username}

    credits_text = "∞" if user_id == ADMIN_ID else str(credits)
    await update.message.reply_text(
        f"💬 Промт: *{text}*\n_Осталось генераций: {credits_text}_\n\nНачать генерацию?",
        parse_mode="Markdown", reply_markup=provider_keyboard(prompt_id)
    )

async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data
    user_id = query.from_user.id
    chat_id = query.message.chat_id

    if data == "stats":
        await query.answer()
        check_daily_reset()
        key = str(user_id)
        user_stats = stats["by_user"].get(key, {"total": 0, "today": 0})
        credits = get_credits(user_id)
        credits_line = "💎 *Генерации:* неограниченные (Администратор)" if user_id == ADMIN_ID else f"💎 *Генераций осталось:* *{credits}*"
        await query.message.reply_text(
            f"📊 *Твоя статистика*\n\n{credits_line}\n\n📈 *История:*\n• Сегодня: *{user_stats['today']}*\n• Всего: *{user_stats['total']}*",
            parse_mode="Markdown", reply_markup=main_menu_keyboard(user_id)
        )
        return

    if data == "help":
        await query.answer()
        await query.message.reply_text(
            "📖 *Как пользоваться ботом:*\n\n1. Напиши описание картинки на любом языке\n2. Нажми кнопку генерации\n3. Получи картинку!\n\n_Генерации выдаёт администратор._",
            parse_mode="Markdown", reply_markup=main_menu_keyboard(user_id)
        )
        return

    if data == "admin_panel":
        if user_id != ADMIN_ID:
            await query.answer("⛔ Нет доступа")
            return
        await query.answer()
        await query.message.reply_text("🛠 *Админ панель*\n\nВыбери действие:", parse_mode="Markdown", reply_markup=admin_panel_keyboard())
        return

    if data == "admin_give":
        if user_id != ADMIN_ID:
            await query.answer("⛔ Нет доступа")
            return
        await query.answer()
        admin_state["step"] = "waiting_user_id"
        admin_state["target_user_id"] = None
        await query.message.reply_text("👤 Введи *ID пользователя* которому хочешь дать генерации:", parse_mode="Markdown")
        return

    if data == "admin_users":
        if user_id != ADMIN_ID:
            await query.answer("⛔ Нет доступа")
            return
        await query.answer()
        check_daily_reset()
        if not user_credits:
            await query.message.reply_text("👥 Пользователей с выданными генерациями пока нет.", reply_markup=admin_panel_keyboard())
            return
        lines = []
        for uid, credits in user_credits.items():
            s = stats["by_user"].get(uid, {})
            name = f"@{s['username']}" if s.get("username") else f"ID: {uid}"
            lines.append(f"• {name} — 💎 {credits} осталось | 🖼 {s.get('total', 0)} всего")
        await query.message.reply_text(
            f"👥 *Пользователи ({len(user_credits)}):*\n\n" + "\n".join(lines),
            parse_mode="Markdown", reply_markup=admin_panel_keyboard()
        )
        return

    if data == "admin_stats":
        if user_id != ADMIN_ID:
            await query.answer("⛔ Нет доступа")
            return
        await query.answer()
        check_daily_reset()
        await query.message.reply_text(
            f"📊 *Общая статистика бота*\n\n🖼 Сегодня: *{stats['today']}*\n🖼 Всего: *{stats['total']}*\n👥 Уникальных пользователей: *{len(stats['by_user'])}*",
            parse_mode="Markdown", reply_markup=admin_panel_keyboard()
        )
        return

    if data.startswith("cancel:"):
        prompt_id = data.replace("cancel:", "")
        pending_prompts.pop(prompt_id, None)
        await query.answer("Отменено")
        await query.message.delete()
        return

    if data.startswith("gen:"):
        prompt_id = data.replace("gen:", "")
        pending = pending_prompts.get(prompt_id)

        if not pending:
            await query.answer("Промт устарел, напиши снова")
            await query.message.delete()
            return

        if get_credits(pending["user_id"]) <= 0:
            await query.answer("❌ Генерации закончились")
            await query.message.edit_text("❌ *У тебя закончились генерации.*\n\nОбратись к администратору.", parse_mode="Markdown")
            pending_prompts.pop(prompt_id, None)
            return

        await query.answer("⏳ Генерирую...")
        await query.message.edit_text(f"⏳ Генерирую изображение...\n\nПромт: _{pending['prompt']}_", parse_mode="Markdown")

        try:
            translated = translate_to_english(pending["prompt"])
            image_bytes = generate_image(translated)
            deduct_credit(pending["user_id"])
            record_generation(pending["user_id"], pending["username"])
            pending_prompts.pop(prompt_id, None)

            await query.message.delete()
            remaining = get_credits(pending["user_id"])
            remaining_text = "∞" if pending["user_id"] == ADMIN_ID else str(remaining)

            await context.bot.send_photo(
                chat_id,
                photo=io.BytesIO(image_bytes),
                caption=f"🎨 *{pending['prompt']}*\n_Осталось генераций: {remaining_text}_",
                parse_mode="Markdown",
                reply_markup=main_menu_keyboard(pending["user_id"])
            )
        except Exception as e:
            print(f"Generation error: {e}")
            pending_prompts.pop(prompt_id, None)
            await query.message.edit_text(
                "❌ Не удалось сгенерировать изображение. Попробуй изменить описание и написать снова.",
                reply_markup=main_menu_keyboard(user_id)
            )

# ─── Main ──────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    keep_alive()
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("admin", admin_command))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    app.add_handler(CallbackQueryHandler(handle_callback))
    print("✅ Bot started!")
    app.run_polling()