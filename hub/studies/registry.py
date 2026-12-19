"""What the registry does, apart from HTTP: every rule a document has to meet to be kept.

The registry keeps documents exactly as they were signed and checks what it can:
who signed each one, that the digests and the chain of versions hold, and that
nobody files keys in another person's name. Nodes check everything again, so a
check missing here lets nothing run; it only lets the editor show something wrong.
"""

import json
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from studies import db, documents
from studies.auth import BindingError, Caller, Issuers


class RegistryError(Exception):
    def __init__(self, status: int, detail: Any):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def parse(model: type[BaseModel], raw: Any) -> BaseModel:
    """The document checked against its model. The raw document stays what is kept."""
    if not isinstance(raw, dict):
        raise RegistryError(422, "not a JSON object")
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


def _keys_of(session: Session, study: db.Study, caller: Caller) -> tuple[str, dict] | None:
    """The caller's place in the study and the keys they joined with, if they are in it."""
    if study.proposer == caller.person:
        return "proposer", _loaded(study.draft)["proposer"]
    request = session.scalar(select(db.JoinRequest).where(
        db.JoinRequest.study_id == study.study_id, db.JoinRequest.person == caller.person))
    if request is None:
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


def _latest(session: Session, study_id: str) -> db.Version | None:
    return session.scalar(select(db.Version).where(db.Version.study_id == study_id)
                          .order_by(db.Version.version.desc()).limit(1))


def _version(session: Session, study_id: str, version: int) -> db.Version:
    row = session.get(db.Version, (study_id, version))
    if row is None:
        raise RegistryError(404, "no such version")
    return row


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
        open_to_join=True, created_at=now,
        # A draft no version ever came from goes after the same period as an ended study.
        delete_after=now + timedelta(days=keep_days)))
    return study_id


def read_draft(session: Session, study_id: str, caller: Caller) -> dict:
    study = _study(session, study_id)
    if not study.open_to_join and _keys_of(session, study, caller) is None:
        raise RegistryError(404, "no such study")
    return {"study_id": study_id, "open_to_join": study.open_to_join,
            "draft": _loaded(study.draft)}


def set_joining(session: Session, study_id: str, caller: Caller, open_to_join: bool) -> None:
    study = _study(session, study_id)
    if study.proposer != caller.person:
        raise RegistryError(403, "only the proposer opens or closes a study to join requests")
    study.open_to_join = open_to_join


def file_join_request(session: Session, study_id: str, raw: dict, caller: Caller,
                      issuers: Issuers, now: datetime) -> str:
    study = _study(session, study_id)
    if not study.open_to_join:
        raise RegistryError(409, "the study is closed to join requests")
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
    if held is not None:
        if held.digest == digest:
            return digest
        # New keys, or another role: the proposer looks again.
        session.delete(held)
        session.flush()
    session.add(db.JoinRequest(digest=digest, study_id=study_id, person=caller.person,
                               role=request.role, document=_stored(raw), accepted=False,
                               stored_at=now))
    return digest


def _join_request_view(row: db.JoinRequest) -> dict:
    return {"digest": row.digest, "role": row.role, "accepted": row.accepted,
            "join_request": _loaded(row.document)}


def join_requests(session: Session, study_id: str, caller: Caller) -> list[dict]:
    study = _study(session, study_id)
    query = select(db.JoinRequest).where(db.JoinRequest.study_id == study_id)
    if study.proposer != caller.person:
        query = query.where(db.JoinRequest.person == caller.person)
    rows = session.scalars(query.order_by(db.JoinRequest.stored_at)).all()
    if not rows and study.proposer != caller.person:
        raise RegistryError(404, "no such study")
    return [_join_request_view(row) for row in rows]


def decide_join_request(session: Session, study_id: str, digest: str, caller: Caller,
                        accept: bool) -> None:
    study = _study(session, study_id)
    if study.proposer != caller.person:
        raise RegistryError(403, "only the proposer accepts or refuses join requests")
    row = session.get(db.JoinRequest, digest)
    if row is None or row.study_id != study_id:
        raise RegistryError(404, "no such join request")
    if accept:
        row.accepted = True
    else:
        # A refused request is deleted at once (docs/studies.md).
        session.delete(row)


