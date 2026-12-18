"""/api/runs/{run_id}/defects and /api/internal/defects.

Two endpoints:

- ``GET /api/runs/{run_id}/defects`` — list defects for a run, filterable
  by priority/severity *code* and kind. Used by the Defects tab on the
  run results page.
- ``POST /api/internal/defects`` — worker posts a new defect it detected.
  Protected by WORKER_TOKEN, same as other ``/internal`` endpoints.

PER-120: priority and severity are now reference rows. Filters accept
their codes (``urgent``, ``blocker``, …) so the URL stays human-readable;
sort order comes from the referenced row's ``sort_order`` column.
"""

from __future__ import annotations

import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi import status as http_status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.internal_runs import require_worker_token
from app.auth.users import current_active_user
from app.db import get_async_session
from app.i18n_content import localize_ref_item, pick_request_lang
from app.models.defect import (
    DefectKind,
    DefectModel,
    DefectPriorityRef,
    DefectSeverityRef,
)
from app.models.reference import RefDefectStatus
from app.models.run import Run
from app.models.user import User
from app.schemas.defect import (
    DefectCreate,
    DefectRead,
    DefectRefRead,
    DefectTriageUpdate,
)

logger = logging.getLogger(__name__)

# Public router — mounted under /api (defects are listed per run)
public_router = APIRouter(prefix="/api/runs", tags=["defects"])
# Worker-token router — mounted under /api/internal
internal_router = APIRouter(
    prefix="/api/internal/defects", tags=["defects", "internal"]
)


# Codes used when the worker posts a defect with an unknown priority /
# severity code. Match the migration seed (``medium`` / ``major``).
_DEFAULT_PRIORITY_CODE = "medium"
_DEFAULT_SEVERITY_CODE = "major"


async def _resolve_ref(
    session: AsyncSession,
    model: type[DefectPriorityRef] | type[DefectSeverityRef],
    code: str,
    fallback_code: str,
) -> DefectPriorityRef | DefectSeverityRef:
    """Look the reference row up by ``code``; fall back to the default
    if unknown. Logs the miss so the operator can fix the agent prompt
    instead of silently demoting every defect."""
    row = (
        await session.execute(select(model).where(model.code == code))
    ).scalar_one_or_none()
    if row is not None:
        return row
    logger.warning(
        "Unknown %s code %r posted by worker; falling back to %r",
        model.__tablename__, code, fallback_code,
    )
    fallback = (
        await session.execute(select(model).where(model.code == fallback_code))
    ).scalar_one_or_none()
    if fallback is None:
        # Both the requested code AND the default are missing — the
        # reference table is broken. Surface it instead of crashing on
        # the FK insert with a less-helpful error.
        raise HTTPException(
            status_code=500,
            detail=(
                f"{model.__tablename__} reference is empty or missing "
                f"the {fallback_code!r} default; reseed the migration."
            ),
        )
    return fallback


async def _load_status_map(session: AsyncSession) -> dict[str, RefDefectStatus]:
    rows = (await session.execute(select(RefDefectStatus))).scalars().all()
    return {row.code: row for row in rows}


def _serialize_defect(
    defect: DefectModel,
    status_map: dict[str, RefDefectStatus],
    lang: str,
) -> DefectRead:
    st_code = (defect.status or "open").strip().lower() or "open"
    st_row = status_map.get(st_code) or status_map.get("open")
    st_ref = (
        DefectRefRead.model_validate(
            localize_ref_item("defect-statuses", st_row, lang)
        )
        if st_row is not None
        else None
    )
    prio_ref = DefectRefRead.model_validate(
        localize_ref_item("defect-priorities", defect.priority, lang)
    )
    sev_ref = DefectRefRead.model_validate(
        localize_ref_item("defect-severities", defect.severity, lang)
    )
    return DefectRead(
        id=defect.id,
        run_id=defect.run_id,
        step_idx=defect.step_idx,
        screen_id_hash=defect.screen_id_hash,
        screen_name=defect.screen_name,
        priority=prio_ref,
        severity=sev_ref,
        kind=defect.kind,
        status=st_code,
        status_ref=st_ref,
        title=defect.title,
        description=defect.description,
        screenshot_path=defect.screenshot_path,
        external_ticket_id=defect.external_ticket_id,
        llm_analysis_json=defect.llm_analysis_json,
        created_at=defect.created_at,
    )


