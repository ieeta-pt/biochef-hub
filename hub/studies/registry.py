"""What the registry does, apart from HTTP: every rule a document has to meet to be kept.

The registry keeps documents exactly as they were signed and checks what it can:
who signed each one, that the digests and the chain of versions hold, and that
nobody files keys in another person's name. Nodes check everything again, so a
check missing here lets nothing run; it only lets the editor show something wrong.
"""

import hashlib
import json
import re
import secrets
from datetime import datetime, timedelta
from typing import Any

import jwt
from pydantic import BaseModel, ValidationError
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from studies import db, documents
from studies.auth import BindingError, Caller, Issuers


class RegistryError(Exception):
    def __init__(self, status: int, detail: Any):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _too_deep(value: Any) -> bool:
    """Whether JSON has more than MAX_LEVELS levels. A few hundred can be kept but not sent
    back, and then nobody opens the study again."""
    level = [value]
    for _ in range(documents.MAX_LEVELS):
        level = [inner for outer in level if isinstance(outer, (dict, list))
                 for inner in (outer.values() if isinstance(outer, dict) else outer)]
        if not level:
            return False
    return True


def parse(model: type[BaseModel], raw: Any) -> BaseModel:
    """The document checked against its model. The raw document stays what is kept."""
    if not isinstance(raw, dict):
        raise RegistryError(422, "not a JSON object")
    if _too_deep(raw):
        raise RegistryError(422, f"the document has more than {documents.MAX_LEVELS} levels")
    try:
        return model.model_validate(raw)
    except ValidationError as failure:
        raise RegistryError(422, [
            {"loc": list(error["loc"]), "msg": error["msg"]} for error in failure.errors()
        ]) from None
    except ValueError as failure:
        raise RegistryError(422, str(failure)) from None


def _stored(document: dict) -> bytes:
    return documents.canonical(document)


def _loaded(data: bytes) -> dict:
    return json.loads(data)


def _time(text: str) -> datetime:
    return db.utc(datetime.fromisoformat(text))


def _study(session: Session, study_id: str) -> db.Study:
    study = session.get(db.Study, study_id)
    if study is None:
        raise RegistryError(404, "no such study")
    return study


def _locked(session: Session, study_id: str) -> db.Study:
    """The study, held until the end of the transaction: whoever changes it at the same time
    waits here, and then reads it as the first one left it."""
    study = session.scalar(select(db.Study).where(db.Study.study_id == study_id)
                           .with_for_update().execution_options(populate_existing=True))
    if study is None:
        raise RegistryError(404, "no such study")
    return study


def _keys_of(session: Session, study: db.Study, caller: Caller) -> tuple[str, dict] | None:
    """The caller's place in the study and the keys they joined with, if they are in it."""
    return _place(session, study, caller.person)


def _place(session: Session, study: db.Study, person: str) -> tuple[str, dict] | None:
    if study.proposer == person:
        return "proposer", _loaded(study.draft)["proposer"]
    request = session.scalar(select(db.JoinRequest).where(
        db.JoinRequest.study_id == study.study_id, db.JoinRequest.person == person))
    if request is None or request.left_at is not None:
        return None
    return ("member" if request.accepted else "pending"), _loaded(request.document)


def _member_of(session: Session, study: db.Study, caller: Caller) -> dict:
    place = _keys_of(session, study, caller)
    if place is None or place[0] == "pending":
        # The same answer as for a study that does not exist: who is in which study
        # is nobody else's business.
        raise RegistryError(404, "no such study")
    return place[1]


def _same_keys(entry: dict, keys: dict) -> bool:
    if "signing_key" not in entry:
        return entry["result_key"] == keys["result_key"]
    return (entry["ls_aai_id"] == keys["ls_aai_id"] and entry["signing_key"] == keys["signing_key"]
            and entry["result_key"] == keys["result_key"])


def _same_person(entry: dict, keys: dict) -> bool:
    """Whether a member of a version is the person of these keys, who may have made new ones
    since. A version names who only gets results by their key alone."""
    if "ls_aai_id" not in entry:
        return entry["result_key"] == keys["result_key"]
    return entry["ls_aai_id"] == keys["ls_aai_id"]


def _latest(session: Session, study_id: str) -> db.Version | None:
    return session.scalar(select(db.Version).where(db.Version.study_id == study_id)
                          .order_by(db.Version.version.desc()).limit(1))


def _version(session: Session, study_id: str, version: int) -> db.Version:
    row = session.get(db.Version, (study_id, version))
    if row is None:
        raise RegistryError(404, "no such version")
    return row


def _listed(session: Session, study_id: str, keys: dict) -> bool:
    """Whether a version of the study lists someone with these keys."""
    return any(_same_keys(entry, keys) for document in session.scalars(
        select(db.Version.document).where(db.Version.study_id == study_id))
        for entry in _loaded(document)["members"])


def _runs_jobs_in(version: dict, keys: dict) -> str | None:
    """The member name of whoever has these keys and runs jobs in the version, if anyone."""
    return next((entry["member"] for entry in version["members"]
                 if "signing_key" in entry and _same_keys(entry, keys)), None)


def _when(moment: datetime | None) -> str | None:
    return db.utc(moment).isoformat() if moment is not None else None


def _ended(study: db.Study, now: datetime) -> bool:
    return study.ends_at is not None and db.utc(study.ends_at) <= now


def _bound(issuers: Issuers, keys: dict, caller: Caller) -> None:
    try:
        issuers.check_binding(keys, caller)
    except BindingError as failure:
        raise RegistryError(422, str(failure)) from None


# Drafts and joining


