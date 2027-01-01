# ruff: noqa: ANN201, D100, D101, D102, D103, INP001, PT009, SLF001

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from custom_components.eufy_sdk import sensor
from custom_components.eufy_sdk.sensor import (
    EufySdkPropertySensor,
    untracked_consumable,
)

SN = "T2071P0000000001"
TANK = "dirtyWaterTankHours"
SPEC = {"name": TANK, "type": "number", "unit": "h", "kind": "hours"}
# An Omni S1's report: every part but the dirty water tank.
REPORT = {"sideBrushHours": 12, "filterHours": 12, "mopHours": 0, TANK: None}


def entity(state: dict) -> EufySdkPropertySensor:
    coord = Mock()
    coord.data = {SN: {"capabilities": ["vacuum"], "state": dict(state)}}
    ent = EufySdkPropertySensor(coord, SN, SPEC)
    ent.hass = Mock()
    ent.entity_id = "sensor.omni_s1_dirty_water_tank_hours"
    ent.async_write_ha_state = Mock()
    return ent


class UntrackedConsumableTests(unittest.TestCase):
    def test_a_part_missing_from_a_report_is_untracked(self):
        self.assertTrue(untracked_consumable(REPORT, TANK))

    def test_a_maintenance_counter_missing_from_a_report_is_untracked(self):
        cloth = "rollerMopClothMaintenanceHours"
        self.assertTrue(untracked_consumable({**REPORT, cloth: None}, cloth))

    def test_a_part_at_zero_hours_is_tracked(self):
        self.assertFalse(untracked_consumable({**REPORT, TANK: 0}, TANK))

    def test_nothing_is_untracked_before_a_report_arrives(self):
        self.assertFalse(untracked_consumable({TANK: None}, TANK))
        self.assertFalse(untracked_consumable({}, TANK))

    def test_other_properties_are_never_untracked(self):
        self.assertFalse(untracked_consumable({**REPORT, "battery": None}, "battery"))


class RuntimeRemovalTests(unittest.TestCase):
    def test_a_registered_sensor_is_removed_from_the_registry(self):
        ent = entity(REPORT)
        ent.registry_entry = Mock()
        registry = Mock()
        with patch.object(sensor.er, "async_get", return_value=registry):
            ent._handle_coordinator_update()
        registry.async_remove.assert_called_once_with(ent.entity_id)
        ent.async_write_ha_state.assert_not_called()

    def test_an_unregistered_sensor_removes_itself(self):
        ent = entity(REPORT)
        ent.registry_entry = None
        ent.async_remove = AsyncMock()
        with patch.object(sensor.er, "async_get", return_value=Mock()):
            ent._handle_coordinator_update()
        ent.hass.async_create_task.assert_called_once()
        ent.async_write_ha_state.assert_not_called()

    def test_a_tracked_part_writes_its_state(self):
        ent = entity({**REPORT, TANK: 3})
        ent._handle_coordinator_update()
        ent.async_write_ha_state.assert_called_once()
        self.assertEqual(ent.native_value, 3)


class SetupTests(unittest.IsolatedAsyncioTestCase):
    async def test_setup_skips_and_unregisters_an_untracked_part(self):
        coord = Mock()
        coord.data = {SN: {"capabilities": ["vacuum"], "state": dict(REPORT)}}
        coord.solix_devices = {}
        specs = [SPEC, {**SPEC, "name": "filterHours"}]
        entry = SimpleNamespace(
            data={"host": "bridge.local"},
            async_on_unload=Mock(),
            runtime_data=SimpleNamespace(
                coordinator=coord, properties={SN: specs}, client=Mock()
            ),
        )
        registry = Mock()
        registry.async_get_entity_id.side_effect = lambda platform, _d, uid: (
            "sensor.old_tank" if (platform, uid) == ("sensor", f"{SN}_{TANK}") else None
        )
        added: list = []
        with patch.object(sensor.er, "async_get", return_value=registry):
            await sensor.async_setup_entry(Mock(), entry, added.extend)
        registry.async_remove.assert_called_once_with("sensor.old_tank")
        props = [e._prop for e in added if isinstance(e, EufySdkPropertySensor)]
        self.assertEqual(props, ["filterHours"])


if __name__ == "__main__":
    unittest.main()
