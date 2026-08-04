"""
Бот-ассистент для учёта трат.

Команды:
1. /addcategory Продукты 4000   -> добавить категорию с бюджетом на месяц
2. Просто отправьте число, например: 400   -> бот спросит категорию кнопками
3. /categories   -> остатки по категориям с прогресс-барами
4. /report       -> итог месяца: сколько потрачено, сколько дней осталось, сколько можно тратить в день
5. /history      -> последние траты, сгруппированные по дням
6. /resetmonth   -> обновить месяц вручную (остатки = бюджетам заново)
7. /delcategory Продукты -> удалить категорию

Бюджет на новый месяц сбрасывается автоматически 1-го числа — руками ничего делать не нужно.
"""

import calendar
import html
import logging
import os
import re
from datetime import datetime, time
from urllib.parse import urlparse

import pg8000.dbapi as pg8000

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

# ==========================================
# ТОКЕН БОТА
# ==========================================
BOT_TOKEN = os.getenv("BOT_TOKEN", "ВАШ_ТОКЕН_СЮДА")

# ==========================================
# ПОДКЛЮЧЕНИЕ К POSTGRESQL
# ==========================================
DATABASE_URL = os.getenv("DATABASE_URL")

DB_CONFIG = {
    "host": os.getenv("DB_HOST", "localhost"),
    "port": os.getenv("DB_PORT", "5432"),
    "dbname": os.getenv("DB_NAME", "expenses"),
    "user": os.getenv("DB_USER", "postgres"),
    "password": os.getenv("DB_PASSWORD", "ВАШ_ПАРОЛЬ"),
}

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


def _connection_params():
    if DATABASE_URL:
        parsed = urlparse(DATABASE_URL)
        return {
            "user": parsed.username,
            "password": parsed.password,
            "host": parsed.hostname,
            "port": parsed.port or 5432,
            "database": parsed.path.lstrip("/"),
        }
    return {
        "user": DB_CONFIG["user"],
        "password": DB_CONFIG["password"],
        "host": DB_CONFIG["host"],
        "port": int(DB_CONFIG["port"]),
        "database": DB_CONFIG["dbname"],
    }


def db():
    conn = pg8000.connect(**_connection_params())
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute(
        """CREATE TABLE IF NOT EXISTS categories (
            name TEXT PRIMARY KEY,
            budget NUMERIC NOT NULL,
            remaining NUMERIC NOT NULL
        )"""
    )
    cur.execute(
        """CREATE TABLE IF NOT EXISTS transactions (
            id SERIAL PRIMARY KEY,
            category TEXT NOT NULL,
            amount NUMERIC NOT NULL,
            date TEXT NOT NULL
        )"""
    )
    cur.execute(
        """CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )"""
    )
    cur.close()
    return conn


# ==========================================
# ПОМОЩНИКИ ДЛЯ ВИЗУАЛА
# ==========================================

def progress_bar(spent_ratio: float, length: int = 10) -> str:
    """Строит визуальную шкалу вида ███████░░░ по доле потраченного (0..1+)."""
    filled = round(min(spent_ratio, 1.0) * length)
    filled = max(0, min(length, filled))
    return "█" * filled + "░" * (length - filled)


def status_mark(spent_ratio: float) -> str:
    """Цветовой индикатор состояния категории."""
    if spent_ratio >= 1.0:
        return "🔴"
    if spent_ratio >= 0.85:
        return "🟠"
    if spent_ratio >= 0.6:
        return "🟡"
    return "🟢"


def esc(text) -> str:
    return html.escape(str(text))


def set_chat_id(chat_id: int):
    conn = db()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO settings (key, value) VALUES ('chat_id', %s) "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
        (str(chat_id),),
    )
    cur.close()
    conn.close()


def get_chat_id():
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT value FROM settings WHERE key = 'chat_id'")
    row = cur.fetchone()
    cur.close()
    conn.close()
    return int(row[0]) if row else None


# ==========================================
# КОМАНДЫ
# ==========================================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    set_chat_id(update.effective_chat.id)
    text = (
        "<b>Привет! Я слежу за твоими тратами по категориям.</b>\n\n"
        "Сначала добавь категории с месячным бюджетом:\n"
        "<code>/addcategory Продукты 4000</code>\n"
        "<code>/addcategory Транспорт 1000</code>\n\n"
        "Дальше просто пиши мне сумму каждой траты (например: <code>400</code>), "
        "а я спрошу, куда её отнести.\n\n"
        "<b>Команды:</b>\n"
        "/categories — бюджет по категориям с прогресс-барами\n"
        "/report — итог месяца и сколько можно тратить в день\n"
        "/history — последние траты по дням\n"
        "/resetmonth — сбросить бюджет вручную (обычно не нужно — это происходит само 1-го числа)\n"
        "/delcategory Название — удалить категорию"
    )
    await update.message.reply_text(text, parse_mode="HTML")


