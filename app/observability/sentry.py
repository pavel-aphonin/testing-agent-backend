"""Optional error reporting. Only source locations and controlled labels leave the API."""

from __future__ import annotations

import logging
import re

import sentry_sdk
from sentry_sdk.integrations.asyncio import AsyncioIntegration
from sentry_sdk.integrations.logging import LoggingIntegration

logger = logging.getLogger(__name__)
_initialised = False


def _symbol(value: object) -> str:
    return value if isinstance(value, str) and re.fullmatch(r"[\w.<>]{1,128}", value) else "unknown"


def _safe_event(event, hint):
    # Rebuild rather than redact: exception messages, SQL parameters, headers,
    # locals, arbitrary log extras, attachments and breadcrumbs are untrusted.
    hint.pop("attachments", None)
    clean = {
        k: event[k]
        for k in ("event_id", "timestamp", "platform", "level", "environment", "release")
        if k in event
    }
    clean["tags"] = {"service": "markov-api"}
    values = []
    for exc in (event.get("exception") or {}).get("values", []):
        frames = []
        for f in (exc.get("stacktrace") or {}).get("frames", []):
            frames.append(
                {
                    "module": _symbol(f.get("module")),
                    "function": _symbol(f.get("function")),
                    "lineno": f.get("lineno"),
                    "in_app": bool(f.get("in_app")),
                }
            )
        values.append({"type": _symbol(exc.get("type")), "stacktrace": {"frames": frames}})
    if values:
        clean["exception"] = {"values": values}
    else:
        # Preserve grouping for log-only errors without forwarding free text.
        clean["message"] = "Server error in " + _symbol(event.get("logger"))
    return clean


def _safe_span(span, hint):
    attributes = span.get("attributes") or {}
    op = attributes.get("sentry.op")
    if op not in ("http.server", "http.client", "db", "middleware.starlette", "function"):
        op = "other"
    span["name"] = op
    span["attributes"] = {"sentry.op": op}
    return span


def init_sentry(
    dsn: str,
    *,
    environment: str = "dev",
    release: str = "",
    traces_sample_rate: float = 0.0,
) -> bool:
    global _initialised
    if _initialised:
        return True
    if not dsn or not dsn.strip():
        return False
    try:
        sentry_sdk.init(
            dsn=dsn.strip(),
            environment=environment,
            release=release or None,
            traces_sample_rate=traces_sample_rate,
            trace_propagation_targets=[],
            integrations=[
                LoggingIntegration(level=None, event_level=logging.ERROR),
                AsyncioIntegration(),
            ],
            data_collection={
                "user_info": False,
                "cookies": {"mode": "off"},
                "http_headers": {"request": {"mode": "off"}},
                "http_bodies": [],
                "url_query_params": {"mode": "off"},
                "gen_ai": {"inputs": False, "outputs": False},
                "mcp": {"inputs": False, "outputs": False},
                "graphql": {"document": False, "variables": False},
                "database_query_data": False,
                "stack_frame_variables": False,
                "frame_context_lines": 0,
                "queues": False,
            },
            max_request_body_size="never",
            auto_session_tracking=False,
            max_breadcrumbs=0,
            before_send=_safe_event,
            before_send_span=_safe_span,
            before_send_log=lambda *_: None,
            before_send_metric=lambda *_: None,
        )
    except Exception as exc:  # noqa: BLE001 - optional diagnostics must fail open
        # Do not print even an invalid DSN. Observability cannot block sign-in.
        logger.warning("Sentry initialization failed (%s)", type(exc).__name__)
        return False
    _initialised = True
    logger.info("Sentry enabled (env=%s, release=%s)", environment, release)
    return True


class MarkovApiVerification(Exception):
    """Controlled deployment check, separate from application failures."""


def verify_release():
    if not _initialised:
        return
    try:
        try:
            raise MarkovApiVerification()
        except MarkovApiVerification as check:
            event_id = sentry_sdk.capture_exception(check)
        sentry_sdk.flush(timeout=3)
        logger.info("Sentry verification event %s", event_id)
    except Exception as exc:  # noqa: BLE001 - telemetry must fail open
        logger.warning("Sentry verification unavailable (%s)", type(exc).__name__)
