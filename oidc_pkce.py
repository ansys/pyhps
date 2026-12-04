# Copyright (C) 2022 - 2026 ANSYS, Inc. and/or its affiliates.
# SPDX-License-Identifier: MIT
#
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""Log in to HPS through an OIDC provider and print the access token.

Uses the OAuth 2.0 authorization code flow with PKCE. The browser is redirected to a local
HTTP server on a free port, which receives the authorization code. The access token is
printed to stdout. Progress messages go to stderr.

Mostly inspired by:
    - https://www.camiloterevinto.com/post/oauth-pkce-flow-from-python-desktop
    - https://www.stefaanlippens.net/oauth-code-flow-pkce.html
"""

import argparse
import base64
import hashlib
import secrets
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib import parse

import requests
from requests import Request

LOGIN_TIMEOUT_SECONDS = 300
REQUEST_TIMEOUT_SECONDS = 30

SUCCESS_PAGE = """
<html>
    <head>
        <script type="text/javascript">
            window.close();
        </script>
    </head>
    <body>
        <p>Operation successful. You can safely close this window.</p>
    </body>
</html>
"""


class OAuthHttpServer(HTTPServer):
    """Local server that receives the OIDC redirect on a free port."""

    def __init__(self):
        """Bind to a free port on localhost."""
        super().__init__(("localhost", 0), OAuthHttpHandler)
        self.callback_params: dict[str, list[str]] = {}


class OAuthHttpHandler(BaseHTTPRequestHandler):
    """Store the query parameters of the OIDC redirect."""

    def do_GET(self):
        """Handle the OIDC redirect."""
        self.server.callback_params = parse.parse_qs(parse.urlparse(self.path).query)

        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(SUCCESS_PAGE.encode("utf-8"))

    def log_message(self, format, *args):
        """Silence request logging."""
        return


def generate_pkce_pair() -> tuple[str, str]:
    """Return a PKCE code verifier and its S256 code challenge."""
    code_verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    code_challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return code_verifier, code_challenge


def prepare_auth_url(
    config: dict[str, str], redirect_uri: str, code_challenge: str, state: str
) -> str:
    """Return the authorization URL that starts the login."""
    return (
        Request(
            method="GET",
            url=config["auth_url"],
            params={
                "response_type": "code",
                "client_id": config["client_id"],
                "scope": config["scope"],
                "redirect_uri": redirect_uri,
                "state": state,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
            },
        )
        .prepare()
        .url
    )


def _get_json(url: str, description: str) -> dict:
    response = requests.get(url=url, timeout=REQUEST_TIMEOUT_SECONDS)
    if response.status_code != 200:
        raise RuntimeError(f"Failed to get {description} from {url}: {response.text}")
    return response.json()


def get_config(hps_url: str) -> dict[str, str]:
    """Read the OIDC endpoints and client settings from an HPS server."""
    raw_config = _get_json(hps_url.rstrip("/") + "/jms/api/v1", "JMS config")
    auth_base_url = raw_config["services"]["external_auth_url"]
    discovery = _get_json(
        auth_base_url.rstrip("/") + "/.well-known/openid-configuration",
        "OIDC discovery document",
    )
    return {
        "client_id": raw_config["settings"]["spa_client_id"],
        "scope": f"openid offline_access {raw_config['settings']['oidc_required_scope']}",
        "auth_url": discovery["authorization_endpoint"],
        "token_url": discovery["token_endpoint"],
    }


def exchange_code(config: dict[str, str], code: str, redirect_uri: str, code_verifier: str) -> str:
    """Exchange an authorization code for an access token."""
    response = requests.post(
        url=config["token_url"],
        data={
            "code": code,
            "client_id": config["client_id"],
            "grant_type": "authorization_code",
            "scope": config["scope"],
            "redirect_uri": redirect_uri,
            "code_verifier": code_verifier,
        },
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    if response.status_code != 200:
        raise RuntimeError(f"Failed to exchange authorization code: {response.text}")
    return response.json()["access_token"]


def login(config: dict[str, str]) -> str:
    """Log in through the browser and return an access token."""
    code_verifier, code_challenge = generate_pkce_pair()
    state = secrets.token_urlsafe(32)

    with OAuthHttpServer() as httpd:
        httpd.timeout = LOGIN_TIMEOUT_SECONDS
        redirect_uri = f"http://localhost:{httpd.server_port}"
        auth_uri = prepare_auth_url(config, redirect_uri, code_challenge, state)

        print(
            f"Opening browser to log in. If it does not open, visit:\n{auth_uri}", file=sys.stderr
        )
        webbrowser.open_new(auth_uri)
        httpd.handle_request()
        params = httpd.callback_params

    if "error" in params:
        raise RuntimeError(f"Login failed: {params['error'][0]}")
    if params.get("state", [None])[0] != state:
        raise RuntimeError("Login callback state does not match the request.")
    code = params.get("code", [None])[0]
    if not code:
        raise RuntimeError("No authorization code received. Login was cancelled or timed out.")
    return exchange_code(config, code, redirect_uri, code_verifier)


def main() -> None:
    """Log in to HPS and print the access token."""
    parser = argparse.ArgumentParser(description="Log in to HPS and print the access token.")
    parser.add_argument("-u", "--url", default="https://hps.ansys.com/hps", help="HPS base URL.")
    args = parser.parse_args()

    config = get_config(args.url)
    print(login(config))


if __name__ == "__main__":
    main()
