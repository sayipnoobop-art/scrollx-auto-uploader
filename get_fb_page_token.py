"""One-time helper to get a never-expiring Facebook Page Access Token for GitHub Secrets."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import sys
from typing import Any

import requests

DEFAULT_GRAPH_VERSION = "v21.0"
TIMEOUT_SECONDS = 30


def _configure_utf8_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _parse_json_or_raise(resp: requests.Response) -> dict[str, Any]:
    try:
        payload = resp.json()
    except ValueError as exc:
        resp.raise_for_status()
        raise RuntimeError(f"Unexpected non-JSON response: {resp.text[:300]}") from exc

    if not resp.ok or "error" in payload:
        err = payload.get("error", {})
        msg = err.get("message") or resp.text[:300]
        code = err.get("code", resp.status_code)
        raise RuntimeError(f"Meta Graph API error (code={code}): {msg}")
    return payload


def exchange_for_long_lived_user_token(
    app_id: str,
    app_secret: str,
    short_lived_token: str,
    graph_version: str = DEFAULT_GRAPH_VERSION,
) -> str:
    """Exchange a short-lived Graph Explorer User Token for a 60-day User Token."""
    resp = requests.get(
        f"https://graph.facebook.com/{graph_version}/oauth/access_token",
        params={
            "grant_type": "fb_exchange_token",
            "client_id": app_id,
            "client_secret": app_secret,
            "fb_exchange_token": short_lived_token,
        },
        timeout=TIMEOUT_SECONDS,
    )
    data = _parse_json_or_raise(resp)
    token = data.get("access_token", "").strip()
    if not token:
        raise RuntimeError("No access_token returned when exchanging for long-lived user token.")
    return token


def fetch_page_tokens(
    long_lived_user_token: str,
    graph_version: str = DEFAULT_GRAPH_VERSION,
) -> list[dict[str, Any]]:
    """Fetch Page IDs and never-expiring Page Access Tokens via /me/accounts."""
    resp = requests.get(
        f"https://graph.facebook.com/{graph_version}/me/accounts",
        params={
            "fields": "id,name,access_token",
            "access_token": long_lived_user_token,
        },
        timeout=TIMEOUT_SECONDS,
    )
    data = _parse_json_or_raise(resp)
    return list(data.get("data", []))


def describe_token_expiry(
    app_id: str,
    app_secret: str,
    page_token: str,
    graph_version: str = DEFAULT_GRAPH_VERSION,
) -> str:
    """Check token expiry via /debug_token (0 means Never expires)."""
    try:
        resp = requests.get(
            f"https://graph.facebook.com/{graph_version}/debug_token",
            params={
                "input_token": page_token,
                "access_token": f"{app_id}|{app_secret}",
            },
            timeout=TIMEOUT_SECONDS,
        )
        data = _parse_json_or_raise(resp).get("data", {})
        expires_at = int(data.get("expires_at", -1))
        if expires_at == 0:
            return "Never"
        if expires_at > 0:
            dt = datetime.fromtimestamp(expires_at, tz=timezone.utc)
            return dt.strftime("%Y-%m-%d %H:%M UTC")
    except Exception:
        pass
    return "Unknown"


def main() -> int:
    _configure_utf8_console()
    parser = argparse.ArgumentParser(
        description="Get FB_PAGE_ID and never-expiring FB_PAGE_ACCESS_TOKEN for Scrollx."
    )
    parser.add_argument("--app-id", help="Meta App ID")
    parser.add_argument("--app-secret", help="Meta App Secret")
    parser.add_argument("--user-token", help="Short-lived User Access Token from Graph API Explorer")
    parser.add_argument("--graph-version", default=DEFAULT_GRAPH_VERSION)
    args = parser.parse_args()

    app_id = (args.app_id or input("Enter Meta App ID: ")).strip()
    app_secret = (args.app_secret or input("Enter Meta App Secret: ")).strip()
    short_token = (
        args.user_token or input("Enter Short-Lived User Access Token from Graph API Explorer: ")
    ).strip()

    if not app_id or not app_secret or not short_token:
        print("Error: App ID, App Secret, and User Access Token are all required.", file=sys.stderr)
        return 1

    long_user_token = exchange_for_long_lived_user_token(
        app_id, app_secret, short_token, graph_version=args.graph_version
    )
    pages = fetch_page_tokens(long_user_token, graph_version=args.graph_version)

    if not pages:
        print(
            "No Facebook Pages returned by /me/accounts. Make sure you granted "
            "pages_show_list, pages_manage_posts, pages_read_engagement and are an Admin of the Page.",
            file=sys.stderr,
        )
        return 1

    print("\n" + "=" * 65)
    print("SUCCESS! Add FB_PAGE_ID and FB_PAGE_ACCESS_TOKEN in GitHub Secrets:")
    print("=" * 65)
    for page in pages:
        page_id = page.get("id", "")
        page_name = page.get("name", "(Unnamed Page)")
        page_token = page.get("access_token", "")
        expiry = describe_token_expiry(
            app_id, app_secret, page_token, graph_version=args.graph_version
        )
        print(f"Page Name            : {page_name}")
        print(f"FB_PAGE_ID           = {page_id}")
        print(f"FB_PAGE_ACCESS_TOKEN = {page_token}")
        print(f"Token Expires        : {expiry}")
        print("-" * 65)
    return 0


if __name__ == "__main__":
    sys.exit(main())
