"""Prototype bearer-token authentication mapping configured tokens to trusted recruiter identities.

NOT production authentication: static shared secrets, no expiry/rotation, no roles, no MFA/SSO.
The identity comes only from the server-side token map, never from a request body.
"""
import hmac
from dataclasses import dataclass

from talentscout.domain.errors import Unauthenticated


@dataclass(frozen=True)
class Principal:
    recruiter_id: str


class TokenAuthenticator:
    def __init__(self, tokens: dict[str, str]):
        self._tokens = [(t.encode(), identity) for t, identity in tokens.items() if t and identity]

    @property
    def configured(self) -> bool:
        return bool(self._tokens)

    def authenticate(self, authorization: str | None) -> Principal:
        if not authorization or not authorization.lower().startswith("bearer "):
            raise Unauthenticated("missing bearer token", headers={"WWW-Authenticate": "Bearer"})
        presented = authorization[7:].strip().encode()
        match = None
        for token, identity in self._tokens:  # compare against all: no early-exit timing signal
            if hmac.compare_digest(token, presented):
                match = identity
        if match is None:
            raise Unauthenticated("invalid bearer token", headers={"WWW-Authenticate": "Bearer"})
        return Principal(match)