async def add_category(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if len(context.args) < 2:
        await update.message.reply_text(
            "Использование: /addcategory Название Сумма\nПример: /addcategory Продукты 4000"
        )
        return
    *name_parts, amount_str = context.args
    name = " ".join(name_parts)
    try:
        amount = float(amount_str.replace(",", "."))
    except ValueError:
        await update.message.reply_text("Сумма должна быть числом. Пример: /addcategory Продукты 4000")
        return

    conn = db()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO categories (name, budget, remaining) VALUES (%s, %s, %s) "
        "ON CONFLICT (name) DO UPDATE SET budget = EXCLUDED.budget, remaining = EXCLUDED.remaining",
        (name, amount, amount),
    )
    cur.close()
    conn.close()
    await update.message.reply_text(
        f"✅ Категория «<b>{esc(name)}</b>» добавлена с бюджетом {amount:.0f}.",
        parse_mode="HTML",
    )


async def del_category(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Использование: /delcategory Название")
        return
    name = " ".join(context.args)
    conn = db()
    cur = conn.cursor()
    cur.execute("DELETE FROM categories WHERE name = %s", (name,))
    cur.close()
    conn.close()
    await update.message.reply_text(f"Категория «{esc(name)}» удалена (если она была).", parse_mode="HTML")


async def categories(update: Update, context: ContextTypes.DEFAULT_TYPE):
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT name, budget, remaining FROM categories ORDER BY name")
    rows = cur.fetchall()
    cur.close()
    conn.close()
    if not rows:
        await update.message.reply_text("Категорий пока нет. Добавь: /addcategory Продукты 4000")
        return

    lines = ["<b>💰 Бюджет по категориям</b>\n"]
    for name, budget, remaining in rows:
        budget = float(budget)
        remaining = float(remaining)
        spent = budget - remaining
        ratio = (spent / budget) if budget > 0 else 0
        bar = progress_bar(ratio)
        mark = status_mark(ratio)
        lines.append(
            f"{mark} <b>{esc(name)}</b>\n"
            f"<code>{bar}</code> {ratio*100:.0f}%\n"
            f"осталось <code>{remaining:.0f}</code> из <code>{budget:.0f}</code>\n"
        )
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def history(update: Update, context: ContextTypes.DEFAULT_TYPE):
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT category, amount, date FROM transactions ORDER BY id DESC LIMIT 20")
    rows = cur.fetchall()
    cur.close()
    conn.close()
    if not rows:
        await update.message.reply_text("Пока нет ни одной траты.")
        return

    lines = ["<b>🧾 Последние траты</b>\n"]
    current_day = None
    for category, amount, date in rows:
        day = date.split(" ")[0]
        if day != current_day:
            lines.append(f"\n<b>{esc(day)}</b>")
            current_day = day
        time_part = date.split(" ")[1] if " " in date else ""
        lines.append(f"  <code>{float(amount):.0f}</code> — {esc(category)} <i>{esc(time_part)}</i>")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


RU_MONTHS = [
    "", "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
]


def _build_report_text(rows, now=None) -> str:
    now = now or datetime.now()
    total_budget = sum(float(b) for _, b, _ in rows)
    total_remaining = sum(float(r) for _, _, r in rows)
    total_spent = total_budget - total_remaining

    days_in_month = calendar.monthrange(now.year, now.month)[1]
    days_left = max(days_in_month - now.day + 1, 1)
    avg_per_day = total_remaining / days_left if total_remaining > 0 else 0

    worst = None
    worst_ratio = -1
    for name, budget, remaining in rows:
        budget = float(budget)
        remaining = float(remaining)
        ratio = ((budget - remaining) / budget) if budget > 0 else 0
        if ratio > worst_ratio:
            worst_ratio = ratio
            worst = name

    month_label = f"{RU_MONTHS[now.month]} {now.year}"
    lines = [
        f"<b>📊 Итог месяца ({month_label})</b>\n",
        f"Потрачено: <code>{total_spent:.0f}</code> из <code>{total_budget:.0f}</code>",
        f"Осталось: <code>{total_remaining:.0f}</code>",
        f"<code>{progress_bar(total_spent / total_budget if total_budget else 0)}</code>\n",
        f"Дней до конца месяца: <b>{days_left}</b>",
        f"Можно тратить в день, чтобы уложиться: <code>{avg_per_day:.0f}</code>\n",
    ]
    if worst and worst_ratio >= 0:
        lines.append(f"⚠️ Быстрее всего тает: <b>{esc(worst)}</b> ({worst_ratio*100:.0f}% бюджета)")
    return "\n".join(lines)


async def report(update: Update, context: ContextTypes.DEFAULT_TYPE):
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT name, budget, remaining FROM categories ORDER BY name")
    rows = cur.fetchall()
    cur.close()
    conn.close()
    if not rows:
        await update.message.reply_text("Категорий пока нет. Добавь: /addcategory Продукты 4000")
        return
    await update.message.reply_text(_build_report_text(rows), parse_mode="HTML")


async def reset_month(update: Update, context: ContextTypes.DEFAULT_TYPE):
    conn = db()
    cur = conn.cursor()
    cur.execute("UPDATE categories SET remaining = budget")
    cur.close()
    conn.close()
    await update.message.reply_text("✅ Остатки по всем категориям сброшены к бюджету на новый месяц.")


# ==========================================
# ОБРАБОТКА ТРАТ
# ==========================================

async def handle_amount(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip().replace(",", ".")
    if not re.fullmatch(r"\d+(\.\d+)?", text):
        await update.message.reply_text("Не понял сумму. Просто отправь число, например: 400")
        return
    amount = float(text)

    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT name FROM categories ORDER BY name")
    rows = cur.fetchall()
    cur.close()
    conn.close()

    if not rows:
        await update.message.reply_text("Сначала добавь хотя бы одну категорию: /addcategory Продукты 4000")
        return

    context.user_data["pending_amount"] = amount

    keyboard = [[InlineKeyboardButton(name, callback_data=f"cat::{name}")] for (name,) in rows]
    await update.message.reply_text(
        f"Куда потрачено <code>{amount:.0f}</code>?",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )


async def handle_category_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    amount = context.user_data.get("pending_amount")
    if amount is None:
        await query.edit_message_text("Эта сумма уже обработана или устарела. Отправь сумму заново.")
        return

    category = query.data.split("::", 1)[1]

    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT budget, remaining FROM categories WHERE name = %s", (category,))
    row = cur.fetchone()
    if row is None:
        await query.edit_message_text("Такой категории уже нет. Отправь сумму заново.")
        cur.close()
        conn.close()
        return

    budget = float(row[0])
    remaining = float(row[1]) - amount
    cur.execute("UPDATE categories SET remaining = %s WHERE name = %s", (remaining, category))
    cur.execute(
        "INSERT INTO transactions (category, amount, date) VALUES (%s, %s, %s)",
        (category, amount, datetime.now().strftime("%d.%m %H:%M")),
    )
    cur.close()
    conn.close()

    context.user_data["pending_amount"] = None

    ratio = (budget - remaining) / budget if budget > 0 else 0
    bar = progress_bar(ratio)
    mark = status_mark(ratio)

    text = (
        f"✅ Записал <code>{amount:.0f}</code> → <b>{esc(category)}</b>\n\n"
        f"{mark} <code>{bar}</code> {ratio*100:.0f}%\n"
        f"осталось <code>{remaining:.0f}</code> из <code>{budget:.0f}</code>"
    )
    if ratio >= 1.0:
        text += f"\n\n🔴 Бюджет по «{esc(category)}» превышен!"
    elif ratio >= 0.85:
        text += f"\n\n⚠️ Осталось меньше 15% бюджета по «{esc(category)}»."

    await query.edit_message_text(text, parse_mode="HTML")


# ==========================================
# АВТОСБРОС БЮДЖЕТА 1-ГО ЧИСЛА
# ==========================================

async def monthly_reset_job(context: ContextTypes.DEFAULT_TYPE):
    chat_id = get_chat_id()
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT name, budget, remaining FROM categories ORDER BY name")
    rows = cur.fetchall()

    if chat_id and rows:
        report_text = "<b>Месяц закрыт, вот итог:</b>\n\n" + _build_report_text(rows)
        try:
            await context.bot.send_message(chat_id=chat_id, text=report_text, parse_mode="HTML")
        except Exception as e:
            logger.warning(f"Не удалось отправить месячный отчёт: {e}")

    cur.execute("UPDATE categories SET remaining = budget")
    cur.close()
    conn.close()

    if chat_id:
        try:
            await context.bot.send_message(
                chat_id=chat_id,
                text="🔄 Бюджет на новый месяц обновлён автоматически.",
            )
        except Exception as e:
            logger.warning(f"Не удалось отправить сообщение о сбросе: {e}")


def main():
    if not BOT_TOKEN or BOT_TOKEN == "ВАШ_ТОКЕН_СЮДА":
        print("!!! Токен бота не задан. Впиши его в BOT_TOKEN или задай переменную окружения BOT_TOKEN !!!")
        return

    try:
        test_conn = db()
        test_conn.close()
        print("Подключение к PostgreSQL успешно.")
    except Exception as e:
        print(f"Не получилось подключиться к PostgreSQL: {e}")
        return

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("addcategory", add_category))
    app.add_handler(CommandHandler("delcategory", del_category))
    app.add_handler(CommandHandler("categories", categories))
    app.add_handler(CommandHandler("report", report))
    app.add_handler(CommandHandler("history", history))
    app.add_handler(CommandHandler("resetmonth", reset_month))
    app.add_handler(CallbackQueryHandler(handle_category_choice, pattern=r"^cat::"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_amount))

    if app.job_queue is not None:
        app.job_queue.run_monthly(monthly_reset_job, when=time(hour=0, minute=5), day=1)
    else:
        print("Внимание: автосброс бюджета отключён (не установлен job-queue). "
              "Проверь, что в requirements.txt указано python-telegram-bot[job-queue].")

    print("Бот запущен. Останови его Ctrl+C, когда нужно.")
    app.run_polling()


if __name__ == "__main__":
    main()
