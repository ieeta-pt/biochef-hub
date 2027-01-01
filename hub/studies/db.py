"""The registry's tables. Each document is kept as the RFC 8785 bytes of what was signed.

Postgres in every deployment. The tests also run on SQLite.
"""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    create_engine,
    event,
    text,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker


class Base(DeclarativeBase):
    pass


class Study(Base):
    __tablename__ = "studies"

    study_id: Mapped[str] = mapped_column(String(71), primary_key=True)
    draft: Mapped[bytes] = mapped_column(LargeBinary)
    proposer: Mapped[str] = mapped_column(String(600), index=True)
    goal: Mapped[str] = mapped_column(String(4000))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # From the latest version: when the study ends, and when it is deleted.
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delete_after: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )


class JoinRequest(Base):
    __tablename__ = "join_requests"
    __table_args__ = (UniqueConstraint("study_id", "person"),)

    digest: Mapped[str] = mapped_column(String(71), primary_key=True)
    study_id: Mapped[str] = mapped_column(
        ForeignKey("studies.study_id", ondelete="CASCADE"), index=True
    )
    person: Mapped[str] = mapped_column(String(600))
    role: Mapped[str] = mapped_column(String(32))
    document: Mapped[bytes] = mapped_column(LargeBinary)
    accepted: Mapped[bool] = mapped_column(Boolean, default=False)
    stored_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # A member who left. The request stays: the versions that name them are signed, and a
    # node that has not checked one yet needs it.
    left_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Invitation(Base):
    """An invitation to join a study, sent by email. Only the hash of its secret is kept."""

    __tablename__ = "invitations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    study_id: Mapped[str] = mapped_column(
        ForeignKey("studies.study_id", ondelete="CASCADE"), index=True
    )
    # Deleted once it is no longer needed; the invitation stays without it.
    email: Mapped[str | None] = mapped_column(String(254), nullable=True)
    role: Mapped[str] = mapped_column(String(32))
    secret_hash: Mapped[str] = mapped_column(String(64), unique=True)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    emailed: Mapped[bool] = mapped_column(Boolean, default=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # The join request of who used it: the one they sent last, if they changed keys.
    join_request: Mapped[str | None] = mapped_column(String(71), nullable=True)
    declined_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    canceled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Version(Base):
    __tablename__ = "versions"

    study_id: Mapped[str] = mapped_column(
        ForeignKey("studies.study_id", ondelete="CASCADE"), primary_key=True
    )
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    digest: Mapped[str] = mapped_column(String(71), unique=True)
    document: Mapped[bytes] = mapped_column(LargeBinary)
    stored_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class VersionNode(Base):
    """Which nodes a version names, so that a node's pending items are one query."""

    __tablename__ = "version_nodes"

    study_id: Mapped[str] = mapped_column(String(71), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    node: Mapped[str] = mapped_column(String(64), primary_key=True, index=True)
    __table_args__ = (
        ForeignKeyConstraint(
            ["study_id", "version"], ["versions.study_id", "versions.version"], ondelete="CASCADE"
        ),
    )


class StudyEnd(Base):
    """The proposer's signed end of a study, for one version and those before it."""

    __tablename__ = "study_ends"
    __table_args__ = (
        ForeignKeyConstraint(
            ["study_id", "version"], ["versions.study_id", "versions.version"], ondelete="CASCADE"
        ),
    )

    study_id: Mapped[str] = mapped_column(String(71), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    document: Mapped[bytes] = mapped_column(LargeBinary)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # The latest date of that version and those before it. After it every node has stopped by
    # itself, and none is sent this.
    needed_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    stored_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Acceptance(Base):
    __tablename__ = "acceptances"
    __table_args__ = (UniqueConstraint("study_id", "version", "member"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    study_id: Mapped[str] = mapped_column(
        ForeignKey("studies.study_id", ondelete="CASCADE"), index=True
    )
    version: Mapped[int] = mapped_column(Integer)
    member: Mapped[str] = mapped_column(String(64))
    person: Mapped[str] = mapped_column(String(600))
    document: Mapped[bytes] = mapped_column(LargeBinary)
    # {node: sealed token}: each node gets only its own.
    sealed_tokens: Mapped[bytes] = mapped_column(LargeBinary)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    stored_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    def tokens(self) -> dict:
        return json.loads(self.sealed_tokens)


class Workflow(Base):
    """A workflow in one version of a study. The same one can be in several versions, and its
    nodes decide on it again in each."""

    __tablename__ = "workflows"
    __table_args__ = (UniqueConstraint("study_id", "study_version", "digest"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    study_id: Mapped[str] = mapped_column(
        ForeignKey("studies.study_id", ondelete="CASCADE"), index=True
    )
    study_version: Mapped[int] = mapped_column(Integer)
    digest: Mapped[str] = mapped_column(String(71), index=True)
    document: Mapped[bytes] = mapped_column(LargeBinary)
    added_by: Mapped[str] = mapped_column(String(600))
    withdrawn: Mapped[bool] = mapped_column(Boolean, default=False)
    stored_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # The editor's name and drawing of it, as sent: neither signed nor in the digest.
    about: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    # When its nodes were asked to approve it. Until then they are not shown it.
    asked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Decision(Base):
    """A node's signed decision, as the node signed it. Known by node and decision_id."""

    __tablename__ = "decisions"

    node: Mapped[str] = mapped_column(String(64), primary_key=True)
    decision_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    study_id: Mapped[str] = mapped_column(
        ForeignKey("studies.study_id", ondelete="CASCADE"), index=True
    )
    # The version it is about, or the one it decides a workflow for.
    study_version: Mapped[int] = mapped_column(Integer)
    subject_type: Mapped[str] = mapped_column(String(32))
    subject_hash: Mapped[str] = mapped_column(String(71), index=True)
    action: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    document: Mapped[bytes] = mapped_column(LargeBinary)
    signature: Mapped[str] = mapped_column(String(86))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    stored_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Statement(Base):
    """The latest signed statement of a study's newest version."""

    __tablename__ = "statements"

    study_id: Mapped[str] = mapped_column(
        ForeignKey("studies.study_id", ondelete="CASCADE"), primary_key=True
    )
    version: Mapped[int] = mapped_column(Integer)
    document: Mapped[bytes] = mapped_column(LargeBinary)
    signature: Mapped[str] = mapped_column(String(86))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


def utc(moment: datetime | None) -> datetime | None:
    """SQLite gives dates back without their zone; every date here is UTC."""
    if moment is None or moment.tzinfo is not None:
        return moment
    return moment.replace(tzinfo=timezone.utc)


def select_one():
    return text("SELECT 1")


def make_engine(url: str) -> Engine:
    engine = create_engine(url, pool_pre_ping=True)
    if engine.dialect.name == "sqlite":
        @event.listens_for(engine, "connect")
        def _foreign_keys(connection, _record):
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()
    return engine


class Database:
    def __init__(self, engine: Engine):
        self.engine = engine
        self._sessions = sessionmaker(engine, expire_on_commit=False)

    @contextmanager
    def session(self) -> Iterator[Session]:
        with self._sessions() as session, session.begin():
            yield session
