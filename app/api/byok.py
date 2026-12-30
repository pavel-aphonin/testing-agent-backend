"""Actor-scoped BYOK endpoints. No personal secret accepted or returned."""

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.users import current_active_user
from app.db import get_async_session
from app.models.byok import Assignment, Connection, History
from app.models.runner_node import RunnerNode
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember
from app.services.byok import (
    ROLES,
    ExceptionEntry,
    ExceptionRequest,
    Group,
    Rule,
    Service,
    Spec,
    Target,
    initial_services,
    membership,
    policy,
    require_access,
)

router = APIRouter(prefix="/api/byok", tags=["byok"])
DB = Annotated[AsyncSession, Depends(get_async_session)]
Me = Annotated[User, Depends(current_active_user)]


async def admin(user: Me):
    if not user.is_superuser:
        raise HTTPException(403, "System administrator required")
    return user


Admin = Annotated[User, Depends(admin)]


class Settings(Spec):
    enabled: bool
    default_allow: bool


class Change(Spec):
    version: int = Field(ge=1)
    settings: Settings | None = None
    group: Group | None = None
    rule: Rule | None = None
    service: Service | None = None
    delete_service: str | None = None
    exception: ExceptionRequest | None = None
    revoke: UUID | None = None


@router.get("/admin")
async def overview(db: DB, user: Admin):
    row, doc = await policy(db)
    users = (
        (await db.execute(select(User.id, User.email).where(User.is_active).order_by(User.email)))
        .mappings()
        .all()
    )
    spaces = (
        (
            await db.execute(
                select(Workspace.id, Workspace.name).where(
                    ~Workspace.is_archived, ~Workspace.is_group
                )
            )
        )
        .mappings()
        .all()
    )
    members = (
        (await db.execute(select(WorkspaceMember.user_id, WorkspaceMember.workspace_id)))
        .mappings()
        .all()
    )
    logs = (await db.scalars(select(History).order_by(History.version.desc()).limit(200))).all()
    return dict(
        version=row.version,
        **doc.model_dump(),
        users=users,
        workspaces=spaces,
        members=members,
        history=[
            {"actor": h.actor, "at": h.at, "version": h.version, "event": h.event} for h in logs
        ],
    )


@router.post("/admin/evaluate")
async def evaluate(t: Target, db: DB, user: Admin):
    await membership(db, t.user, t.workspace)
    row, doc = await policy(db)
    return dict(version=row.version, **doc.decide(t))


