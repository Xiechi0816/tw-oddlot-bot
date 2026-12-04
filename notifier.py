import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import TelegramError

log = logging.getLogger(__name__)

LIMIT = 4000


def chunks(text):
    if len(text) <= LIMIT:
        return [text]
    out, buf = [], ""
    for line in text.split("\n"):
        if len(buf) + len(line) + 1 > LIMIT:
            out.append(buf)
            buf = ""
        buf += line + "\n"
    if buf:
        out.append(buf)
    return out


def keyboard(buttons):
    if not buttons:
        return None
    rows = buttons if isinstance(buttons[0], list) else [buttons]
    return InlineKeyboardMarkup([[InlineKeyboardButton(label, callback_data=data) for label, data in row] for row in rows])


async def send(bot, chat_id, out):
    parts = chunks(out.text)
    for i, part in enumerate(parts):
        last = i == len(parts) - 1
        try:
            await bot.send_message(
                chat_id=chat_id,
                text=part,
                disable_notification=out.level == "green",
                reply_markup=keyboard(out.buttons) if last else None,
            )
        except TelegramError as exc:
            log.error("telegram send failed: %s", exc)


async def send_all(bot, chat_id, outs):
    for out in outs:
        await send(bot, chat_id, out)
