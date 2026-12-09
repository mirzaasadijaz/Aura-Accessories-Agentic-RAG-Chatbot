"""ASGI entry point: ``uvicorn main:app``."""

import logging
import os

from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

from aura.api import create_app  # noqa: E402  (configuration must load before the app)

app = create_app()