def create_draft(session: Session, raw: dict, caller: Caller, issuers: Issuers,
                 now: datetime, keep_days: int) -> str:
    draft = parse(documents.Draft, raw)
    if not documents.es256_valid(raw["proposer"]["signing_key"], raw):
        raise RegistryError(422, "the draft is not signed with the proposer's signing key")
    _bound(issuers, raw["proposer"], caller)
    study_id = documents.study_id_of(raw)
    held = session.get(db.Study, study_id)
    if held is not None:
        return study_id
    session.add(db.Study(
        study_id=study_id, draft=_stored(raw), proposer=caller.person, goal=draft.goal,
        created_at=now,
        # A draft no version ever came from goes after the same period as an ended study.
        delete_after=now + timedelta(days=keep_days)))
    return study_id


def read_draft(session: Session, study_id: str, caller: Caller) -> dict:
    """For who is in the study or waits to be accepted. Who holds an invitation opens it."""
    study = _study(session, study_id)
    if _keys_of(session, study, caller) is None:
        raise RegistryError(404, "no such study")
    return {"study_id": study_id, "draft": _loaded(study.draft)}


# Invitations

INVITATION_DAYS = 7
MAX_OPEN_PER_STUDY = 50
MAX_PER_PERSON_A_DAY = 100
NOT_VALID = "this invitation is not valid"
# Only the characters of a plain address: no comma, quote or space that a header would
# read as a second recipient or a new line.
EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9-]{1,63}(\.[A-Za-z0-9-]{1,63})+")
SECRET = re.compile(r"[A-Za-z0-9_-]{43}")
ROLES = ("runs_jobs", "receives_results")


def _secret_hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _state(row: db.Invitation, now: datetime) -> str:
    if row.canceled_at:
        return "canceled"
    if row.declined_at:
        return "declined"
    if row.used_at:
        return "used"
    if db.utc(row.expires_at) <= now:
        return "expired"
    return "sent" if row.emailed else "not_sent"


def _open(now: datetime) -> tuple:
    """Not used, declined or cancelled, and still in time."""
    return (db.Invitation.used_at.is_(None), db.Invitation.declined_at.is_(None),
            db.Invitation.canceled_at.is_(None), db.Invitation.expires_at > now)


def _close(session: Session, row: db.Invitation, now: datetime, **values) -> bool:
    """Use, decline or cancel an invitation, only while it is open: when two of these
    happen at once, the second changes nothing."""
    closed = session.execute(
        update(db.Invitation).where(db.Invitation.id == row.id, *_open(now)).values(**values),
        execution_options={"synchronize_session": False})
    session.refresh(row)
    return closed.rowcount == 1


def _proposers(session: Session, study_id: str, caller: Caller) -> db.Study:
    study = _study(session, study_id)
    if study.proposer != caller.person:
        raise RegistryError(403, "only the proposer invites")
    return study


def _study_title(study: db.Study) -> str:
    draft = _loaded(study.draft)
    return draft.get("name") or draft["goal"]


def invite(session: Session, study_id: str, body: dict, caller: Caller, editor: str,
           now: datetime) -> dict:
    """A new invitation, with its link. The link's secret is never kept: only its hash is."""
    study = _proposers(session, study_id, caller)
    email, role = body.get("email"), body.get("role")
    if set(body) != {"email", "role"} or not isinstance(email, str) or role not in ROLES:
        raise RegistryError(422, 'the body is {"email": "…", "role": "runs_jobs"} '
                                 'or with "receives_results"')
    if len(email) > 254 or not EMAIL.fullmatch(email):
        raise RegistryError(422, "not an email address")
    if _ended(study, now):
        raise RegistryError(409, "the study has ended")
    if not editor:
        raise RegistryError(503, "the registry has no editor address for the invitation's "
                                 "link: set STUDIES_EDITOR_URL")
    not_used = session.scalar(select(func.count()).select_from(db.Invitation).where(
        db.Invitation.study_id == study_id, *_open(now)))
    if not_used >= MAX_OPEN_PER_STUDY:
        raise RegistryError(429, f"the study has {MAX_OPEN_PER_STUDY} invitations not used "
                                 "yet; cancel one, or wait for some to be used")
    sent_today = session.scalar(select(func.count()).select_from(db.Invitation).join(
        db.Study, db.Study.study_id == db.Invitation.study_id).where(
        db.Study.proposer == caller.person, db.Invitation.sent_at > now - timedelta(days=1)))
    if sent_today >= MAX_PER_PERSON_A_DAY:
        raise RegistryError(429, f"at most {MAX_PER_PERSON_A_DAY} invitations in 24 hours")
    secret = secrets.token_urlsafe(32)
    row = db.Invitation(study_id=study_id, email=email.lower(), role=role,
                        secret_hash=_secret_hash(secret), sent_at=now,
                        expires_at=now + timedelta(days=INVITATION_DAYS), emailed=False)
    session.add(row)
    session.flush()
    draft = _loaded(study.draft)
    return {"invitation_id": row.id, "expires_at": _when(row.expires_at),
            "link": f"{editor.rstrip('/')}/#/invite/{study_id}/{secret}",
            "to": row.email, "role": role, "study": _study_title(study),
            "inviter": _name_in(draft["proposer"]["binding_token"])}


def mark_emailed(session: Session, invitation_id: int) -> None:
    session.execute(update(db.Invitation).where(db.Invitation.id == invitation_id)
                    .values(emailed=True))


def invitations(session: Session, study_id: str, caller: Caller, now: datetime) -> list[dict]:
    _proposers(session, study_id, caller)
    rows = session.scalars(select(db.Invitation).where(db.Invitation.study_id == study_id)
                           .order_by(db.Invitation.id)).all()
    return [{"invitation_id": row.id, "email": row.email, "role": row.role,
             "state": _state(row, now), "sent_at": _when(row.sent_at),
             "expires_at": _when(row.expires_at), "used_at": _when(row.used_at),
             "join_request": row.join_request} for row in rows]


