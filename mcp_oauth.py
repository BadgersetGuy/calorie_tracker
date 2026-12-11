"""OAuth authorization for ChatGPT browser connections to the household MCP server."""
import hashlib
import hmac
import os
import re
import secrets
import time
from base64 import urlsafe_b64encode
from urllib.parse import urlencode

from flask import abort, jsonify, make_response, redirect, render_template, request
from itsdangerous import BadData, URLSafeSerializer, URLSafeTimedSerializer
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError

SCOPE = "diary"
ACCESS_AGE = 3600
REFRESH_AGE = 30 * 24 * 3600
CODE_AGE = 300
CONSENT_AGE = 600
COOKIE = "__Host-meal_oauth"
VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}")
CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")
CALLBACK = re.compile(r"https://chatgpt\.com/(?:connector_platform_oauth_redirect|connector/oauth/[A-Za-z0-9_-]{1,128})")
PUBLIC_ROUTES = {
    "/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp",
    "/.well-known/oauth-authorization-server", "/mcp/oauth/register", "/mcp/oauth/authorize", "/mcp/oauth/token",
}


def origin():
    return os.getenv("PUBLIC_API_URL", "https://calorie-tracker-billowing-rain-2129.fly.dev").rstrip("/")


def resource():
    return origin() + "/mcp"


def challenge():
    return f'Bearer resource_metadata="{origin()}/.well-known/oauth-protected-resource/mcp", scope="{SCOPE}"'


def serializer(kind, timed=True):
    secret = os.getenv("MOBILE_API_TOKEN", "")
    if len(secret) < 32:
        raise ValueError("OAuth requires a configured household token")
    factory = URLSafeTimedSerializer if timed else URLSafeSerializer
    return factory(secret, salt="everyday-meals-oauth-" + kind, signer_kwargs={"digest_method": hashlib.sha256})


def trusted_access(authorization):
    scheme, _, credential = authorization.partition(" ")
    if scheme.lower() != "bearer" or len(credential) > 2048:
        return False
    try:
        claims = serializer("access").loads(credential, max_age=ACCESS_AGE)
        return claims.get("resource") == resource() and claims.get("scope") == SCOPE
    except (BadData, ValueError):
        return False


