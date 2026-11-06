"""Local Google OAuth with the official SDK, imported only for Gmail commands."""
import json
import os
import tempfile
from pathlib import Path

from .gmail import GmailError


SCOPES = ["https://www.googleapis.com/auth/gmail.readonly", "https://www.googleapis.com/auth/gmail.compose"]
TOKEN_URI = "https://oauth2.googleapis.com/token"


def write_private_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise ValueError("Refusing to write through a credential-file symlink")
    fd, temporary = tempfile.mkstemp(prefix=".northstar-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def sdk():
    try:
        from google.auth.transport.requests import AuthorizedSession, Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError:
        raise GmailError("gmail_dependencies_missing: install the optional Gmail dependencies described in GMAIL_DEMO.md") from None
    return AuthorizedSession, Request, Credentials, InstalledAppFlow


def authorize(client_path, token_path):
    _, _, _, InstalledAppFlow = sdk()
    try:
        config = json.loads(Path(client_path).read_text())
        client = config["installed"]
        if client.get("token_uri") != TOKEN_URI or client.get("auth_uri") not in (
            "https://accounts.google.com/o/oauth2/auth", "https://accounts.google.com/o/oauth2/v2/auth"
        ) or not client.get("client_id", "").endswith(".apps.googleusercontent.com"):
            raise GmailError("invalid_google_desktop_client")
        flow = InstalledAppFlow.from_client_config(config, scopes=SCOPES, autogenerate_code_verifier=True)
        credentials = flow.run_local_server(host="127.0.0.1", port=0, timeout_seconds=180,
                                           access_type="offline", prompt="consent", open_browser=True,
                                           success_message="Gmail demo connected. You can close this tab.")
        if not credentials.refresh_token:
            raise GmailError("google_refresh_token_missing")
        write_private_json(token_path, json.loads(credentials.to_json()))
    except GmailError:
        raise
    except Exception:
        raise GmailError("gmail_authorization_failed: check the Desktop client, test-user access, and Gmail API setup") from None


def connect(token_path):
    AuthorizedSession, Request, Credentials, _ = sdk()
    try:
        token = json.loads(Path(token_path).read_text())
        if token.get("token_uri") != TOKEN_URI or not set(SCOPES).issubset(token.get("scopes", [])):
            raise GmailError("gmail_scope_mismatch: run gmail auth again")
        credentials = Credentials.from_authorized_user_info(token)
        if not credentials.valid:
            credentials.refresh(Request())
            write_private_json(token_path, json.loads(credentials.to_json()))
        return GmailHTTP(AuthorizedSession(credentials))
    except GmailError:
        raise
    except Exception:
        raise GmailError("gmail_connection_failed: run gmail auth to reconnect") from None


class GmailHTTP:
    def __init__(self, session):
        self.session = session

    def _request(self, method, path, *, params=None, payload=None):
        try:
            response = self.session.request(method, "https://gmail.googleapis.com/gmail/v1/users/me/" + path,
                                            params=params, json=payload, timeout=30, allow_redirects=False)
            if not 200 <= response.status_code < 300:
                raise GmailError("gmail_http_" + str(response.status_code))
            result = response.json()
            if not isinstance(result, dict):
                raise GmailError("invalid_gmail_response")
            return result
        except GmailError:
            raise
        except Exception:
            raise GmailError("gmail_request_failed") from None

    def profile(self):
        return self._request("GET", "profile")

    def get_message(self, message_id):
        return self._request("GET", "messages/" + message_id, params={"format": "raw"})

    def list_messages(self, query, limit):
        count, page_token = 0, None
        while limit is None or count < limit:
            params = {"q": query, "maxResults": 100 if limit is None else min(100, limit - count)}
            if page_token:
                params["pageToken"] = page_token
            response = self._request("GET", "messages", params=params)
            for message in response.get("messages", []):
                yield message
                count += 1
                if limit is not None and count >= limit:
                    return
            page_token = response.get("nextPageToken")
            if not page_token:
                return

    def create_draft(self, payload):
        return self._request("POST", "drafts", payload=payload)

    def send_message(self, payload):
        return self._request("POST", "messages/send", payload=payload)

    def close(self):
        self.session.close()