def cancel_invitation(session: Session, study_id: str, invitation_id: int, caller: Caller,
                      now: datetime) -> None:
    _proposers(session, study_id, caller)
    row = session.get(db.Invitation, invitation_id)
    if row is None or row.study_id != study_id:
        raise RegistryError(404, "no such invitation")
    if not _close(session, row, now, canceled_at=now, email=None) and row.used_at is not None:
        raise RegistryError(409, "the invitation was used already; refuse the join request "
                                 "instead")


def _secret_of(body: dict) -> str:
    if set(body) != {"secret"} or not isinstance(body["secret"], str):
        raise RegistryError(422, 'the body is {"secret": "…"}')
    return body["secret"]


def _by_secret(session: Session, secret: str) -> db.Invitation | None:
    if not SECRET.fullmatch(secret):
        return None
    return session.scalar(select(db.Invitation).where(
        db.Invitation.secret_hash == _secret_hash(secret)))


def _valid(session: Session, study: db.Study, secret: str, now: datetime) -> db.Invitation:
    """The invitation the secret opens. Any other secret gets the same answer."""
    row = _by_secret(session, secret)
    if (row is None or row.study_id != study.study_id
            or _state(row, now) not in ("sent", "not_sent")):
        raise RegistryError(404, NOT_VALID)
    if _ended(study, now):
        raise RegistryError(409, "the study has ended")
    return row


def open_invitation(session: Session, study_id: str, body: dict, now: datetime) -> dict:
    study = _study(session, study_id)
    row = _valid(session, study, _secret_of(body), now)
    draft = _loaded(study.draft)
    return {"study_id": study_id, "draft": draft, "role": row.role,
            "invited_by": _name_in(draft["proposer"]["binding_token"]),
            "expires_at": _when(row.expires_at)}


def decline_invitation(session: Session, study_id: str, body: dict, now: datetime) -> None:
    study = _study(session, study_id)
    row = _valid(session, study, _secret_of(body), now)
    if not _close(session, row, now, declined_at=now, email=None):
        raise RegistryError(404, NOT_VALID)


def invitations_for(session: Session, caller: Caller, now: datetime) -> list[dict]:
    """The invitations waiting for the caller's verified email, without what opens them."""
    if caller.email is None:
        return []
    rows = session.execute(select(db.Invitation, db.Study).join(
        db.Study, db.Study.study_id == db.Invitation.study_id).where(
        db.Invitation.email == caller.email).order_by(db.Invitation.id)).all()
    return [{"name": _study_title(study),
             "invited_by": _name_in(_loaded(study.draft)["proposer"]["binding_token"]),
             "expires_at": _when(row.expires_at)}
            for row, study in rows
            if _state(row, now) in ("sent", "not_sent") and not _ended(study, now)]


def _of_request(session: Session, study_id: str, digest: str, **values) -> None:
    """Change the invitation that a join request used."""
    session.execute(update(db.Invitation).where(
        db.Invitation.study_id == study_id, db.Invitation.join_request == digest)
        .values(**values))


# Joining


def _join_body(body: dict) -> tuple[dict, str | None]:
    if (not isinstance(body.get("join_request"), dict)
            or not set(body) <= {"join_request", "secret"} or "join_request" not in body
            or not isinstance(body.get("secret", ""), str)):
        raise RegistryError(422, 'the body is {"join_request": {…}, "secret": "…"}')
    return body["join_request"], body.get("secret")


def file_join_request(session: Session, study_id: str, body: dict, caller: Caller,
                      issuers: Issuers, now: datetime) -> str:
    """With an invitation's secret, which it uses up in the same transaction. Without one,
    only who has a join request in the study already, with the same role: new keys."""
    raw, secret = _join_body(body)
    study = _study(session, study_id)
    request = parse(documents.JoinRequest, raw)
    if request.study_id != study_id:
        raise RegistryError(422, "the join request is for another study")
    if study.proposer == caller.person:
        raise RegistryError(409, "the proposer is in the study already")
    if not documents.es256_valid(raw["signing_key"], raw):
        raise RegistryError(422, "the join request is not signed with the key it carries")
    _bound(issuers, raw, caller)
    digest = documents.digest(raw)
    held = session.scalar(select(db.JoinRequest).where(
        db.JoinRequest.study_id == study_id, db.JoinRequest.person == caller.person))
    if secret is None:
        # Who left comes back with a new invitation only, with the same keys or others.
        if held is None or held.left_at is not None:
            raise RegistryError(404, NOT_VALID)
        if held.digest == digest:
            return digest
        if held.role != request.role:
            raise RegistryError(409, "another role needs an invitation")
    else:
        row = _by_secret(session, secret)
        if (row is not None and row.join_request == digest
                and held is not None and held.digest == digest and held.left_at is None):
            # The same request again: the first answer may have been lost.
            return digest
        row = _valid(session, study, secret, now)
        if row.role != request.role:
            raise RegistryError(422, "the join request's role is not the invitation's")
        if not _close(session, row, now, used_at=now, join_request=digest):
            if row.join_request == digest:
                # The same request, sent twice at once.
                return digest
            raise RegistryError(404, NOT_VALID)
    if held is not None:
        # New keys, or another role from a new invitation: the proposer looks again. The
        # invitation stays with who used it, so its address is still beside their request.
        # One used before they left stays with the request it was used for.
        if held.left_at is None:
            _of_request(session, study_id, held.digest, join_request=digest)
        session.delete(held)
        session.flush()
    session.add(db.JoinRequest(digest=digest, study_id=study_id, person=caller.person,
                               role=request.role, document=_stored(raw), accepted=False,
                               stored_at=now))
    return digest


