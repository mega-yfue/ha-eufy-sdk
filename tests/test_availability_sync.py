# ruff: noqa: ANN201, D100, D101, D102, INP001, PT009

import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

import custom_components.eufy_sdk as integration
from custom_components.eufy_sdk.availability_sync import apply_availability_event
from custom_components.eufy_sdk.const import CONF_HOST, CONF_PORT
from custom_components.eufy_sdk.entity import device_offline

SN = "T8223P0000000001"


def _silent_doorbell() -> dict:
    return {
        "sn": SN,
        "stationSn": SN,
        "codec": "camera",
        "power": "wired",
        "capabilities": ["doorbell"],
        "lastSeenMs": time.time() * 1000 - 2 * 60 * 60 * 1000,
    }


class AvailabilitySyncTests(unittest.TestCase):
    def setUp(self):
        self.coordinator = Mock(data={SN: _silent_doorbell()})

    def _apply(self, **facts: object) -> bool:
        return apply_availability_event(
            self.coordinator,
            {"event": "availabilityChanged", "deviceSn": SN, **facts},
        )

    def test_a_silent_device_heard_from_is_available_at_once(self):
        self.assertTrue(device_offline(self.coordinator.data[SN]))
        self.assertTrue(self._apply(p2pReachable=True))
        self.assertFalse(device_offline(self.coordinator.data[SN]))
        self.coordinator.async_update_listeners.assert_called_once_with()

    def test_a_device_no_longer_reachable_goes_offline_by_its_last_report(self):
        self.coordinator.data[SN]["p2pReachable"] = True
        self._apply(p2pReachable=False)
        self.assertTrue(device_offline(self.coordinator.data[SN]))

    def test_facts_the_event_leaves_out_are_kept(self):
        self.coordinator.data[SN]["availability"] = "unavailable"
        last_seen = self.coordinator.data[SN]["lastSeenMs"]
        self._apply(p2pReachable=True)
        self.assertEqual(self.coordinator.data[SN]["availability"], "unavailable")
        self.assertEqual(self.coordinator.data[SN]["lastSeenMs"], last_seen)
        self._apply(p2pReachable=True, availability="available", lastSeenMs=5)
        self.assertEqual(self.coordinator.data[SN]["availability"], "available")
        self.assertEqual(self.coordinator.data[SN]["lastSeenMs"], 5)

    def test_an_unknown_device_or_other_event_is_ignored(self):
        event = {"event": "availabilityChanged", "deviceSn": "x", "p2pReachable": True}
        self.assertFalse(apply_availability_event(self.coordinator, event))
        event = {"event": "motion", "deviceSn": SN, "p2pReachable": True}
        self.assertFalse(apply_availability_event(self.coordinator, event))
        self.coordinator.data = None
        self.assertFalse(self._apply(p2pReachable=True))
        self.coordinator.async_update_listeners.assert_not_called()


class SetupTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_event_reaches_the_coordinator(self):
        hass = Mock()
        hass.config_entries.async_forward_entry_setups = AsyncMock()
        entry = Mock(options={}, domain="eufy_sdk", entry_id="test-entry")
        entry.data = {CONF_HOST: "bridge", CONF_PORT: 3000}
        entry.add_update_listener = Mock(return_value=lambda: None)
        coordinator = Mock(data={SN: _silent_doorbell()})
        coordinator.async_config_entry_first_refresh = AsyncMock()
        client = Mock(bridge_id=None)
        client.set_poll_ms = AsyncMock()
        client.get_properties = AsyncMock(return_value=[])
        with (
            patch.object(
                integration, "EufySdkDataUpdateCoordinator", return_value=coordinator
            ),
            patch.object(
                integration, "EufySdkApiClient", return_value=client
            ) as make_client,
            patch.object(integration, "async_get_clientsession", return_value=Mock()),
            patch.object(
                integration, "async_get_loaded_integration", return_value=Mock()
            ),
        ):
            await integration.async_setup_entry(hass, entry)
        on_event = make_client.call_args.kwargs["on_event"]
        on_event({"event": "availabilityChanged", "deviceSn": SN, "p2pReachable": True})
        self.assertFalse(device_offline(coordinator.data[SN]))


if __name__ == "__main__":
    unittest.main()
