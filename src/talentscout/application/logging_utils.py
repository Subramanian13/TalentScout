"""Credential redaction for logs and persisted error text."""
import logging
import re

_PATTERNS = [re.compile(r"sk-[A-Za-z0-9_\-]{8,}"), re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-~+/=]+"),
             re.compile(r"apr_[A-Za-z0-9_\-]{8,}"),
             re.compile(r"(?i)(api[_-]?key|token|password|secret)(\"?\s*[:=]\s*\"?)[^\s\",}]+")]


def redact_text(text: str, extra_secrets: tuple[str, ...] = ()) -> str:
    for secret in extra_secrets:
        if secret:
            text = text.replace(secret, "[REDACTED]")
    text = _PATTERNS[3].sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]", text)
    for pattern in _PATTERNS[:3]:
        text = pattern.sub("[REDACTED]", text)
    return text


class RedactingFilter(logging.Filter):
    def __init__(self, secrets: tuple[str, ...] = ()):
        super().__init__()
        self.secrets = secrets

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact_text(record.getMessage(), self.secrets)
        record.args = ()
        return True


_SECRETS: set[str] = set()
_FACTORY_INSTALLED = False


def _install_record_factory() -> None:
    """Redact at record creation so EVERY logger (children included) is covered.

    A ``logging.Filter`` attached to a parent logger does not see records emitted by its child loggers,
    so filters alone would leave ``talentscout.runner`` etc. unprotected. Tracebacks are pre-rendered
    and redacted too, since exception text can embed a credential.
    """
    global _FACTORY_INSTALLED
    if _FACTORY_INSTALLED:
        return
    previous = logging.getLogRecordFactory()

    def factory(*args, **kwargs):
        record = previous(*args, **kwargs)
        try:
            secrets = tuple(_SECRETS)
            record.msg = redact_text(record.getMessage(), secrets)
            record.args = ()
            if record.exc_info and not record.exc_text:
                import traceback
                record.exc_text = redact_text("".join(traceback.format_exception(*record.exc_info)),
                                              secrets)
        except Exception:  # noqa: BLE001, S110 - logging must never raise
            pass
        return record
    logging.setLogRecordFactory(factory)
    _FACTORY_INSTALLED = True


def install(secrets: tuple[str, ...] = ()) -> None:
    _SECRETS.update(s for s in secrets if s)
    _install_record_factory()
    for name in ("talentscout", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        if not any(isinstance(f, RedactingFilter) for f in logger.filters):
            logger.addFilter(RedactingFilter(secrets))
