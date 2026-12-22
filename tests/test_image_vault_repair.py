"""The bridge's v8 image decode status raises or clears one repair issue."""

# ruff: noqa: INP001, S101

from unittest import TestCase
from unittest.mock import Mock, patch

from custom_components.eufy_sdk import image_vault
from custom_components.eufy_sdk.const import DOMAIN


class ImageVaultRepairTests(TestCase):
    """One issue, worded by status, cleared when decoding works or is unknown."""

    def _apply(self, status: object) -> tuple[Mock, Mock]:
        with (
            patch.object(image_vault.ir, "async_create_issue") as create,
            patch.object(image_vault.ir, "async_delete_issue") as delete,
        ):
            image_vault.apply_image_vault(Mock(), status)
        return create, delete

    def test_each_failing_status_raises_the_issue_with_its_own_wording(self) -> None:
        """The issue id stays the same, so a new status replaces the old one."""
        for status, key in image_vault.IMAGE_VAULT_TRANSLATION_KEYS.items():
            create, delete = self._apply(status)
            delete.assert_not_called()
            create.assert_called_once()
            args, kwargs = create.call_args
            assert args[1:] == (DOMAIN, image_vault.IMAGE_VAULT_ISSUE)
            assert kwargs["translation_key"] == key
            assert kwargs["is_fixable"] is False

    def test_ok_unknown_or_absent_status_clears_the_issue(self) -> None:
        """A decoded image, a newer status, or a bridge without it clears it."""
        for status in ("ok", None, "something-new", 3):
            create, delete = self._apply(status)
            create.assert_not_called()
            delete.assert_called_once()
            assert delete.call_args.args[1:] == (DOMAIN, image_vault.IMAGE_VAULT_ISSUE)

    def test_every_status_has_an_english_issue(self) -> None:
        """Each translation key has a title and description in en.json."""
        import json  # noqa: PLC0415
        from pathlib import Path  # noqa: PLC0415

        en = json.loads(
            (Path(image_vault.__file__).parent / "translations" / "en.json").read_text()
        )
        for key in image_vault.IMAGE_VAULT_TRANSLATION_KEYS.values():
            assert en["issues"][key]["title"]
            assert en["issues"][key]["description"]