@public_router.get("/{run_id}/defects", response_model=list[DefectRead])
async def list_run_defects(
    run_id: UUID,
    request: Request,
    user: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
    priority: Annotated[
        str | None,
        Query(
            description=(
                "Filter by priority code (e.g. `urgent`, `high`); "
                "omit for all."
            ),
        ),
    ] = None,
    severity: Annotated[
        str | None,
        Query(
            description=(
                "Filter by severity code (e.g. `blocker`, `critical`); "
                "omit for all."
            ),
        ),
    ] = None,
    kind: Annotated[
        str | None,
        Query(description="Filter by defect kind (functional, ui, ...)"),
    ] = None,
    status: Annotated[
        str | None,
        Query(
            description=(
                "Filter by triage status code (e.g. `open`, `confirmed`, `resolved`); "
                "omit for all."
            ),
        ),
    ] = None,
) -> list[DefectRead]:
    """List defects for a run, optionally filtered by priority code,
    severity code, kind, and triage status.

    Results are sorted by ``priority.sort_order`` ascending (most urgent
    first), then by step order — matches how a QA triages.
    """
    lang = pick_request_lang(request)
    run = (
        await session.execute(select(Run).where(Run.id == run_id))
    ).scalar_one_or_none()
    if run is None:
        raise HTTPException(status_code=404, detail="Запуск не найден")
    from app.api.runs import _can_access_run
    if not await _can_access_run(user, run, session):
        raise HTTPException(status_code=403, detail="Нет доступа к этому запуску")

    stmt = select(DefectModel).where(DefectModel.run_id == run_id)
    if priority:
        stmt = stmt.join(DefectPriorityRef, DefectModel.priority_id == DefectPriorityRef.id).where(
            DefectPriorityRef.code == priority
        )
    if severity:
        stmt = stmt.join(DefectSeverityRef, DefectModel.severity_id == DefectSeverityRef.id).where(
            DefectSeverityRef.code == severity
        )
    if kind:
        stmt = stmt.where(DefectModel.kind == kind)
    if status:
        stmt = stmt.where(DefectModel.status == status.strip().lower())

    # Highest urgency first, then chronological. Sort comes from the
    # referenced priority row so admins can re-order the scale without
    # touching defect rows.
    if not priority:
        stmt = stmt.join(
            DefectPriorityRef, DefectModel.priority_id == DefectPriorityRef.id
        )
    stmt = stmt.order_by(
        DefectPriorityRef.sort_order.asc(),
        DefectModel.step_idx.asc(),
    )

    defects = list((await session.execute(stmt)).scalars().unique().all())
    status_map = await _load_status_map(session)
    return [_serialize_defect(d, status_map, lang) for d in defects]


