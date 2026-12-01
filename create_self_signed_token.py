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

"""Create a self-signed HPS token for the user identified by an existing token.

The user ID is read from the ``UID`` or ``sub`` claim of the input token. The input token
is decoded without verification. The signing key is the ``hps-default`` key of the HPS
deployment.

Requires the ``ansys-rep-common`` package, which is not a pyhps dependency. The new token
is printed to stdout, so it can be captured in a shell variable.
"""

import argparse

import jwt
from ansys.rep.common.auth.self_signed_token_provider import SelfSignedTokenProvider

TOKEN_LIFETIME_SECONDS = 6000


def create_self_signed_token(token: str, signing_key: str, account: str = "") -> str:
    """Return a self-signed token for the user in ``token``."""
    if not token or not signing_key:
        raise ValueError("Both a token and a signing key are required.")
    payload = jwt.decode(
        token,
        options={
            "verify_signature": False,
            "verify_aud": False,
            "verify_iss": False,
            "verify_exp": False,
        },
    )
    user_id = payload["UID"] if "UID" in payload else payload["sub"]
    provider = SelfSignedTokenProvider({"hps-default": signing_key})
    if account:
        extra = {"account_admin": True, "oid": user_id}
    else:
        extra = {"service_admin": True, "oid": user_id}
    return provider.generate_signed_token(user_id, user_id, account, TOKEN_LIFETIME_SECONDS, extra)


def main() -> None:
    """Print a self-signed token for the user in the ``--token`` argument."""
    parser = argparse.ArgumentParser(description="Create a self-signed HPS token.")
    parser.add_argument("-t", "--token", required=True, help="Existing token for the user.")
    parser.add_argument(
        "-a",
        "--account",
        default="",
        help="Account ID. With an account the token gets account_admin, otherwise service_admin.",
    )
    parser.add_argument(
        "-s", "--signing_key", required=True, help="Signing key for the hps-default key."
    )
    args = parser.parse_args()
    print(create_self_signed_token(args.token, args.signing_key, args.account))


if __name__ == "__main__":
    main()
