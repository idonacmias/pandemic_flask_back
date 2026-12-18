"""Send one test email, to check the mail settings in back/.env (Brevo or
SMTP, see lib/mailer.py). Touches no database. Run from back/:

    uv run python -m tools.send_test_mail you@example.com
"""
import os
import smtplib
import sys
import urllib.error

from lib.settings import load_env
from lib import mailer


def main():
    if len(sys.argv) != 2 or "@" not in sys.argv[1]:
        sys.exit("usage: uv run python -m tools.send_test_mail you@example.com")
    to = sys.argv[1]
    load_env()
    way = mailer.how()
    if way == "test":
        sys.exit("No mail settings: fill in BREVO_API_KEY and MAIL_FROM, or SMTP_USER and SMTP_PASSWORD, "
                 "in back/.env (see .env.example)")
    print(f"Sending from {mailer._sender()} through {way} to {to} ...")
    try:
        (mailer.send_brevo if way == "brevo" else mailer.send_smtp)(
            to, "Pandemic: test email", "It works: the game can send email (password resets).\n")
    except smtplib.SMTPAuthenticationError:
        sys.exit("Gmail refused the login: check SMTP_USER, and that SMTP_PASSWORD is an App Password "
                 "(not the account's own password) with 2-Step Verification on.")
    except smtplib.SMTPServerDisconnected as e:
        sys.exit(f"Could not send: {e}. With Gmail this usually means SMTP_PASSWORD is not an App Password.")
    except (OSError, smtplib.SMTPException, urllib.error.URLError) as e:
        sys.exit(f"Could not send: {e}")
    print("Sent. Check the inbox (and the spam folder).")


if __name__ == "__main__":
    main()
