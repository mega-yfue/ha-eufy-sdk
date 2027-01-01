# ruff: noqa: ANN201, D100, D101, D102, INP001, PT009, PT027, SLF001

import asyncio
import unittest
from collections.abc import Coroutine
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from custom_components.eufy_sdk import button, quick_responses, select
from custom_components.eufy_sdk.api import EufySdkApiClientError
from custom_components.eufy_sdk.const import ATTR_RESPONSES

SN = "T8213P0000000001"
NO_PLAY = "T8223P0000000001"
CAMERA = "T8410P0000000001"

PLAYS = {"actions": {"doorbell": ["quickResponses", "playQuickResponse"]}}
LIST_ONLY = {"actions": {"doorbell": ["quickResponses"]}}
NO_DOORBELL = {"actions": {"camera": ["talkback"]}}

# The bridge's `quickResponses` reply.
REPLY = [
    {
        "voiceId": 1,
        "name": "Please leave it at the door",
        "path": "/system/snd//QuickReply_1.snd",
        "custom": False,
    },
    {
        "voiceId": 2,
        "name": "We'll be right there",
        "path": "/system/snd//QuickReply_2.snd",
        "custom": False,
    },
    {
        "voiceId": 101,
        "name": "Back in five",
        "path": "/user/quick_respone_diy//QuickReply_5.aac",
        "custom": True,
    },
]


def _setup(platform: ModuleType, data: dict) -> list:
    coordinator = Mock()
    coordinator.data = data
    coordinator.solix_devices = {}
    coordinator.async_add_listener = lambda _cb: lambda: None
    entry = SimpleNamespace(
        runtime_data=SimpleNamespace(
            coordinator=coordinator,
            properties={},
            preset_slots={},
            selected_preset={},
            quick_responses={},
            selected_quick_response={},
        ),
        async_on_unload=lambda _unsub: None,
    )
    coordinator.config_entry = entry
    added: list = []
    asyncio.run(platform.async_setup_entry(Mock(), entry, added.extend))
    return added


class GatingTests(unittest.TestCase):
    """The select and button exist only where the doorbell lists list AND play."""

    def _sns(self, platform: ModuleType, cls: type) -> list[str]:
        data = {SN: dict(PLAYS), NO_PLAY: dict(LIST_ONLY), CAMERA: dict(NO_DOORBELL)}
        return [e._sn for e in _setup(platform, data) if isinstance(e, cls)]

    def test_select_only_where_the_doorbell_plays(self):
        self.assertEqual(self._sns(select, select.EufySdkQuickResponseSelect), [SN])

    def test_button_only_where_the_doorbell_plays(self):
        self.assertEqual(self._sns(button, button.EufySdkPlayQuickResponseButton), [SN])

    def test_offered_reads_the_summary_actions(self):
        self.assertTrue(quick_responses.offered(PLAYS))
        self.assertFalse(quick_responses.offered(LIST_ONLY))
        self.assertFalse(quick_responses.offered({}))
        self.assertFalse(quick_responses.offered(None))


class LabelTests(unittest.TestCase):
    def test_names_are_the_labels_and_duplicates_carry_their_id(self):
        responses = quick_responses.parse_responses(
            [
                {"voiceId": 1, "name": "Hello"},
                {"voiceId": 100, "name": "Hello"},
                {"voiceId": 101, "name": ""},
                {"voiceId": 102, "name": "Bye"},
                {"name": "no id"},
            ]
        )
        self.assertEqual(
            quick_responses.labels(responses),
            {"Hello (1)": 1, "Hello (100)": 100, "#101": 101, "Bye": 102},
        )

    def test_restore_round_trips(self):
        responses = quick_responses.parse_responses(REPLY)
        restored = quick_responses.from_dicts(quick_responses.as_dicts(responses))
        self.assertEqual(restored, responses)
        self.assertEqual(quick_responses.from_dicts(None), [])


async def _never_answers(*_args: object) -> None:
    await asyncio.Event().wait()


class SelectTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tasks: list[asyncio.Task] = []
        coord = Mock()
        coord.data = {SN: {"name": "Front door", **PLAYS}}
        coord.last_update_success = True
        self.runtime = coord.config_entry.runtime_data
        self.runtime.quick_responses = {}
        self.runtime.selected_quick_response = {}
        self.runtime.client.action = AsyncMock(return_value=REPLY)
        coord.config_entry.async_create_background_task = Mock(
            side_effect=lambda _hass, coro, _name: self._track(coro)
        )
        self.coord = coord
        self.entity = self._entity()

    def _entity(self) -> select.EufySdkQuickResponseSelect:
        ent = select.EufySdkQuickResponseSelect(self.coord, SN)
        ent.hass = Mock()
        ent.async_get_last_state = AsyncMock(return_value=None)
        ent.async_on_remove = Mock()
        ent.async_write_ha_state = Mock()
        return ent

    def _track(self, coro: Coroutine) -> asyncio.Task:
        task = asyncio.ensure_future(coro)
        self.tasks.append(task)
        return task

    async def asyncTearDown(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    async def _add(self) -> None:
        with patch.object(CoordinatorEntity, "async_added_to_hass", AsyncMock()):
            await self.entity.async_added_to_hass()
        await asyncio.gather(*self.tasks)

    async def test_the_read_populates_the_options(self):
        self.assertFalse(self.entity.available)
        await self._add()

        self.runtime.client.action.assert_awaited_once_with(SN, "quickResponses")
        self.assertEqual(
            self.entity.options,
            ["Please leave it at the door", "We'll be right there", "Back in five"],
        )
        self.assertEqual(self.entity.current_option, "Please leave it at the door")
        self.assertEqual(self.runtime.selected_quick_response, {SN: 1})
        self.assertTrue(self.entity.available)

    async def test_choosing_a_response_points_the_button_at_its_voice_id(self):
        await self._add()
        await self.entity.async_select_option("Back in five")
        self.assertEqual(self.runtime.selected_quick_response, {SN: 101})
        with self.assertRaises(HomeAssistantError):
            await self.entity.async_select_option("Not on the doorbell")

    async def test_setup_does_not_wait_for_a_doorbell_that_does_not_answer(self):
        self.runtime.client.action = AsyncMock(side_effect=_never_answers)
        with patch.object(CoordinatorEntity, "async_added_to_hass", AsyncMock()):
            await asyncio.wait_for(self.entity.async_added_to_hass(), timeout=1)
        self.assertEqual(len(self.tasks), 1)
        self.assertFalse(self.tasks[0].done())
        self.entity.async_on_remove.assert_called_once_with(self.tasks[0].cancel)

    async def test_a_failed_read_keeps_the_known_responses(self):
        await self._add()
        self.runtime.client.action = AsyncMock(
            side_effect=EufySdkApiClientError("timeout")
        )
        await self.entity._reread()
        self.assertEqual(len(self.entity.options), 3)

    async def test_a_restart_restores_the_list_and_choice_without_reading(self):
        last = SimpleNamespace(
            state="Back in five",
            attributes={
                ATTR_RESPONSES: quick_responses.as_dicts(
                    quick_responses.parse_responses(REPLY)
                )
            },
        )
        self.entity.async_get_last_state = AsyncMock(return_value=last)
        await self._add()

        self.runtime.client.action.assert_not_awaited()
        self.assertEqual(self.entity.current_option, "Back in five")
        self.assertEqual(self.runtime.selected_quick_response, {SN: 101})

    async def test_rereads_while_streaming_and_keeps_the_choice(self):
        await self._add()
        await self.entity.async_select_option("Back in five")
        self.runtime.client.action = AsyncMock(
            return_value=[*REPLY, {"voiceId": 102, "name": "New"}]
        )
        self.coord.data[SN]["streaming"] = True
        self.entity._last_read = None
        with patch.object(CoordinatorEntity, "_handle_coordinator_update", Mock()):
            self.entity._handle_coordinator_update()
            self.entity._handle_coordinator_update()  # not due again yet
        await asyncio.gather(*self.tasks)

        self.runtime.client.action.assert_awaited_once_with(SN, "quickResponses")
        self.assertIn("New", self.entity.options)
        self.assertEqual(self.entity.current_option, "Back in five")


class PlayButtonTests(unittest.IsolatedAsyncioTestCase):
    def _button(self, selected: dict) -> button.EufySdkPlayQuickResponseButton:
        coord = Mock()
        coord.data = {SN: dict(PLAYS)}
        coord.config_entry.runtime_data.selected_quick_response = selected
        coord.config_entry.runtime_data.client.action = AsyncMock(return_value=None)
        return button.EufySdkPlayQuickResponseButton(coord, SN)

    async def test_press_plays_the_selected_voice_id(self):
        ent = self._button({SN: 101})
        await ent.async_press()
        ent.client.action.assert_awaited_once_with(SN, "playQuickResponse", 101)
        self.assertEqual(ent.unique_id, f"{SN}_play_quick_response")
        self.assertEqual(ent.translation_key, "play_quick_response")

    async def test_press_without_a_known_response_is_refused(self):
        ent = self._button({})
        with self.assertRaises(HomeAssistantError) as caught:
            await ent.async_press()
        self.assertEqual(caught.exception.translation_key, "quick_response_none")
        ent.client.action.assert_not_awaited()

    async def test_a_failed_play_surfaces_as_a_home_assistant_error(self):
        ent = self._button({SN: 1})
        ent.client.action = AsyncMock(
            side_effect=EufySdkApiClientError("could not engage a live stream")
        )
        with self.assertRaises(HomeAssistantError):
            await ent.async_press()