@public_router.patch("/{run_id}/defects/{defect_id}", response_model=DefectRead)
async def update_run_defect(
    run_id: UUID,
    defect_id: UUID,
    payload: DefectTriageUpdate,
    request: Request,
    user: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> DefectRead:
    """Update triage status and/or external ticket link for a defect."""
    lang = pick_request_lang(request)
    run = (
        await session.execute(select(Run).where(Run.id == run_id))
    ).scalar_one_or_none()
    if run is None:
        raise HTTPException(status_code=404, detail="Запуск не найден")
    from app.api.runs import _can_access_run
    if not await _can_access_run(user, run, session):
        raise HTTPException(status_code=403, detail="Нет доступа к этому запуску")
    if not user.is_superuser and not (
        {"defects.edit", "runs.edit"} & set(user.permissions or [])
    ):
        raise HTTPException(status_code=403, detail="Недостаточно прав")

    defect = (
        await session.execute(
            select(DefectModel).where(
                DefectModel.id == defect_id,
                DefectModel.run_id == run_id,
            )
        )
    ).scalar_one_or_none()
    if defect is None:
        raise HTTPException(status_code=404, detail="Дефект не найден")

    status_map = await _load_status_map(session)
    if "status" in payload.model_fields_set and payload.status is not None:
        new_status = payload.status.strip().lower()
        valid_codes = set(status_map.keys()) | {
            "open",
            "confirmed",
            "in_progress",
            "resolved",
            "false_positive",
            "wont_fix",
        }
        if new_status not in valid_codes:
            raise HTTPException(
                status_code=422,
                detail=f"Неизвестный статус дефекта: {payload.status}",
            )
        defect.status = new_status

    if "external_ticket_id" in payload.model_fields_set:
        cleaned = (
            payload.external_ticket_id.strip()
            if payload.external_ticket_id is not None
            else None
        )
        defect.external_ticket_id = cleaned or None

    await session.commit()
    await session.refresh(defect)
    return _serialize_defect(defect, status_map, lang)


@internal_router.post(
    "",
    response_model=DefectRead,
    status_code=http_status.HTTP_201_CREATED,
    dependencies=[Depends(require_worker_token)],
)
async def create_defect(
    payload: DefectCreate,
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> DefectRead:
    """Worker posts a defect it detected during exploration.

    The worker's defect detector (LLM analysis of an observed failure)
    fills in title/description/priority_code/severity_code/kind. Infra
    noise (network drops, unloaded screens) is filtered out on the
    worker side — it should never reach here with kind=infra_noise
    unless we explicitly want to keep it for debugging.
    """
    # Verify run exists (FK would catch it anyway, but this gives a
    # nicer error than a DB constraint violation).
    run_exists = (
        await session.execute(select(Run.id).where(Run.id == payload.run_id))
    ).scalar_one_or_none()
    if run_exists is None:
        raise HTTPException(status_code=404, detail="Run not found")

    # Resolve `kind` against RefDefectKind dictionary (allowing custom admin kinds)
    from app.models.reference import RefDefectKind

    kind = (payload.kind or "functional").strip().lower()
    known_kind = (
        await session.execute(select(RefDefectKind.code).where(RefDefectKind.code == kind))
    ).scalar_one_or_none()
    if not known_kind:
        try:
            DefectKind(kind)
        except ValueError:
            kind = DefectKind.FUNCTIONAL.value

    _LEGACY_PRIO_MAP = {"p0": "urgent", "p1": "high", "p2": "medium", "p3": "low"}
    raw_p = (payload.priority or payload.priority_code or _DEFAULT_PRIORITY_CODE).strip().lower()
    prio_code = _LEGACY_PRIO_MAP.get(raw_p, raw_p)
    raw_s = (payload.severity or payload.severity_code or _DEFAULT_SEVERITY_CODE).strip().lower()
    sev_code = {"p0": "blocker", "p1": "critical", "p2": "major", "p3": "minor"}.get(raw_s, raw_s)

    priority = await _resolve_ref(
        session, DefectPriorityRef,
        prio_code, _DEFAULT_PRIORITY_CODE,
    )
    severity = await _resolve_ref(
        session, DefectSeverityRef,
        sev_code, _DEFAULT_SEVERITY_CODE,
    )

    defect = DefectModel(
        run_id=payload.run_id,
        step_idx=payload.step_idx,
        screen_id_hash=payload.screen_id_hash,
        screen_name=payload.screen_name,
        priority_id=priority.id,
        severity_id=severity.id,
        kind=kind,
        title=payload.title,
        description=payload.description,
        screenshot_path=payload.screenshot_path,
        llm_analysis_json=payload.llm_analysis_json,
    )
    session.add(defect)
    await session.commit()
    await session.refresh(defect)

    # Fire the "defect.created" event for any app installed in the
    # owning workspace that subscribes to it via manifest.hooks.
    try:
        from app.models.run import Run as _Run
        run = await session.get(_Run, defect.run_id)
        if run is not None:
            from app.services.app_events import emit_event
            await emit_event(
                "defect.created",
                {
                    "defect_id": str(defect.id),
                    "run_id": str(defect.run_id),
                    "priority": priority.code,
                    "severity": severity.code,
                    "kind": defect.kind,
                    "title": defect.title,
                    "description": defect.description,
                    "screen_name": defect.screen_name,
                },
                workspace_id=run.workspace_id,
            )
    except Exception:
        # Never fail the defect write because a webhook misbehaves.
        logger.exception("emit_event defect.created failed")

    status_map = await _load_status_map(session)
    return _serialize_defect(defect, status_map, "ru")
