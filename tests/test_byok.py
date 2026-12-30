from datetime import UTC, datetime, timedelta
from itertools import product
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.services.byok import ROLES, Document, ExceptionEntry, Group, Model, Rule, Service, Target


def test_all_policy_combinations():
    t = Target(user=uuid4(), workspace=uuid4(), service="openai")
    group = Group(name="A", members={t.user})
    for enabled, active, default in product((False, True), repeat=3):
        for effects in product(("allow", "deny", "inherit"), repeat=3):
            doc = Document(enabled=enabled, default_allow=default, groups=[group])
            if not active:
                doc.services[0].state = "disabled"
            for (scope, subject), effect in zip(
                [("workspace", t.workspace), ("group", group.id), ("user", t.user)],
                effects,
                strict=True,
            ):
                doc.rules.append(Rule(scope=scope, subject=subject, effect=effect))
            assert doc.decide(t)["allowed"] == (
                enabled and active and "deny" not in effects and ("allow" in effects or default)
            )


def test_exception_lifecycle_and_competing_denials():
    t = Target(user=uuid4(), workspace=uuid4(), service="openai")
    g, h = [Group(name=n, members={t.user}) for n in ("A", "B")]
    d = Document(
        groups=[g, h],
        rules=[
            Rule(scope="group", subject=g.id, effect="deny"),
            Rule(scope="user", subject=t.user, effect="allow"),
        ],
    )
    now = datetime.now(UTC)
    ex = ExceptionEntry(
        **t.model_dump(), group=g.id, expires=now + timedelta(minutes=5), reason="QA"
    )
    d.exceptions.append(ex)
    assert d.decide(t, now)["allowed"]
    assert not d.decide(t, ex.expires)["allowed"]
    assert not d.decide(t.model_copy(update={"workspace": uuid4()}))["allowed"]
    assert not d.decide(t.model_copy(update={"service": "anthropic"}))["allowed"]
    for scope, subject in [("group", h.id), ("workspace", t.workspace), ("user", t.user)]:
        d.rules.append(Rule(scope=scope, subject=subject, effect="deny", service=t.service))
        assert not d.decide(t)["allowed"]
        d.rules.pop()
    d.enabled = False
    assert not d.decide(t)["allowed"]
    d.enabled = True
    ex.revoked = now
    assert not d.decide(t)["allowed"]


def test_models_and_mechanical_roles():
    assert len(ROLES) == 11
    m = Model(id="x", name="x")
    assert m.accepts("PLANNER")
    for name in ("MEMORY", "SCREEN_PARSER", "PLATFORM_ADAPTER", "SCREEN_SEEKER", "invalid"):
        assert not m.accepts(name)
    assert Document().services[0].models[-1].accepts("MEMORY")


@pytest.mark.parametrize(
    "url", ["http://example.org", "https://user:key@example.org", "https://example.org/?token=foo"]
)
def test_no_credentials_in_catalog(url):
    with pytest.raises(ValidationError):
        Service(id="qa", name="QA", auth="bearer", url=url)


def test_group_exemption_cannot_clear_another_group():
    t = Target(user=uuid4(), workspace=uuid4(), service="openai")
    groups = [Group(name=name, members={t.user}) for name in ["A", "B"]]
    doc = Document(
        groups=groups,
        rules=[Rule(scope="group", subject=g.id, effect="deny") for g in groups]
        + [Rule(scope="user", subject=t.user, effect="allow")],
        exceptions=[
            ExceptionEntry(
                **t.model_dump(),
                group=groups[0].id,
                expires=datetime.now(UTC) + timedelta(hours=1),
                reason="QA",
            )
        ],
    )
    decision = doc.decide(t)
    assert not decision["allowed"]
    assert decision["denied_by"] == [f"group:{groups[1].id}"]
    assert decision["exceptions"] == [f"group:{groups[0].id}"]


def test_service_specific_grant_does_not_override_broad_denial():
    t = Target(user=uuid4(), workspace=uuid4(), service="openai")
    doc = Document(
        default_allow=True,
        rules=[
            Rule(scope="workspace", subject=t.workspace, effect="deny"),
            Rule(scope="user", subject=t.user, service=t.service, effect="allow"),
        ],
    )
    assert not doc.decide(t)["allowed"]
    doc.rules.pop(0)
    assert doc.decide(t)["allowed"]
    doc.enabled = False
    assert not doc.decide(t)["allowed"]


def test_untrusted_registration_rejects_secret_fields():
    from app.api.byok import Registration

    with pytest.raises(ValidationError):
        Registration(
            service="openai",
            node=uuid4(),
            generation=uuid4(),
            label="Test",
            suffix="TEST",
            key="not-a-real-credential",
        )
