"""Production build guard. This must work in a standalone Vercel checkout."""

import json
import os
import time
import tomllib
from pathlib import Path
from urllib.request import Request, urlopen

from app.releases import RELEASES, validate_history, version_key


def check_upgrade(version: str, live: dict) -> None:
    if live.get("status") != "ok" or live.get("database") != "ok":
        raise ValueError("Cannot verify the production API")
    if version_key(version) <= version_key(live["version"]):
        raise ValueError(f"Release {version} must be newer than production {live['version']}")


def production_health() -> dict:
    req = Request("https://api.markovagent.app/health", headers={"Cache-Control": "no-cache"})
    for attempt in range(3):
        try:
            with urlopen(req, timeout=8) as response:
                return json.load(response)
        except (OSError, ValueError):
            if attempt == 2:
                raise
            time.sleep(1 + attempt)


if __name__ == "__main__":
    project = tomllib.loads(Path("pyproject.toml").read_text())["project"]
    version = project["version"]
    validate_history(version, RELEASES)
    if os.getenv("VERCEL_ENV") not in {"development", "preview"}:
        check_upgrade(version, production_health())
    print(f"Release gate passed for API {version} (ru, en)")
