"""FastAPI application factory, error handling, middleware and routes (/api/v1)."""

import logging
import re
import threading
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, FastAPI, Header, Path, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError, OperationalError

from talentscout.api import schemas as sc
from talentscout.application import agent_factory as af
from talentscout.application.approvals import ApprovalService, ProposalService, ShortlistSaveService
from talentscout.application.auth import Principal, TokenAuthenticator
from talentscout.application.executions import ExecutionService
from talentscout.application.executor import LocalExecutor
from talentscout.application.idempotency import RequestContext
from talentscout.application.logging_utils import install as install_log_redaction
from talentscout.application.profiles import ProfileVersionProvider
from talentscout.application.queries import QueryService
from talentscout.application.runner import JobRunner
from talentscout.application.sessions import SessionService
from talentscout.application.settings import AppSettings
from talentscout.domain.errors import AppError, PayloadTooLarge
from talentscout.persistence.db import Database, schema_is_current, upgrade_to_head

log = logging.getLogger("talentscout.api")
CORRELATION_RE = re.compile(r"^[A-Za-z0-9._\-]{8,64}$")
SessionId = Annotated[str, Path(pattern=sc.ID_PATTERN, description="Session identifier")]
ProposalId = Annotated[str, Path(pattern=sc.ID_PATTERN)]
ExecutionId = Annotated[str, Path(pattern=sc.ID_PATTERN)]
ChangeId = Annotated[str, Path(pattern=sc.ID_PATTERN)]
ERRORS = {401: {"model": sc.ErrorResponse}, 404: {"model": sc.ErrorResponse},
          409: {"model": sc.ErrorResponse}, 422: {"model": sc.ErrorResponse},
          503: {"model": sc.ErrorResponse}}


@dataclass
class Container:
    settings: AppSettings
    db: Database
    auth: TokenAuthenticator
    sessions: SessionService
    executions: ExecutionService
    proposals: ProposalService
    approvals: ApprovalService
    saver: ShortlistSaveService
    queries: QueryService
    executor: LocalExecutor | None
    resources: object | None = None
    gateway: object | None = None

    def queue_stats(self) -> dict:
        from sqlalchemy import func, select

        from talentscout.persistence import models as m
        with self.db.read() as s:
            rows = s.execute(select(m.ExecutionJob.status, func.count())
                             .group_by(m.ExecutionJob.status)).all()
        return {"jobs_by_status": {status: count for status, count in rows},
                "max_pending_jobs": self.settings.max_pending_jobs,
                "worker_count": self.settings.worker_count}


class BodyLimit:
    """Pure-ASGI request size limit; counts streamed bytes too (no trusting Content-Length)."""

    def __init__(self, app, limit: int):
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        declared = headers.get(b"content-length")
        if declared and declared.isdigit() and int(declared) > self.limit:
            return await self._reject(scope, receive, send)
        seen = 0

        async def limited():
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > self.limit:
                    raise PayloadTooLarge("request body too large")
            return message
        try:
            await self.app(scope, limited, send)
        except PayloadTooLarge:
            await self._reject(scope, receive, send)

    async def _reject(self, scope, receive, send):
        response = JSONResponse({"error": {"code": "payload_too_large", "details": {},
                                           "message": f"request body exceeds {self.limit} bytes",
                                           "correlation_id": None}}, status_code=413)
        await response(scope, receive, send)


