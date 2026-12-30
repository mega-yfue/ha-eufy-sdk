# ruff: noqa: ANN003, ANN201, D100, D101, D102, INP001, PT009, SLF001

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from custom_components.eufy_sdk import binary_sensor
from custom_components.eufy_sdk.const import EVENT_TYPE

LOCK = "T85F0P0000000001"
OTHER_LOCK = "T85F0P0000000002"
CAMERA = "T8425P0000000001"


def push(event: str, sn: str = LOCK, **data) -> SimpleNamespace:
    """Build a bridge push as the integration re-fires it on the bus."""
    return SimpleNamespace(
        event_type=EVENT_TYPE, data={"event": event, "deviceSn": sn, **data}
    )


JAM = {"eventType": 519, "alarm": "LOCK_MECHANICAL_ANOMALY"}
LOCKED = {"eventType": 262, "locked": True}
UNLOCKED = {"eventType": 257, "locked": False}


class LockJammedTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        coordinator = Mock()
        coordinator.data = {
            LOCK: {"capabilities": ["lock"]},
            OTHER_LOCK: {"capabilities": ["lock"]},
            CAMERA: {"capabilities": ["motion"]},
        }
        coordinator.solix_devices = {}
        entry = Mock()
        entry.runtime_data.coordinator = coordinator
        entry.runtime_data.properties = {}
        added: list = []
        await binary_sensor.async_setup_entry(Mock(), entry, added.extend)
        self.sensors = {
            e._sn: e
            for e in added
            if isinstance(e, binary_sensor.EufyLockJammedBinarySensor)
        }
        self.sensor = self.sensors[LOCK]
        self.sensor.async_write_ha_state = Mock()

    async def _restore(self, state: str | None) -> bool | None:
        self.sensor.hass = Mock()
        last = None if state is None else SimpleNamespace(state=state)
        self.sensor.async_get_last_state = AsyncMock(return_value=last)
        await self.sensor.async_added_to_hass()
        return self.sensor.is_on

    def test_each_lock_gets_one_and_starts_unknown(self):
        self.assertEqual(set(self.sensors), {LOCK, OTHER_LOCK})
        self.assertEqual(self.sensor.unique_id, f"{LOCK}_lock_jammed")
        self.assertIsNone(self.sensor.is_on)

    def test_stays_on_until_the_lock_reports_locked(self):
        self.sensor._handle_event(push("lockAlarm", **JAM))
        self.assertTrue(self.sensor.is_on)
        self.sensor._handle_event(push("lockState", **UNLOCKED))
        self.assertTrue(self.sensor.is_on)
        self.sensor._handle_event(push("lockState", **LOCKED))
        self.assertFalse(self.sensor.is_on)

    def test_ignores_other_alarms_devices_and_undecoded_reports(self):
        self.sensor._handle_event(push("lockAlarm", eventType=513, alarm="LOW_POWER"))
        self.sensor._handle_event(push("lockAlarm", sn=OTHER_LOCK, **JAM))
        self.sensor._handle_event(push("lockState", eventType=769))
        self.assertIsNone(self.sensor.is_on)
        self.sensor.async_write_ha_state.assert_not_called()

    async def test_restores_a_jam_across_restart(self):
        self.assertTrue(await self._restore("on"))

    async def test_an_unusable_last_state_stays_unknown(self):
        self.assertIsNone(await self._restore("unavailable"))
