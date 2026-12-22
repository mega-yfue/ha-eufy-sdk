"""
Warn when the bridge cannot decode a v8-encrypted "Last event" image.

A HomeBase on Local Advanced Encryption answers with v8 images, which the bridge
decodes only with the owner's vault password. The bridge reports how that went as
`imageVault`; a repair issue says what to do when it did not work, and is cleared
once an image decodes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.core import callback
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

IMAGE_VAULT_ISSUE = "image_vault"

# The bridge's `imageVault` status → the translation key of its repair issue.
IMAGE_VAULT_TRANSLATION_KEYS = {
    "no-password": "image_vault_no_password",
    "wrong-password": "image_vault_wrong_password",
    "locked": "image_vault_locked",
    "failed": "image_vault_failed",
}


@callback
def apply_image_vault(hass: HomeAssistant, status: object) -> None:
    """Raise the repair issue for a failing `imageVault` status, or clear it."""
    key = IMAGE_VAULT_TRANSLATION_KEYS.get(status) if isinstance(status, str) else None
    if key is None:
        ir.async_delete_issue(hass, DOMAIN, IMAGE_VAULT_ISSUE)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        IMAGE_VAULT_ISSUE,
        is_fixable=False,
        is_persistent=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=key,
    )
