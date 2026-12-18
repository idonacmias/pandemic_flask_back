"""Send one test email, to check the mail settings in back/.env.
Touches no database. Run from back/:

    uv run python -m tools.send_test_mail you@example.com
"""
import os
import smtplib
import sys

from lib.settings import load_env
from lib import mailer


def main():
    if len(sys.argv) != 2 or "@" not in sys.argv[1]:
        sys.exit("usage: uv run python -m tools.send_test_mail you@example.com")
    to = sys.argv[1]
    load_env()
    if not mailer.configured():
        sys.exit("No mail settings: fill in SMTP_USER and SMTP_PASSWORD in back/.env (see .env.example)")
    host, port = os.environ.get("SMTP_HOST", "smtp.gmail.com"), int(os.environ.get("SMTP_PORT", 587))
    print(f"Sending from {os.environ['SMTP_USER']} through {host}:{port} to {to} ...")
    try:
        with smtplib.SMTP(host, port, timeout=20) as smtp:
            smtp.starttls()
            smtp.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
            smtp.send_message(mailer._message(to, "Pandemic: test email",
                                              "It works: the game can send email (password resets).\n"))
    except smtplib.SMTPAuthenticationError:
        sys.exit("Gmail refused the login: check SMTP_USER, and that SMTP_PASSWORD is an App Password "
                 "(not the account's own password) with 2-Step Verification on.")
    except (OSError, smtplib.SMTPException) as e:
        sys.exit(f"Could not send: {e}")
    print("Sent. Check the inbox (and the spam folder).")


if __name__ == "__main__":
    main()
