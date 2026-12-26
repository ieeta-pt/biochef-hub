"""The signed documents of a study, as Pydantic models, and how they are checked.

Versions, acceptances, workflows and node decisions have the shapes of
biochef-coordinator's models.py, which agents already read: a change there is a
change here. The draft and the join request are new (docs/studies.md in
biochef-infra).

The registry keeps each document exactly as it was signed. The models only check:
an unknown field or a value of the wrong type is refused, never dropped or
converted, and a date stays the string that was signed.
"""

import base64
import binascii
import hashlib
import re
import unicodedata
from datetime import datetime
from typing import Annotated, Any, Literal, Self

import rfc8785
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    WithJsonSchema,
    model_validator,
)

DRAFT_SCHEMA = "biochef.study-draft.v1"
JOIN_REQUEST_SCHEMA = "biochef.join-request.v1"
STATEMENT_SCHEMA = "biochef.study-statement.v1"
DECISION_SCHEMA = "biochef.node-decision.v1"
MEMBER_KEYS_SCHEMA = "biochef.member-keys.v1"
STUDY_END_SCHEMA = "biochef.study-end.v1"

# biochef-coordinator's limits, so that nothing unbounded is stored.
MAX_ID_CHARS = 64
MAX_NODES = 64
MAX_LICENSES = 32
MAX_MEMBERS = 256
MAX_DATASETS = 256
MAX_TEXT_CHARS = 4_000
MAX_TOKEN_CHARS = 16_384
MAX_SEALED_TOKEN_CHARS = 16_384
MAX_WORKFLOW_NODES = 1_000
MAX_NAME_CHARS = 200
MAX_CANVAS_BYTES = 256 * 1024
MAX_LEVELS = 64

Digest = Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")]
MemberId = Annotated[str, StringConstraints(min_length=1, max_length=MAX_ID_CHARS)]
NodeName = Annotated[str, StringConstraints(min_length=1, max_length=MAX_ID_CHARS)]
Text = Annotated[str, StringConstraints(max_length=MAX_TEXT_CHARS)]
Token = Annotated[str, StringConstraints(min_length=1, max_length=MAX_TOKEN_CHARS)]
Subject = Annotated[str, StringConstraints(min_length=1, max_length=255)]

# Control, format and line or paragraph separators: what can break a name over lines or
# change the order it reads in (U+202E). The agent keeps the same out of the names it shows.
HIDDEN = {"Cc", "Cf", "Zl", "Zp"}


def _plain_name(value: str) -> str:
    if value != value.strip():
        raise ValueError("a name has no spaces around it")
    if any(unicodedata.category(char) in HIDDEN for char in value):
        raise ValueError("a name is one line, with no control or invisible characters")
    return value


Name = Annotated[
    str,
    StringConstraints(min_length=1, max_length=MAX_NAME_CHARS),
    AfterValidator(_plain_name),
]


def _says_its_zone(value: str) -> str:
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("not an ISO 8601 date and time") from None
    if moment.tzinfo is None:
        raise ValueError("an ISO 8601 date and time must say its zone")
    return value


Timestamp = Annotated[
    str,
    StringConstraints(max_length=64),
    AfterValidator(_says_its_zone),
    WithJsonSchema({"type": "string", "format": "date-time"}),
]


def _is_32_bytes(value: str) -> str:
    # 43 characters hold 258 bits; the last 2 must be zero, or two spellings decode
    # to the same coordinate.
    decoded = base64.urlsafe_b64decode(value + "=")
    if base64.urlsafe_b64encode(decoded).rstrip(b"=").decode() != value:
        raise ValueError("not the canonical base64url form of 32 bytes")
    return value


Coordinate = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{43}$"), AfterValidator(_is_32_bytes)
]
AgeRecipient = Annotated[str, StringConstraints(pattern=r"^age1[02-9ac-hj-np-z]{58}$")]
Ed25519Signature = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{86}$")]


class Signed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, populate_by_name=False)


class SigningKey(Signed):
    """A member's public signing key, as a P-256 JWK with exactly crv, kty, x and y."""

    kty: Literal["EC"]
    crv: Literal["P-256"]
    x: Coordinate
    y: Coordinate


class Signature(Signed):
    """A member's ES256 signature over a document's RFC 8785 form without this field."""

    alg: Literal["ES256"]
    key: str | None = Field(None, max_length=256, description="Informative only.")
    sig: str = Field(pattern=r"^[A-Za-z0-9_-]{86}$")


class Keys(Signed):
    """What a person signs in with: both keys and the ID token that binds them."""

    ls_aai_id: Subject = Field(description="The person's sub at LS Login.")
    signing_key: SigningKey
    result_key: AgeRecipient
    binding_token: Token = Field(
        description="LS Login ID token whose nonce is the hash of both keys."
    )


class DraftNode(Signed):
    node: NodeName
    datasets: list[Annotated[str, StringConstraints(max_length=MAX_ID_CHARS)]] = Field(
        max_length=MAX_DATASETS
    )


