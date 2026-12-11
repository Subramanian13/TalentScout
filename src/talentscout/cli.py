"""Operator commands: ``check-config``, ``check-provider``, ``maintenance``.

    python -m talentscout.cli check-config [--require-live]
    python -m talentscout.cli check-provider
    python -m talentscout.cli maintenance [--apply]

Credentials are read only from TalentScout's own ``.env`` and the process environment. They are never
printed: reports contain presence, the *source* (``.env`` vs process environment), host and length
class only. Nothing here reads another project's files.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from urllib.parse import urlparse

from talentscout.application.settings import ROOT, AppSettings

ENV_FILE = ROOT / ".env"


def _env_file_keys() -> set[str]:
    keys: set[str] = set()
    if ENV_FILE.is_file():
        for line in ENV_FILE.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                keys.add(line.split("=", 1)[0].strip())
    return keys


def credential_source(name: str) -> str:
    """Where a setting comes from, without revealing its value."""
    in_env = bool(os.environ.get(name))
    in_file = name in _env_file_keys()
    if in_env and in_file:
        return "process-environment (overrides .env)"
    return "process-environment" if in_env else (".env" if in_file else "unset")


def validate_config(require_live: bool = False) -> dict:
    """Validate configuration. Returns a report; ``ok`` is False when something is unusable."""
    from talentscout.config import Settings
    problems: list[str] = []
    warnings: list[str] = []
    live = Settings(_env_file=ENV_FILE)
    key = live.llm_api_key.get_secret_value()
    host = urlparse(live.llm_base_url).hostname or ""
    configured = bool(key) and live.llm_model != "unset" and "example.invalid" not in live.llm_base_url
    if not key:
        (problems if require_live else warnings).append("LLM_API_KEY is not set (live model unavailable)")
    elif key != key.strip() or any(c.isspace() for c in key):
        problems.append("LLM_API_KEY contains whitespace")
    elif len(key) < 20:
        problems.append("LLM_API_KEY looks too short to be a valid key")
    if live.llm_model in {"unset", "replace-me", ""}:
        (problems if require_live else warnings).append("LLM_MODEL is not set")
    if "example.invalid" in live.llm_base_url:
        (problems if require_live else warnings).append("LLM_BASE_URL is the placeholder value")
    elif not live.llm_base_url.startswith("https://") and host not in {"localhost", "127.0.0.1"}:
        problems.append("LLM_BASE_URL must use https:// (plain http is allowed only for localhost)")
    if not 1 <= live.llm_max_concurrent <= 64:
        problems.append("LLM_MAX_CONCURRENT must be between 1 and 64")
    app = AppSettings()
    tokens = app.recruiter_tokens
    if not tokens:
        warnings.append("TALENTSCOUT_RECRUITER_TOKENS is empty: every authenticated request is refused")
    weak = [t for t in tokens if len(t) < 16]
    if weak:
        problems.append(f"{len(weak)} recruiter token(s) shorter than 16 characters")
    if app.database_url.startswith("sqlite"):
        warnings.append("SQLite is single-writer; use PostgreSQL for concurrent multi-process deployments")
    return {"ok": not problems, "live_model_configured": configured, "problems": problems,
            "warnings": warnings,
            "provider": {"base_url_host": host or None, "model": live.llm_model,
                         "api_key_present": bool(key), "api_key_source": credential_source("LLM_API_KEY"),
                         "base_url_source": credential_source("LLM_BASE_URL"),
                         "model_source": credential_source("LLM_MODEL"),
                         "timeout_seconds": live.llm_timeout_seconds,
                         "max_concurrent": live.llm_max_concurrent},
            "app": {"database_backend": app.database_url.split(":", 1)[0],
                    "recruiter_tokens_configured": len(tokens), "worker_count": app.worker_count,
                    "max_pending_jobs": app.max_pending_jobs, "reuse_resources": app.reuse_resources}}


async def check_provider() -> dict:
    """Profile-free connectivity check: one fixed prompt, no candidate or recruiter data."""
    from talentscout.config import Settings
    from talentscout.domain.ports import PermanentPortError, RetryablePortError
    from talentscout.infrastructure.models.openai_compatible import (
        ModelAuthError,
        OpenAICompatibleProvider,
    )
    settings = Settings(_env_file=ENV_FILE)
    try:
        provider = OpenAICompatibleProvider(settings)
    except ValueError:
        return {"connected": False, "error": "not_configured",
                "detail": "set LLM_BASE_URL, LLM_MODEL and LLM_API_KEY in TalentScout's own .env"}
    try:
        payload, usage = await provider.complete_json(
            [{"role": "system", "content": "Return a small JSON object with status set to ok."},
             {"role": "user", "content": "Connectivity check. Return JSON."}],
            max_output_tokens=300, timeout=20)
        return {"connected": payload.get("status") == "ok", "model": provider.model_id,
                "input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens,
                "estimated_cost_usd": usage.estimated_cost_usd, "latency_ms": round(usage.elapsed_ms, 1),
                "attempts": usage.attempts}
    except ModelAuthError:
        return {"connected": False, "error": "authentication_failed",
                "detail": "the provider rejected the configured credentials"}
    except RetryablePortError as exc:
        return {"connected": False, "error": "provider_unavailable", "detail": type(exc).__name__}
    except PermanentPortError as exc:
        return {"connected": False, "error": "request_rejected", "detail": type(exc).__name__}
    finally:
        await provider.close()


def run_maintenance(apply: bool) -> dict:
    from talentscout.application.maintenance import MaintenanceService
    from talentscout.persistence.db import Database, schema_is_current, upgrade_to_head
    settings = AppSettings()
    db = Database(settings.database_url)
    try:
        if not schema_is_current(db):
            upgrade_to_head(db.url)
        return MaintenanceService(db, settings).run(apply=apply)
    finally:
        db.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="talentscout.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    cfg = sub.add_parser("check-config", help="validate environment configuration (never prints secrets)")
    cfg.add_argument("--require-live", action="store_true")
    sub.add_parser("check-provider", help="profile-free provider connectivity check (one tiny request)")
    maint = sub.add_parser("maintenance", help="retention sweep; DRY-RUN unless --apply")
    maint.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "check-config":
        report = validate_config(args.require_live)
        print(json.dumps(report, indent=2))
        return 0 if report["ok"] else 2
    if args.command == "check-provider":
        report = asyncio.run(check_provider())
        print(json.dumps(report, indent=2))
        return 0 if report.get("connected") else 3
    report = run_maintenance(args.apply)
    print(json.dumps(report, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
