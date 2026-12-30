"""Mask installation secrets on read and keep them on a masked re-save.

The workspace UI loads ``settings`` into a form and writes the same
object back. Replacing a secret with a mask must not erase the stored
value when the moderator saves the form unchanged.

A field is secret when any known version schema of the package marks
it ``type: secret``, or when the key name matches the legacy heuristic
used for installations that have no schema. A value that was secret in
an earlier version stays masked after the field is removed, renamed in
type, or the installation rolls back. Stored user values are kept.
"""

from __future__ import annotations

SECRET_MASK = "********"

_SECRET_MARKERS = (
    "token",
    "password",
    "secret",
    "api_key",
    "apikey",
    "credential",
)


def is_secret_key(key: str) -> bool:
    lowered = key.lower().replace("-", "_")
    return any(marker in lowered for marker in _SECRET_MARKERS)


def schema_from_manifest(manifest: dict | None) -> list | None:
    if not isinstance(manifest, dict):
        return None
    schema = manifest.get("settings_schema")
    return schema if isinstance(schema, list) else None


def secret_codes(schema: list | dict | None) -> set[str]:
    """Return field codes declared ``type: secret`` in a version schema."""
    codes: set[str] = set()
    fields = schema
    if isinstance(schema, dict):
        nested = schema.get("settings_schema")
        fields = nested if isinstance(nested, list) else None
    if not isinstance(fields, list):
        return codes
    for field in fields:
        if not isinstance(field, dict):
            continue
        if field.get("type") == "secret" and field.get("code"):
            codes.add(str(field["code"]))
    return codes


def combine_schemas(*schemas: list | dict | None) -> list:
    combined: list = []
    for schema in schemas:
        if isinstance(schema, list):
            combined.extend(schema)
        elif isinstance(schema, dict) and isinstance(schema.get("settings_schema"), list):
            combined.extend(schema["settings_schema"])
    return combined


def is_secret_field(key: str, schema: list | dict | None = None) -> bool:
    if key in secret_codes(schema):
        return True
    return is_secret_key(key)


def missing_required_secrets(settings: dict | None, schema: list | dict | None) -> list[str]:
    """Required secret codes that are empty or still carry the form mask."""
    present = settings if isinstance(settings, dict) else {}
    missing: list[str] = []
    fields = schema
    if isinstance(schema, dict):
        nested = schema.get("settings_schema")
        fields = nested if isinstance(nested, list) else None
    if not isinstance(fields, list):
        return missing
    for field in fields:
        if not isinstance(field, dict):
            continue
        if field.get("type") != "secret" or not field.get("required") or not field.get("code"):
            continue
        value = present.get(field["code"])
        if value in (None, "", SECRET_MASK):
            missing.append(str(field["code"]))
    return missing


def mask_settings(settings: dict | None, schema: list | dict | None = None) -> dict:
    if not isinstance(settings, dict):
        return {}
    masked = {}
    for key, value in settings.items():
        if is_secret_field(str(key), schema) and value not in (None, ""):
            masked[key] = SECRET_MASK
        else:
            masked[key] = value
    return masked


def merge_settings(
    stored: dict | None,
    incoming: dict | None,
    schema: list | dict | None = None,
) -> dict:
    """Apply an update, preserving a stored secret when the client echoes the mask."""
    current = dict(stored or {})
    if not isinstance(incoming, dict):
        return current
    merged = dict(incoming)
    # The form only submits fields in the active version. Keep omitted
    # secrets for rollback, while respecting explicit clears and replacements.
    for key, previous in current.items():
        if key not in incoming and previous not in (None, "", SECRET_MASK):
            if is_secret_field(str(key), schema):
                merged[key] = previous
    for key, value in incoming.items():
        if not is_secret_field(str(key), schema) or value != SECRET_MASK:
            continue
        previous = current.get(key)
        if previous not in (None, "", SECRET_MASK):
            merged[key] = previous
        else:
            # A mask with no previously stored secret must not be written.
            merged.pop(key, None)
    return merged
