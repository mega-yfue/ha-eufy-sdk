# ruff: noqa: ANN201, D100, D101, D102, INP001, PT009, SLF001

import unittest
from unittest.mock import Mock

from custom_components.eufy_sdk.camera import EufySdkCamera

DOORBELL = "T8214P0000000001"  # battery doorbell that can talk
MAINS = "T8425P0000000001"  # mains camera that can talk
MUTE = "T8161P0000000001"  # battery camera with no speaker
QUIET = "T8423P0000000001"  # mains camera with no speaker
ACTIONS = "T8426P0000000001"  # mains camera listing talkback among its actions


def _camera(
    sn: str, *, option: bool = False, view: dict | None = None
) -> EufySdkCamera:
    coordinator = Mock()
    coordinator.data = {
        DOORBELL: {
            "capabilities": ["camera", "battery", "doorbell"],
            "power": "battery",
            "stream": f"/stream/{DOORBELL}",
            "canTalk": True,
        },
        MAINS: {
            "capabilities": ["camera"],
            "power": "wired",
            "stream": "/s",
            "canTalk": True,
        },
        MUTE: {
            "capabilities": ["camera", "battery"],
            "power": "battery",
            "stream": "/s",
            "canTalk": False,
        },
        QUIET: {"capabilities": ["camera"], "power": "wired", "stream": "/s"},
        ACTIONS: {
            "capabilities": ["camera"],
            "power": "wired",
            "stream": "/s",
            "actions": {"camera": ["talkback"]},
        },
    }
    return EufySdkCamera(
        coordinator, sn, "10.0.0.5", 3000, 8554, view=view, battery_two_way_audio=option
    )


class TwoWayAudioTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_mains_camera_that_can_talk_has_two_way_audio(self):
        cam = _camera(MAINS)
        self.assertTrue(cam._two_way_audio())
        self.assertEqual(
            await cam.stream_source(), f"rtsp://10.0.0.5:8554/{MAINS}?backchannel=1"
        )

    async def test_a_battery_doorbell_keeps_the_direct_feed_without_the_option(self):
        cam = _camera(DOORBELL)
        self.assertFalse(cam._two_way_audio())
        self.assertEqual(
            await cam.stream_source(), f"http://10.0.0.5:3000/stream/{DOORBELL}"
        )

    async def test_the_option_moves_a_talking_battery_camera_to_the_restream(self):
        cam = _camera(DOORBELL, option=True)
        self.assertTrue(cam._two_way_audio())
        self.assertEqual(
            await cam.stream_source(), f"rtsp://10.0.0.5:8554/{DOORBELL}?backchannel=1"
        )

    async def test_the_option_leaves_a_camera_that_cannot_talk_on_the_direct_feed(self):
        cam = _camera(MUTE, option=True)
        self.assertFalse(cam._two_way_audio())
        self.assertEqual(await cam.stream_source(), "http://10.0.0.5:3000/s")

    def test_a_secondary_view_has_no_backchannel(self):
        view = {
            "view": 1,
            "id": f"{MAINS}_view_1",
            "stream": f"/stream/{MAINS}?view=1",
            "snapshot": f"/snapshot/{MAINS}?view=1",
        }
        self.assertFalse(_camera(MAINS, view=view)._two_way_audio())

    async def test_a_mains_camera_that_cannot_talk_asks_for_no_backchannel(self):
        cam = _camera(QUIET)
        self.assertFalse(cam._two_way_audio())
        self.assertEqual(await cam.stream_source(), f"rtsp://10.0.0.5:8554/{QUIET}")

    async def test_talkback_listed_in_actions_counts_as_talking(self):
        cam = _camera(ACTIONS)
        self.assertTrue(cam._two_way_audio())
        self.assertEqual(
            await cam.stream_source(), f"rtsp://10.0.0.5:8554/{ACTIONS}?backchannel=1"
        )
