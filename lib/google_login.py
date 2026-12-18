"""Log in with Google (OpenID Connect, the "authorization code" flow, with
PKCE). The player's browser goes to Google (auth_link), Google sends it back
to /auth/google/callback with a code, and this server trades the code for
the player's identity (identity): Google's account id ("sub"), name and email.

Settings (back/.env): GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET, from the
OAuth client registered in Google Cloud Console (README.md). Without them
the "Continue with Google" button doesn't show."""
import base64
import hashlib
import json
import os
import secrets
import time
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
ISSUERS = ("https://accounts.google.com", "accounts.google.com")


class GoogleError(Exception):
    """The Google login didn't work; the message is for the player."""


def client_id():
    return os.environ.get("GOOGLE_CLIENT_ID", "").strip()


def configured():
    return bool(client_id() and os.environ.get("GOOGLE_CLIENT_SECRET", "").strip())


def new_secrets():
    """(state, verifier): state ties Google's answer to this browser's
    request; verifier proves to Google that the code is traded by whoever
    asked for it (PKCE). Both are kept in a short-lived cookie meanwhile."""
    return secrets.token_urlsafe(24), secrets.token_urlsafe(48)


def _challenge(verifier):
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def auth_link(redirect_uri, state, verifier, lang="en"):
    """Google's page where the player picks an account and agrees."""
    return AUTH_URL + "?" + urlencode({
        "client_id": client_id(),
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "code_challenge": _challenge(verifier),
        "code_challenge_method": "S256",
        "prompt": "select_account",
        "hl": lang if lang in ("en", "he") else "en",
    })


def identity(code, redirect_uri, verifier):
    """Trade the code from Google's answer for the player's identity: the
    claims of their ID token ({sub, name, email, email_verified, ...})."""
    data = urlencode({
        "code": code,
        "client_id": client_id(),
        "client_secret": os.environ.get("GOOGLE_CLIENT_SECRET", "").strip(),
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
        "code_verifier": verifier,
    }).encode()
    try:
        with urlopen(Request(TOKEN_URL, data=data), timeout=15) as answer:
            body = json.load(answer)
    except (URLError, OSError, ValueError) as e:
        print(f"[google] the code exchange failed: {e}")
        raise GoogleError("Google login didn't work: try again") from None
    return check_id_token(body.get("id_token"))


def check_id_token(token, now=None):
    """The claims of an ID token, if it is Google's, for this app, and not
    expired. Its signature isn't checked: the token came straight from
    Google's token address over HTTPS, not through the browser (OpenID
    Connect Core 3.1.3.7 allows that)."""
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (AttributeError, IndexError, ValueError):
        raise GoogleError("Google login didn't work: try again") from None
    now = time.time() if now is None else now
    if (not isinstance(claims, dict) or claims.get("iss") not in ISSUERS or claims.get("aud") != client_id()
            or not isinstance(claims.get("exp"), (int, float)) or claims["exp"] < now or not claims.get("sub")):
        raise GoogleError("Google login didn't work: try again")
    return claims


def verified_email(claims):
    """The account's email, if Google has confirmed it belongs to them."""
    email = claims.get("email")
    ok = claims.get("email_verified") in (True, "true")
    return email.strip() if ok and isinstance(email, str) and email.strip() else None


def owns_email(claims):
    """Is the Google account still the owner of its email? Only for Gmail and
    Google Workspace addresses (hd): another address was confirmed once, when
    the Google account was made, and may belong to someone else by now."""
    email = verified_email(claims)
    return bool(email) and (email.casefold().endswith("@gmail.com") or bool(claims.get("hd")))