def _join_request_view(row: db.JoinRequest) -> dict:
    return {"digest": row.digest, "role": row.role, "accepted": row.accepted,
            "left_at": _when(row.left_at), "join_request": _loaded(row.document)}


def join_requests(session: Session, study_id: str, caller: Caller) -> list[dict]:
    study = _study(session, study_id)
    query = select(db.JoinRequest).where(db.JoinRequest.study_id == study_id)
    if study.proposer != caller.person:
        query = query.where(db.JoinRequest.person == caller.person,
                            db.JoinRequest.left_at.is_(None))
    rows = session.scalars(query.order_by(db.JoinRequest.stored_at)).all()
    if not rows and study.proposer != caller.person:
        raise RegistryError(404, "no such study")
    return [_join_request_view(row) for row in rows]


def decide_join_request(session: Session, study_id: str, digest: str, caller: Caller,
                        accept: bool) -> None:
    study = _study(session, study_id)
    if study.proposer != caller.person:
        raise RegistryError(403, "only the proposer accepts or refuses join requests")
    # A version stored at the same time may list them: it waits for this, or this sees it.
    _locked(session, study_id)
    row = session.get(db.JoinRequest, digest)
    if row is None or row.study_id != study_id or row.left_at is not None:
        raise RegistryError(404, "no such join request")
    if not accept and row.accepted and _listed(session, study_id, _loaded(row.document)):
        # Nodes still check the versions that name them against it.
        raise RegistryError(409, "a version of the study lists them; a new version without "
                                 "them takes them out")
    _of_request(session, study_id, digest, email=None)
    if accept:
        row.accepted = True
    else:
        # A refused request is deleted at once (docs/studies.md).
        session.delete(row)


def withdraw_join_request(session: Session, study_id: str, caller: Caller) -> None:
    _study(session, study_id)
    row = session.scalar(select(db.JoinRequest).where(
        db.JoinRequest.study_id == study_id, db.JoinRequest.person == caller.person))
    if row is None or row.left_at is not None:
        raise RegistryError(404, "no such join request")
    if row.accepted:
        # A member who goes is kept as having left, beside the versions that name them.
        raise RegistryError(409, "leave the study instead")
    session.delete(row)


def leave(session: Session, study_id: str, caller: Caller, now: datetime) -> None:
    """A confirmed member leaves. Their request stays, with when they left: nodes still
    check the signed versions that name them against it."""
    study = _study(session, study_id)
    if study.proposer == caller.person:
        raise RegistryError(409, "whoever created the study ends it")
    row = session.scalar(select(db.JoinRequest).where(
        db.JoinRequest.study_id == study_id, db.JoinRequest.person == caller.person))
    if row is None or not row.accepted or row.left_at is not None:
        raise RegistryError(404, "no such study")
    row.left_at = now


# Versions, acceptances and workflows


def store_version(session: Session, study_id: str, raw: dict, caller: Caller, now: datetime,
                  keep_days: int) -> str:
    study = _study(session, study_id)
    if study.proposer != caller.person:
        raise RegistryError(403, "only the proposer signs versions")
    version = parse(documents.StudyVersion, raw)
    digest = documents.version_digest(raw)
    study = _locked(session, study_id)
    held = session.get(db.Version, (study_id, version.version))
    if held is not None:
        if held.document == _stored(raw):
            return digest
        raise RegistryError(409, f"version {version.version} is kept already, and versions "
                                 "never change")
    if version.study_id != study_id:
        raise RegistryError(422, "the version is of another study")
    latest = _latest(session, study_id)
    expected = 1 if latest is None else latest.version + 1
    if version.version != expected:
        raise RegistryError(409, f"the next version is {expected}")
    if version.previous_digest != (None if latest is None else latest.digest):
        raise RegistryError(409, "previous_digest is not the digest of the latest version")
    draft = _loaded(study.draft)
    if not documents.es256_valid(draft["proposer"]["signing_key"], raw):
        raise RegistryError(422, "the version is not signed with the proposer's signing key")

    accepted = session.scalars(select(db.JoinRequest).where(
        db.JoinRequest.study_id == study_id, db.JoinRequest.accepted,
        db.JoinRequest.left_at.is_(None))).all()
    joined = [(row.role, _loaded(row.document)) for row in accepted]
    before = _loaded(latest.document)["members"] if latest is not None else []
    used = set()
    for entry in raw["members"]:
        runs_jobs = "signing_key" in entry
        if entry["member"] == raw["proposer"]:
            if not _same_keys(entry, draft["proposer"]):
                raise RegistryError(422, "the proposer is listed with other keys than the "
                                         "draft's")
            continue
        role = "runs_jobs" if runs_jobs else "receives_results"
        match = next((index for index, (their_role, keys) in enumerate(joined)
                      if index not in used and their_role == role and _same_keys(entry, keys)),
                     None)
        if match is None:
            raise RegistryError(422, f"member {entry['member']} has no accepted join request "
                                     "with these keys and this role")
        used.add(match)

    session.add(db.Version(study_id=study_id, version=version.version, digest=digest,
                           document=_stored(raw), stored_at=now))
    session.flush()
    for node in raw["nodes"]:
        session.add(db.VersionNode(study_id=study_id, version=version.version, node=node["node"]))
    # Whoever was in the version before and is not in this one leaves with it, also with new keys.
    # Someone accepted since then waits for the next.
    for index, (row, (_, keys)) in enumerate(zip(accepted, joined)):
        if index not in used and any(_same_person(entry, keys) for entry in before):
            row.left_at = now
    if latest is not None:
        _carry_workflows(session, study_id, latest.version, version.version)
    study.goal = version.goal
    study.ends_at = _time(version.ends_at)
    study.delete_after = study.ends_at + timedelta(days=keep_days)
    return digest


