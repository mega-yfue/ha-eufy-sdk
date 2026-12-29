# ruff: noqa: ANN201, D101, D102, INP001, PT009, SLF001
"""
aiDetectType (param 1298) as per-bit switches on eufy-sdk 0.5.0 and later.

The payloads are the shapes a bridge on eufy-sdk 0.6.0 sends for a T8124: the flat
spec carries no `kind`, the motion read carries `type: "string"` with
`kind: "bitfield"`, and the decoded getter answers the integer mask.
"""

import unittest
from copy import deepcopy
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.eufy_sdk import switch
from custom_components.eufy_sdk.entity import classify
from custom_components.eufy_sdk.manifest_reads import (
    normalize_properties,
    normalize_snapshot,
)
from custom_components.eufy_sdk.sensor import _is_sensor
from custom_components.eufy_sdk.switch import EufyBitmaskSwitch

SN = "EXAMPLE-CAM-0001"
MASK = 0x3000B  # enabled base + face recognition, human and pet; vehicle off
SPEC = {
    "name": "aiDetectType",
    "type": "string",
    "writable": True,
    "reported": True,
}
READ = {
    "accessor": "aiDetectType",
    "property": "aiDetectType",
    "type": "string",
    "kind": "bitfield",
    "writable": True,
}
METADATA = {
    "properties": [SPEC],
    "decodedProperties": {
        "bound": True,
        "details": [{"capability": "motion", "accessor": "motion", "reads": [READ]}],
    },
}
DEVICE = {
    "sn": SN,
    "model": "T8124",
    "capabilities": ["camera", "motion"],
    "state": {"aiDetectType": MASK},
    "decodedState": {"motion": {"aiDetectType": MASK}},
}


async def _switches(device: dict, metadata: dict) -> list[Any]:
    sn = device["sn"]
    coordinator = Mock(
        data={sn: normalize_snapshot(device, metadata)},
        solix_devices={},
        last_update_success=True,
    )
    entry = Mock()
    entry.runtime_data.coordinator = coordinator
    entry.runtime_data.properties = {sn: normalize_properties(metadata)}
    add = Mock()
    await switch.async_setup_entry(Mock(), entry, add)
    return [e for e in add.call_args.args[0] if isinstance(e, EufyBitmaskSwitch)]


