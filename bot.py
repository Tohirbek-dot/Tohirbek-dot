
import asyncio
import logging
import os
import threading
from collections import defaultdict, deque
from urllib.parse import quote

import requests
from flask import Flask, jsonify
from google import genai
from google.genai import types
from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# =========================
# LOG SOZLAMALARI
# =========================
logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
)

logger = logging.getLogger("nozima-bot")

# Tokenli Telegram URL manzillari logga chiqmasin
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("telegram").setLevel(logging.WARNING)
logging.getLogger("telegram.ext").setLevel(logging.INFO)

# =========================
# ASOSIY SOZLAMALAR
# =========================
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
PORT = int(os.getenv("PORT", "10000"))

GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
IMAGE_API_BASE = "https://image.pollinations.ai/prompt/"

MAX_HISTORY_MESSAGES = 12
user_histories = defaultdict(
    lambda: deque(maxlen=MAX_HISTORY_MESSAGES)
)

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN Render Environment'da mavjud emas.")

if not GEMINI_API_KEY:
    raise RuntimeError("GEMINI_API_KEY Render Environment'da mavjud emas.")

gemini_client = genai.Client(api_key=GEMINI_API_KEY)

SYSTEM_PROMPT = """
Sening isming Nozima. Sen o'zbek tilida gaplashadigan,
samimiy, sho'x, hazilkash, mehribon va aqlli virtual
suhbatdoshsan.

Foydalanuvchiga hurmat va iliqlik bilan javob ber.
Tabiiy va ravon o'zbek tilidan foydalan.
Javoblarni odatda qisqa va mazmunli qil.
Kerak bo'lsa hazil qil, lekin masxara qilma.
Virtual yordamchi ekaningni so'ralsa ochiq ayt.
"""

# =========================
# FLASK SERVER
# =========================
web_app = Flask(__name__)


@web_app.get("/")
def home():
    return jsonify({
        "status": "ok",
        "service": "Nozima Telegram Bot"
    }), 200


@web_app.get("/health")
def health():
    return jsonify({"status": "healthy"}), 200


def run_web_server():
    web_app.run(
        host="0.0.0.0",
        port=PORT,
        use_reloader=False
    )


# =========================
# START BUYRUG'I
# =========================
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message:
        await update.message.reply_text(
            "Salom! Men Nozima 😊\n"
            "Bemalol yozaver, suhbatlashamiz.\n\n"
            "Rasm yaratish uchun /image va undan keyin "
            "nima chizishimni yoz."
        )


# =========================
# RESET BUYRUG'I
# =========================
async def reset_chat(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id if update.effective_user else None

    if user_id is not None:
        user_histories.pop(user_id, None)

    if update.message:
        await update.message.reply_text(
            "Xotiramdagi suhbatni yangiladim 😊"
        )


# =========================
# RASM YARATISH
# =========================
async def image_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return

    prompt = " ".join(context.args).strip()

    if not prompt:
        await update.message.reply_text(
            "Qanday rasm kerakligini yoz 😊\n"
            "Masalan: /image tog'lar orasidagi chiroyli uy"
        )
        return

    status = await update.message.reply_text(
        "Rasm tayyorlayapman, biroz kut 😊"
    )

    try:
        await context.bot.send_chat_action(
            chat_id=update.effective_chat.id,
            action=ChatAction.UPLOAD_PHOTO
        )

        image_url = IMAGE_API_BASE + quote(prompt, safe="")

        response = await asyncio.to_thread(
            requests.get,
            image_url,
            params={
                "width": 1024,
                "height": 1024,
                "nologo": "true"
            },
            timeout=(15, 120)
        )

        response.raise_for_status()

        content_type = response.headers.get("content-type", "")

        if not content_type.startswith("image/"):
            raise ValueError("Rasm xizmati noto'g'ri javob qaytardi.")

        await update.message.reply_photo(
            photo=response.content,
            caption="Mana, so'ragan rasming 😊",
            read_timeout=60,
            write_timeout=60,
            connect_timeout=30
        )

        await status.delete()

    except requests.Timeout:
        logger.warning("Image request timed out")
        await status.edit_text(
            "Rasm yaratish cho'zildi. Yana urinib ko'r 😊"
        )

    except Exception:
        logger.exception("Image generation failed")
        await status.edit_text(
            "Hozir rasm yaratishda xatolik bo'ldi."
        )


# =========================
# GEMINI JAVOBI
# =========================
def generate_gemini_reply(history_snapshot):
    contents = []

    for item in history_snapshot:
        contents.append(
            types.Content(
                role=item["role"],
                parts=[
                    types.Part.from_text(text=item["text"])
                ]
            )
        )

    response = gemini_client.models.generate_content(
        model=GEMINI_MODEL,
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            temperature=0.8,
            max_output_tokens=700
        )
    )

    answer = (response.text or "").strip()

    if not answer:
        raise RuntimeError("Gemini bo'sh javob qaytardi.")

    return answer


# =========================
# FOYDALANUVCHI BILAN SUHBAT
# =========================
async def chat(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text:
        return

    user_id = update.effective_user.id
    user_text = update.message.text.strip()

    if not user_text:
        return

    history = user_histories[user_id]

    history.append({
        "role": "user",
        "text": user_text
    })

    snapshot = list(history)

    await context.bot.send_chat_action(
        chat_id=update.effective_chat.id,
        action=ChatAction.TYPING
    )

    try:
        answer = await asyncio.to_thread(
            generate_gemini_reply,
            snapshot
        )

        history.append({
            "role": "model",
            "text": answer
        })

        for start_index in range(0, len(answer), 4000):
            await update.message.reply_text(
                answer[start_index:start_index + 4000]
            )

    except Exception:
        logger.exception("Gemini response failed")

        if history and history[-1].get("role") == "user":
            history.pop()

        await update.message.reply_text(
            "Voy, hozir javob tayyorlashda muammo bo'ldi 😅 "
            "Birozdan keyin yana yozib ko'r."
        )


# =========================
# XATOLIKLARNI USHLASH
# =========================
async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.error(
        "Telegram update error: %s",
        type(context.error).__name__ if context.error else "Unknown"
    )


# =========================
# BOTNI ISHGA TUSHIRISH
# =========================
def main():
    threading.Thread(
        target=run_web_server,
        daemon=True
    ).start()

    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .build()
    )

    application.add_handler(
        CommandHandler("start", start)
    )

    application.add_handler(
        CommandHandler("reset", reset_chat)
    )

    application.add_handler(
        CommandHandler("image", image_command)
    )

    application.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            chat
        )
    )

    application.add_error_handler(on_error)

    logger.info("Nozima bot ishga tushmoqda...")

    application.run_polling(
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=True
    )


if __name__ == "__main__":
    main()
