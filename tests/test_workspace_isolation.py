"""Regression checks for workspace isolation, secret masking, and screenshots.

These tests exercise the decision helpers directly. They do not start the
API, the database, or any simulator.
"""

import unittest
from uuid import uuid4

from app.services.access_scope import row_visible, workspace_filter
from app.services.installation_secrets import (
    SECRET_MASK,
    combine_schemas,
    mask_settings,
    merge_settings,
    missing_required_secrets,
)
from app.services.screenshot_store import (
    accept_worker_screenshot_path,
    blob_url_allowed,
    resolve_screenshot_file,
    safe_screenshot_filename,
)


class WorkspaceScopeTests(unittest.TestCase):
    def setUp(self):
        self.user = uuid4()
        self.space_a = uuid4()
        self.space_b = uuid4()

    def test_member_reads_own_workspace(self):
        self.assertTrue(
            row_visible(
                workspace_id=self.space_a,
                owner_id=uuid4(),
                user_id=self.user,
                allowed=[self.space_a],
            )
        )

    def test_member_of_two_workspaces_reads_both(self):
        allowed = [self.space_a, self.space_b]
        self.assertTrue(row_visible(workspace_id=self.space_a, owner_id=None, user_id=self.user, allowed=allowed))
        self.assertTrue(row_visible(workspace_id=self.space_b, owner_id=None, user_id=self.user, allowed=allowed))

    def test_other_workspace_is_hidden(self):
        self.assertFalse(
            row_visible(
                workspace_id=self.space_b,
                owner_id=self.user,
                user_id=self.user,
                allowed=[self.space_a],
            )
        )

    def test_legacy_row_without_workspace_is_owner_only(self):
        self.assertTrue(
            row_visible(workspace_id=None, owner_id=self.user, user_id=self.user, allowed=[self.space_a])
        )
        self.assertFalse(
            row_visible(workspace_id=None, owner_id=uuid4(), user_id=self.user, allowed=[self.space_a])
        )

    def test_superuser_sees_every_workspace(self):
        self.assertTrue(
            row_visible(workspace_id=self.space_b, owner_id=uuid4(), user_id=self.user, allowed=None)
        )

    def test_user_without_membership_sees_only_own_legacy_rows(self):
        self.assertFalse(
            row_visible(workspace_id=self.space_a, owner_id=self.user, user_id=self.user, allowed=[])
        )
        self.assertTrue(
            row_visible(workspace_id=None, owner_id=self.user, user_id=self.user, allowed=[])
        )

    def test_sql_filter_is_absent_for_superuser(self):
        self.assertIsNone(workspace_filter(object(), object(), self.user, None))


