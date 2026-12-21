"""python -m studies members|internal|migrate|health

- members: the members' API, on port 8080
- internal: the coordinator's API, on port 8081, over TLS and only for the coordinator's
  certificate. It brings the database up to date first.
- migrate: brings the database up to date, and stops
- health: whether the API in this container answers, for the image's health check
"""

import logging
import socket
import ssl
import sys
import urllib.request
from pathlib import Path

import uvicorn
from alembic import command
from alembic.config import Config

from studies import db
from studies.app import internal_app, members_app
from studies.config import Settings

MIGRATIONS = Path(__file__).parent / "migrations"


def migrate(settings: Settings) -> None:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    config.attributes["url"] = settings.database()
    command.upgrade(config, "head")


def mutual_tls(settings: Settings) -> dict:
    """What makes uvicorn serve only whoever holds the coordinator's certificate. That
    certificate is the only one trusted, so there is no authority that could sign another."""
    files = {name: getattr(settings, name) for name in
             ("internal_cert_file", "internal_key_file", "coordinator_cert_file")}
    missing = [f"STUDIES_{name.upper()}" for name, path in files.items() if path is None]
    if missing:
        raise RuntimeError(f"{', '.join(missing)} required")
    return {"ssl_certfile": files["internal_cert_file"], "ssl_keyfile": files["internal_key_file"],
            "ssl_ca_certs": files["coordinator_cert_file"], "ssl_cert_reqs": ssl.CERT_REQUIRED}


def answers_over_tls(settings: Settings, port: int = 8081) -> bool:
    """Whether the coordinator's API is up with its own certificate. It ends this
    connection right after the handshake, since the container has no client certificate."""
    context = ssl.create_default_context(cafile=settings.internal_cert_file)
    context.check_hostname = False
    try:
        with (socket.create_connection(("127.0.0.1", port), timeout=4) as plain,
              context.wrap_socket(plain)):
            return True
    except OSError:
        return False


def health() -> int:
    settings = Settings()
    if settings.internal_cert_file is None:
        try:
            with urllib.request.urlopen("http://127.0.0.1:8080/healthz", timeout=4):
                return 0
        except OSError:
            return 1
    if not answers_over_tls(settings):
        return 1
    with db.Database(db.make_engine(settings.database())).session() as session:
        session.execute(db.select_one())
    return 0


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    what = argv[0] if argv else ""
    if what == "health":
        return health()
    if what not in ("members", "internal", "migrate"):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    settings = Settings()
    if what == "migrate":
        migrate(settings)
        return 0
    if what == "members":
        uvicorn.run(members_app(settings), host="0.0.0.0", port=8080, proxy_headers=True,
                    forwarded_allow_ips="*", server_header=False)
        return 0
    tls = mutual_tls(settings)
    migrate(settings)
    uvicorn.run(internal_app(settings), host="0.0.0.0", port=8081, server_header=False, **tls)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
