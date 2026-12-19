"""The emails about accounts, in the player's language (en / he): the link
that confirms an address and the one that resets a password. The links point
to the game's pages: PUBLIC_URL, else the first of FRONTEND_ORIGINS (never
the request's own address, which a caller could fake)."""
import os
import threading
import time
from urllib.parse import quote

from lib import mailer
from lib.capacity import same_home
from db import CONFIRM_HOURS, RESET_MINUTES

TEXTS = {
    "en": {
        "confirm_subject": "Confirm your email for Pandemic",
        "confirm": "Hi,\n\nTo use this address for your Pandemic account, open this link"
                   " (it works for {hours} hours):\n\n{link}\n\nIf you didn't ask for this, ignore this email.\n",
        "reset_subject": "Reset your Pandemic password",
        "reset": "Hi {name},\n\nSomeone (hopefully you) asked to reset the password of your Pandemic account."
                 " To choose a new one, open this link (it works once, for {minutes} minutes):\n\n{link}\n\n"
                 "If you didn't ask for this, ignore this email: your password stays as it is.\n",
    },
    "he": {
        "confirm_subject": "אישור כתובת האימייל שלכם בפנדמיק",
        "confirm": "שלום,\n\nכדי להשתמש בכתובת הזו בחשבון הפנדמיק שלכם, פתחו את הקישור"
                   " (הוא עובד {hours} שעות):\n\n{link}\n\nאם לא ביקשתם את זה, התעלמו מהמייל.\n",
        "reset_subject": "איפוס הסיסמה שלכם בפנדמיק",
        "reset": "שלום {name},\n\nמישהו (אנחנו מקווים שאתם) ביקש לאפס את הסיסמה של חשבון הפנדמיק שלכם."
                 " כדי לבחור סיסמה חדשה, פתחו את הקישור (הוא עובד פעם אחת, {minutes} דקות):\n\n{link}\n\n"
                 "אם לא ביקשתם את זה, התעלמו מהמייל: הסיסמה נשארת כמו שהיא.\n",
    },
}


def inbox(email):
    """The address to count by: Gmail ignores dots and what follows a +,
    many others only the latter."""
    name, _, domain = email.strip().casefold().rpartition("@")
    name = name.split("+")[0]
    if domain in ("gmail.com", "googlemail.com"):
        name, domain = name.replace(".", ""), "gmail.com"
    return f"{name}@{domain}"


class MailLimit:
    """How many emails may go out in `window` seconds: to one inbox, and asked
    for from one internet address. All kinds of emails count together."""

    def __init__(self, per_inbox=3, per_address=10, window=3600, clock=time.monotonic):
        self.per_inbox, self.per_address, self.window, self.clock = per_inbox, per_address, window, clock
        self._lock = threading.Lock()
        self.sent = []                   # (when, inbox, internet address), of the last `window` seconds

    def take(self, email, address):
        """Count one email about to go out: its entry (for give_back), or
        None if that is too many."""
        to, by = inbox(email), same_home(address)
        with self._lock:
            now = self.clock()
            self.sent = [m for m in self.sent if now - m[0] < self.window]
            if (sum(m[1] == to for m in self.sent) >= self.per_inbox
                    or sum(m[2] == by for m in self.sent) >= self.per_address):
                return None
            self.sent.append((now, to, by))
            return self.sent[-1]

    def give_back(self, entry):
        """It didn't go out after all."""
        with self._lock:
            if entry in self.sent:
                self.sent.remove(entry)


limit = MailLimit()
TOO_MANY = "Too many emails: try again in an hour"


def public_url():
    url = os.environ.get("PUBLIC_URL") or os.environ.get(
        "FRONTEND_ORIGINS", "http://localhost:8000").split(",")[0]
    return url.strip().rstrip("/")


def _texts(lang):
    return TEXTS[lang if isinstance(lang, str) and lang in TEXTS else "en"]


def send_confirm(email, code, lang="en"):
    """(Without the player's name: the address may be a stranger's, and a name
    can hold any text.)"""
    t = _texts(lang)
    link = f"{public_url()}/confirm-email?code={quote(code)}"
    mailer.send(email, t["confirm_subject"], t["confirm"].format(hours=CONFIRM_HOURS, link=link))


def send_reset(player, code, lang="en"):
    t = _texts(lang)
    link = f"{public_url()}/reset-password?code={quote(code)}"
    mailer.send(player.email, t["reset_subject"], t["reset"].format(name=player.name, minutes=RESET_MINUTES, link=link))
