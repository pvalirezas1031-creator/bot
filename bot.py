import asyncio
import json
import logging
import os
from pathlib import Path

from aiohttp import web
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatMemberStatus
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("bots")

# ---------- CONFIG (from environment variables) ----------
ADMIN_BOT_TOKEN = os.environ["ADMIN_BOT_TOKEN"]
MAIN_BOT_TOKEN = os.environ["MAIN_BOT_TOKEN"]
MAIN_BOT_USERNAME = os.environ["MAIN_BOT_USERNAME"]  # without @
STORAGE_CHANNEL_ID = int(os.environ["STORAGE_CHANNEL_ID"])  # e.g. -1001234567890
ADMIN_USER_ID = int(os.environ["ADMIN_USER_ID"])  # your numeric Telegram user id
DATA_FILE = Path(os.environ.get("DATA_FILE", "channels.json"))
PORT = int(os.environ.get("PORT", "10000"))


def load_data():
    if DATA_FILE.exists():
        return json.loads(DATA_FILE.read_text())
    return {"channels": []}


def save_data(data):
    DATA_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2))


# ---------- ADMIN BOT ----------

async def admin_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_USER_ID:
        return
    await update.message.reply_text(
        "سلام. برای ساخت لینک، فایل/فیلم رو همینجا بفرست.\n\n"
        "دستورات مدیریت کانال‌های جوین اجباری:\n"
        "/addchannel آیدی_یا_یوزرنیم لینک_دعوت\n"
        "/removechannel آیدی_یا_یوزرنیم\n"
        "/listchannels"
    )


async def add_channel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_USER_ID:
        return
    if len(context.args) < 2:
        await update.message.reply_text(
            "فرمت درست:\n/addchannel @channel_username https://t.me/channel_username"
        )
        return
    chat_id, link = context.args[0], context.args[1]
    data = load_data()
    data["channels"].append({"id": chat_id, "link": link})
    save_data(data)
    await update.message.reply_text(f"اضافه شد: {chat_id}")


async def remove_channel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_USER_ID:
        return
    if len(context.args) < 1:
        await update.message.reply_text("فرمت درست:\n/removechannel @channel_username")
        return
    chat_id = context.args[0]
    data = load_data()
    data["channels"] = [c for c in data["channels"] if c["id"] != chat_id]
    save_data(data)
    await update.message.reply_text(f"حذف شد: {chat_id}")


async def list_channels(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_USER_ID:
        return
    data = load_data()
    if not data["channels"]:
        await update.message.reply_text("هیچ کانالی ثبت نشده.")
        return
    text = "\n".join(f"- {c['id']}  ({c['link']})" for c in data["channels"])
    await update.message.reply_text(text)


async def handle_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_USER_ID:
        return
    msg = update.message
    forwarded = await context.bot.copy_message(
        chat_id=STORAGE_CHANNEL_ID,
        from_chat_id=msg.chat_id,
        message_id=msg.message_id,
    )
    link = f"https://t.me/{MAIN_BOT_USERNAME}?start={forwarded.message_id}"
    await msg.reply_text(f"لینک ساخته شد:\n{link}")


# ---------- MAIN BOT ----------

async def check_membership(bot, user_id, channels):
    missing = []
    for c in channels:
        try:
            member = await bot.get_chat_member(chat_id=c["id"], user_id=user_id)
            if member.status not in (
                ChatMemberStatus.MEMBER,
                ChatMemberStatus.ADMINISTRATOR,
                ChatMemberStatus.OWNER,
            ):
                missing.append(c)
        except Exception as e:
            log.warning("membership check failed for %s: %s", c["id"], e)
            missing.append(c)
    return missing


def build_join_keyboard(missing, payload):
    rows = [
        [InlineKeyboardButton(text=f"عضویت در {c['id']}", url=c["link"])]
        for c in missing
    ]
    rows.append([InlineKeyboardButton(text="✅ عضو شدم", callback_data=f"check:{payload}")])
    return InlineKeyboardMarkup(rows)


async def main_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args
    if not args:
        await update.message.reply_text(
            "سلام! برای دریافت فایل، از لینک اختصاصی که ادمین بهت داده استفاده کن."
        )
        return
    payload = args[0]
    data = load_data()
    missing = await check_membership(context.bot, update.effective_user.id, data["channels"])
    if missing:
        await update.message.reply_text(
            "برای دریافت فایل، ابتدا عضو کانال‌های زیر شو:",
            reply_markup=build_join_keyboard(missing, payload),
        )
        return
    await deliver_file(context.bot, update.effective_chat.id, payload)


async def deliver_file(bot, chat_id, payload):
    try:
        message_id = int(payload)
    except ValueError:
        await bot.send_message(chat_id, "لینک نامعتبره.")
        return
    await bot.copy_message(chat_id=chat_id, from_chat_id=STORAGE_CHANNEL_ID, message_id=message_id)


async def check_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    payload = query.data.split(":", 1)[1]
    data = load_data()
    missing = await check_membership(context.bot, query.from_user.id, data["channels"])
    if missing:
        await query.answer("هنوز عضو همه‌ی کانال‌ها نیستی.", show_alert=True)
        await query.edit_message_reply_markup(reply_markup=build_join_keyboard(missing, payload))
        return
    await query.answer("عضویت تایید شد ✅")
    await deliver_file(context.bot, query.from_user.id, payload)


# ---------- RUN BOTH BOTS + TINY WEB SERVER (for free-host keep-alive pings) ----------

async def run_all():
    admin_app = Application.builder().token(ADMIN_BOT_TOKEN).build()
    admin_app.add_handler(CommandHandler("start", admin_start))
    admin_app.add_handler(CommandHandler("addchannel", add_channel))
    admin_app.add_handler(CommandHandler("removechannel", remove_channel))
    admin_app.add_handler(CommandHandler("listchannels", list_channels))
    admin_app.add_handler(
        MessageHandler(filters.VIDEO | filters.Document.ALL | filters.PHOTO, handle_media)
    )

    main_app = Application.builder().token(MAIN_BOT_TOKEN).build()
    main_app.add_handler(CommandHandler("start", main_start))
    main_app.add_handler(CallbackQueryHandler(check_callback, pattern=r"^check:"))

    await admin_app.initialize()
    await admin_app.start()
    await admin_app.updater.start_polling()

    await main_app.initialize()
    await main_app.start()
    await main_app.updater.start_polling()

    async def health(request):
        return web.Response(text="ok")

    web_app = web.Application()
    web_app.router.add_get("/", health)
    runner = web.AppRunner(web_app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()

    log.info("Both bots are running.")
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(run_all())