class Draft(Signed):
    """What the proposer signs first. The study ID is the SHA-256 of it, signature included."""

    schema_: Literal[DRAFT_SCHEMA] = Field(alias="schema")
    name: Name | None = None
    goal: Text
    starts_at: Timestamp | None = Field(None, description="To be read only: no node holds to it.")
    nodes: list[DraftNode] = Field(min_length=1, max_length=MAX_NODES)
    proposer: Keys
    created_at: Timestamp
    signature: Signature


class JoinRequest(Keys):
    """A person's request to join a study, signed with the key it carries."""

    schema_: Literal[JOIN_REQUEST_SCHEMA] = Field(alias="schema")
    study_id: Digest
    role: Literal["runs_jobs", "receives_results"]
    at: Timestamp
    signature: Signature


class StudyEnd(Signed):
    """The proposer ends the study before the date of its version, signed with the draft's key,
    so that each node can tell the proposer ended it and not the coordinator."""

    schema_: Literal[STUDY_END_SCHEMA] = Field(alias="schema")
    study_id: Digest
    version: int = Field(ge=1, description="The newest version. The end holds for it and "
                                           "for the versions before it.")
    ends_at: Timestamp
    at: Timestamp
    signature: Signature


class Member(Signed):
    member: MemberId
    ls_aai_id: Subject
    signing_key: SigningKey
    result_key: AgeRecipient
    binding_token: Token


class ResultMember(Signed):
    member: MemberId
    result_key: AgeRecipient


class StudyNode(Signed):
    node: NodeName
    encryption_key: Digest
    datasets: list[Annotated[str, StringConstraints(max_length=MAX_ID_CHARS)]] = Field(
        max_length=MAX_DATASETS
    )


class OutputRules(Signed):
    aggregates_only: bool
    min_count: int
    types: list[Annotated[str, StringConstraints(max_length=32)]] = Field(max_length=64)
    max_bytes: int


class StudyVersion(Signed):
    """One version of a study, signed by its proposer."""

    study_id: Digest
    version: int = Field(ge=1)
    previous_digest: Digest | None = None
    name: Name | None = None
    goal: Text
    starts_at: Timestamp | None = Field(None, description="To be read only: no node holds to it.")
    members: list[Member | ResultMember] = Field(min_length=1, max_length=MAX_MEMBERS)
    nodes: list[StudyNode] = Field(min_length=1, max_length=MAX_NODES)
    output_rules: OutputRules
    result_recipients: Literal["submitter", "all_members"]
    ends_at: Timestamp
    proposer: MemberId
    signature: Signature

    @model_validator(mode="after")
    def _members_are_unique_and_the_proposer_can_run(self) -> Self:
        ids = [m.member for m in self.members]
        if len(set(ids)) != len(ids):
            raise ValueError("each member is listed once")
        nodes = [n.node for n in self.nodes]
        if len(set(nodes)) != len(nodes):
            raise ValueError("each node is listed once")
        if not any(isinstance(m, Member) and m.member == self.proposer for m in self.members):
            raise ValueError("the proposer is a member who can run jobs")
        return self


class SealedToken(Signed):
    enc: Literal["age-x25519"]
    ciphertext: str = Field(min_length=1, max_length=MAX_SEALED_TOKEN_CHARS)


class AcceptedLicense(Signed):
    id: int
    digest: Digest


class Acceptance(Signed):
    study_id: Digest
    version: int
    digest: Digest
    member: MemberId
    sealed_tokens: dict[NodeName, Digest] = Field(default={}, max_length=MAX_NODES)
    licenses: dict[NodeName, list[AcceptedLicense]] = Field(default={}, max_length=MAX_NODES)
    at: Timestamp
    signature: Signature

    @model_validator(mode="after")
    def _each_license_once(self) -> Self:
        for node, licenses in self.licenses.items():
            if len(licenses) > MAX_LICENSES:
                raise ValueError(f"at most {MAX_LICENSES} licenses for {node}")
            ids = [license.id for license in licenses]
            if len(set(ids)) != len(ids):
                raise ValueError(f"each license is named once for {node}")
        return self


def _sha256_of_base64(value: str) -> str:
    try:
        raw = base64.b64decode(value, validate=True)
    except binascii.Error:
        raise ValueError("not base64") from None
    return "sha256:" + hashlib.sha256(raw).hexdigest()


class AcceptanceSubmission(BaseModel):
    """An acceptance and the sealed token for each node it names."""

    model_config = ConfigDict(extra="forbid")

    acceptance: Acceptance
    sealed_tokens: dict[NodeName, SealedToken] = Field(max_length=MAX_NODES)

    @model_validator(mode="after")
    def _one_token_per_node_named(self) -> Self:
        if set(self.sealed_tokens) != set(self.acceptance.sealed_tokens):
            raise ValueError("one sealed token for each node the acceptance names")
        for node, token in self.sealed_tokens.items():
            if self.acceptance.sealed_tokens[node] != _sha256_of_base64(token.ciphertext):
                raise ValueError(f"the sealed token for {node} is not the one the acceptance names")
        return self


class ToolData(Signed):
    repo: str = Field(max_length=512)
    paramValues: dict[str, Any]


