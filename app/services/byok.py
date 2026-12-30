"""BYOK decisions. A grant never overrides a denial. Exceptions only skip their source rule."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from app.models.byok import Assignment, Connection, Policy
from app.models.module_assignment import ModuleRole
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember

ROLES = [r.value for r in ModuleRole]
VISION = {"SCREEN_PARSER", "DYNAMIC_PERCEIVER", "GROUNDER", "GROUNDING_VERIFIER"}


class Spec(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Model(Spec):
    id: str = Field(pattern=r"^[\w./:-]{1,128}$")
    name: str = Field(min_length=1, max_length=100)
    text: bool = True
    vision: bool = False
    embeddings: bool = False

    def accepts(self, role):
        if role not in ROLES:
            return False
        if role == "MEMORY":
            return self.embeddings
        return self.text and (role not in VISION or self.vision)


class Service(Spec):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    name: str = Field(min_length=1, max_length=64)
    url: str = Field(max_length=256)
    auth: Literal["bearer", "x-api-key"]
    state: Literal["draft", "enabled", "disabled"] = "draft"
    models: list[Model] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def validate_target(self):
        u = urlsplit(self.url)
        if (
            u.scheme != "https"
            or not u.hostname
            or u.username is not None
            or u.password is not None
            or u.query
            or u.fragment
            or u.port not in (None, 443)
            or "\\" in self.url
        ):
            raise ValueError("HTTPS provider URL without credentials required")
        if len({m.id for m in self.models}) != len(self.models):
            raise ValueError("Duplicate model")
        if self.state == "enabled" and not self.models:
            raise ValueError("Add a model before publishing")
        return self


def initial_services():
    return [
        Service(
            id="openai",
            name="OpenAI",
            url="https://api.openai.com/v1",
            auth="bearer",
            state="enabled",
            models=[
                Model(id="gpt-4.1-mini", name="GPT-4.1 mini", vision=True),
                Model(id="gpt-4.1", name="GPT-4.1", vision=True),
                Model(
                    id="text-embedding-3-small",
                    name="text-embedding-3-small",
                    text=False,
                    embeddings=True,
                ),
            ],
        ),
        Service(
            id="anthropic",
            name="Anthropic",
            url="https://api.anthropic.com/v1",
            auth="x-api-key",
            state="enabled",
            models=[Model(id="claude-sonnet-4-6", name="Claude Sonnet", vision=True)],
        ),
    ]


class Group(Spec):
    id: UUID = Field(default_factory=uuid4)
    name: str = Field(min_length=1, max_length=100)
    members: set[UUID] = Field(default_factory=set)


class Rule(Spec):
    scope: Literal["workspace", "group", "user"]
    subject: UUID
    service: str | None = None
    effect: Literal["allow", "deny", "inherit"]

    def matches(self, other):
        return (self.scope, self.subject, self.service) == (
            other.scope,
            other.subject,
            other.service,
        )


class Target(Spec):
    user: UUID
    workspace: UUID
    service: str


class ExceptionRequest(Target):
    group: UUID
    expires: AwareDatetime
    reason: str = Field(min_length=1, max_length=500)


class ExceptionEntry(ExceptionRequest):
    id: UUID = Field(default_factory=uuid4)
    revoked: AwareDatetime | None = None


class Document(Spec):
    enabled: bool = True
    default_allow: bool = False
    services: list[Service] = Field(default_factory=initial_services)
    groups: list[Group] = Field(default_factory=list)
    rules: list[Rule] = Field(default_factory=list)
    exceptions: list[ExceptionEntry] = Field(default_factory=list)

    def provider(self, name):
        return next((p for p in self.services if p.id == name), None)

    def decide(self, t: Target, now=None):
        now = now or datetime.now(UTC)
        provider = self.provider(t.service)
        reasons = []
        grants = []
        skipped = []
        if not self.enabled:
            reasons.append("system")
        if not provider or provider.state != "enabled":
            reasons.append("service")
        groups = {g.id for g in self.groups if t.user in g.members}
        subjects = {"workspace": {t.workspace}, "user": {t.user}, "group": groups}
        for r in self.rules:
            if r.subject not in subjects[r.scope] or r.service not in (None, t.service):
                continue
            source = f"{r.scope}:{r.subject}"
            if r.effect == "allow":
                grants.append(source)
            elif r.effect == "deny":
                if r.scope == "group" and any(
                    ex.group == r.subject
                    and ex.user == t.user
                    and ex.workspace == t.workspace
                    and ex.service == t.service
                    and ex.revoked is None
                    and ex.expires > now
                    for ex in self.exceptions
                ):
                    skipped.append(source)
                else:
                    reasons.append(source)
        if not grants and not self.default_allow and not reasons:
            reasons.append("default")
        return {
            "allowed": not reasons,
            "denied_by": reasons,
            "allowed_by": grants,
            "exceptions": skipped,
            "default_allow": self.default_allow,
        }


async def policy(session, *, write=False, lock=False):
    q = select(Policy).where(Policy.id == 1).execution_options(populate_existing=True)
    if write or lock:
        q = q.with_for_update(read=not write)
    row = (await session.execute(q)).scalar_one_or_none()
    if not row:
        raise HTTPException(503, "BYOK unavailable")
    return row, Document.model_validate(row.document)


async def membership(session, user, workspace):
    # Superusers also need actual membership to spend a personal key.
    q = (
        select(WorkspaceMember.id)
        .join(Workspace, Workspace.id == WorkspaceMember.workspace_id)
        .join(User, User.id == WorkspaceMember.user_id)
        .where(
            WorkspaceMember.workspace_id == workspace,
            WorkspaceMember.user_id == user,
            User.is_active,
            ~Workspace.is_archived,
            ~Workspace.is_group,
        )
    )
    if not await session.scalar(q):
        raise HTTPException(403, "Not an active member")


def require_access(doc, user, workspace, service):
    decision = doc.decide(Target(user=user, workspace=workspace, service=service))
    if not decision["allowed"]:
        raise HTTPException(403, "BYOK denied")


async def resolve(session, user, workspace, role, *, node=None, lock=False):
    await membership(session, user, workspace)
    _, doc = await policy(session, lock=lock)
    q = (
        select(Assignment, Connection)
        .join(Connection, Connection.id == Assignment.connection_id)
        .where(
            Assignment.workspace_id == workspace,
            Assignment.user_id == user,
            Assignment.role == role,
            Connection.user_id == user,
            Connection.workspace_id == workspace,
        )
    )
    if lock:
        q = q.with_for_update(read=True)
    pair = (await session.execute(q)).first()
    if not pair:
        raise HTTPException(403, "BYOK assignment unavailable")
    a, c = pair
    if node is not None and c.node_id != node:
        raise HTTPException(403, "Use the paired Mac")
    require_access(doc, user, workspace, c.service)
    service = doc.provider(c.service)
    if not any(m.id == a.model and m.accepts(role) for m in service.models):
        raise HTTPException(403, "Model unavailable")
    return {
        "connection": str(c.id),
        "generation": str(c.generation),
        "model": a.model,
        "service": c.service,
        "role": role,
        "node": str(c.node_id),
        "url": service.url,
        "auth": service.auth,
    }


async def approve_demo(session, user, payload):
    if (
        not payload.app_file_id
        or not payload.app_file_id.startswith("local:")
        or payload.install_mode == "use_installed"
    ):
        raise HTTPException(422, "Use a local build for BYOK")
    selection = await resolve(
        session,
        user.id,
        payload.workspace_id,
        "PLANNER",
        node=UUID(payload.app_file_id.split(":")[1]),
        lock=True,
    )
    if (
        str(payload.byok_generation) != selection["generation"]
        or payload.byok_model != selection["model"]
        or str(payload.byok_connection) != selection["connection"]
    ):
        raise HTTPException(409, "Choose the connection again")
    return selection
