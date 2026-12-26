"""The two APIs, from one image: one for members, one for the coordinator.

- members: what the editor calls, with the member's ID token. Public, behind the
  central proxy. It holds no key.
- internal: what the coordinator calls to pass documents to nodes and their decisions
  back, and where the latest-version statements are signed. It is on a network with
  the coordinator only, asks for its certificate (__main__.py), and alone holds the
  statement key.
"""

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Annotated, Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import APIRouter, Body, FastAPI, Path, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from studies import db, mail, registry
from studies.auth import CurrentMember, Issuers
from studies.config import Settings
from studies.sites import NoSiteList, SiteList

API = "/api/v1"
INTERNAL = "/internal/v1"
MAX_BODY = 2 * 1024 * 1024
EXPIRE_EVERY_S = 3600

logger = logging.getLogger(__name__)

StudyId = Annotated[str, Path(pattern=r"^sha256:[0-9a-f]{64}$")]
DigestPath = Annotated[str, Path(pattern=r"^sha256:[0-9a-f]{64}$")]
NodePath = Annotated[str, Path(min_length=1, max_length=64)]
Document = Annotated[dict[str, Any], Body()]


def now() -> datetime:
    return datetime.now(timezone.utc)


class BodyLimit(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        length = request.headers.get("content-length")
        if length is not None and (not length.isdigit() or int(length) > MAX_BODY):
            return JSONResponse({"detail": "the body is too large"}, status_code=413)
        if request.method in ("POST", "PUT") and length is None:
            return JSONResponse({"detail": "a body says its length"}, status_code=411)
        return await call_next(request)


def _errors(app: FastAPI) -> None:
    @app.exception_handler(registry.RegistryError)
    async def _registry_error(_request, failure: registry.RegistryError):
        return JSONResponse({"detail": failure.detail}, status_code=failure.status)

    @app.exception_handler(NoSiteList)
    async def _no_site_list(_request, failure: NoSiteList):
        logger.warning("No site list to check decisions with: %s", failure)
        return JSONResponse({"detail": "no site list in date to check the node's key with"},
                            status_code=503, headers={"Retry-After": "60"})


def _health(app: FastAPI) -> None:
    @app.get("/healthz", include_in_schema=False)
    def healthz(request: Request) -> dict:
        with request.app.state.db.session() as session:
            session.execute(db.select_one())
        return {"status": "ok"}


def members_app(settings: Settings, database: db.Database | None = None) -> FastAPI:
    if not settings.oidc_audience:
        raise RuntimeError("STUDIES_OIDC_AUDIENCE is required: the editor's client id")
    if settings.smtp_host and not settings.mail_from:
        raise RuntimeError("STUDIES_MAIL_FROM is required with STUDIES_SMTP_HOST")
    app = FastAPI(title="BioChef studies registry", version="1",
                  summary="Studies, from draft to their nodes' decisions, for their members.")
    app.state.settings = settings
    app.state.db = database or db.Database(db.make_engine(settings.database()))
    app.state.issuers = Issuers(settings.oidc_issuers, settings.oidc_audience)
    app.add_middleware(BodyLimit)
    if settings.editor_origins:
        app.add_middleware(CORSMiddleware, allow_origins=settings.editor_origins,
                           allow_methods=["GET", "POST", "DELETE"],
                           allow_headers=["Authorization", "Content-Type"], max_age=600)
    _errors(app)
    _health(app)
    router = APIRouter(prefix=API)
    keep = settings.keep_ended_days
    editor = settings.editor_url or (settings.editor_origins[0] if settings.editor_origins else "")

    def run(request: Request, work):
        with request.app.state.db.session() as session:
            return work(session)

    @router.get("/studies", summary="The studies the member proposed, joined or asked to join")
    def mine(request: Request, member: CurrentMember) -> list[dict]:
        return run(request, lambda s: registry.my_studies(s, member))

    @router.post("/studies", status_code=201, summary="Create a study from its signed draft")
    def create(request: Request, member: CurrentMember, draft: Document) -> dict:
        issuers = request.app.state.issuers
        study_id = run(request, lambda s: registry.create_draft(s, draft, member, issuers, now(), keep))
        return {"study_id": study_id}

    @router.get("/studies/{study_id}", summary="Everything about a study, for its members")
    def read(request: Request, member: CurrentMember, study_id: StudyId) -> dict:
        return run(request, lambda s: registry.study_view(s, study_id, member))

    @router.get("/studies/{study_id}/draft",
                summary="The draft, for who is in the study or waits to be accepted")
    def draft(request: Request, member: CurrentMember, study_id: StudyId) -> dict:
        return run(request, lambda s: registry.read_draft(s, study_id, member))

    @router.post("/studies/{study_id}/invitations", status_code=201,
                 summary="The proposer invites someone by email")
    def invite(request: Request, member: CurrentMember, study_id: StudyId,
               body: Document) -> dict:
        made = run(request, lambda s: registry.invite(s, study_id, body, member, editor, now()))
        # Sent once the invitation is kept, with no transaction open.
        emailed = bool(settings.smtp_host) and mail.send(settings, mail.Invitation(
            to=made["to"], study=made["study"], inviter=made["inviter"], role=made["role"],
            link=made["link"], expires_at=datetime.fromisoformat(made["expires_at"])))
        if emailed:
            run(request, lambda s: registry.mark_emailed(s, made["invitation_id"]))
        return {"invitation_id": made["invitation_id"], "expires_at": made["expires_at"],
                "link": made["link"], "emailed": emailed}

    @router.get("/studies/{study_id}/invitations", summary="The study's invitations")
    def invitations(request: Request, member: CurrentMember, study_id: StudyId) -> list[dict]:
        return run(request, lambda s: registry.invitations(s, study_id, member, now()))

    @router.delete("/studies/{study_id}/invitations/{invitation_id}", status_code=204,
                   summary="The proposer cancels an invitation")
    def cancel(request: Request, member: CurrentMember, study_id: StudyId,
               invitation_id: int) -> None:
        run(request, lambda s: registry.cancel_invitation(s, study_id, invitation_id, member,
                                                          now()))

    @router.post("/studies/{study_id}/invitations/open",
                 summary="What an invitation is for, without using it")
    def open_(request: Request, _member: CurrentMember, study_id: StudyId,
              body: Document) -> dict:
        return run(request, lambda s: registry.open_invitation(s, study_id, body, now()))

    @router.post("/studies/{study_id}/invitations/decline", status_code=204,
                 summary="Decline an invitation")
    def decline(request: Request, _member: CurrentMember, study_id: StudyId,
                body: Document) -> None:
        run(request, lambda s: registry.decline_invitation(s, study_id, body, now()))

    @router.get("/invitations",
                summary="The invitations waiting for the caller's verified email")
    def waiting(request: Request, member: CurrentMember) -> list[dict]:
        return run(request, lambda s: registry.invitations_for(s, member, now()))

    @router.post("/studies/{study_id}/join-requests", status_code=201,
                 summary="Join with an invitation, or file new keys, signed with them")
    def join(request: Request, member: CurrentMember, study_id: StudyId, body: Document) -> dict:
        issuers = request.app.state.issuers
        digest = run(request, lambda s: registry.file_join_request(s, study_id, body, member,
                                                                    issuers, now()))
        return {"digest": digest}

    @router.get("/studies/{study_id}/join-requests",
                summary="Every join request for the proposer; their own for anyone else")
    def requests_(request: Request, member: CurrentMember, study_id: StudyId) -> list[dict]:
        return run(request, lambda s: registry.join_requests(s, study_id, member))

    @router.delete("/studies/{study_id}/join-requests/mine", status_code=204,
                   summary="Withdraw one's own join request")
    def withdraw_request(request: Request, member: CurrentMember, study_id: StudyId) -> None:
        run(request, lambda s: registry.withdraw_join_request(s, study_id, member))

    @router.post("/studies/{study_id}/join-requests/{digest}/accept", status_code=204,
                 summary="The proposer accepts a join request")
    def accept(request: Request, member: CurrentMember, study_id: StudyId,
               digest: DigestPath) -> None:
        run(request, lambda s: registry.decide_join_request(s, study_id, digest, member, True))

    @router.post("/studies/{study_id}/join-requests/{digest}/refuse", status_code=204,
                 summary="The proposer refuses a join request, which is deleted")
    def refuse(request: Request, member: CurrentMember, study_id: StudyId,
               digest: DigestPath) -> None:
        run(request, lambda s: registry.decide_join_request(s, study_id, digest, member, False))

    @router.post("/studies/{study_id}/versions", status_code=201,
                 summary="Store a version the proposer signed")
    def version(request: Request, member: CurrentMember, study_id: StudyId,
                body: Document) -> dict:
        digest = run(request, lambda s: registry.store_version(s, study_id, body, member, now(),
                                                                keep))
        return {"digest": digest}

    @router.post("/studies/{study_id}/end", status_code=204,
                 summary="The proposer ends the study before its date, signed")
    def end(request: Request, member: CurrentMember, study_id: StudyId, body: Document) -> None:
        run(request, lambda s: registry.end_study(s, study_id, body, member, now(), keep))

    @router.post("/studies/{study_id}/leave", status_code=204,
                 summary="A confirmed member leaves the study")
    def leave(request: Request, member: CurrentMember, study_id: StudyId) -> None:
        run(request, lambda s: registry.leave(s, study_id, member, now()))

    @router.post("/studies/{study_id}/versions/{version}/acceptances", status_code=204,
                 summary="A member's signed acceptance, with a sealed token for each node")
    def acceptance(request: Request, member: CurrentMember, study_id: StudyId, version: int,
                   body: Document) -> None:
        run(request, lambda s: registry.store_acceptance(s, study_id, version, body, member,
                                                         now()))

    @router.post("/studies/{study_id}/workflows", status_code=201,
                 summary="Add a workflow to a version")
    def workflow(request: Request, member: CurrentMember, study_id: StudyId,
                 body: Document) -> dict:
        digest = run(request, lambda s: registry.add_workflow(s, study_id, body, member, now()))
        return {"digest": digest}

    @router.post("/studies/{study_id}/workflows/{digest}/ask", status_code=204,
                 summary="Ask the nodes to approve a workflow shared with the study")
    def ask(request: Request, member: CurrentMember, study_id: StudyId,
            digest: DigestPath) -> None:
        run(request, lambda s: registry.ask_workflow(s, study_id, digest, member, now()))

    @router.post("/studies/{study_id}/workflows/{digest}/withdraw", status_code=204,
                 summary="Withdraw a workflow from new jobs")
    def withdraw_workflow(request: Request, member: CurrentMember, study_id: StudyId,
                          digest: DigestPath) -> None:
        run(request, lambda s: registry.withdraw_workflow(s, study_id, digest, member))

    app.include_router(router)
    return app


def _statement_key(settings: Settings) -> Ed25519PrivateKey:
    if settings.statement_key_file is None:
        raise RuntimeError("STUDIES_STATEMENT_KEY_FILE is required")
    key = serialization.load_pem_private_key(settings.statement_key_file.read_bytes(), None)
    if not isinstance(key, Ed25519PrivateKey):
        raise RuntimeError("STUDIES_STATEMENT_KEY_FILE is not an Ed25519 private key")
    return key


def internal_app(settings: Settings, database: db.Database | None = None,
                 sites: SiteList | None = None) -> FastAPI:
    key = _statement_key(settings)
    if sites is None:
        if not settings.site_list_registry or settings.site_list_public_key_file is None:
            raise RuntimeError("STUDIES_SITE_LIST_REGISTRY and STUDIES_SITE_LIST_PUBLIC_KEY_FILE "
                               "are required")
        sites = SiteList(settings.site_list_registry, settings.site_list_public_key_file)
    database = database or db.Database(db.make_engine(settings.database()))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async def expire():
            while True:
                try:
                    with database.session() as session:
                        gone = registry.expire(session, now())
                    if gone:
                        logger.info("Deleted %d studies past their keep period", gone)
                except Exception:  # noqa: BLE001 - logged, and tried again in an hour
                    logger.exception("Could not delete the studies past their keep period")
                await asyncio.sleep(EXPIRE_EVERY_S)
        task = asyncio.create_task(expire())
        yield
        task.cancel()

    app = FastAPI(title="BioChef studies registry, the coordinator's side", version="1",
                  lifespan=lifespan)
    app.state.settings, app.state.db, app.state.sites = settings, database, sites
    app.add_middleware(BodyLimit)
    _errors(app)
    _health(app)
    router = APIRouter(prefix=INTERNAL)

    def run(work):
        with database.session() as session:
            return work(session)

    @router.get("/nodes/{node}/pending",
                summary="Versions and workflows the node has not decided, its acceptances, "
                        "and the studies ended before their date")
    def pending(node: NodePath) -> dict:
        return run(lambda s: registry.pending_for(s, node, now()))

    @router.get("/nodes/{node}/studies/{study_id}/versions/{version}",
                summary="A version that names the node")
    def version(node: NodePath, study_id: StudyId, version: int) -> dict:
        return run(lambda s: registry.version_for(s, study_id, version, node))

    @router.get("/nodes/{node}/studies/{study_id}/versions/{version}/joining",
                summary="The draft and the accepted join requests behind a version")
    def joining(node: NodePath, study_id: StudyId, version: int) -> dict:
        return run(lambda s: registry.joining_for(s, study_id, version, node))

    @router.get("/nodes/{node}/studies/{study_id}/versions/{version}/acceptances",
                summary="The version's acceptances, each with the node's sealed token if it has one")
    def acceptances(node: NodePath, study_id: StudyId, version: int) -> list[dict]:
        return run(lambda s: registry.acceptances_for(s, study_id, version, node))

    @router.get("/nodes/{node}/workflows/{digest}", summary="A workflow before the node")
    def workflow(node: NodePath, digest: DigestPath) -> dict:
        return run(lambda s: registry.workflow_for(s, digest, node))

    @router.post("/decisions", status_code=204,
                 summary="A node's signed decision, as the node sent it")
    def decision(body: Document) -> None:
        run(lambda s: registry.store_decision(s, body, sites.node_key, now()))

    @router.get("/studies/{study_id}/statement",
                summary="The signed statement of the study's newest version")
    def statement(study_id: StudyId) -> dict:
        return run(lambda s: registry.statement(s, study_id, key, settings.statement_minutes,
                                                now()))

    app.include_router(router)
    return app