@router.post("/admin")
async def change(request: Change, db: DB, user: Admin, preview: bool = False):
    fields = request.model_dump(exclude_none=True, exclude={"version"})
    if len(fields) != 1:
        raise HTTPException(422, "Choose one action")
    row, d = await policy(db, write=True)
    if row.version != request.version:
        raise HTTPException(409, "Policy changed. Refresh and compare.")
    now = datetime.now(UTC)
    before = None
    decision = None
    if s := request.settings:
        before = {"enabled": d.enabled, "default_allow": d.default_allow}
        d.enabled, d.default_allow = s.enabled, s.default_allow
    elif group := request.group:
        old = next((g for g in d.groups if g.id == group.id), None)
        if any(g.id != group.id and g.name.casefold() == group.name.casefold() for g in d.groups):
            raise HTTPException(409, "Duplicate group")
        ids = set(
            await db.scalars(select(User.id).where(User.is_active, User.id.in_(group.members)))
        )
        if ids != group.members:
            raise HTTPException(422, "Unknown member")
        if old:
            before = old.model_dump(mode="json")
            d.groups.remove(old)
            for e in d.exceptions:
                if e.group == group.id and e.user not in ids and not e.revoked:
                    e.revoked = now
        d.groups.append(group)
    elif r := request.rule:
        if r.service and not d.provider(r.service):
            raise HTTPException(422, "Unknown service")
        if r.scope == "group":
            valid = any(g.id == r.subject for g in d.groups)
        elif r.scope == "workspace":
            w = await db.get(Workspace, r.subject)
            valid = w and not w.is_group and not w.is_archived
        else:
            u = await db.get(User, r.subject)
            valid = u and u.is_active
        if not valid:
            raise HTTPException(422, "Unknown subject")
        old = next((a for a in d.rules if a.matches(r)), None)
        before = old.effect if old else "inherit"
        if old:
            d.rules.remove(old)
        if r.effect != "inherit":
            d.rules.append(r)
        if r.scope == "group" and before != r.effect:
            for e in d.exceptions:
                if e.group == r.subject and r.service in (None, e.service) and not e.revoked:
                    e.revoked = now
    elif provider := request.service:
        old = d.provider(provider.id)
        if any(
            s.id != provider.id and s.name.casefold() == provider.name.casefold()
            for s in d.services
        ):
            raise HTTPException(409, "Duplicate service")
        builtin = next((s for s in initial_services() if s.id == provider.id), None)
        if builtin and (provider.url, provider.auth) != (builtin.url, builtin.auth):
            raise HTTPException(422, "Built-in provider address and authorization cannot change")
        if old:
            before = old.model_dump()
            if (old.url, old.auth) != (provider.url, provider.auth) and await db.scalar(
                select(Connection.id).where(Connection.service == provider.id).limit(1)
            ):
                raise HTTPException(409, "Service has connections")
            d.services.remove(old)
        d.services.append(provider)
    elif request.delete_service is not None:
        name = request.delete_service
        old = d.provider(name)
        if not old:
            raise HTTPException(404, "Unknown service")
        if await db.scalar(
            select(func.count()).select_from(Connection).where(Connection.service == name)
        ):
            raise HTTPException(409, "Service has connections")
        before = old.model_dump()
        d.services.remove(old)
        d.rules = [r for r in d.rules if r.service != name]
        for e in d.exceptions:
            if e.service == name and not e.revoked:
                e.revoked = now
    elif x := request.exception:
        await membership(db, x.user, x.workspace)
        if x.expires <= now:
            raise HTTPException(422, "Expiration must be in the future")
        previous = d.decide(x, now)
        if "group:" + str(x.group) not in previous["denied_by"]:
            raise HTTPException(409, "No matching group denial")
        entry = ExceptionEntry(**x.model_dump())
        d.exceptions.append(entry)
        decision = d.decide(x, now)
        if not preview and not decision["allowed"]:
            raise HTTPException(409, decision)
        fields = {"exception": entry.model_dump(mode="json")}
    elif request.revoke:
        ex = next((e for e in d.exceptions if e.id == request.revoke), None)
        if not ex or ex.revoked or ex.expires <= now:
            raise HTTPException(409, "Exception no longer active")
        before = ex.model_dump(mode="json")
        ex.revoked = now
        decision = d.decide(ex, now)
    else:
        raise HTTPException(422, "Unknown change")
    if preview:
        return {"version": row.version, "decision": decision}
    row.document = d.model_dump(mode="json")
    row.version += 1
    event = (
        request.model_dump(mode="json", exclude_none=True, exclude={"version"})
        if not request.exception
        else fields
    )
    db.add(History(version=row.version, actor=user.id, event={"before": before, "change": event}))
    await db.commit()
    return {"version": row.version, "decision": decision}


@router.get("/me/{workspace}")
async def personal(workspace: UUID, db: DB, user: Me):
    await membership(db, user.id, workspace)
    _, doc = await policy(db)
    cs = (
        await db.scalars(
            select(Connection).where(
                Connection.user_id == user.id, Connection.workspace_id == workspace
            )
        )
    ).all()
    assignments = (
        await db.scalars(
            select(Assignment).where(
                Assignment.user_id == user.id, Assignment.workspace_id == workspace
            )
        )
    ).all()
    return {
        "services": [
            dict(
                **s.model_dump(),
                allowed=doc.decide(Target(user=user.id, workspace=workspace, service=s.id))[
                    "allowed"
                ],
                roles={m.id: [role for role in ROLES if m.accepts(role)] for m in s.models},
            )
            for s in doc.services
            if s.state != "draft"
        ],
        "connections": [
            {
                "id": c.id,
                "node": c.node_id,
                "service": c.service,
                "label": c.label,
                "suffix": c.suffix,
                "generation": c.generation,
            }
            for c in cs
        ],
        "assignments": {
            a.role: {"connection": a.connection_id, "model": a.model} for a in assignments
        },
    }


