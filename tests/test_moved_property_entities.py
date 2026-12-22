# ruff: noqa: ANN001, ANN201, D100, D101, D102, D103, D107, INP001, PT009

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from custom_components.eufy_sdk import alarm_control_panel, entity
from custom_components.eufy_sdk.alarm_control_panel import arming_mode_writable

SN = "T8223000000000001"
ARMING = {"name": "armingMode", "type": "number", "kind": "enum"}


class FakeRegistry:
    """An entity registry holding `(platform, unique_id)` rows."""

    def __init__(self, *rows: tuple[str, str]) -> None:
        self.rows = {row: f"{row[0]}.{row[1]}" for row in rows}
        self.removed: list[str] = []

    def async_get_entity_id(self, platform, _domain, uid):
        return self.rows.get((platform, uid))

    def async_remove(self, entity_id):
        self.removed.append(entity_id)


def cleanup(registry: FakeRegistry, specs: list[dict]) -> list[str]:
    with patch.object(entity.er, "async_get", return_value=registry):
        entity.remove_moved_property_entities(Mock(), SN, specs)
    return registry.removed


class MovedPropertyEntityTests(unittest.TestCase):
    def test_a_select_turned_read_only_leaves_no_select_behind(self):
        spec = {"name": "snoozeTime", "type": "number", "enumValues": ["off", "30s"]}
        registry = FakeRegistry(("select", f"{SN}_snoozeTime"))
        self.assertEqual(cleanup(registry, [spec]), [f"select.{SN}_snoozeTime"])

    def test_a_number_turned_read_only_leaves_no_number_behind(self):
        spec = {"name": "ringVolume", "type": "number", "unit": "%"}
        registry = FakeRegistry(("number", f"{SN}_ringVolume"))
        self.assertEqual(cleanup(registry, [spec]), [f"number.{SN}_ringVolume"])

    def test_a_switch_turned_read_only_leaves_no_switch_behind(self):
        spec = {"name": "chimeEnabled", "type": "bool"}
        registry = FakeRegistry(("switch", f"{SN}_chimeEnabled"))
        self.assertEqual(cleanup(registry, [spec]), [f"switch.{SN}_chimeEnabled"])

    def test_a_setting_writable_again_leaves_no_sensor_behind(self):
        spec = {"name": "ringVolume", "type": "number", "unit": "%", "writable": True}
        registry = FakeRegistry(("sensor", f"{SN}_ringVolume"))
        self.assertEqual(cleanup(registry, [spec]), [f"sensor.{SN}_ringVolume"])

    def test_the_current_platform_is_kept(self):
        spec = {"name": "ringVolume", "type": "number", "unit": "%", "writable": True}
        registry = FakeRegistry(("number", f"{SN}_ringVolume"))
        self.assertEqual(cleanup(registry, [spec]), [])

    def test_bitfields_are_left_alone(self):
        spec = {"name": "aiDetectType", "type": "number", "kind": "bitfield"}
        registry = FakeRegistry(
            ("sensor", f"{SN}_aiDetectType"), ("number", f"{SN}_aiDetectType")
        )
        self.assertEqual(cleanup(registry, [spec]), [])


def setup_panels(properties: dict, registry: FakeRegistry) -> list:
    coord = Mock()
    coord.data = {SN: {"capabilities": ["arming"], "state": {}}}
    entry = SimpleNamespace(
        runtime_data=SimpleNamespace(coordinator=coord, properties=properties)
    )
    added: list = []
    with patch.object(alarm_control_panel.er, "async_get", return_value=registry):
        asyncio.run(alarm_control_panel.async_setup_entry(Mock(), entry, added.extend))
    return added


class AlarmPanelGateTests(unittest.TestCase):
    def test_writable_arming_mode_gets_a_panel(self):
        self.assertTrue(arming_mode_writable([{**ARMING, "writable": True}]))

    def test_read_only_arming_mode_gets_none(self):
        self.assertFalse(arming_mode_writable([{**ARMING, "writable": False}]))

    def test_unknown_properties_keep_the_panel(self):
        self.assertTrue(arming_mode_writable(None))
        self.assertTrue(arming_mode_writable([{"name": "battery", "type": "number"}]))

    def test_read_only_arming_mode_removes_an_existing_panel(self):
        registry = FakeRegistry(("alarm_control_panel", f"{SN}_alarm_control_panel"))
        added = setup_panels({SN: [{**ARMING, "writable": False}]}, registry)
        self.assertEqual(added, [])
        self.assertEqual(
            registry.removed, [f"alarm_control_panel.{SN}_alarm_control_panel"]
        )

    def test_writable_arming_mode_creates_the_panel(self):
        registry = FakeRegistry()
        added = setup_panels({SN: [{**ARMING, "writable": True}]}, registry)
        self.assertEqual(len(added), 1)
        self.assertEqual(registry.removed, [])


if __name__ == "__main__":
    unittest.main()
