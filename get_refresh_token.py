"""One-time helper to generate a Google OAuth2 Refresh Token for GitHub Actions."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/spreadsheets",
]


def _configure_utf8_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _find_client_secret_file(explicit_path: str | None) -> Path | None:
    if explicit_path:
        path = Path(explicit_path)
        if not path.exists():
            raise FileNotFoundError(f"Client secret file not found: {path}")
        return path

    matches = sorted(Path.cwd().glob("client_secret*.json"))
    return matches[0] if matches else None


def _clean_credential_input(raw_value: str) -> str:
    """Strip quotes and any accidental trailing JSON snippet when pasting from JSON."""
    cleaned = raw_value.strip().lstrip('"').lstrip("'")
    for delimiter in ('"', "'", ","):
        if delimiter in cleaned:
            cleaned = cleaned.split(delimiter, 1)[0]
    return cleaned.strip()


def _build_flow(client_secrets_path: Path | None) -> tuple[InstalledAppFlow, str, str]:
    if client_secrets_path:
        print(f"Using client secrets file: {client_secrets_path.name}")
        raw = json.loads(client_secrets_path.read_text(encoding="utf-8"))
        section = raw.get("installed") or raw.get("web") or {}
        client_id = str(section.get("client_id", "")).strip()
        client_secret = str(section.get("client_secret", "")).strip()
        flow = InstalledAppFlow.from_client_secrets_file(
            str(client_secrets_path), scopes=SCOPES
        )
        return flow, client_id, client_secret

    print("No client_secret*.json found in this folder.")
    first_input = input(
        "Enter your Google OAuth Client ID (or paste full client_secret JSON): "
    ).strip()

    if first_input.startswith("{"):
        raw = json.loads(first_input)
        section = raw.get("installed") or raw.get("web") or {}
        client_id = str(section.get("client_id", "")).strip()
        client_secret = str(section.get("client_secret", "")).strip()
    else:
        client_id = _clean_credential_input(first_input)
        client_secret = _clean_credential_input(
            input("Enter your Google OAuth Client Secret: ")
        )

    if not client_id or not client_secret:
        raise ValueError("Both Client ID and Client Secret are required.")

    client_config = {
        "installed": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }
    }
    flow = InstalledAppFlow.from_client_config(client_config, scopes=SCOPES)
    return flow, client_id, client_secret


def main() -> int:
    _configure_utf8_console()
    parser = argparse.ArgumentParser(
        description="Generate a Google OAuth2 refresh token for Scrollx auto-uploader."
    )
    parser.add_argument(
        "--client-secrets",
        help="Path to client_secret_*.json downloaded from Google Cloud Console",
    )
    args = parser.parse_args()

    secrets_path = _find_client_secret_file(args.client_secrets)
    flow, client_id, client_secret = _build_flow(secrets_path)

    print("\nOpening your browser for Google sign-in...")
    print(
        "Tip: Sign in with the Google account that owns your Scrollx YouTube channel, "
        "Drive folder, and Schedule Google Sheet."
    )
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")

    if not creds.refresh_token:
        print(
            "\nError: Google did not return a refresh token. "
            "Visit https://myaccount.google.com/permissions, remove this app, "
            "and run this script again.",
            file=sys.stderr,
        )
        return 1

    print("\n" + "=" * 60)
    print("SUCCESS! Add these 3 secrets in GitHub -> Settings -> Secrets -> Actions:")
    print("=" * 60)
    print(f"GOOGLE_CLIENT_ID     = {client_id}")
    print(f"GOOGLE_CLIENT_SECRET = {client_secret}")
    print(f"GOOGLE_REFRESH_TOKEN = {creds.refresh_token}")
    print("=" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())
