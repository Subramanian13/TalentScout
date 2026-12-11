"""Structured application errors. Messages are safe to return to clients."""


class AppError(Exception):
    status = 500
    code = "internal_error"

    def __init__(self, message: str, *, details: dict | None = None, code: str | None = None,
                 headers: dict[str, str] | None = None):
        super().__init__(message)
        self.message = message
        self.details = details or {}
        self.headers = headers or {}
        if code:
            self.code = code


class Unauthenticated(AppError):
    status, code = 401, "unauthenticated"


class Forbidden(AppError):
    status, code = 403, "forbidden"


class NotFound(AppError):
    status, code = 404, "not_found"


class ValidationFailed(AppError):
    status, code = 422, "validation_failed"


class InvalidTransition(AppError):
    status, code = 409, "invalid_state_transition"


class ConcurrencyConflict(AppError):
    status, code = 409, "version_conflict"


class IdempotencyConflict(AppError):
    status, code = 409, "idempotency_key_reuse"


class StaleApproval(AppError):
    status, code = 409, "stale_approval"


class ApprovalInvalid(AppError):
    status, code = 403, "approval_invalid"


class Overloaded(AppError):
    status, code = 503, "overloaded"


class PayloadTooLarge(AppError):
    status, code = 413, "payload_too_large"


class StaleCheckpoint(ConcurrencyConflict):
    code = "stale_checkpoint"


class LostLease(Exception):
    """The worker no longer owns the job (lease expired and was reassigned, or job cancelled)."""