def create_app(settings: AppSettings | None = None, *, agent_factory=None, mcp_factory=None,
               live_available=None) -> FastAPI:
    settings = settings or AppSettings()
    install_log_redaction(tuple(settings.recruiter_tokens))
    db = Database(settings.database_url)
    if not schema_is_current(db):
        upgrade_to_head(db.url)
    gateway = None
    if mcp_factory is None:
        gateway = af.PersistenceGateway(settings)  # long-lived persistence MCP, replaced on failure
    saver = ShortlistSaveService(db, settings, mcp_factory or af.make_save_client_factory(settings),
                                 gateway=gateway)
    session_service = SessionService(db, settings)
    live = live_available or af.live_available
    factory = agent_factory or af.make_default_factory(settings)
    runner = JobRunner(db, settings, factory)
    resources = (factory.build_resources()
                 if settings.reuse_resources and hasattr(factory, "build_resources") else None)
    executor = (LocalExecutor(db, settings, runner, saver, session_service, resources=resources)
                if settings.executor_enabled else None)
    profiles = ProfileVersionProvider(settings.profiles_path)
    container = Container(
        settings=settings, db=db, auth=TokenAuthenticator(settings.recruiter_tokens),
        sessions=session_service,
        executions=ExecutionService(db, settings, live_available=live,
                                    wake=(executor.wake if executor else lambda: None)),
        proposals=ProposalService(db), approvals=ApprovalService(db, settings, profiles, saver),
        saver=saver, queries=QueryService(db), executor=executor, resources=resources,
        gateway=gateway)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if not container.auth.configured:
            log.warning("no recruiter tokens configured: every authenticated request will be refused")
        if executor:
            executor.start()
        if gateway:
            threading.Thread(target=gateway.warm, daemon=True, name="gateway-warmup").start()
        try:
            yield
        finally:
            if executor:
                executor.stop()
            if gateway:
                gateway.close()
            db.dispose()

    app = FastAPI(
        title="TalentScout API", version="1.0.0", lifespan=lifespan,
        description=("Persistent recruiting-agent backend. Prototype bearer-token auth (NOT "
                     "production-grade). All mutating POSTs require an `Idempotency-Key` header."))
    app.state.container = container
    app.add_middleware(BodyLimit, limit=settings.max_request_bytes)

    @app.middleware("http")
    async def correlation(request: Request, call_next):
        supplied = request.headers.get("x-correlation-id", "")
        request.state.correlation_id = supplied if CORRELATION_RE.match(supplied) else uuid.uuid4().hex
        response = await call_next(request)
        response.headers["X-Correlation-ID"] = request.state.correlation_id
        return response

    def error_response(request: Request, status: int, code: str, message: str,
                       details: dict | None = None, headers: dict | None = None):
        return JSONResponse({"error": {"code": code, "message": message, "details": details or {},
                                       "correlation_id": getattr(request.state, "correlation_id", None)}},
                            status_code=status, headers=headers)

    @app.exception_handler(AppError)
    async def app_error(request: Request, exc: AppError):
        return error_response(request, exc.status, exc.code, exc.message, exc.details, exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        details = [{"loc": [str(p) for p in e["loc"]], "msg": e["msg"], "type": e["type"]}
                   for e in exc.errors()[:20]]  # never echo submitted values
        return error_response(request, 422, "validation_error", "request validation failed",
                              {"errors": details})

    @app.exception_handler(OperationalError)
    async def db_busy(request: Request, exc: OperationalError):
        log.warning("database operational error: %s", type(exc.orig).__name__)
        return error_response(request, 503, "database_busy", "temporarily unavailable; retry",
                              headers={"Retry-After": "2"})

    @app.exception_handler(IntegrityError)
    async def db_conflict(request: Request, exc: IntegrityError):
        log.warning("integrity conflict: %s", type(exc.orig).__name__)
        return error_response(request, 409, "conflict", "the request conflicts with current state")

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception):
        log.exception("unhandled error")
        return error_response(request, 500, "internal_error", "internal server error")

    # ------------------------------------------------------------------ deps
    def principal(request: Request, authorization: Annotated[str | None, Header()] = None) -> Principal:
        return request.app.state.container.auth.authenticate(authorization)

    def context(request: Request, who: Annotated[Principal, Depends(principal)],
                idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None
                ) -> RequestContext:
        return RequestContext(who.recruiter_id, request.state.correlation_id, idempotency_key)

    Ctx = Annotated[RequestContext, Depends(context)]
    v1 = "/api/v1/sessions"

    def respond(response: Response, result: tuple[int, dict, bool]) -> dict:
        status, body, replayed = result
        response.status_code = status
        response.headers["Idempotent-Replay"] = "true" if replayed else "false"
        return body

    # ---------------------------------------------------------------- health
    @app.get("/health/live", tags=["health"])
    def live_check():
        return {"status": "live"}

    @app.get("/health/ready", tags=["health"])
    def ready_check(response: Response):
        checks = {}
        try:
            container.db.ping()
            checks["database"] = "ok"
            checks["schema"] = "current" if schema_is_current(container.db) else "outdated"
        except Exception:  # noqa: BLE001
            checks["database"] = "unavailable"
        if container.executor:
            checks["executor"] = ("draining" if container.executor.stopping else
                                  "ok" if container.executor.alive() else "stopped")
        if container.resources is not None:
            checks["resources"] = container.resources.health()["status"]
        ok = checks.get("database") == "ok" and checks.get("schema") == "current" and \
            checks.get("executor", "ok") == "ok" and checks.get("resources", "ok") == "ok"
        response.status_code = 200 if ok else 503
        return {"status": "ready" if ok else "not_ready", "checks": checks}

    @app.get("/health/resources", tags=["health"])
    def resource_health(ctx: Ctx):
        """Operational view of long-lived resources and executor load (no secrets, no candidate data)."""
        body = {"executor": container.executor.stats() if container.executor else None,
                "resources": container.resources.health() if container.resources else None,
                "persistence_mcp": container.gateway.health() if container.gateway else None,
                "queue": container.queue_stats()}
        return body

    # -------------------------------------------------------------- sessions
    @app.post(v1, status_code=201, response_model=sc.SessionOut, responses=ERRORS, tags=["sessions"])
    def create_session(body: sc.SessionCreate, response: Response, ctx: Ctx):
        return respond(response, container.sessions.create(ctx, body.model_dump()))

    @app.get(v1 + "/{session_id}", response_model=sc.SessionOut, responses=ERRORS, tags=["sessions"])
    def get_session(session_id: SessionId, ctx: Ctx):
        return container.sessions.get(ctx, session_id)

    @app.post(v1 + "/{session_id}/cancel", response_model=sc.SessionOut, responses=ERRORS,
              tags=["sessions"])
    def cancel_session(session_id: SessionId, ctx: Ctx):
        return container.sessions.cancel(ctx, session_id)

    @app.get(v1 + "/{session_id}/requirements", tags=["sessions"], responses=ERRORS,
             summary="Requirement versions (history of mandatory/preferred requirements)")
    def requirement_versions(session_id: SessionId, ctx: Ctx):
        return container.sessions.requirement_versions(ctx, session_id)

    # ------------------------------------------------------------ executions
    @app.post(v1 + "/{session_id}/executions", status_code=202, response_model=sc.ExecutionOut,
              responses=ERRORS, tags=["executions"],
              summary="Queue an agent execution (returns immediately; poll the execution)")
    def start_execution(session_id: SessionId, body: sc.ExecutionCreate, response: Response,
                        ctx: Ctx):
        payload = body.model_dump(exclude_none=False)
        payload["limits"] = body.limits.model_dump() if body.limits else None
        return respond(response, container.executions.start(ctx, session_id, payload))

    @app.get(v1 + "/{session_id}/executions/{execution_id}", response_model=sc.ExecutionOut,
             responses=ERRORS, tags=["executions"])
    def get_execution(session_id: SessionId, execution_id: ExecutionId, ctx: Ctx):
        return container.executions.get(ctx, session_id, execution_id)

    @app.post(v1 + "/{session_id}/clarifications", status_code=202, response_model=sc.ExecutionOut,
              responses=ERRORS, tags=["executions"])
    def submit_clarifications(session_id: SessionId, body: sc.ClarificationSubmit,
                              response: Response, ctx: Ctx):
        return respond(response, container.executions.submit_clarifications(
            ctx, session_id, body.model_dump()))

    @app.post(v1 + "/{session_id}/feedback", status_code=202, response_model=sc.FeedbackOut,
              responses=ERRORS, tags=["feedback"],
              summary="Recruiter feedback (preference → refinement; mandatory change → approval)")
    def submit_feedback(session_id: SessionId, body: sc.FeedbackCreate, response: Response, ctx: Ctx):
        return respond(response, container.executions.submit_feedback(
            ctx, session_id, body.model_dump(exclude_none=True)))

    # ------------------------------------------------------------- proposals
    @app.get(v1 + "/{session_id}/proposals", response_model=sc.ProposalPage, responses=ERRORS,
             tags=["proposals"])
    def list_proposals(session_id: SessionId, ctx: Ctx, cursor: int = Query(0, ge=0),
                       limit: int = Query(20, ge=1, le=100)):
        return container.proposals.list(ctx, session_id, cursor, limit)

    @app.get(v1 + "/{session_id}/proposals/{proposal_id}", response_model=sc.ProposalDetail,
             responses=ERRORS, tags=["proposals"])
    def get_proposal(session_id: SessionId, proposal_id: ProposalId, ctx: Ctx,
                     cursor: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
                     include_evidence: bool = True):
        return container.proposals.get(ctx, session_id, proposal_id, offset=cursor, limit=limit,
                                       include_evidence=include_evidence)

    @app.post(v1 + "/{session_id}/proposals/{proposal_id}/approve", response_model=sc.ApprovalOut,
              responses=ERRORS, tags=["approval"],
              summary="Approve a proposal (recruiter action; persists the shortlist through MCP)")
    def approve_proposal(session_id: SessionId, proposal_id: ProposalId, body: sc.ApproveRequest,
                         response: Response, ctx: Ctx):
        status, view, replayed = container.approvals.approve(ctx, session_id, proposal_id,
                                                             body.model_dump())
        return respond(response, (status, view, replayed))

    @app.post(v1 + "/{session_id}/proposals/{proposal_id}/reject", response_model=sc.ProposalOut,
              responses=ERRORS, tags=["approval"])
    def reject_proposal(session_id: SessionId, proposal_id: ProposalId, body: sc.RejectRequest,
                        response: Response, ctx: Ctx):
        return respond(response, container.proposals.reject(ctx, session_id, proposal_id,
                                                            body.reason))

    @app.post(v1 + "/{session_id}/proposals/{proposal_id}/save", response_model=sc.ApprovalOut,
              responses=ERRORS, tags=["approval"],
              summary="Retry persisting an approved shortlist through MCP after a failure")
    def retry_save(session_id: SessionId, proposal_id: ProposalId, ctx: Ctx):
        return container.saver.retry(ctx, session_id, proposal_id)

    # ---------------------------------------------------- requirement changes
    @app.post(v1 + "/{session_id}/requirement-changes/{change_id}/approve", status_code=202,
              response_model=sc.ChangeDecisionOut, responses=ERRORS, tags=["requirements"])
    def approve_change(session_id: SessionId, change_id: ChangeId, response: Response, ctx: Ctx):
        return respond(response, container.executions.decide_change(ctx, session_id, change_id, True))

    @app.post(v1 + "/{session_id}/requirement-changes/{change_id}/reject",
              response_model=sc.ChangeDecisionOut, responses=ERRORS, tags=["requirements"])
    def reject_change(session_id: SessionId, change_id: ChangeId, response: Response, ctx: Ctx):
        return respond(response, container.executions.decide_change(ctx, session_id, change_id, False))

    # --------------------------------------------------------- results/traces
    @app.get(v1 + "/{session_id}/results", response_model=sc.ResultsOut, responses=ERRORS,
             tags=["results"])
    def results(session_id: SessionId, ctx: Ctx, cursor: str | None = None,
                limit: int = Query(20, ge=1, le=100)):
        return container.queries.results(ctx, session_id, cursor, limit)

    @app.get(v1 + "/{session_id}/traces", response_model=sc.TracePage, responses=ERRORS,
             tags=["traces"])
    def traces(session_id: SessionId, ctx: Ctx, cursor: str | None = None,
               limit: int = Query(50, ge=1, le=200), execution_id: str | None = Query(
                   None, pattern=sc.ID_PATTERN), event_type: str | None = Query(
                   None, pattern=r"^[A-Z_]{1,30}$")):
        return container.queries.traces(ctx, session_id, cursor, limit, execution_id, event_type)

    return app
