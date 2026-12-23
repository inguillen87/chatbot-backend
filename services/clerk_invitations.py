"""Invite a person by email through the platform's sign-in provider.

The provider sends the message itself, so no mail password lives in Chatboc. The person
accepts with their own password or Google account, and the verified email links them to
the Chatboc account that already carries that email.
"""

from __future__ import annotations

import os

import requests
from flask import current_app

SENT = "sent"
ALREADY_REGISTERED = "already_registered"
UNAVAILABLE = "unavailable"


def _base_url() -> str:
    return str(os.getenv("CLERK_BACKEND_API_URL") or "https://api.clerk.com").rstrip("/")


def login_url() -> str:
    base = str(os.getenv("APP_BASE_URL") or "https://www.chatboc.ar").strip().rstrip("/")
    return base + "/login"


def invite(email: str) -> str:
    from services.clerk_auth_service import _clerk_secret_key, clerk_enabled

    secret = _clerk_secret_key()
    email = str(email or "").strip().lower()
    if not secret or not email or not clerk_enabled():
        return UNAVAILABLE
    headers = {"Authorization": "Bearer " + secret}
    try:
        found = requests.get(_base_url() + "/v1/users", headers=headers, timeout=(3, 8), allow_redirects=False,
                             params={"email_address": email, "limit": 1})
        if found.status_code == 200 and isinstance(found.json(), list) and found.json():
            return ALREADY_REGISTERED
        made = requests.post(_base_url() + "/v1/invitations", headers=headers, timeout=(3, 8), allow_redirects=False,
                             json={"email_address": email, "redirect_url": login_url(), "notify": True,
                                   "ignore_existing": True, "expires_in_days": 7})
        if made.status_code in (200, 201):
            return SENT
        current_app.logger.warning("[clerk_invite] provider answered %s", made.status_code)
    except (requests.RequestException, ValueError):
        current_app.logger.warning("[clerk_invite] provider unreachable")
    return UNAVAILABLE
