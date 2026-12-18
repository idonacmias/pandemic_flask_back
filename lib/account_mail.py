"""The emails about accounts, in the player's language (en / he): the link
that confirms an address and the one that resets a password. The links point
to the game's pages: PUBLIC_URL, else the first of FRONTEND_ORIGINS (never
the request's own address, which a caller could fake)."""
import os
from urllib.parse import quote

from lib import mailer
from db import CONFIRM_HOURS, RESET_MINUTES

TEXTS = {
    "en": {
        "confirm_subject": "Confirm your email for Pandemic",
        "confirm": "Hi {name},\n\nTo use this address for your Pandemic account, open this link"
                   " (it works for {hours} hours):\n\n{link}\n\nIf you didn't ask for this, ignore this email.\n",
        "reset_subject": "Reset your Pandemic password",
        "reset": "Hi {name},\n\nSomeone (hopefully you) asked to reset the password of your Pandemic account."
                 " To choose a new one, open this link (it works once, for {minutes} minutes):\n\n{link}\n\n"
                 "If you didn't ask for this, ignore this email: your password stays as it is.\n",
    },
    "he": {
        "confirm_subject": "אישור כתובת האימייל שלכם בפנדמיק",
        "confirm": "שלום {name},\n\nכדי להשתמש בכתובת הזו בחשבון הפנדמיק שלכם, פתחו את הקישור"
                   " (הוא עובד {hours} שעות):\n\n{link}\n\nאם לא ביקשתם את זה, התעלמו מהמייל.\n",
        "reset_subject": "איפוס הסיסמה שלכם בפנדמיק",
        "reset": "שלום {name},\n\nמישהו (אנחנו מקווים שאתם) ביקש לאפס את הסיסמה של חשבון הפנדמיק שלכם."
                 " כדי לבחור סיסמה חדשה, פתחו את הקישור (הוא עובד פעם אחת, {minutes} דקות):\n\n{link}\n\n"
                 "אם לא ביקשתם את זה, התעלמו מהמייל: הסיסמה נשארת כמו שהיא.\n",
    },
}


def public_url():
    url = os.environ.get("PUBLIC_URL") or os.environ.get(
        "FRONTEND_ORIGINS", "http://localhost:8000").split(",")[0]
    return url.strip().rstrip("/")


def _texts(lang):
    return TEXTS[lang if isinstance(lang, str) and lang in TEXTS else "en"]


def send_confirm(player, email, code, lang="en"):
    t = _texts(lang)
    link = f"{public_url()}/confirm-email?code={quote(code)}"
    mailer.send(email, t["confirm_subject"], t["confirm"].format(name=player.name, hours=CONFIRM_HOURS, link=link))


def send_reset(player, code, lang="en"):
    t = _texts(lang)
    link = f"{public_url()}/reset-password?code={quote(code)}"
    mailer.send(player.email, t["reset_subject"], t["reset"].format(name=player.name, minutes=RESET_MINUTES, link=link))