def _carry_workflows(session: Session, study_id: str, before: int, version: int) -> None:
    """A new version keeps the workflows of the one before, except the withdrawn ones. Its nodes
    decide on each again, and only once a member asks them."""
    for row in session.scalars(select(db.Workflow).where(
            db.Workflow.study_id == study_id, db.Workflow.study_version == before,
            db.Workflow.withdrawn.is_(False)).order_by(db.Workflow.stored_at, db.Workflow.id)).all():
        session.add(db.Workflow(study_id=study_id, study_version=version, digest=row.digest,
                                document=row.document, added_by=row.added_by, withdrawn=False,
                                stored_at=row.stored_at, about=row.about, asked_at=None))


def store_acceptance(session: Session, study_id: str, version: int, raw: dict, caller: Caller,
                     now: datetime) -> None:
    study = _study(session, study_id)
    keys = _member_of(session, study, caller)
    if _ended(study, now):
        raise RegistryError(409, "the study has ended")
    row = _version(session, study_id, version)
    submission = parse(documents.AcceptanceSubmission, raw)
    acceptance = raw["acceptance"]
    if (submission.acceptance.study_id, submission.acceptance.version) != (study_id, version):
        raise RegistryError(422, "the acceptance is of another study version")
    if submission.acceptance.digest != row.digest:
        raise RegistryError(422, "the acceptance names another digest than this version's")
    document = _loaded(row.document)
    entry = next((m for m in document["members"] if m["member"] == submission.acceptance.member),
                 None)
    if entry is None:
        raise RegistryError(422, f"{submission.acceptance.member} is not a member of this version")
    if not _same_keys(entry, keys):
        raise RegistryError(403, "the acceptance is another member's")
    # A version lists no signing key for who only receives results: theirs is the one
    # their join request carries, which each node gets too.
    if not documents.es256_valid(keys["signing_key"], acceptance):
        raise RegistryError(422, "the acceptance is not signed with the member's signing key")
    nodes = {node["node"] for node in document["nodes"]}
    if not set(submission.acceptance.sealed_tokens) <= nodes:
        raise RegistryError(422, "a sealed token for a node the version does not name")
    if not set(submission.acceptance.licenses) <= nodes:
        raise RegistryError(422, "licenses for a node the version does not name")

    at = _time(submission.acceptance.at)
    held = session.scalar(select(db.Acceptance).where(
        db.Acceptance.study_id == study_id, db.Acceptance.version == version,
        db.Acceptance.member == submission.acceptance.member))
    stored = _stored(acceptance)
    if held is not None:
        if held.document == stored:
            return
        # A later acceptance by the same member replaces the earlier one, as nodes keep it.
        if at <= db.utc(held.at):
            raise RegistryError(409, "a later acceptance by this member is kept already")
        session.delete(held)
        session.flush()
    session.add(db.Acceptance(
        study_id=study_id, version=version, member=submission.acceptance.member,
        person=caller.person, document=stored,
        sealed_tokens=documents.canonical(raw["sealed_tokens"]), at=at, stored_at=now))


def add_workflow(session: Session, study_id: str, raw: dict, caller: Caller,
                 now: datetime) -> str:
    study = _study(session, study_id)
    keys = _member_of(session, study, caller)
    # A version stored at the same time carries the workflows it finds: one added after it to the
    # version before would stay behind. An end stored at the same time is seen here too.
    study = _locked(session, study_id)
    if _ended(study, now):
        raise RegistryError(409, "the study has ended")
    body = parse(documents.AddWorkflow, raw)
    row = _version(session, study_id, body.study_version)
    if _runs_jobs_in(_loaded(row.document), keys) is None:
        raise RegistryError(403, "only a member of this version who runs jobs adds a workflow")
    latest = _latest(session, study_id).version
    if body.study_version != latest:
        raise RegistryError(409, f"the latest version is {latest}")
    digest = documents.digest(raw["workflow"])
    held = session.scalar(select(db.Workflow).where(
        db.Workflow.study_id == study_id, db.Workflow.study_version == latest,
        db.Workflow.digest == digest))
    if held is not None:
        if held.withdrawn:
            raise RegistryError(409, "the workflow was withdrawn")
        # Sent again, it keeps its name and drawing, and a request once made stays made.
        if body.ask and held.asked_at is None:
            held.asked_at = now
        return digest
    session.add(db.Workflow(study_id=study_id, study_version=body.study_version, digest=digest,
                            document=_stored(raw["workflow"]), added_by=caller.person,
                            withdrawn=False, stored_at=now,
                            about=_stored(raw["about"]) if body.about is not None else None,
                            asked_at=now if body.ask else None))
    return digest


def _workflow_rows(session: Session, study_id: str, digest: str) -> list[db.Workflow]:
    """The workflow in each version that has it, the latest first."""
    return list(session.scalars(select(db.Workflow).where(
        db.Workflow.study_id == study_id, db.Workflow.digest == digest)
        .order_by(db.Workflow.study_version.desc())).all())


def ask_workflow(session: Session, study_id: str, digest: str, caller: Caller,
                 now: datetime) -> None:
    """Ask the nodes to approve a workflow that was only shared with the study, in the latest
    version that has it."""
    study = _study(session, study_id)
    keys = _member_of(session, study, caller)
    study = _locked(session, study_id)
    row = next(iter(_workflow_rows(session, study_id, digest)), None)
    if row is None:
        raise RegistryError(404, "no such workflow")
    if _runs_jobs_in(_loaded(_version(session, study_id, row.study_version).document),
                     keys) is None:
        raise RegistryError(403, "only a member of the workflow's version who runs jobs asks "
                                 "its nodes")
    if _ended(study, now):
        raise RegistryError(409, "the study has ended")
    if row.withdrawn:
        raise RegistryError(409, "the workflow was withdrawn")
    if row.asked_at is None:
        row.asked_at = now