class InstallationSecretTests(unittest.TestCase):
    def test_list_masks_tokens_and_keeps_plain_fields(self):
        masked = mask_settings({"jira_url": "https://jira.example", "api_token": "secret-token"})
        self.assertEqual(masked["jira_url"], "https://jira.example")
        self.assertEqual(masked["api_token"], SECRET_MASK)
        self.assertNotIn("secret-token", masked.values())

    def test_resave_of_mask_keeps_stored_secret(self):
        stored = {"jira_url": "https://jira.example", "api_token": "secret-token"}
        incoming = {"jira_url": "https://jira.example", "api_token": SECRET_MASK}
        merged = merge_settings(stored, incoming)
        self.assertEqual(merged["api_token"], "secret-token")

    def test_new_secret_replaces_stored_value(self):
        merged = merge_settings({"api_token": "old"}, {"api_token": "new-token"})
        self.assertEqual(merged["api_token"], "new-token")

    def test_schema_secret_with_neutral_name_is_masked(self):
        schema = [
            {"code": "pin", "name": "PIN", "type": "secret"},
            {"code": "label", "name": "Label", "type": "string"},
        ]
        stored = {"pin": "synthetic-pin", "label": "ordinary"}
        masked = mask_settings(stored, schema)
        self.assertEqual(masked["pin"], SECRET_MASK)
        self.assertEqual(masked["label"], "ordinary")
        self.assertNotIn("synthetic-pin", masked.values())

    def test_schema_plain_field_stays_open(self):
        schema = [{"code": "label", "name": "Label", "type": "string"}]
        masked = mask_settings({"label": "ordinary"}, schema)
        self.assertEqual(masked["label"], "ordinary")

    def test_schema_mask_resave_keeps_stored_secret(self):
        schema = [{"code": "pin", "name": "PIN", "type": "secret"}]
        stored = {"pin": "synthetic-pin", "label": "ordinary"}
        incoming = {"pin": SECRET_MASK, "label": "ordinary"}
        merged = merge_settings(stored, incoming, schema)
        self.assertEqual(merged["pin"], "synthetic-pin")
        self.assertEqual(merged["label"], "ordinary")
        self.assertEqual(mask_settings(merged, schema)["pin"], SECRET_MASK)

    def test_schema_secret_replacement_is_stored_and_masked(self):
        schema = [{"code": "pin", "name": "PIN", "type": "secret"}]
        merged = merge_settings({"pin": "old-pin"}, {"pin": "new-pin"}, schema)
        self.assertEqual(merged["pin"], "new-pin")
        self.assertEqual(mask_settings(merged, schema)["pin"], SECRET_MASK)
        self.assertNotEqual(mask_settings(merged, schema)["pin"], "new-pin")

    def test_mask_without_stored_secret_is_not_persisted(self):
        schema = [{"code": "pin", "name": "PIN", "type": "secret"}]
        merged = merge_settings({}, {"pin": SECRET_MASK, "label": "ordinary"}, schema)
        self.assertNotIn("pin", merged)
        self.assertEqual(merged["label"], "ordinary")

    def test_version_change_unions_secret_fields(self):
        previous = [{"code": "pin", "name": "PIN", "type": "secret"}]
        nxt = [{"code": "otp", "name": "OTP", "type": "secret"}]
        schema = combine_schemas(previous, nxt)
        stored = {"pin": "old-pin", "otp": "old-otp"}
        incoming = {"pin": SECRET_MASK, "otp": SECRET_MASK}
        merged = merge_settings(stored, incoming, schema)
        self.assertEqual(merged["pin"], "old-pin")
        self.assertEqual(merged["otp"], "old-otp")
        masked = mask_settings(merged, schema)
        self.assertEqual(masked["otp"], SECRET_MASK)
        self.assertEqual(masked["pin"], SECRET_MASK)
        self.assertNotIn("old-pin", masked.values())

    def test_removed_secret_stays_masked_on_later_read(self):
        historical = combine_schemas(
            [{"code": "pin", "name": "PIN", "type": "secret"}],
            [{"code": "otp", "name": "OTP", "type": "secret"}],
        )
        stored = {"pin": "old-pin", "api_token": "tok", "label": "ordinary"}
        masked = mask_settings(stored, historical)
        self.assertEqual(masked["pin"], SECRET_MASK)
        self.assertEqual(masked["label"], "ordinary")
        self.assertEqual(stored["pin"], "old-pin")

    def test_type_change_from_secret_keeps_mask(self):
        historical = combine_schemas(
            [{"code": "pin", "name": "PIN", "type": "secret"}],
            [{"code": "pin", "name": "PIN", "type": "string"}],
        )
        masked = mask_settings({"pin": "old-pin", "label": "ordinary"}, historical)
        self.assertEqual(masked["pin"], SECRET_MASK)
        self.assertEqual(masked["label"], "ordinary")

    def test_rollback_still_masks_historical_secret(self):
        historical = combine_schemas(
            [{"code": "pin", "name": "PIN", "type": "secret"}],
            [{"code": "otp", "name": "OTP", "type": "secret"}],
            [{"code": "pin", "name": "PIN", "type": "secret"}],
        )
        masked = mask_settings({"pin": "old-pin", "otp": "new-otp"}, historical)
        self.assertEqual(masked["pin"], SECRET_MASK)
        self.assertEqual(masked["otp"], SECRET_MASK)

    def test_version_forms_preserve_secrets_in_both_directions(self):
        history = combine_schemas(
            [{"code": "pin", "type": "secret"}],
            [{"code": "otp", "type": "secret"}],
        )
        original = {"pin": "first", "label": "start"}
        v2 = merge_settings(original, {"otp": "second", "label": "edited"}, history)
        self.assertEqual(v2, {"pin": "first", "otp": "second", "label": "edited"})
        restored = merge_settings(v2, {"pin": SECRET_MASK, "label": "back"}, history)
        self.assertEqual(restored, {"pin": "first", "otp": "second", "label": "back"})
        self.assertEqual(mask_settings(restored, history), {
            "pin": SECRET_MASK, "otp": SECRET_MASK, "label": "back",
        })
        self.assertEqual(original, {"pin": "first", "label": "start"})

    def test_explicit_secret_change_wins_over_history(self):
        schema = [{"code": "pin", "type": "secret"}]
        for value in (None, "", "replacement"):
            with self.subTest(value=value):
                updated = merge_settings({"pin": "old"}, {"pin": value}, schema)
                self.assertEqual(updated, {"pin": value})

    def test_only_omitted_secrets_are_carried_forward(self):
        stored = {"api_token": "token", "label": "old", "password": SECRET_MASK}
        self.assertEqual(merge_settings(stored, {}), {"api_token": "token"})

    def test_install_mask_without_stored_secret_is_dropped(self):
        schema = [
            {"code": "pin", "name": "PIN", "type": "secret"},
            {"code": "label", "name": "Label", "type": "string"},
        ]
        stored = merge_settings({}, {"pin": SECRET_MASK, "label": "ordinary"}, schema)
        self.assertNotIn("pin", stored)
        self.assertEqual(stored["label"], "ordinary")
        self.assertNotEqual(stored.get("pin"), SECRET_MASK)

    def test_required_secret_mask_is_not_accepted_as_value(self):
        schema = [{"code": "pin", "name": "PIN", "type": "secret", "required": True}]
        stored = merge_settings({}, {"pin": SECRET_MASK}, schema)
        self.assertEqual(missing_required_secrets(stored, schema), ["pin"])
        self.assertEqual(missing_required_secrets({"pin": "real-pin"}, schema), [])

    def test_legacy_name_heuristic_still_applies_without_schema(self):
        masked = mask_settings({"api_token": "secret-token", "label": "ordinary"})
        self.assertEqual(masked["api_token"], SECRET_MASK)
        self.assertEqual(masked["label"], "ordinary")


