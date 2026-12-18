"""Who calls: a member by their ID token, or the coordinator by its secret.

The member's ID token is checked as biochef-coordinator's auth.py checks it: against
the issuer's published keys, for the editor, still valid, from the editor's login
(its nonce), and never an access token. The member is named by issuer#sub, because
a sub is unique only within one issuer.

A binding token is the ID token that ties a person's keys to them: its nonce is the
hash of those keys. The registry checks it when a draft or a join request arrives,
so nobody files keys in another person's name. Nodes check it again on their own.
"""

import hmac
import http.client
import json
import logging
import re
import threading
import urllib.request
from dataclasses import dataclass
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from studies.documents import member_keys_nonce

ALGORITHMS = ["RS256", "RS384", "RS512", "ES256", "ES384", "ES512", "PS256", "PS384", "PS512"]
TIMEOUT_S = 10
LEEWAY_S = 30
ACCESS_TOKEN_TYPES = {"at+jwt", "application/at+jwt"}
LOGIN_NONCE = re.compile(r"biochef\.login\.[A-Za-z0-9_-]{43}")
UNREACHABLE = (OSError, ValueError, http.client.HTTPException)

logger = logging.getLogger(__name__)

bearer = HTTPBearer(
    auto_error=False,
    scheme_name="IdToken",
    description="The member's ID token from the editor's login. Never an access token.",
)
coordinator_bearer = HTTPBearer(auto_error=False, scheme_name="CoordinatorSecret")


class Unauthenticated(HTTPException):
    def __init__(self, detail: str) -> None:
        super().__init__(401, detail, headers={"WWW-Authenticate": "Bearer"})


class ProviderUnreachable(HTTPException):
    def __init__(self, issuer: str, failure: Exception) -> None:
        logger.warning("Cannot check ID tokens from %s: %r", issuer, failure)
        super().__init__(503, "The identity provider cannot be reached.")


class BindingError(ValueError):
    """A binding token that does not tie these keys to the caller."""


@dataclass(frozen=True)
class Caller:
    issuer: str
    sub: str

    @property
    def person(self) -> str:
        return f"{self.issuer}#{self.sub}"


class Issuers:
    """The trusted issuers' signing keys, found through their discovery documents."""

    def __init__(self, issuers: list[str], audience: str):
        self.issuers = list(issuers)
        self.audience = audience
        self._clients: dict[str, jwt.PyJWKClient] = {}
        self._lock = threading.Lock()

    def _client(self, issuer: str) -> jwt.PyJWKClient:
        with self._lock:
            if issuer in self._clients:
                return self._clients[issuer]
        url = issuer.rstrip("/") + "/.well-known/openid-configuration"
        with urllib.request.urlopen(url, timeout=TIMEOUT_S) as response:
            discovery = json.load(response)
        if not isinstance(discovery, dict):
            raise ValueError(f"the discovery document at {url} is not a JSON object")
        # OpenID Connect Discovery 1.0, section 4.3.
        if discovery.get("issuer") != issuer:
            raise ValueError(f"the discovery document at {url} names another issuer")
        if not isinstance(discovery.get("jwks_uri"), str):
            raise ValueError(f"the discovery document at {url} names no jwks_uri")
        client = jwt.PyJWKClient(discovery["jwks_uri"], timeout=TIMEOUT_S)
        with self._lock:
            self._clients[issuer] = client
        return client

    def _key(self, token: str, issuer: str):
        try:
            client = self._client(issuer)
            client.get_signing_keys()
        except (*UNREACHABLE, jwt.PyJWTError) as failure:
            raise ProviderUnreachable(issuer, failure) from None
        try:
            return client.get_signing_key_from_jwt(token)
        except (*UNREACHABLE, jwt.PyJWKClientConnectionError, jwt.PyJWKSetError) as failure:
            raise ProviderUnreachable(issuer, failure) from None
        except jwt.PyJWTError:
            return None

    def _claims(self, token: str, *, check_expiry: bool) -> dict:
        """The token's claims once it is an ID token the editor got from a trusted issuer.

        Raises Unauthenticated, with what is wrong in its detail."""
        try:
            header = jwt.get_unverified_header(token)
            unverified = jwt.decode(token, options={"verify_signature": False})
        except jwt.InvalidTokenError:
            raise Unauthenticated("Not a JWT.") from None
        if str(header.get("typ", "")).lower() in ACCESS_TOKEN_TYPES or "scope" in unverified:
            raise Unauthenticated("An access token, not an ID token.")
        issuer = unverified.get("iss")
        if issuer not in self.issuers:
            raise Unauthenticated("Not from an issuer this registry trusts.")
        key = self._key(token, issuer)
        if key is None:
            raise Unauthenticated("Signed with no key the issuer publishes.")
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=ALGORITHMS,
                audience=self.audience,
                issuer=issuer,
                leeway=LEEWAY_S,
                options={"require": ["iss", "sub", "aud", "iat"] + (["exp"] if check_expiry else []),
                         "verify_exp": check_expiry},
            )
        except jwt.PyJWTError as failure:
            raise Unauthenticated(f"{failure}.") from None
        # OpenID Connect Core 1.0, section 3.1.3.7, steps 4 and 5.
        several = isinstance(claims["aud"], list) and len(claims["aud"]) > 1
        if ("azp" in claims or several) and claims.get("azp") != self.audience:
            raise Unauthenticated("Not issued to the editor: no azp, or another client.")
        return claims

    def member(self, token: str) -> Caller:
        """The member an ID token from the editor's login names."""
        claims = self._claims(token, check_expiry=True)
        nonce = claims.get("nonce")
        if not isinstance(nonce, str) or not LOGIN_NONCE.fullmatch(nonce):
            raise Unauthenticated("Not from the editor's login: no login nonce.")
        return Caller(claims["iss"], claims["sub"])

    def check_binding(self, keys: dict, caller: Caller) -> None:
        """That keys' binding token ties these keys to the caller.

        Its expiry is not checked: a binding token stays valid while its issuer still
        publishes the key that signed it (docs/identity.md in biochef-infra)."""
        try:
            claims = self._claims(keys["binding_token"], check_expiry=False)
        except Unauthenticated as failure:
            raise BindingError(f"binding_token: {failure.detail}") from None
        if claims.get("nonce") != member_keys_nonce(keys["signing_key"], keys["result_key"]):
            raise BindingError("binding_token: its nonce is not the hash of these keys")
        if claims["sub"] != keys["ls_aai_id"]:
            raise BindingError("binding_token: about another person than ls_aai_id")
        if Caller(claims["iss"], claims["sub"]) != caller:
            raise BindingError("binding_token: about another person than the one calling")


def current_member(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Caller:
    """A plain def, so FastAPI runs it in a thread: fetching the issuer's keys blocks."""
    if credentials is None:
        raise Unauthenticated("No ID token.")
    return request.app.state.issuers.member(credentials.credentials)


def the_coordinator(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(coordinator_bearer)],
) -> None:
    secret = request.app.state.coordinator_secret
    if credentials is None or not hmac.compare_digest(
        credentials.credentials.encode(), secret.encode()
    ):
        raise Unauthenticated("Only the coordinator calls this API.")


CurrentMember = Annotated[Caller, Depends(current_member)]
Coordinator = Depends(the_coordinator)
