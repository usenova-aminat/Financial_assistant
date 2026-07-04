"""
Бот-ассистент для учёта трат.

Как пользоваться:
1. /addcategory Продукты 4000   -> добавить категорию с бюджетом на месяц
2. Просто отправьте число, например: 400   -> бот спросит категорию кнопками
3. /categories   -> посмотреть остатки по всем категориям
4. /history      -> последние траты
5. /resetmonth   -> обновить месяц (остатки = бюджетам заново)
6. /delcategory Продукты -> удалить категорию
"""

import logging
import os
import re
from datetime import datetime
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
# Локально: впиши прямо тут вместо os.getenv(...), или задай переменную окружения.
# На Railway/Render: задаётся в настройках проекта (Variables), сюда лезть не нужно.
# ==========================================
BOT_TOKEN = os.getenv("BOT_TOKEN", "ВАШ_ТОКЕН_СЮДА")

# ==========================================
# ПОДКЛЮЧЕНИЕ К POSTGRESQL
# Railway/Render сами дают переменную DATABASE_URL — бот её подхватит автоматически.
# Локально (через pgAdmin) — впиши свои данные ниже вместо значений по умолчанию.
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
    cur.close()
    return conn


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (
        "Привет! Я буду помогать тебе следить за тратами по категориям.\n\n"
        "Сначала добавь категории с месячным бюджетом, например:\n"
        "/addcategory Продукты 4000\n"
        "/addcategory Транспорт 1000\n\n"
        "Дальше просто пиши мне сумму каждой траты (например: 400), "
        "а я спрошу, куда её отнести, и вычту из бюджета.\n\n"
        "Команды:\n"
        "/categories — остатки по бюджету\n"
        "/history — последние траты\n"
        "/resetmonth — обновить месяц (сбросить остатки к бюджету)\n"
        "/delcategory Название — удалить категорию"
    )
    await update.message.reply_text(text)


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
    await update.message.reply_text(f"Категория «{name}» добавлена с бюджетом {amount:.0f}.")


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
    await update.message.reply_text(f"Категория «{name}» удалена (если она была).")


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
    lines = ["Остатки по категориям:\n"]
    for name, budget, remaining in rows:
        spent = budget - remaining
        lines.append(f"• {name}: осталось {remaining:.0f} из {budget:.0f} (потрачено {spent:.0f})")
    await update.message.reply_text("\n".join(lines))


async def history(update: Update, context: ContextTypes.DEFAULT_TYPE):
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT category, amount, date FROM transactions ORDER BY id DESC LIMIT 10")
    rows = cur.fetchall()
    cur.close()
    conn.close()
    if not rows:
        await update.message.reply_text("Пока нет ни одной траты.")
        return
    lines = ["Последние траты:\n"]
    for category, amount, date in rows:
        lines.append(f"• {date}: {amount:.0f} — {category}")
    await update.message.reply_text("\n".join(lines))


async def reset_month(update: Update, context: ContextTypes.DEFAULT_TYPE):
    conn = db()
    cur = conn.cursor()
    cur.execute("UPDATE categories SET remaining = budget")
    cur.close()
    conn.close()
    await update.message.reply_text("Готово! Остатки по всем категориям сброшены к бюджету на новый месяц.")


async def handle_amount(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Пользователь написал число — спрашиваем категорию кнопками."""
    text = update.message.text.strip().replace(",", ".")
    if not re.fullmatch(r"\d+(\.\d+)?", text):
        await update.message.reply_text(
            "Не понял сумму. Просто отправь число, например: 400"
        )
        return
    amount = float(text)

    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT name FROM categories ORDER BY name")
    rows = cur.fetchall()
    cur.close()
    conn.close()

    if not rows:
        await update.message.reply_text(
            "Сначала добавь хотя бы одну категорию: /addcategory Продукты 4000"
        )
        return

    context.user_data["pending_amount"] = amount

    keyboard = [
        [InlineKeyboardButton(name, callback_data=f"cat::{name}")] for (name,) in rows
    ]
    await update.message.reply_text(
        f"Куда потрачено {amount:.0f}?",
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
    cur.execute("SELECT remaining FROM categories WHERE name = %s", (category,))
    row = cur.fetchone()
    if row is None:
        await query.edit_message_text("Такой категории уже нет. Отправь сумму заново.")
        cur.close()
        conn.close()
        return

    remaining = float(row[0]) - amount
    cur.execute("UPDATE categories SET remaining = %s WHERE name = %s", (remaining, category))
    cur.execute(
        "INSERT INTO transactions (category, amount, date) VALUES (%s, %s, %s)",
        (category, amount, datetime.now().strftime("%d.%m %H:%M")),
    )
    cur.close()
    conn.close()

    context.user_data["pending_amount"] = None

    await query.edit_message_text(
        f"Записал: {amount:.0f} → «{category}».\nОсталось в этой категории: {remaining:.0f}."
    )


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
        print("Проверь DB_CONFIG в начале файла (host/port/dbname/user/password) и что база создана в pgAdmin.")
        return

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("addcategory", add_category))
    app.add_handler(CommandHandler("delcategory", del_category))
    app.add_handler(CommandHandler("categories", categories))
    app.add_handler(CommandHandler("history", history))
    app.add_handler(CommandHandler("resetmonth", reset_month))
    app.add_handler(CallbackQueryHandler(handle_category_choice, pattern=r"^cat::"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_amount))

    print("Бот запущен. Останови его Ctrl+C, когда нужно.")
    app.run_polling()


if __name__ == "__main__":
    main()
