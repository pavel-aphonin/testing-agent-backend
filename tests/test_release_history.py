"""Keep the API version and both localized release histories in sync."""

import tomllib
from pathlib import Path

from app.api.release_notes import ReleaseNoteCreate
from app.i18n_content import RELEASE_NOTES_EN, has_cyrillic, localize_release_note_fields
from app.seed import release_notes


def test_current_version_is_latest_published_note():
    package = Path(__file__).resolve().parents[1] / "pyproject.toml"
    version = tomllib.loads(package.read_text())["project"]["version"]
    notes = release_notes()
    assert len(notes) == len({note["version"] for note in notes})
    assert max(notes, key=lambda note: note["released_at"])["version"] == version
    assert notes[0]["version"] == version


def test_release_history_has_both_languages():
    for row in release_notes():
        note = ReleaseNoteCreate.model_validate(row)
        assert note.is_published
        fields = (note.title, note.excerpt, note.body_md)
        assert localize_release_note_fields(note.version, *fields, "ru") == fields
        translated = localize_release_note_fields(note.version, *fields, "en")
        expected = RELEASE_NOTES_EN[note.version]
        assert translated == tuple(expected[key] for key in ("title", "excerpt", "body_md")), note.version
        assert all(text and not has_cyrillic(text) for text in translated), note.version


def test_production_gate():
    from copy import deepcopy

    import pytest

    from app.releases import RELEASES, validate_history
    from check_release import check_upgrade

    version = RELEASES[0]["version"]
    validate_history(version, RELEASES)
    for lang in ("ru", "en"):
        for field in ("title", "excerpt", "body_md"):
            broken = deepcopy(RELEASES)
            broken[0][lang][field] = "   "
            with pytest.raises(ValueError):
                validate_history(version, broken)
        broken = deepcopy(RELEASES)
        broken[0][lang] = broken[0]["en" if lang == "ru" else "ru"]
        with pytest.raises(ValueError):
            validate_history(version, broken)
    with pytest.raises(ValueError):
        validate_history("0.0.0", RELEASES)
    live = {"status": "ok", "database": "ok", "version": "0.17.9"}
    check_upgrade("0.17.10", live)
    for bad in ("0.17.9", "0.17.8", "0.017.10", "0.17.9-test"):
        with pytest.raises(ValueError):
            check_upgrade(bad, live)
    with pytest.raises(ValueError):
        check_upgrade("0.17.10", dict(live, database="error"))