def withdraw_workflow(session: Session, study_id: str, digest: str, caller: Caller) -> None:
    study = _study(session, study_id)
    _member_of(session, study, caller)
    # Withdrawn in every version: a node may still hold an earlier one.
    study = _locked(session, study_id)
    rows = _workflow_rows(session, study_id, digest)
    if not rows:
        raise RegistryError(404, "no such workflow")
    if caller.person not in (rows[0].added_by, study.proposer):
        raise RegistryError(403, "only who added the workflow, or the proposer, withdraws it")
    for row in rows:
        row.withdrawn = True


# Ending a study before its date

END_LATE_BY = timedelta(minutes=5)


def end_study(session: Session, study_id: str, raw: dict, caller: Caller, now: datetime,
              keep_days: int) -> None:
    """The proposer's signed end, checked in the order docs/studies-registry.md gives."""
    study = _study(session, study_id)
    if study.proposer != caller.person:
        raise RegistryError(403, "only the proposer ends the study")
    end = parse(documents.StudyEnd, raw)
    if end.study_id != study_id:
        raise RegistryError(422, "the end is of another study")
    if not documents.es256_valid(_loaded(study.draft)["proposer"]["signing_key"], raw):
        raise RegistryError(422, "the end is not signed with the proposer's signing key")
    # Two ends at once: the second waits here for the first, and then sees it.
    study = _locked(session, study_id)
    latest = _latest(session, study_id)
    if latest is None:
        raise RegistryError(409, "the study has no version yet")
    held = session.get(db.StudyEnd, (study_id, end.version))
    if held is not None and held.document == _stored(raw):
        return
    if end.version != latest.version:
        raise RegistryError(409, f"the latest version is {latest.version}")
    if _ended(study, now):
        raise RegistryError(409, "the study has ended")
    ends_at = _time(end.ends_at)
    version_ends_at = _time(_loaded(latest.document)["ends_at"])
    if ends_at > version_ends_at:
        raise RegistryError(422, "a later end is a new version of the study")
    if ends_at < now - END_LATE_BY:
        raise RegistryError(422, "the end is more than five minutes in the past")
    if held is not None and db.utc(held.ends_at) <= ends_at:
        raise RegistryError(409, "the study ends earlier already")
    # A node left out of a shorter version may hold an earlier one, with a later date.
    last = max(_time(_loaded(document)["ends_at"]) for document in session.scalars(
        select(db.Version.document).where(db.Version.study_id == study_id)))
    if held is None:
        held = db.StudyEnd(study_id=study_id, version=end.version)
        session.add(held)
    held.document, held.ends_at, held.stored_at = _stored(raw), ends_at, now
    held.needed_until = last
    study.ends_at = ends_at
    study.delete_after = ends_at + timedelta(days=keep_days)
    if ends_at <= now:
        session.execute(update(db.Invitation).where(
            db.Invitation.study_id == study_id, *_open(now)).values(canceled_at=now, email=None),
            execution_options={"synchronize_session": False})


# Reading


def _decisions(session: Session, study_id: str, version: int,
               subject_hash: str) -> list[db.Decision]:
    """What was decided on a version, or on a workflow in that version."""
    return list(session.scalars(select(db.Decision).where(
        db.Decision.study_id == study_id, db.Decision.study_version == version,
        db.Decision.subject_hash == subject_hash)
        .order_by(db.Decision.at, db.Decision.decision_id)).all())


STATES = {"approve": "approved", "refuse": "refused", "withdraw": "withdrawn"}


def _per_node(nodes: list[str], decisions: list[db.Decision]) -> list[dict]:
    """Each node's last decision, with every decision as the node signed it, so that the
    editor checks the signatures against the site list itself."""
    out = []
    for node in nodes:
        mine = [row for row in decisions if row.node == node]
        state = "pending"
        if mine:
            last = mine[-1]
            state = "superseded" if last.reason == "superseded" else STATES[last.action]
        out.append({"node": node, "state": state, "decisions": [
            {"decision_id": row.decision_id, "decision": _loaded(row.document),
             "signature": row.signature} for row in mine]})
    return out


def _statement_view(session: Session, study_id: str) -> dict | None:
    row = session.get(db.Statement, study_id)
    if row is None:
        return None
    return {"statement": _loaded(row.document), "signature": row.signature}


def study_view(session: Session, study_id: str, caller: Caller) -> dict:
    """Everything a member sees of a study, sealed tokens aside."""
    study = _study(session, study_id)
    place = _keys_of(session, study, caller)
    if place is None or place[0] == "pending":
        raise RegistryError(404, "no such study")
    versions = []
    for row in session.scalars(select(db.Version).where(db.Version.study_id == study_id)
                               .order_by(db.Version.version)).all():
        document = _loaded(row.document)
        acceptances = session.scalars(select(db.Acceptance).where(
            db.Acceptance.study_id == study_id, db.Acceptance.version == row.version)
            .order_by(db.Acceptance.member)).all()
        end = session.get(db.StudyEnd, (study_id, row.version))
        versions.append({
            "version": row.version, "digest": row.digest, "stored_at": _when(row.stored_at),
            "study_version": document, "end": _loaded(end.document) if end else None,
            "acceptances": [_loaded(a.document) for a in acceptances],
            "nodes": _per_node([n["node"] for n in document["nodes"]],
                               _decisions(session, study_id, row.version, row.digest)),
        })
    workflows = []
    for row in session.scalars(select(db.Workflow).where(db.Workflow.study_id == study_id)
                               .order_by(db.Workflow.study_version, db.Workflow.stored_at,
                                         db.Workflow.id)).all():
        version = _loaded(session.get(db.Version, (study_id, row.study_version)).document)
        nodes = [n["node"] for n in version["nodes"]]
        adder = _place(session, study, row.added_by)
        workflows.append({"digest": row.digest, "study_version": row.study_version,
                          "withdrawn": row.withdrawn, "workflow": _loaded(row.document),
                          "about": _loaded(row.about) if row.about is not None else None,
                          # Their name in that version, never their login; None once gone.
                          "added_by": (_runs_jobs_in(version, adder[1])
                                       if adder and adder[0] != "pending" else None),
                          "added_at": _when(row.stored_at), "asked_at": _when(row.asked_at),
                          "nodes": _per_node(nodes, _decisions(
                              session, study_id, row.study_version, row.digest))})
    return {"study_id": study_id, "role": place[0],
            "draft": _loaded(study.draft), "versions": versions, "workflows": workflows,
            "end": versions[-1]["end"] if versions else None,
            "statement": _statement_view(session, study_id)}