def register_mcp_oauth(app, db):
    class Redeemed(db.Model):
        __tablename__ = "mobile_mcp_oauth_redeemed"
        nonce = db.Column(db.String(48), primary_key=True)
        expires_at = db.Column(db.BigInteger, nullable=False, index=True)

    with app.app_context():
        Redeemed.__table__.create(db.engine, checkfirst=True)

    def private(response, status=200):
        response = make_response(response, status) if isinstance(response, str) else make_response(response)
        response.headers.update({
            "Cache-Control": "no-store",
            "Pragma": "no-cache",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'none'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
        })
        return response

    def error(code, status=400):
        response = jsonify(error=code)
        response.status_code = status
        return private(response)

    def ready():
        if len(os.getenv("MOBILE_API_TOKEN", "")) < 32 or not origin().startswith("https://"):
            abort(503)

    def client_redirect(client_id):
        if not isinstance(client_id, str) or len(client_id) > 1024:
            raise ValueError("Invalid OAuth client")
        callback = serializer("client", timed=False).loads(client_id).get("redirect")
        if not isinstance(callback, str) or not CALLBACK.fullmatch(callback):
            raise ValueError("Invalid OAuth client")
        return callback

    def consume(nonce, age):
        now = int(time.time())
        try:
            db.session.execute(delete(Redeemed).where(Redeemed.expires_at < now))
            db.session.add(Redeemed(nonce=nonce, expires_at=now + age))
            db.session.commit()
            return True
        except IntegrityError:
            db.session.rollback()
            return False

    @app.get("/.well-known/oauth-protected-resource")
    @app.get("/.well-known/oauth-protected-resource/mcp")
    def mcp_oauth_resource():
        ready()
        return jsonify(resource=resource(), authorization_servers=[origin()], scopes_supported=[SCOPE],
            bearer_methods_supported=["header"], resource_name="Everyday Meals")

    @app.get("/.well-known/oauth-authorization-server")
    def mcp_oauth_server():
        ready()
        base = origin() + "/mcp/oauth"
        return jsonify(issuer=origin(), authorization_endpoint=base + "/authorize",
            token_endpoint=base + "/token", registration_endpoint=base + "/register",
            response_types_supported=["code"], grant_types_supported=["authorization_code", "refresh_token"],
            token_endpoint_auth_methods_supported=["none"], code_challenge_methods_supported=["S256"],
            scopes_supported=[SCOPE])

    @app.post("/mcp/oauth/register")
    def mcp_oauth_register():
        ready()
        data = request.get_json(silent=True)
        redirects = data.get("redirect_uris") if isinstance(data, dict) else None
        if not isinstance(redirects, list) or len(redirects) != 1 or not isinstance(redirects[0], str) or not CALLBACK.fullmatch(redirects[0]):
            return error("invalid_redirect_uri")
        if data.get("token_endpoint_auth_method", "none") != "none":
            return error("invalid_client_metadata")
        client_id = serializer("client", timed=False).dumps(dict(redirect=redirects[0]))
        response = jsonify(client_id=client_id, redirect_uris=redirects, token_endpoint_auth_method="none",
            grant_types=["authorization_code", "refresh_token"], response_types=["code"], scope=SCOPE)
        response.status_code = 201
        return private(response)

    def consent_page(proof, callback=None, problem="", status=200):
        response = private(render_template("mcp_authorize.html", proof=proof, problem=problem), status)
        if callback and CALLBACK.fullmatch(callback):
            # Chromium checks the 303 destination against the original form policy.
            response.headers["Content-Security-Policy"] = response.headers["Content-Security-Policy"].replace(
                "form-action 'self'", "form-action 'self' " + callback)
        return response

    def stale_consent():
        return consent_page(None, problem="This connection request has ended. Return to ChatGPT and choose Connect again.", status=400)

    @app.route("/mcp/oauth/authorize", methods=["GET", "POST"])
    def mcp_oauth_authorize():
        ready()
        if request.method == "GET":
            args = request.args
            try:
                callback = client_redirect(args.get("client_id", ""))
            except (BadData, ValueError):
                return error("invalid_client")
            if callback != args.get("redirect_uri"):
                return error("invalid_request")
            if (args.get("response_type") != "code" or args.get("code_challenge_method") != "S256"
                    or not CHALLENGE.fullmatch(args.get("code_challenge", "")) or args.get("resource", resource()) != resource()):
                return error("invalid_request")
            if args.get("scope", SCOPE) not in ("", SCOPE):
                return error("invalid_scope")
            state = args.get("state", "")
            if len(state) > 1024:
                return error("invalid_request")
            nonce = secrets.token_urlsafe(24)
            proof = serializer("consent").dumps(dict(nonce=nonce, state=state, redirect_uri=callback,
                client_id=args["client_id"], code_challenge=args["code_challenge"], resource=resource()))
            response = consent_page(proof, callback)
            response.set_cookie(COOKIE, nonce, max_age=CONSENT_AGE, path="/", secure=True, httponly=True, samesite="Strict")
            return response

        if request.mimetype != "application/x-www-form-urlencoded" or (request.content_length or 0) > 8192:
            return error("invalid_request")
        proof = request.form.get("proof", "")
        try:
            pending = serializer("consent").loads(proof, max_age=CONSENT_AGE)
        except BadData:
            return stale_consent()
        if not hmac.compare_digest(pending["nonce"], request.cookies.get(COOKIE, "")) or pending["resource"] != resource():
            return stale_consent()
        code = request.form.get("household_token", "")
        if request.form.get("decision") == "deny":
            result = dict(error="access_denied")
        elif hmac.compare_digest(code.encode("utf-8"), os.environ["MOBILE_API_TOKEN"].encode("utf-8")):
            # One approval per consent form. The issued code has a separate replay check.
            if not consume(pending.pop("nonce"), CONSENT_AGE):
                return stale_consent()
            pending["nonce"] = secrets.token_urlsafe(24)
            result = dict(code=serializer("code").dumps(pending))
        else:
            return consent_page(proof, pending["redirect_uri"], "That household code didn't match.", 401)
        if pending["state"]:
            result["state"] = pending["state"]
        response = private(redirect(pending["redirect_uri"] + "?" + urlencode(result), code=303))
        response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="Strict")
        return response

    @app.post("/mcp/oauth/token")
    def mcp_oauth_token():
        ready()
        if request.mimetype != "application/x-www-form-urlencoded" or (request.content_length or 0) > 8192:
            return error("invalid_request")
        form = request.form
        client_id = form.get("client_id")
        try:
            callback = client_redirect(client_id)
        except (BadData, ValueError):
            return error("invalid_client", 401)
        if form.get("resource", resource()) != resource():
            return error("invalid_target")
        grant_type = form.get("grant_type")
        try:
            if grant_type == "authorization_code":
                age = CODE_AGE
                claims = serializer("code").loads(form.get("code", ""), max_age=age)
                verifier = form.get("code_verifier", "")
                if not VERIFIER.fullmatch(verifier) or form.get("redirect_uri") != callback:
                    return error("invalid_grant")
                digest = urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
                if not hmac.compare_digest(digest, claims["code_challenge"]):
                    return error("invalid_grant")
            elif grant_type == "refresh_token":
                age = REFRESH_AGE
                claims = serializer("refresh").loads(form.get("refresh_token", ""), max_age=age)
                if form.get("scope", SCOPE) not in ("", SCOPE):
                    return error("invalid_scope")
            else:
                return error("unsupported_grant_type")
        except BadData:
            return error("invalid_grant")
        if claims["client_id"] != client_id or claims["resource"] != resource() or not consume(claims["nonce"], age):
            return error("invalid_grant")
        grant = dict(client_id=client_id, scope=SCOPE, resource=resource(), nonce=secrets.token_urlsafe(24))
        return private(jsonify(token_type="Bearer", expires_in=ACCESS_AGE, scope=SCOPE,
            access_token=serializer("access").dumps(grant), refresh_token=serializer("refresh").dumps(grant)))