def withdraw_join_request(session: Session, study_id: str, caller: Caller) -> None:
    _study(session, study_id)
    row = session.scalar(select(db.JoinRequest).where(
        db.JoinRequest.study_id == study_id, db.JoinRequest.person == caller.person))
    if row is None:
        raise RegistryError(404, "no such join request")
    session.delete(row)


# Versions, acceptances and workflows


def store_version(session: Session, study_id: str, raw: dict, caller: Caller, now: datetime,
                  keep_days: int) -> str:
    study = _study(session, study_id)
    if study.proposer != caller.person:
        raise RegistryError(403, "only the proposer signs versions")
    version = parse(documents.StudyVersion, raw)
    digest = documents.version_digest(raw)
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
        db.JoinRequest.study_id == study_id, db.JoinRequest.accepted)).all()
    joined = [(row.role, _loaded(row.document)) for row in accepted]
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
    study.goal = version.goal
    study.ends_at = _time(version.ends_at)
    study.delete_after = study.ends_at + timedelta(days=keep_days)
    return digest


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
    if _ended(study, now):
        raise RegistryError(409, "the study has ended")
    body = parse(documents.AddWorkflow, raw)
    row = _version(session, study_id, body.study_version)
    document = _loaded(row.document)
    if not any("signing_key" in entry and _same_keys(entry, keys)
               for entry in document["members"]):
        raise RegistryError(403, "only a member of this version who runs jobs adds a workflow")
    digest = documents.digest(raw["workflow"])
    held = session.scalar(select(db.Workflow).where(
        db.Workflow.study_id == study_id, db.Workflow.digest == digest))
    if held is not None:
        if held.study_version != body.study_version:
            raise RegistryError(409, f"the workflow was added to version {held.study_version}")
        return digest
    session.add(db.Workflow(study_id=study_id, study_version=body.study_version, digest=digest,
                            document=_stored(raw["workflow"]), added_by=caller.person,
                            withdrawn=False, stored_at=now))
    return digest


def withdraw_workflow(session: Session, study_id: str, digest: str, caller: Caller) -> None:
    study = _study(session, study_id)
    _member_of(session, study, caller)
    row = session.scalar(select(db.Workflow).where(
        db.Workflow.study_id == study_id, db.Workflow.digest == digest))
    if row is None:
        raise RegistryError(404, "no such workflow")
    if caller.person not in (row.added_by, study.proposer):
        raise RegistryError(403, "only who added the workflow, or the proposer, withdraws it")
    row.withdrawn = True


# Reading


