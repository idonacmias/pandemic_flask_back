"""Sending email (password reset, confirming an address) through an SMTP
server: Gmail with an App Password, or any mail service. Settings in the
environment or back/.env (see .env.example):

  SMTP_USER, SMTP_PASSWORD   the account; without them: test mode
  SMTP_HOST, SMTP_PORT       default smtp.gmail.com, 587 (STARTTLS)
  MAIL_FROM_NAME             the sender's name (default "Pandemic Game")

Test mode: nothing is sent; the email is printed in the server's log and
kept in `outbox` (the tests read the links there)."""
import os
import smtplib
import ssl
import threading
from email.message import EmailMessage
from email.utils import formataddr

outbox = []          # test mode: the emails "sent" (newest last)


def configured():
    return bool(os.environ.get("SMTP_USER") and os.environ.get("SMTP_PASSWORD"))


def _message(to, subject, text):
    message = EmailMessage()
    message["From"] = formataddr((os.environ.get("MAIL_FROM_NAME", "Pandemic Game"), os.environ["SMTP_USER"]))
    message["To"] = to
    message["Subject"] = subject
    message.set_content(text)
    return message


def _send_now(to, subject, text):
    host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    port = int(os.environ.get("SMTP_PORT", 587))
    try:
        with smtplib.SMTP(host, port, timeout=20) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            smtp.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
            smtp.send_message(_message(to, subject, text))
        print(f"[mail] sent \"{subject}\" to {to}")
    except (OSError, smtplib.SMTPException) as e:
        print(f"[mail] could not send \"{subject}\" to {to}: {e}")


def send(to, subject, text):
    """Send in the background (the request doesn't wait for the mail server,
    and takes as long whether an email goes out or not)."""
    if not configured():
        outbox.append({"to": to, "subject": subject, "text": text})
        print(f"[mail] test mode (no SMTP_USER / SMTP_PASSWORD): to {to}: {subject}\n{text}")
        return
    threading.Thread(target=_send_now, args=(to, subject, text), daemon=True).start()
