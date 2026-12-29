# ruff: noqa: ANN201, D100, D101, D102, INP001, PT009, SLF001

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from custom_components.eufy_sdk import select
from custom_components.eufy_sdk.entity import has_action

SN = "T8416P0000000001"
OTHER = "T8416P0000000002"
ZOOMS = {"actions": {"ptz": ["left", "zoom"]}, "capabilities": ["camera", "ptz"]}
SPLIT = {"actions": {"ptz": ["left"]}, "capabilities": ["camera", "ptz"]}


class HasActionTests(unittest.TestCase):
    def test_reads_the_summary_actions(self):
        self.assertTrue(has_action(ZOOMS, "ptz", "zoom"))
        self.assertFalse(has_action(SPLIT, "ptz", "zoom"))
        self.assertFalse(has_action({"capabilities": ["ptz"]}, "ptz", "zoom"))
        self.assertFalse(has_action(None, "ptz", "zoom"))


def _setup(data: dict) -> tuple[list, list, SimpleNamespace]:
    listeners: list = []
    coordinator = Mock()
    coordinator.data = data
    coordinator.solix_devices = {}
    coordinator.async_add_listener = lambda cb: listeners.append(cb) or (lambda: None)
    entry = SimpleNamespace(
        runtime_data=SimpleNamespace(
            coordinator=coordinator, properties={}, preset_slots={}, selected_preset={}
        ),
        async_on_unload=lambda _unsub: None,
    )
    coordinator.config_entry = entry
    added: list = []
    asyncio.run(select.async_setup_entry(Mock(), entry, added.extend))
    return added, listeners, coordinator


def _zooms(added: list) -> list[str]:
    return [e._sn for e in added if isinstance(e, select.EufySdkZoomSelect)]


class ZoomSetupTests(unittest.TestCase):
    def test_a_camera_listing_zoom_gets_the_select(self):
        added, _, _ = _setup({SN: dict(ZOOMS), OTHER: dict(SPLIT)})
        self.assertEqual(_zooms(added), [SN])

    def test_a_camera_that_starts_listing_zoom_later_gets_it_then(self):
        added, listeners, coordinator = _setup({SN: dict(SPLIT)})
        self.assertEqual(_zooms(added), [])
        coordinator.data = {SN: dict(ZOOMS)}
        for cb in listeners:
            cb()
        for cb in listeners:
            cb()  # no second entity for the same camera
        self.assertEqual(_zooms(added), [SN])


class ZoomEntityTests(unittest.IsolatedAsyncioTestCase):
    def _entity(self, record: dict) -> select.EufySdkZoomSelect:
        coordinator = Mock()
        coordinator.data = {SN: record}
        coordinator.last_update_success = True
        coordinator.config_entry.runtime_data.client.action = AsyncMock()
        ent = select.EufySdkZoomSelect(coordinator, SN)
        ent.async_write_ha_state = Mock()
        return ent

    def test_available_follows_the_listed_action(self):
        self.assertTrue(self._entity(dict(ZOOMS)).available)
        self.assertFalse(self._entity(dict(SPLIT)).available)

    def test_the_level_follows_the_cameras_zoom_report(self):
        ent = self._entity(dict(ZOOMS))
        event = SimpleNamespace(
            data={
                "deviceSn": SN,
                "event": "ptzNotify",
                "kind": "zoom",
                "payload": {"dstZoom": 3},
            }
        )
        ent._on_event(event)
        self.assertEqual(ent.current_option, "3x")
        rotate = SimpleNamespace(
            data={"deviceSn": SN, "event": "ptzNotify", "kind": "rotate"}
        )
        ent._on_event(rotate)
        self.assertEqual(ent.current_option, "3x")

    async def test_choosing_a_level_sends_the_zoom_action(self):
        ent = self._entity(dict(ZOOMS))
        await ent.async_select_option("2x")
        ent.client.action.assert_awaited_once_with(SN, "zoom", 2)
        self.assertEqual(ent.current_option, "2x")