def _decisions(session: Session, study_id: str, subject_hash: str) -> list[db.Decision]:
    return list(session.scalars(select(db.Decision).where(
        db.Decision.study_id == study_id, db.Decision.subject_hash == subject_hash)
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
        versions.append({
            "version": row.version, "digest": row.digest, "study_version": document,
            "acceptances": [_loaded(a.document) for a in acceptances],
            "nodes": _per_node([n["node"] for n in document["nodes"]],
                               _decisions(session, study_id, row.digest)),
        })
    workflows = []
    for row in session.scalars(select(db.Workflow).where(db.Workflow.study_id == study_id)
                               .order_by(db.Workflow.stored_at)).all():
        version = session.get(db.Version, (study_id, row.study_version))
        nodes = [n["node"] for n in _loaded(version.document)["nodes"]]
        workflows.append({"digest": row.digest, "study_version": row.study_version,
                          "withdrawn": row.withdrawn, "workflow": _loaded(row.document),
                          "nodes": _per_node(nodes, _decisions(session, study_id, row.digest))})
    return {"study_id": study_id, "role": place[0], "open_to_join": study.open_to_join,
            "draft": _loaded(study.draft), "versions": versions, "workflows": workflows,
            "statement": _statement_view(session, study_id)}


def my_studies(session: Session, caller: Caller) -> list[dict]:
    rows = session.scalars(select(db.Study).where(db.Study.proposer == caller.person)).all()
    joined = session.execute(select(db.Study, db.JoinRequest.accepted).join(
        db.JoinRequest, db.JoinRequest.study_id == db.Study.study_id)
        .where(db.JoinRequest.person == caller.person)).all()
    out = [(row, "proposer") for row in rows]
    out += [(row, "member" if accepted else "pending") for row, accepted in joined]
    listed = []
    for study, role in sorted(out, key=lambda pair: db.utc(pair[0].created_at)):
        latest = _latest(session, study.study_id)
        listed.append({"study_id": study.study_id, "goal": study.goal, "role": role,
                       "latest_version": latest.version if latest else None,
                       "ends_at": db.utc(study.ends_at).isoformat() if study.ends_at else None})
    return listed


# The coordinator's side


def pending_for(session: Session, node: str, now: datetime) -> dict:
    """What the coordinator passes on to one node: versions and workflows it has not
    decided, and the acceptances of the versions that name it."""
    # By study: one workflow can be in several studies, each decided on its own.
    decided = {(row.study_id, row.subject_hash) for row in session.scalars(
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
        if (version.study_id, version.digest) in decided:
            continue
        # Once a node approves a version, older ones it never decided leave its list.
        if version.version < approved_up_to.get(version.study_id, 0):
            continue
        pending.append({"kind": "study", "study_id": version.study_id,
                        "version": version.version, "digest": version.digest})
    for row in session.scalars(select(db.Workflow).where(db.Workflow.withdrawn.is_(False))
                               .order_by(db.Workflow.stored_at)).all():
        if (row.study_id, row.study_version) in live and (row.study_id, row.digest) not in decided:
            pending.append({"kind": "workflow", "study_id": row.study_id,
                            "version": row.study_version, "digest": row.digest})
    acceptances = []
    for row in session.scalars(select(db.Acceptance).order_by(db.Acceptance.stored_at)).all():
        if (row.study_id, row.version) in live:
            acceptances.append({"study_id": row.study_id, "version": row.version,
                                "member": row.member})
    return {"pending_approvals": pending, "acceptances": acceptances}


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
    for row in session.scalars(select(db.Workflow).where(db.Workflow.digest == digest)).all():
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
    if decision.subject_type == "study_version":
        row = session.scalar(select(db.Version).where(db.Version.digest == decision.subject_hash))
        if row is None or session.get(db.VersionNode,
                                      (row.study_id, row.version, decision.node)) is None:
            raise RegistryError(404, "no version with this digest names the node")
        study_id = row.study_id
    else:
        before = [row for row in session.scalars(select(db.Workflow).where(
                      db.Workflow.digest == decision.subject_hash).order_by(db.Workflow.stored_at))
                  if session.get(db.VersionNode,
                                 (row.study_id, row.study_version, decision.node)) is not None]
        if not before:
            raise RegistryError(404, "no workflow with this digest is before the node")
        study_id = _workflow_study(session, decision, before)
    stored = _stored(raw["decision"])
    held = session.get(db.Decision, (decision.node, approval.decision_id))
    if held is not None:
        if held.document == stored and held.signature == approval.signature:
            return
        raise RegistryError(409, "the node sent another decision under this decision_id")
    session.add(db.Decision(
        node=decision.node, decision_id=approval.decision_id, study_id=study_id,
        subject_type=decision.subject_type, subject_hash=decision.subject_hash,
        action=decision.action, reason=decision.reason, document=stored,
        signature=approval.signature, at=_time(decision.at), stored_at=now))


def _workflow_study(session: Session, decision, before: list[db.Workflow]) -> str:
    """The study a node's decision on a workflow is about. The node names the workflow by
    its digest and by its own id for it, not by study, and one workflow can be in several
    studies: a decision under an id the node used before goes to the same study, and one
    under a new id to the oldest study the node has not decided it for."""
    earlier = session.scalars(select(db.Decision).where(
        db.Decision.node == decision.node, db.Decision.subject_type == "workflow_version",
        db.Decision.subject_hash == decision.subject_hash)).all()
    for row in earlier:
        if _loaded(row.document)["subject_id"] == decision.subject_id:
            return row.study_id
    decided = {row.study_id for row in earlier}
    return next((row.study_id for row in before if row.study_id not in decided),
                before[-1].study_id)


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
    """Delete every study past its keep period, with all it holds."""
    gone = session.scalars(select(db.Study.study_id).where(db.Study.delete_after <= now)).all()
    if gone:
        session.execute(delete(db.Study).where(db.Study.study_id.in_(gone)))
    return len(gone)