class ScreenshotPathTests(unittest.TestCase):
    def setUp(self):
        self.run_id = uuid4()

    def test_plain_filename_is_accepted(self):
        self.assertEqual(safe_screenshot_filename("screen.png"), "screen.png")

    def test_parent_segments_are_rejected(self):
        self.assertIsNone(safe_screenshot_filename("../secret.png"))
        self.assertIsNone(accept_worker_screenshot_path(self.run_id, f"screenshots/{self.run_id}/../x.png"))

    def test_path_of_another_run_is_rejected(self):
        other = uuid4()
        self.assertIsNone(
            accept_worker_screenshot_path(self.run_id, f"screenshots/{other}/screen.png")
        )

    def test_own_run_path_is_accepted(self):
        path = f"screenshots/{self.run_id}/screen.png"
        self.assertEqual(accept_worker_screenshot_path(self.run_id, path), path)

    def test_arbitrary_https_redirect_is_rejected(self):
        self.assertFalse(blob_url_allowed("https://example.com/shot.png"))
        self.assertIsNone(accept_worker_screenshot_path(self.run_id, "https://example.com/shot.png"))

    def test_vercel_blob_https_is_accepted(self):
        url = "https://abc.blob.vercel-storage.com/screenshots/run/screen.png"
        self.assertTrue(blob_url_allowed(url))
        self.assertEqual(accept_worker_screenshot_path(self.run_id, url), url)

    def test_vercel_blob_public_subdomain_is_accepted(self):
        url = "https://fixture.public.blob.vercel-storage.com/item"
        self.assertTrue(blob_url_allowed(url))
        self.assertEqual(accept_worker_screenshot_path(self.run_id, url), url)

    def test_vercel_blob_apex_is_rejected(self):
        url = "https://blob.vercel-storage.com/screenshots/run/screen.png"
        self.assertFalse(blob_url_allowed(url))
        self.assertIsNone(accept_worker_screenshot_path(self.run_id, url))

    def test_resolve_rejects_escape_from_run_directory(self):
        self.assertIsNone(resolve_screenshot_file("/tmp/uploads", self.run_id, "../outside.png"))
        resolved = resolve_screenshot_file(
            "/tmp/uploads", self.run_id, f"screenshots/{self.run_id}/screen.png"
        )
        self.assertIsNotNone(resolved)
        self.assertTrue(str(resolved).endswith(f"screenshots/{self.run_id}/screen.png"))


if __name__ == "__main__":
    unittest.main()