class AiDetectBitfieldTests(unittest.IsolatedAsyncioTestCase):
    def test_decoded_mask_reaches_state(self):
        state = normalize_snapshot(DEVICE, METADATA)["state"]
        self.assertEqual(state["aiDetectType"], MASK)

    def test_decoded_json_object_form_reaches_state_as_its_mask(self):
        device = deepcopy(DEVICE)
        device["state"]["aiDetectType"] = {"ai_detect_type": MASK, "channel": 0}
        state = normalize_snapshot(device, METADATA)["state"]
        self.assertEqual(state["aiDetectType"], MASK)

    def test_missing_decoded_mask_is_unknown(self):
        for value in (None, "196619", True):
            with self.subTest(value=value):
                device = deepcopy(DEVICE)
                device["decodedState"]["motion"]["aiDetectType"] = value
                state = normalize_snapshot(device, METADATA)["state"]
                self.assertIsNone(state["aiDetectType"])

    def test_spec_routes_to_bitfield_not_sensor(self):
        spec = normalize_properties(METADATA)[0]
        self.assertEqual(spec["type"], "number")
        self.assertEqual(spec["kind"], "bitfield")
        self.assertTrue(spec["writable"])
        self.assertEqual(classify(spec), "bitfield")
        self.assertFalse(_is_sensor(spec))

    async def test_each_bit_switch_reads_its_bit(self):
        switches = await _switches(DEVICE, METADATA)
        states = {e._attr_translation_key: e.is_on for e in switches}
        self.assertEqual(
            states,
            {
                "face_recognition": True,
                "detect_human": True,
                "detect_vehicle": False,
                "detect_pet": True,
                "detect_other_motions": False,
            },
        )

    async def test_toggling_a_bit_writes_the_whole_mask(self):
        switches = {
            e._attr_translation_key: e for e in await _switches(DEVICE, METADATA)
        }
        vehicle, pet = switches["detect_vehicle"], switches["detect_pet"]
        vehicle.write = AsyncMock()
        pet.write = AsyncMock()
        await vehicle.async_turn_on()
        vehicle.write.assert_awaited_once_with(MASK | 0x4)
        await pet.async_turn_off()
        pet.write.assert_awaited_once_with(MASK & ~0x8)

    async def test_all_other_motions_is_bit_0x8000(self):
        # The app's "All motions" sets 0x8000 over "Humans only": 0x3000F -> 0x3800F.
        device = deepcopy(DEVICE)
        device["decodedState"]["motion"]["aiDetectType"] = 0x3800F
        device["state"]["aiDetectType"] = 0x3800F
        switches = {
            e._attr_translation_key: e for e in await _switches(device, METADATA)
        }
        other = switches["detect_other_motions"]
        self.assertTrue(other.is_on)
        other.write = AsyncMock()
        await other.async_turn_off()
        other.write.assert_awaited_once_with(0x3000F)

    async def test_nvr_classes_keep_their_ids_and_refuse_whole_mask_writes(self):
        station = "T8N00-fixture"
        for model in ("T8E00", "T8P10"):
            sn = f"{model}-fixture"
            device = {**DEVICE, "sn": sn, "model": model, "stationSn": station}
            switches = await _switches(device, METADATA)
            self.assertEqual(len(switches), 5)
            coordinator = switches[0].coordinator
            coordinator.data[station] = {"sn": station, "model": "T8N00"}
            state = coordinator.data[sn]["state"]
            for mask, enabled in (
                (0x3, {"detect_human"}),
                (0x30000, {"face_recognition"}),
                (0x800C, {"detect_vehicle", "detect_pet", "detect_other_motions"}),
            ):
                state["aiDetectType"] = mask
                self.assertEqual(
                    {e._attr_translation_key for e in switches if e.is_on}, enabled
                )
                for entity in switches:
                    self.assertEqual(
                        entity.unique_id, f"{sn}_aiDetectType_{entity._bit}"
                    )
                    entity.write = AsyncMock()
                    for action in (
                        entity.async_turn_on,
                        entity.async_turn_off,
                        entity.async_toggle,
                    ):
                        with pytest.raises(HomeAssistantError, match="read-only"):
                            await action()
                    entity.write.assert_not_awaited()

    async def test_incomplete_nvr_reports_cannot_show_or_overwrite_a_class(self):
        sn = "T8E00-fixture"
        station = "T8N00-fixture"
        device = {**DEVICE, "sn": sn, "model": "T8E00", "stationSn": station}
        switches = await _switches(device, METADATA)
        coordinator = switches[0].coordinator
        camera = coordinator.data[sn]
        camera["state"]["aiDetectType"] = 3
        self.assertTrue(all(e.is_on is None for e in switches))
        coordinator.data[station] = {"sn": station, "model": "T8N00"}
        for invalid in (None, 0, 1, 2, 0x10003, 0x20003, 0x40003, "3", True, 3.5):
            camera["state"]["aiDetectType"] = invalid
            self.assertTrue(all(e.is_on is None for e in switches))
        camera["state"]["aiDetectType"] = 3
        coordinator.last_update_success = False
        self.assertTrue(all(e.is_on is None for e in switches))
        coordinator.last_update_success = True
        camera["stationSn"] = "T8030-other"
        coordinator.data["T8030-other"] = {"sn": "T8030-other", "model": "T8030"}
        for entity in switches:
            entity.write = AsyncMock()
            self.assertIsNone(entity.is_on)
            with pytest.raises(HomeAssistantError, match="read-only"):
                await entity.async_turn_off()
            entity.write.assert_not_awaited()

    async def test_same_model_on_a_different_verified_station_keeps_its_switches(self):
        station = "T8030-other"
        device = {
            **DEVICE,
            "sn": "T8E00-fixture",
            "model": "T8E00",
            "stationSn": station,
        }
        for entity in await _switches(device, METADATA):
            entity.coordinator.data[station] = {"sn": station, "model": "T8030"}
            entity.write = AsyncMock()
            await entity.async_turn_on()
            entity.write.assert_awaited_once_with(MASK | entity._bit)

    async def test_device_without_the_read_gets_no_bit_switches(self):
        # A camera that never reported 1298 has no installed getter, so no read.
        metadata = deepcopy(METADATA)
        metadata["properties"] = [{**SPEC, "reported": False}]
        metadata["decodedProperties"]["details"][0]["reads"] = []
        device = deepcopy(DEVICE)
        device["state"] = {}
        device["decodedState"] = {"motion": {}}
        self.assertEqual(await _switches(device, metadata), [])
