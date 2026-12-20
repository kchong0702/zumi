import base64
import hashlib
import html
import http.cookiejar
import json
import os
import re
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = os.environ.get("KEYCLOAK_URL", "http://localhost:8180")
REALM = "zumi"
TOKEN_URL = f"{BASE}/realms/{REALM}/protocol/openid-connect/token"
REDIRECT_URI = "http://127.0.0.1:53682/callback"
EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"
ACCESS_TOKEN = "urn:ietf:params:oauth:token-type:access_token"
SECRETS = {
    "zumi-channel": os.environ.get(
        "KEYCLOAK_CHANNEL_CLIENT_SECRET", "dev-zumi-channel-secret"
    ),
    "zumi-harness": os.environ.get(
        "KEYCLOAK_HARNESS_CLIENT_SECRET", "dev-zumi-harness-secret"
    ),
    "zumi-api": os.environ.get("KEYCLOAK_API_CLIENT_SECRET", "dev-zumi-api-secret"),
    "zumi-app": os.environ.get("KEYCLOAK_APP_CLIENT_SECRET", "dev-zumi-app-secret"),
}


class _StopAtRedirectUri(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        """Follows redirects until the one back to the app's redirect URI"""
        if newurl.startswith(REDIRECT_URI):
            raise _Redirected(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _Redirected(Exception):
    pass


class _LocalhostCookies(http.cookiejar.DefaultCookiePolicy):
    def return_ok_secure(self, cookie, request):
        """Sends Secure cookies over plain-HTTP localhost, as browsers do"""
        return True


def _post(url, form, client=None, token=None, body=None):
    """POSTs a form or JSON, as a client or with a bearer token, and returns the JSON reply"""
    headers = {}
    if client:
        credentials = base64.b64encode(f"{client}:{SECRETS[client]}".encode()).decode()
        headers["Authorization"] = f"Basic {credentials}"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    else:
        data = urllib.parse.urlencode(form, doseq=True).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    with urllib.request.urlopen(urllib.request.Request(url, data, headers)) as reply:
        text = reply.read().decode()
        return json.loads(text) if text else None


def _claims(token):
    """The claims of a JWT, without checking its signature"""
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def _admin_token():
    """A token for the master realm's admin, from the bootstrap credentials"""
    return _post(
        f"{BASE}/realms/master/protocol/openid-connect/token",
        {
            "grant_type": "password",
            "client_id": "admin-cli",
            "username": os.environ.get("KEYCLOAK_ADMIN_USERNAME", "admin"),
            "password": os.environ.get("KEYCLOAK_ADMIN_PASSWORD", "admin"),
        },
    )["access_token"]


def _sign_in(email, password):
    """Signs in through the zumi-app login page with PKCE, redeems the code as zumi-app with its
    secret, as the Zumi API does, and returns the tokens"""
    verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(
            http.cookiejar.CookieJar(_LocalhostCookies())
        ),
        _StopAtRedirectUri,
    )
    query = urllib.parse.urlencode(
        {
            "client_id": "zumi-app",
            "response_type": "code",
            "redirect_uri": REDIRECT_URI,
            "scope": "openid offline_access app search browse",
            "state": secrets.token_urlsafe(16),
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    page = (
        opener.open(f"{BASE}/realms/{REALM}/protocol/openid-connect/auth?{query}")
        .read()
        .decode()
    )
    form = re.search(
        r'"loginAction":\s*"([^"]+)"|id="kc-form-login"[^>]*action="([^"]+)"',
        page,
        re.DOTALL,
    )
    action = html.unescape(form.group(1) or form.group(2))
    try:
        opener.open(
            action,
            urllib.parse.urlencode({"username": email, "password": password}).encode(),
        )
    except _Redirected as redirected:
        code = urllib.parse.parse_qs(urllib.parse.urlparse(str(redirected)).query)[
            "code"
        ][0]
    else:
        raise SystemExit("sign-in did not redirect back to the app")
    return _post(
        TOKEN_URL,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "code_verifier": verifier,
        },
        client="zumi-app",
    )


def _refresh(offline_token, scope):
    """Refreshes the offline token as zumi-app, narrowed to scope, and returns the access token"""
    return _post(
        TOKEN_URL,
        {"grant_type": "refresh_token", "refresh_token": offline_token, "scope": scope},
        client="zumi-app",
    )["access_token"]


def _refused(call):
    """Runs call and returns the HTTP status and OAuth error it was refused with"""
    try:
        call()
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or "{}").get("error")
    return 200, None


def _exchange(client, subject_token, audience):
    """Exchanges subject_token, as client, for an access token aimed at audience"""
    return _post(
        TOKEN_URL,
        {
            "grant_type": EXCHANGE,
            "subject_token": subject_token,
            "subject_token_type": ACCESS_TOKEN,
            "requested_token_type": ACCESS_TOKEN,
            "audience": audience,
        },
        client=client,
    )["access_token"]


def _show(label, token):
    """Prints the claims a service checks"""
    claims = _claims(token)
    picked = {
        key: claims.get(key)
        for key in ("iss", "aud", "azp", "sub", "email", "zoneinfo", "locale")
    }
    picked["country"] = (claims.get("address") or {}).get("country")
    print(f"{label}: {json.dumps(picked)}")
    return claims


def main():
    """Checks sign-in, offline refreshes, the token exchanges and client credentials against a
    running Keycloak"""
    admin = _admin_token()
    email, password = (
        f"verify-{secrets.token_hex(4)}@zumi.test",
        secrets.token_urlsafe(18),
    )
    users = f"{BASE}/admin/realms/{REALM}/users"
    _post(
        users,
        None,
        token=admin,
        body={
            "username": email,
            "email": email,
            "emailVerified": True,
            "enabled": True,
            "firstName": "Verify",
            "lastName": "User",
            "attributes": {
                "zoneinfo": ["Asia/Kuala_Lumpur"],
                "country": ["MY"],
                "locale": ["en"],
            },
            "credentials": [
                {"type": "password", "value": password, "temporary": False}
            ],
        },
    )
    request = urllib.request.Request(
        f"{users}?email={urllib.parse.quote(email)}&exact=true",
        headers={"Authorization": f"Bearer {admin}"},
    )
    user_id = json.load(urllib.request.urlopen(request))[0]["id"]
    failures = []
    try:
        offline_token = _sign_in(email, password)["refresh_token"]
        app_token = _refresh(offline_token, "openid app")
        app = _show("app token", app_token)
        run_token = _refresh(offline_token, "openid search")
        run = _show("run token", run_token)
        harness_service = _show(
            "harness service account",
            _post(
                TOKEN_URL, {"grant_type": "client_credentials"}, client="zumi-harness"
            )["access_token"],
        )
        harness = _show(
            "channel → harness", _exchange("zumi-channel", app_token, "zumi-harness")
        )
        api_harness = _show(
            "api → harness", _exchange("zumi-api", app_token, "zumi-harness")
        )
        connectors = _show(
            "harness → connectors",
            _exchange(
                "zumi-harness",
                _exchange("zumi-channel", app_token, "zumi-harness"),
                "zumi-connectors",
            ),
        )
        harness_api = _show(
            "harness → api",
            _exchange(
                "zumi-harness",
                _exchange("zumi-channel", app_token, "zumi-harness"),
                "zumi-api",
            ),
        )
        service = _show(
            "channel service account",
            _post(
                TOKEN_URL, {"grant_type": "client_credentials"}, client="zumi-channel"
            )["access_token"],
        )
        checks = {
            "app token is for the channel service and the Zumi API, not the hub": set(
                app["aud"]
            )
            == {"zumi-channel", "zumi-api"},
            "run token: aud zumi-hub, scope search but not browse, same user": (
                run["aud"],
                "search" in run["scope"].split(),
                "browse" in run["scope"].split(),
                run["sub"],
            )
            == ("zumi-hub", True, False, app["sub"]),
            "harness service account token is for the Zumi API": "zumi-api"
            in harness_service["aud"]
            and harness_service.get("client_id") == "zumi-harness",
            "a refresh asking a scope zumi-app lacks is invalid_scope": _refused(
                lambda: _refresh(offline_token, "openid phone")
            )
            == (400, "invalid_scope"),
            "the channel service cannot exchange a run token": _refused(
                lambda: _exchange("zumi-channel", run_token, "zumi-harness")
            )[0]
            != 200,
            "app token carries zoneinfo, locale and country": (
                app.get("zoneinfo"),
                app.get("locale"),
                (app.get("address") or {}).get("country"),
            )
            == ("Asia/Kuala_Lumpur", "en", "MY"),
            "harness token: aud zumi-harness, azp zumi-channel, same user": (
                harness["aud"],
                harness["azp"],
                harness["sub"],
            )
            == ("zumi-harness", "zumi-channel", app["sub"]),
            "API harness token: aud zumi-harness, azp zumi-api, same user": (
                api_harness["aud"],
                api_harness["azp"],
                api_harness["sub"],
            )
            == ("zumi-harness", "zumi-api", app["sub"]),
            "connectors token: aud zumi-connectors, azp zumi-harness, same user": (
                connectors["aud"],
                connectors["azp"],
                connectors["sub"],
            )
            == ("zumi-connectors", "zumi-harness", app["sub"]),
            "harness API token: aud zumi-api, azp zumi-harness, same user, no client_id": (
                harness_api["aud"],
                harness_api["azp"],
                harness_api["sub"],
                harness_api.get("client_id"),
            )
            == ("zumi-api", "zumi-harness", app["sub"], None),
            "service account token has no user email": service.get("email") is None,
        }
        for client in ("zumi-channel", "zumi-api"):
            check = f"{client} cannot get a connectors token"
            try:
                _exchange(client, app_token, "zumi-connectors")
                checks[check] = False
            except urllib.error.HTTPError as error:
                print(
                    f"{client} → connectors refused: {error.code} {json.loads(error.read()).get('error_description')}"
                )
                checks[check] = error.code == 400
        user = f"{users}/{user_id}"
        profile = json.load(
            urllib.request.urlopen(
                urllib.request.Request(
                    user, headers={"Authorization": f"Bearer {admin}"}
                )
            )
        )
        urllib.request.urlopen(
            urllib.request.Request(
                user,
                json.dumps({**profile, "enabled": False}).encode(),
                {
                    "Authorization": f"Bearer {admin}",
                    "Content-Type": "application/json",
                },
                method="PUT",
            )
        )
        checks["a disabled user's offline token is invalid_grant"] = _refused(
            lambda: _refresh(offline_token, "openid search")
        ) == (400, "invalid_grant")
        for name, passed in checks.items():
            print(f"{'PASS' if passed else 'FAIL'} {name}")
            if not passed:
                failures.append(name)
    finally:
        urllib.request.urlopen(
            urllib.request.Request(
                f"{users}/{user_id}",
                method="DELETE",
                headers={"Authorization": f"Bearer {admin}"},
            )
        )
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
