"""Run via python -m app.cleanup_demos in a scheduled maintenance job."""
import asyncio

from app.main import app  # noqa: F401 - register all model relationships
from app.services.local_demo import sweep

if __name__ == "__main__":
    asyncio.run(sweep())
