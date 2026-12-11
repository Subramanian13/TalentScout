"""Idempotent execution of mutating operations.

The idempotency record is committed in the same transaction as the operation. A retry with the same
key and fingerprint replays the stored outcome; the same key with a different fingerprint is a 409.
Only successful outcomes are recorded, so a failed (rolled back) request may be retried freely.
"""
from collections.abc import Callable
from dataclasses import dataclass, field

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from talentscout.domain.errors import ValidationFailed
from talentscout.domain.hashing import sha256_hex
from talentscout.persistence.db import Database
from talentscout.persistence.repositories import IdempotencyRepository

MAX_KEY_LENGTH = 200


@dataclass
class RequestContext:
    recruiter_id: str
    correlation_id: str
    idempotency_key: str | None = None
    extra: dict = field(default_factory=dict)


def validate_key(key: str | None) -> str:
    if not key or not (8 <= len(key) <= MAX_KEY_LENGTH) or not key.isprintable():
        raise ValidationFailed("Idempotency-Key header (8-200 printable characters) is required",
                               code="idempotency_key_required")
    return key


def run_idempotent(db: Database, ctx: RequestContext, *, operation: str, target: str,
                   request: dict, handler: Callable[[Session], tuple[int, dict, str | None]]
                   ) -> tuple[int, dict, bool]:
    key = validate_key(ctx.idempotency_key)
    scope = f"{ctx.recruiter_id}|{operation}|{target}"
    fingerprint = sha256_hex({"operation": operation, "target": target, "request": request})
    for attempt in range(2):
        try:
            with db.write() as session:
                repo = IdempotencyRepository(session)
                prior = repo.replay(scope, key, fingerprint)
                if prior is not None:
                    return prior.response_status, prior.response_body, True
                status, body, resource_id = handler(session)
                repo.store(scope, key, fingerprint, status, body, resource_id)
                return status, body, False
        except IntegrityError as exc:  # concurrent first use of the same key (PostgreSQL READ COMMITTED)
            if attempt == 1 or "idempotency" not in str(exc).lower():
                raise
    raise AssertionError("unreachable")
