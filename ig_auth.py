"""One-time Instagram auth: captures the OAuth code on localhost:8765,
exchanges it for a long-lived token, resolves the IG user id and writes .env.

Run:  python ig_auth.py
Then open the printed URL in the browser where Facebook is logged in.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer

import requests
from dotenv import dotenv_values, set_key

ENV_PATH = ".env"
GRAPH = "https://graph.facebook.com/v26.0"


def _env() -> dict:
    return dotenv_values(ENV_PATH)


def exchange(params: dict) -> dict:
    resp = requests.get(f"{GRAPH}/oauth/access_token", params=params, timeout=30)
    data = resp.json()
    if "error" in data:
        raise SystemExit(f"token exchange failed: {data['error']}")
    return data


def main() -> None:
    env = _env()
    app_id = env.get("IG_APP_ID", "")
    app_secret = env.get("IG_APP_SECRET", "")
    config_id = env.get("IG_CONFIG_ID", "")
    redirect = env.get("IG_REDIRECT_URI", "http://localhost:8765/")
    if not (app_id and app_secret and config_id):
        raise SystemExit("set IG_APP_ID, IG_APP_SECRET and IG_CONFIG_ID in .env first")

    code_box: dict[str, str] = {}
    done = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if "code" in query:
                code_box["code"] = query["code"][0]
                done.set()
            body = b"<h2>Done - you can close this tab and return to the terminal.</h2>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):  # silence
            pass

    server = HTTPServer(("127.0.0.1", 8765), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    auth_url = (
        "https://www.facebook.com/dialog/oauth"
        f"?client_id={app_id}&redirect_uri={urllib.parse.quote(redirect, safe='')}"
        f"&response_type=code&config_id={config_id}"
    )
    print("Open this URL in the browser where Facebook is logged in:\n")
    print(auth_url)
    webbrowser.open(auth_url)

    print("\nWaiting for the redirect on http://localhost:8765/ ...")
    if not done.wait(timeout=600):
        raise SystemExit("timed out waiting for the OAuth code")

    short = exchange(
        {
            "client_id": app_id,
            "client_secret": app_secret,
            "redirect_uri": redirect,
            "code": code_box["code"],
        }
    )["access_token"]
    print("got short-lived token")

    long = exchange(
        {
            "grant_type": "fb_exchange_token",
            "client_id": app_id,
            "client_secret": app_secret,
            "fb_exchange_token": short,
        }
    )
    token = long["access_token"]
    with open("ig_token.tmp", "w") as fh:
        fh.write(token)
    print(f"long-lived token ok (expires in {long.get('expires_in')}s)")

    pages = requests.get(
        f"{GRAPH}/me/accounts",
        params={"fields": "id,name,access_token,instagram_business_account", "access_token": token},
        timeout=30,
    ).json()
    # /me/accounts can briefly return empty right after permissions change
    for _ in range(3):
        if pages.get("data"):
            break
        time.sleep(3)
        pages = requests.get(
            f"{GRAPH}/me/accounts",
            params={"fields": "id,name,access_token,instagram_business_account", "access_token": token},
            timeout=30,
        ).json()
    ig_id = page_token = None
    for page in pages.get("data", []):
        ig = page.get("instagram_business_account")
        if ig:
            ig_id, page_token = ig["id"], page["access_token"]
            print(f"page '{page.get('name')}' -> IG user id {ig_id}")
            break
    if not ig_id:
        debug = requests.get(
            f"{GRAPH}/me",
            params={"fields": "id,name", "access_token": token},
            timeout=30,
        ).json()
        perms = requests.get(
            f"{GRAPH}/me/permissions",
            params={"access_token": token},
            timeout=30,
        ).json()
        print("me:", debug)
        print("perms:", json.dumps(perms)[:800])
        raise SystemExit("no Instagram business account found on pages")

    set_key(ENV_PATH, "IG_USER_ID", str(ig_id))
    set_key(ENV_PATH, "IG_ACCESS_TOKEN", page_token or token)
    print("wrote IG_USER_ID and IG_ACCESS_TOKEN to .env")

    check = requests.get(
        f"{GRAPH}/{ig_id}",
        params={"fields": "username", "access_token": page_token or token},
        timeout=30,
    ).json()
    print("verify:", check)


if __name__ == "__main__":
    main()