def my_studies(session: Session, caller: Caller) -> list[dict]:
    rows = session.scalars(select(db.Study).where(db.Study.proposer == caller.person)).all()
    joined = session.execute(select(db.Study, db.JoinRequest.accepted).join(
        db.JoinRequest, db.JoinRequest.study_id == db.Study.study_id)
        .where(db.JoinRequest.person == caller.person, db.JoinRequest.left_at.is_(None))).all()
    out = [(row, "proposer") for row in rows]
    out += [(row, "member" if accepted else "pending") for row, accepted in joined]
    listed = []
    for study, role in sorted(out, key=lambda pair: db.utc(pair[0].created_at)):
        latest = _latest(session, study.study_id)
        draft = _loaded(study.draft)
        # The latest version's name, start and nodes for its members, or the draft's while
        # there is none. Someone still waiting to be accepted sees the draft's.
        current = _loaded(latest.document) if latest and role != "pending" else {}
        listed.append({"study_id": study.study_id, "goal": study.goal, "role": role,
                       "name": current.get("name") or draft.get("name"),
                       "starts_at": current.get("starts_at") or draft.get("starts_at"),
                       "nodes": [node["node"] for node in (current or draft)["nodes"]],
                       "proposer_name": _name_in(draft["proposer"]["binding_token"]),
                       "latest_version": latest.version if latest else None,
                       "ends_at": db.utc(study.ends_at).isoformat() if study.ends_at else None})
    return listed


def _name_in(token: str) -> str | None:
    """The name LS Login put in the proposer's binding token, which was checked when the
    draft came in. None if it carries none."""
    try:
        name = jwt.decode(token, options={"verify_signature": False}).get("name")
    except jwt.InvalidTokenError:
        return None
    return name if isinstance(name, str) else None


# The coordinator's side


def pending_for(session: Session, node: str, now: datetime) -> dict:
    """What the coordinator passes on to one node: versions and workflows it has not
    decided, and the acceptances of the versions that name it."""
    # By study and version: one workflow can be in several, each decided on its own.
    decided = {(row.study_id, row.study_version, row.subject_hash) for row in session.scalars(
        select(db.Decision).where(db.Decision.node == node)).all()}
    approved_up_to: dict[str, int] = {}
    for row in session.execute(select(db.Decision.study_id, func.max(db.Version.version))
                               .join(db.Version, db.Version.digest == db.Decision.subject_hash)
                               .where(db.Decision.node == node, db.Decision.action == "approve")
                               .group_by(db.Decision.study_id)).all():
        approved_up_to[row[0]] = row[1]
    named = session.execute(select(db.Version, db.Study).join(
        db.VersionNode, (db.VersionNode.study_id == db.Version.study_id)
        & (db.VersionNode.version == db.Version.version))
        .join(db.Study, db.Study.study_id == db.Version.study_id)
        .where(db.VersionNode.node == node).order_by(db.Version.study_id, db.Version.version)).all()
    pending, live = [], set()
    for version, study in named:
        if _ended(study, now):
            continue
        live.add((version.study_id, version.version))
        if (version.study_id, version.version, version.digest) in decided:
            continue
        # Once a node approves a version, older ones it never decided leave its list.
        if version.version < approved_up_to.get(version.study_id, 0):
            continue
        pending.append({"kind": "study", "study_id": version.study_id,
                        "version": version.version, "digest": version.digest})
    for row in session.scalars(select(db.Workflow).where(db.Workflow.withdrawn.is_(False),
                                                         db.Workflow.asked_at.is_not(None))
                               .order_by(db.Workflow.stored_at)).all():
        # The same for the workflows of those older versions: the node approves none any more.
        if ((row.study_id, row.study_version) in live
                and (row.study_id, row.study_version, row.digest) not in decided
                and row.study_version >= approved_up_to.get(row.study_id, 0)):
            pending.append({"kind": "workflow", "study_id": row.study_id,
                            "version": row.study_version, "digest": row.digest})
    acceptances = []
    for row in session.scalars(select(db.Acceptance).order_by(db.Acceptance.stored_at)).all():
        if (row.study_id, row.version) in live:
            acceptances.append({"study_id": row.study_id, "version": row.version,
                                "member": row.member})
    # To every node a version up to the end's names: one left out of a later version still
    # holds the earlier one approved.
    ends = session.scalars(select(db.StudyEnd).where(
        db.StudyEnd.needed_until > now,
        select(db.VersionNode).where(db.VersionNode.study_id == db.StudyEnd.study_id,
                                     db.VersionNode.version <= db.StudyEnd.version,
                                     db.VersionNode.node == node).exists())
        .order_by(db.StudyEnd.stored_at)).all()
    return {"pending_approvals": pending, "acceptances": acceptances,
            "ends": [_loaded(row.document) for row in ends]}


