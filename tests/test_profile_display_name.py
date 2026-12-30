"""The menu can use a name without making an existing account supply one."""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.schemas.profile import ProfileRead
from app.schemas.user import UserRead, UserUpdate


@pytest.mark.parametrize("schema", (UserRead, ProfileRead))
def test_name_is_optional_and_round_trips(schema):
    user = dict(
        id=uuid4(), email="qa@example.org", role="tester",
        is_active=True, is_verified=True, must_change_password=False,
    )
    assert schema(**user).full_name is None
    assert schema(**user, full_name="Ева Ли").full_name == "Ева Ли"


def test_display_name_patch_preserves_clear_and_unchanged():
    assert "full_name" not in UserUpdate().model_dump(exclude_unset=True)
    for blank in (None, "", "  \n "):
        assert UserUpdate(full_name=blank).model_dump(exclude_unset=True) == {"full_name": None}
    assert UserUpdate(full_name=" Ева  \n Ли ").full_name == "Ева Ли"
    with pytest.raises(ValidationError):
        UserUpdate(full_name="x" * 121)