class WorkflowNode(Signed):
    id: str = Field(max_length=128)
    type: Literal["workflowNode", "inputWorkflowNode", "outputWorkflowNode"]
    data: ToolData | None = None


class WorkflowEdge(Signed):
    source: str = Field(max_length=128)
    sourceHandle: str = Field(max_length=128)
    target: str = Field(max_length=128)
    targetHandle: str | None = Field(None, max_length=128)


class Workflow(Signed):
    nodes: list[WorkflowNode] = Field(max_length=MAX_WORKFLOW_NODES)
    edges: list[WorkflowEdge] = Field(max_length=MAX_WORKFLOW_NODES * 4)


def _small_canvas(value: dict) -> dict:
    try:
        size = len(canonical(value))
    except rfc8785.CanonicalizationError:
        raise ValueError("the canvas is not plain JSON") from None
    if size > MAX_CANVAS_BYTES:
        raise ValueError(f"the canvas is over {MAX_CANVAS_BYTES} bytes")
    return value


class About(BaseModel):
    """How the editor shows a workflow. Neither signed nor in its digest."""

    model_config = ConfigDict(extra="forbid", strict=True)

    name: Name
    canvas: Annotated[dict[str, Any], AfterValidator(_small_canvas)]


class AddWorkflow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    study_version: int
    workflow: Workflow
    about: About | None = None
    # False keeps the workflow in the study without asking its nodes yet.
    ask: bool = Field(True, strict=True)


class VersionDecision(Signed):
    """A node's signed decision on a study or workflow version (biochef.node-decision.v1)."""

    schema_: Literal[DECISION_SCHEMA] = Field(alias="schema")
    node: NodeName
    subject_type: Literal["study_version", "workflow_version"]
    subject_id: str = Field(max_length=128)
    subject_hash: Digest | None
    action: Literal["approve", "refuse", "withdraw"]
    user: str = Field(max_length=256)
    comment: str | None = Field(max_length=MAX_TEXT_CHARS)
    at: Timestamp
    reason: Literal["superseded"] | None
    dac_confirmed: Literal[True] | None = None
    # Of the study version a workflow is decided for: one workflow can be in several studies.
    study_digest: Digest | None = None

    @model_validator(mode="after")
    def _dac_only_on_study_approval(self) -> Self:
        study_approval = self.subject_type == "study_version" and self.action == "approve"
        if study_approval != (self.dac_confirmed is True):
            raise ValueError("dac_confirmed belongs to a study approval, which needs it")
        return self

    @model_validator(mode="after")
    def _study_only_on_a_workflow(self) -> Self:
        if (self.subject_type == "workflow_version") != (self.study_digest is not None):
            raise ValueError("study_digest belongs to a decision on a workflow, which needs it")
        return self


class Approval(Signed):
    """A node's decision as the coordinator passes it on, unchanged."""

    decision_id: int
    decision: VersionDecision
    signature: Ed25519Signature


# Checking


def canonical(document: Any) -> bytes:
    """The exact bytes a signature or a digest covers (RFC 8785)."""
    return rfc8785.dumps(document)


def unsigned(document: dict) -> dict:
    return {key: value for key, value in document.items() if key != "signature"}


def digest(document: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical(document)).hexdigest()


def study_id_of(draft: dict) -> str:
    """The study ID: the SHA-256 of the signed draft, signature included."""
    return digest(draft)


def version_digest(version: dict) -> str:
    """What nodes approve: the SHA-256 of the version without its signature."""
    return digest(unsigned(version))


def _b64url(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def es256_valid(jwk: dict, document: dict) -> bool:
    """Whether the document's signature is jwk's over its RFC 8785 form without it."""
    signature = document.get("signature")
    if not isinstance(signature, dict) or signature.get("alg") != "ES256":
        return False
    try:
        raw = _b64url(signature["sig"])
        if len(raw) != 64:
            return False
        key = ec.EllipticCurvePublicNumbers(
            int.from_bytes(_b64url(jwk["x"]), "big"),
            int.from_bytes(_b64url(jwk["y"]), "big"),
            ec.SECP256R1(),
        ).public_key()
        der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
        key.verify(der, canonical(unsigned(document)), ec.ECDSA(hashes.SHA256()))
    except (KeyError, TypeError, ValueError, binascii.Error, InvalidSignature):
        return False
    return True


def ed25519_valid(key: Ed25519PublicKey, document: Any, signature: str) -> bool:
    """Whether signature (base64url, no padding) is key's over document's RFC 8785 form."""
    try:
        key.verify(_b64url(signature), canonical(document))
    except (InvalidSignature, ValueError, binascii.Error):
        return False
    return True


def member_keys_nonce(signing_key: dict, result_key: str) -> str:
    """The nonce of a binding token, as the editor asks for it and agents check it
    (biochef-agent node/identity.py)."""
    data = canonical({
        "v": MEMBER_KEYS_SCHEMA,
        "result_key": result_key,
        "signing_key": {"crv": "P-256", "kty": "EC", "x": signing_key["x"], "y": signing_key["y"]},
    })
    return base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()


SAFE_ID = re.compile(r"^sha256:[0-9a-f]{64}$")