class Choice(Spec):
    connection: UUID
    generation: UUID
    model: str


@router.put("/me/{workspace}/roles/{role}")
async def assign(workspace: UUID, role: str, db: DB, user: Me, choice: Choice):
    return await _update_assignment(workspace, role, db, user, choice)


@router.delete("/me/{workspace}/roles/{role}")
async def unassign(workspace: UUID, role: str, db: DB, user: Me):
    return await _update_assignment(workspace, role, db, user, None)


async def _update_assignment(workspace: UUID, role: str, db: DB, user: Me, choice: Choice | None):
    await membership(db, user.id, workspace)
    if role not in ROLES:
        raise HTTPException(422, "Code-only or unknown role")
    _, doc = await policy(db, write=True)
    old = await db.get(Assignment, (user.id, workspace, role))
    if not choice:
        if old:
            await db.delete(old)
    else:
        c = await db.get(Connection, choice.connection)
        if not c or c.user_id != user.id or c.workspace_id != workspace:
            raise HTTPException(404, "Unknown connection")
        if choice.generation != c.generation:
            raise HTTPException(409, "Key changed")
        require_access(doc, user.id, workspace, c.service)
        svc = doc.provider(c.service)
        if not any(m.id == choice.model and m.accepts(role) for m in svc.models):
            raise HTTPException(422, "Incompatible model")
        a = old or Assignment(user_id=user.id, workspace_id=workspace, role=role)
        a.connection_id = c.id
        a.model = choice.model
        db.add(a)
    await db.commit()
    return {"ok": True}


class Registration(Spec):
    node: UUID
    service: str
    label: str = Field(min_length=1, max_length=64)
    suffix: str = Field(min_length=4, max_length=4)
    generation: UUID
    previous: UUID | None = None


@router.put("/me/{workspace}/keys/{key}")
async def register(workspace: UUID, key: UUID, item: Registration, db: DB, user: Me):
    await membership(db, user.id, workspace)
    _, doc = await policy(db, write=True)
    require_access(doc, user.id, workspace, item.service)
    node = await db.get(RunnerNode, item.node)
    if (
        not node
        or not node.is_active
        or node.created_by_id != user.id
        or node.workspace_id != workspace
    ):
        raise HTTPException(403, "Personal Mac required")
    c = await db.get(Connection, key, with_for_update=True)
    if c:
        if (c.user_id, c.workspace_id, c.node_id, c.service, c.generation) != (
            user.id,
            workspace,
            item.node,
            item.service,
            item.previous,
        ) or item.previous == item.generation:
            raise HTTPException(409, "Connection changed")
    elif item.previous:
        raise HTTPException(409, "Connection removed")
    else:
        c = Connection(
            id=key, user_id=user.id, workspace_id=workspace, node_id=item.node, service=item.service
        )
    c.label, c.suffix, c.generation = item.label, item.suffix, item.generation
    db.add(c)
    await db.commit()
    return {"id": key}


@router.delete("/me/{workspace}/keys/{key}")
async def remove(workspace: UUID, key: UUID, generation: UUID, db: DB, user: Me):
    await membership(db, user.id, workspace)
    c = await db.get(Connection, key, with_for_update=True)
    if not c or c.workspace_id != workspace or c.user_id != user.id:
        raise HTTPException(404, "Unknown connection")
    if generation != c.generation:
        raise HTTPException(409, "Key changed")
    await db.delete(c)
    await db.commit()
    return {"ok": True}