def _named(session: Session, study_id: str, version: int, node: str) -> db.Version:
    row = _version(session, study_id, version)
    if session.get(db.VersionNode, (study_id, version, node)) is None:
        raise RegistryError(404, "no such version for this node")
    return row


def version_for(session: Session, study_id: str, version: int, node: str) -> dict:
    return _loaded(_named(session, study_id, version, node).document)


def joining_for(session: Session, study_id: str, version: int, node: str) -> dict:
    """The draft and the accepted join requests, for the node's own checks."""
    _named(session, study_id, version, node)
    study = _study(session, study_id)
    rows = session.scalars(select(db.JoinRequest).where(
        db.JoinRequest.study_id == study_id, db.JoinRequest.accepted)
        .order_by(db.JoinRequest.stored_at)).all()
    return {"draft": _loaded(study.draft), "join_requests": [_loaded(r.document) for r in rows]}


def acceptances_for(session: Session, study_id: str, version: int, node: str) -> list[dict]:
    _named(session, study_id, version, node)
    rows = session.scalars(select(db.Acceptance).where(
        db.Acceptance.study_id == study_id, db.Acceptance.version == version)
        .order_by(db.Acceptance.member)).all()
    return [{"acceptance": _loaded(row.document)}
            | ({"sealed_token": row.tokens()[node]} if node in row.tokens() else {})
            for row in rows]


def workflow_for(session: Session, digest: str, node: str) -> dict:
    # One its nodes were not asked about yet is not theirs to read.
    for row in session.scalars(select(db.Workflow).where(
            db.Workflow.digest == digest, db.Workflow.asked_at.is_not(None))).all():
        if session.get(db.VersionNode, (row.study_id, row.study_version, node)) is not None:
            return _loaded(row.document)
    raise RegistryError(404, "no such workflow for this node")


def store_decision(session: Session, raw: dict, node_key, now: datetime) -> None:
    """Keep a node's signed decision. node_key(name) gives the node's signing key from the
    site list, or None for a node not on it."""
    approval = parse(documents.Approval, raw)
    decision = approval.decision
    key = node_key(decision.node)
    if key is None:
        raise RegistryError(422, f"{decision.node} is not on the site list")
    if not documents.ed25519_valid(key, raw["decision"], approval.signature):
        raise RegistryError(422, "the decision is not signed with the node's key")
    if decision.subject_hash is None:
        raise RegistryError(422, "a decision on a version names its digest")
    workflow = decision.subject_type == "workflow_version"
    version = session.scalar(select(db.Version).where(
        db.Version.digest == (decision.study_digest if workflow else decision.subject_hash)))
    if version is None or session.get(db.VersionNode, (version.study_id, version.version,
                                                       decision.node)) is None:
        raise RegistryError(404, "no version with this digest names the node")
    study_id = version.study_id
    if workflow and session.scalar(select(db.Workflow).where(
            db.Workflow.study_id == study_id, db.Workflow.study_version == version.version,
            db.Workflow.digest == decision.subject_hash)) is None:
        raise RegistryError(404, "no workflow with this digest in that study version")
    stored = _stored(raw["decision"])
    held = session.get(db.Decision, (decision.node, approval.decision_id))
    if held is not None:
        if held.document == stored and held.signature == approval.signature:
            return
        raise RegistryError(409, "the node sent another decision under this decision_id")
    session.add(db.Decision(
        node=decision.node, decision_id=approval.decision_id, study_id=study_id,
        study_version=version.version,
        subject_type=decision.subject_type, subject_hash=decision.subject_hash,
        action=decision.action, reason=decision.reason, document=stored,
        signature=approval.signature, at=_time(decision.at), stored_at=now))


def statement(session: Session, study_id: str, key, minutes: int, now: datetime) -> dict:
    """The signed statement of the study's newest version, signed again when half its time
    has gone, so that what a node holds is never close to its end."""
    _study(session, study_id)
    latest = _latest(session, study_id)
    if latest is None:
        raise RegistryError(404, "the study has no version yet")
    held = session.get(db.Statement, study_id)
    if (held is not None and held.version == latest.version
            and db.utc(held.expires_at) - now > timedelta(minutes=minutes / 2)):
        return {"statement": _loaded(held.document), "signature": held.signature}
    expires = now + timedelta(minutes=minutes)
    document = {
        "schema": documents.STATEMENT_SCHEMA, "study_id": study_id, "version": latest.version,
        "digest": latest.digest, "signed_at": _stamp(now), "expires_at": _stamp(expires),
    }
    signature = _ed25519(key, documents.canonical(document))
    if held is None:
        held = db.Statement(study_id=study_id)
        session.add(held)
    held.version, held.document = latest.version, documents.canonical(document)
    held.signature, held.expires_at = signature, expires
    return {"statement": document, "signature": signature}


def _stamp(moment: datetime) -> str:
    return moment.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _ed25519(key, data: bytes) -> str:
    import base64
    return base64.urlsafe_b64encode(key.sign(data)).rstrip(b"=").decode()


def expire(session: Session, now: datetime) -> int:
    """Delete every study past its keep period, with all it holds, and the address of
    every invitation past its time."""
    session.execute(update(db.Invitation).where(
        db.Invitation.expires_at <= now, db.Invitation.email.is_not(None)).values(email=None))
    gone = session.scalars(select(db.Study.study_id).where(db.Study.delete_after <= now)).all()
    if gone:
        session.execute(delete(db.Study).where(db.Study.study_id.in_(gone)))
    return len(gone)
