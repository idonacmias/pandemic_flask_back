"""Sending email (password reset, confirming an address). Settings, in the
environment or back/.env (see .env.example), first match wins:

  MAIL_MODE=test             never send (the tests set it)
  BREVO_API_KEY, MAIL_FROM   Brevo's HTTPS API (port 443): for hosts that
                             block the mail ports, like Render's free plan.
                             MAIL_FROM: a sender address confirmed in Brevo
  SMTP_USER, SMTP_PASSWORD   an SMTP account: Gmail with an App Password, or
  SMTP_HOST, SMTP_PORT       another server (default smtp.gmail.com, 587)
  MAIL_FROM_NAME             the sender's name (default "Pandemic Game")

Without any of them: test mode, where nothing is sent. The email is printed
in the server's log and kept in `outbox` (the tests read the links there)."""
import json
import os
import smtplib
import ssl
import threading
import urllib.error
import urllib.request
from email.message import EmailMessage
from email.utils import formataddr

BREVO_URL = "https://api.brevo.com/v3/smtp/email"
outbox = []          # test mode: the emails "sent" (newest last)


def how():
    """'brevo', 'smtp' or 'test': how emails go out now."""
    if os.environ.get("MAIL_MODE") == "test":
        return "test"
    if os.environ.get("BREVO_API_KEY") and _sender():
        return "brevo"
    if os.environ.get("SMTP_USER") and os.environ.get("SMTP_PASSWORD"):
        return "smtp"
    return "test"


def configured():
    return how() != "test"


def _sender():
    return os.environ.get("MAIL_FROM") or os.environ.get("SMTP_USER", "")


def _name():
    return os.environ.get("MAIL_FROM_NAME", "Pandemic Game")


def _message(to, subject, text):
    message = EmailMessage()
    message["From"] = formataddr((_name(), _sender()))
    message["To"] = to
    message["Subject"] = subject
    message.set_content(text)
    return message


def send_smtp(to, subject, text):
    """Raises on failure (OSError, smtplib.SMTPException)."""
    host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    port = int(os.environ.get("SMTP_PORT", 587))
    with smtplib.SMTP(host, port, timeout=20) as smtp:
        smtp.starttls(context=ssl.create_default_context())
        smtp.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
        smtp.send_message(_message(to, subject, text))


def send_brevo(to, subject, text):
    """Raises on failure (urllib.error.URLError / HTTPError, with Brevo's reason)."""
    body = {"sender": {"name": _name(), "email": _sender()}, "to": [{"email": to}],
            "subject": subject, "textContent": text}
    request = urllib.request.Request(BREVO_URL, data=json.dumps(body).encode(), method="POST", headers={
        "api-key": os.environ["BREVO_API_KEY"], "content-type": "application/json", "accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as e:
        reason = e.read().decode(errors="replace")[:300]
        raise urllib.error.URLError(f"Brevo said {e.code}: {reason}") from None


def _send_now(way, to, subject, text):
    try:
        (send_brevo if way == "brevo" else send_smtp)(to, subject, text)
        print(f"[mail] sent \"{subject}\" to {to} ({way})")
    except (OSError, smtplib.SMTPException) as e:
        print(f"[mail] could not send \"{subject}\" to {to} ({way}): {e}")


def send(to, subject, text):
    """Send in the background (the request doesn't wait for the mail server,
    and takes as long whether an email goes out or not)."""
    way = how()
    if way == "test":
        outbox.append({"to": to, "subject": subject, "text": text})
        print(f"[mail] test mode (no mail settings): to {to}: {subject}\n{text}")
        return
    threading.Thread(target=_send_now, args=(way, to, subject, text), daemon=True).start()
