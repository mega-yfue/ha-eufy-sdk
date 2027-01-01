# ruff: noqa: ANN201, D100, D101, D102, INP001, PT009

import unittest
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import custom_components.eufy_sdk as integration
from custom_components.eufy_sdk.const import CONF_HOST, CONF_PORT


class SetupEventTests(unittest.IsolatedAsyncioTestCase):
    async def test_valueless_arming_event_refreshes_known_device_only(self):
        hass = Mock()
        hass.bus.async_fire = Mock()
        hass.config_entries.async_forward_entry_setups = AsyncMock()

        entry = Mock()
        entry.data = {CONF_HOST: "bridge", CONF_PORT: 3000}
        entry.options = {}
        entry.domain = "eufy_sdk"
        entry.entry_id = "test-entry"
        entry.add_update_listener = Mock(return_value=lambda: None)
        entry.async_on_unload = Mock()
        scheduled = []
        entry.async_create_background_task = Mock(
            side_effect=lambda _hass, coroutine, _name: scheduled.append(coroutine)
        )

        coordinator = Mock(data={"homebase": {"state": {"armingMode": 1}}})
        coordinator.async_config_entry_first_refresh = AsyncMock()
        coordinator.async_request_refresh = AsyncMock()

        client = Mock()
        client.set_poll_ms = AsyncMock()
        client.bridge_id = None
        client.get_properties = AsyncMock(return_value=[])
        callbacks = []

        def make_client(**kwargs: Any) -> Mock:
            callbacks.append(kwargs["on_event"])
            return client

        with (
            patch.object(
                integration, "EufySdkDataUpdateCoordinator", return_value=coordinator
            ),
            patch.object(integration, "EufySdkApiClient", side_effect=make_client),
            patch.object(integration, "async_get_clientsession", return_value=Mock()),
            patch.object(
                integration, "async_get_loaded_integration", return_value=Mock()
            ),
        ):
            await integration.async_setup_entry(hass, entry)
            self.assertEqual(len(callbacks), 1)

        callbacks[0]({"event": "armingModeChanged", "deviceSn": "homebase"})
        self.assertEqual(len(scheduled), 1)
        await scheduled.pop()
        coordinator.async_request_refresh.assert_awaited_once_with()

        callbacks[0]({"event": "armingModeChanged", "deviceSn": "unknown"})
        self.assertEqual(scheduled, [])

    async def test_events_before_the_first_refresh_do_not_raise(self):
        """Events arriving while coordinator.data is still None are skipped."""
        hass = Mock()
        hass.bus.async_fire = Mock()
        hass.config_entries.async_forward_entry_setups = AsyncMock()
        entry = Mock()
        entry.data = {CONF_HOST: "bridge", CONF_PORT: 3000}
        entry.options = {}
        entry.domain = "eufy_sdk"
        entry.entry_id = "test-entry"
        entry.add_update_listener = Mock(return_value=lambda: None)
        entry.async_on_unload = Mock()
        entry.async_create_background_task = Mock()
        coordinator = Mock(data={"homebase": {"state": {}}})
        coordinator.async_config_entry_first_refresh = AsyncMock()
        client = Mock()
        client.set_poll_ms = AsyncMock()
        client.bridge_id = None
        client.get_properties = AsyncMock(return_value=[])
        callbacks = []

        def make_client(**kwargs: Any) -> Mock:
            callbacks.append(kwargs["on_event"])
            return client

        with (
            patch.object(
                integration, "EufySdkDataUpdateCoordinator", return_value=coordinator
            ),
            patch.object(integration, "EufySdkApiClient", side_effect=make_client),
            patch.object(integration, "async_get_clientsession", return_value=Mock()),
            patch.object(
                integration, "async_get_loaded_integration", return_value=Mock()
            ),
        ):
            await integration.async_setup_entry(hass, entry)

        coordinator.data = None  # e.g. a reconnect before the refresh lands
        for event in (
            {"event": "armingModeChanged", "deviceSn": "homebase"},
            {"event": "armingModeChanged", "deviceSn": "homebase", "mode": 1},
            {"event": "contactState", "deviceSn": "sensor", "open": True},
            {"event": "propertyChanged", "deviceSn": "cam", "property": "enabled"},
            {
                "event": "propertyChanged",
                "deviceSn": "cam",
                "property": "x",
                "value": 1,
            },
        ):
            with self.subTest(event=event["event"]):
                callbacks[0](event)  # must not raise
        entry.async_create_background_task.assert_not_called()
        self.assertEqual(hass.bus.async_fire.call_count, 5)


if __name__ == "__main__":
    unittest.main()


class ImageVaultEventTests(unittest.IsolatedAsyncioTestCase):
    async def test_hello_and_image_vault_events_apply_the_status(self):
        hass = Mock()
        hass.bus.async_fire = Mock()
        hass.config_entries.async_forward_entry_setups = AsyncMock()
        entry = Mock()
        entry.data = {CONF_HOST: "bridge", CONF_PORT: 3000}
        entry.options = {}
        entry.domain = "eufy_sdk"
        entry.entry_id = "test-entry"
        entry.add_update_listener = Mock(return_value=lambda: None)
        entry.async_on_unload = Mock()
        coordinator = Mock(data={})
        coordinator.async_config_entry_first_refresh = AsyncMock()
        client = Mock()
        client.set_poll_ms = AsyncMock()
        client.bridge_id = None
        client.get_properties = AsyncMock(return_value=[])
        callbacks = []

        def make_client(**kwargs: Any) -> Mock:
            callbacks.append(kwargs["on_event"])
            return client

        with (
            patch.object(
                integration, "EufySdkDataUpdateCoordinator", return_value=coordinator
            ),
            patch.object(integration, "EufySdkApiClient", side_effect=make_client),
            patch.object(integration, "async_get_clientsession", return_value=Mock()),
            patch.object(
                integration, "async_get_loaded_integration", return_value=Mock()
            ),
            patch.object(integration, "apply_image_vault") as apply,
        ):
            await integration.async_setup_entry(hass, entry)
            # A bridge that comes back may be a newer one that makes a different mp4.
            entry.runtime_data.recordings["clip"] = b"old"
            callbacks[0]({"event": "hello", "imageVault": "no-password"})
            self.assertEqual(entry.runtime_data.recordings, {})
            callbacks[0]({"event": "imageVault", "state": "ok"})
            callbacks[0]({"event": "hello"})

        self.assertEqual(
            [c.args[1] for c in apply.call_args_list], ["no-password", "ok", None]
        )
