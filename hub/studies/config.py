"""Settings, from the environment. Every variable starts with STUDIES_; .env.example lists them.

Secrets are read from files (the *_FILE settings), never from the variables themselves.
"""

from pathlib import Path
from typing import Literal
from urllib.parse import quote

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DRIVER = "postgresql+psycopg://"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="STUDIES_", extra="ignore")

    database_url: str = Field(
        description="Where Postgres is, as postgresql+psycopg://user@host:5432/database, "
        "with no password: that comes from database_password_file."
    )
    database_password_file: Path | None = Field(
        None, description="A file holding the database password."
    )

    # The members' API
    oidc_issuers: list[str] = Field(
        default=["https://login.aai.lifescience-ri.eu/oidc/"],
        description="The identity providers whose ID tokens members bring, as a JSON list. "
        "LS Login by default.",
    )
    oidc_audience: str = Field(
        "", description="The editor's client id there: the aud of members' ID tokens."
    )
    editor_origins: list[str] = Field(
        default=[], description="The editor's origins, which browsers may call from (CORS)."
    )

    # Invitations: the editor's address their links open, and the mail server that sends
    # them. With no host they are made all the same, and the proposer sends the link.
    editor_url: str = Field(
        "", description="The editor's address in invitation links. The first editor origin "
        "if empty."
    )
    smtp_host: str = Field("", description="The mail server that sends invitations.")
    smtp_port: int = Field(587, ge=1, le=65535)
    smtp_tls: Literal["starttls", "tls", "none"] = "starttls"
    smtp_user: str = ""
    smtp_password_file: Path | None = Field(
        None, description="A file holding the mail server's password."
    )
    mail_from: str = Field("", description="The address invitations come from.")

    # The coordinator's API
    internal_cert_file: Path | None = Field(
        None, description="This API's own certificate, in PEM, which the coordinator checks."
    )
    internal_key_file: Path | None = Field(None, description="Its private key, in PEM.")
    coordinator_cert_file: Path | None = Field(
        None, description="The coordinator's client certificate, in PEM. A connection that "
        "shows another, or none, is refused. Two in one file while it is being replaced."
    )
    statement_key_file: Path | None = Field(
        None, description="The Ed25519 private key, in PEM, that signs the latest-version "
        "statements."
    )
    statement_minutes: int = Field(60, ge=5, le=24 * 60)
    site_list_registry: str = Field(
        "", description="The registry the site list is published to, as https://host. "
        "Node decisions are checked against the node keys it lists."
    )
    site_list_public_key_file: Path | None = Field(
        None, description="The site list's Ed25519 public key, in PEM."
    )

    keep_ended_days: int = Field(
        90, ge=0, description="Days an ended study stays readable before it is deleted."
    )

    @field_validator("database_url")
    @classmethod
    def _postgres(cls, url: str) -> str:
        if not (url.startswith(DRIVER) or url.startswith("sqlite")):
            raise ValueError(f"must start with {DRIVER}")
        return url

    def database(self) -> str:
        if self.database_password_file is None or not self.database_url.startswith(DRIVER):
            return self.database_url
        password = quote(self.database_password_file.read_text().strip(), safe="")
        rest = self.database_url[len(DRIVER):]
        user, at, host = rest.partition("@")
        if not at or ":" in user:
            raise ValueError("STUDIES_DATABASE_URL names its user, and no password")
        return f"{DRIVER}{user}:{password}@{host}"
