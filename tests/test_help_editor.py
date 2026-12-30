from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api.help import ArticleWrite, _editor, _editor_data, _translate


def test_requires_admin():
    with pytest.raises(HTTPException) as error:
        _editor(SimpleNamespace(role_code="viewer", is_superuser=False))
    assert error.value.status_code == 403
    for role, root in [("admin", False), ("viewer", True)]:
        assert _editor(SimpleNamespace(role_code=role, is_superuser=root))


@pytest.mark.parametrize("fields", [{}, {"en": {"title": "x", "body_md": "   "}},
                                      {"ru": {"title": "", "body_md": "ok"}}])
def test_reject_empty(fields):
    with pytest.raises(ValidationError):
        ArticleWrite(section="runs", **fields)


def test_editor_overrides_builtin():
    article = SimpleNamespace(title="Пример", body_md="Текст", excerpt=None,
                              section="runs", revision=1, slug="welcome", translations=None)
    assert _editor_data(article)["en"]["title"]
    article.translations = {"en": dict(title="New title", body_md="Updated")}
    assert _translate(article, {"title": "Пример"}, "en") == {"title": "New title"}
    assert _editor_data(article)["ru"]["title"] == "Пример"
