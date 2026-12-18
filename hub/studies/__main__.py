"""python -m studies members|internal|migrate|health

- members: the members' API, on port 8080
- internal: the coordinator's API, on port 8081. It brings the database up to date first.
- migrate: brings the database up to date, and stops
- health: whether the API in this container answers, for the image's health check
"""

import logging
import sys
import urllib.request
from pathlib import Path

import uvicorn
from alembic import command
from alembic.config import Config

from studies.app import internal_app, members_app
from studies.config import Settings

MIGRATIONS = Path(__file__).parent / "migrations"


def migrate(settings: Settings) -> None:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    config.attributes["url"] = settings.database()
    command.upgrade(config, "head")


def health() -> int:
    for port in (8080, 8081):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=4):
                return 0
        except OSError:
            continue
    return 1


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
    migrate(settings)
    uvicorn.run(internal_app(settings), host="0.0.0.0", port=8081, server_header=False)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
