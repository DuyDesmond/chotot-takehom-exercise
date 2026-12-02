from __future__ import annotations

import logging

import uvicorn

from moderation.api.app import create_app
from moderation.config import Settings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)

app = create_app()


def main() -> None:
    settings = Settings.from_env()
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=settings.port,
        log_level="info",
    )


if __name__ == "__main__":
    main()
