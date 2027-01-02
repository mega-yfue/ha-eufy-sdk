# ruff: noqa: ANN201, D100, D101, D102, INP001, PT009

import unittest
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.components.camera import Camera, StreamType

from custom_components.eufy_sdk.camera import EufySdkCamera

BATTERY = "T8161P0000000001"
MAINS = "T8423P0000000001"
LEGACY_BATTERY = "T8170P0000000001"
LEGACY_MAINS = "T8425P0000000001"


def _camera(sn: str) -> EufySdkCamera:
    coordinator = Mock()
    coordinator.data = {
        BATTERY: {
            "capabilities": ["camera", "battery"],
            "state": {"battery": 80},
            "power": "battery",
            "stream": "/s",
        },
        # A mains-only model that still reports the battery capability and a level.
        MAINS: {
            "capabilities": ["camera", "battery"],
            "state": {"battery": 0},
            "power": "wired",
            "stream": "/s",
        },
        # A bridge without the `power` field.
        LEGACY_BATTERY: {
            "capabilities": ["camera", "battery"],
            "state": {"battery": 80},
            "stream": "/s",
        },
        LEGACY_MAINS: {"capabilities": ["camera", "battery"], "stream": "/s"},
    }
    return EufySdkCamera(coordinator, sn, "10.0.0.5", 3000, 8554)


class BatteryCameraStreamTests(unittest.IsolatedAsyncioTestCase):
    async def _starts_worker(self, sn: str) -> bool:
        with patch.object(Camera, "async_create_stream", AsyncMock()) as base:
            await _camera(sn).async_create_stream()
        return base.called

    async def test_a_battery_camera_never_starts_the_ha_stream_worker(self):
        # ha-eufy-sdk#83: the worker retries forever and each retry wakes the camera.
        with patch.object(Camera, "async_create_stream", AsyncMock()) as base:
            self.assertIsNone(await _camera(BATTERY).async_create_stream())
        base.assert_not_called()

    async def test_a_mains_camera_keeps_the_stream_worker(self):
        cam = _camera(MAINS)
        with patch.object(Camera, "async_create_stream", AsyncMock(return_value="s")):
            self.assertEqual(await cam.async_create_stream(), "s")

    async def test_live_view_offers_hls_only_where_the_stream_worker_may_run(self):
        both = {StreamType.HLS, StreamType.WEB_RTC}
        for sn, offered in (
            (BATTERY, {StreamType.WEB_RTC}),
            (LEGACY_BATTERY, {StreamType.WEB_RTC}),
            (MAINS, both),
            (LEGACY_MAINS, both),
        ):
            cam = _camera(sn)
            cam._webrtc_provider = Mock()  # noqa: SLF001
            # Read twice: Home Assistant caches its own answer.
            for _ in range(2):
                types = cam.camera_capabilities.frontend_stream_types
                self.assertEqual(types, offered)

    async def test_without_webrtc_a_battery_camera_keeps_what_ha_offers(self):
        types = _camera(BATTERY).camera_capabilities.frontend_stream_types
        self.assertEqual(types, {StreamType.HLS})

    async def test_without_the_power_field_the_capability_and_level_decide(self):
        self.assertFalse(await self._starts_worker(LEGACY_BATTERY))
        self.assertTrue(await self._starts_worker(LEGACY_MAINS))

    async def test_a_mains_camera_keeps_the_rtsp_restream(self):
        # The stream worker (HLS, camera.record) opens this source too.
        for sn in (MAINS, LEGACY_MAINS):
            self.assertEqual(
                await _camera(sn).stream_source(), f"rtsp://10.0.0.5:8554/{sn}"
            )

    async def test_a_battery_camera_reads_the_bridge_feed(self):
        # Only HA's go2rtc reads it: no ffmpeg remux, no DESCRIBE deadline.
        for sn in (BATTERY, LEGACY_BATTERY):
            self.assertEqual(
                await _camera(sn).stream_source(), "http://10.0.0.5:3000/s"
            )

    async def test_without_a_stream_path_the_feed_is_named_by_serial(self):
        cam = _camera(BATTERY)
        del cam.coordinator.data[BATTERY]["stream"]
        cam = EufySdkCamera(cam.coordinator, BATTERY, "10.0.0.5", 3000, 8554)
        self.assertEqual(
            await cam.stream_source(), f"http://10.0.0.5:3000/stream/{BATTERY}"
        )


if __name__ == "__main__":
    unittest.main()


class BatteryCameraH264Tests(unittest.IsolatedAsyncioTestCase):
    """A camera listed in the bridge's TRANSCODE_H264 gets an H.264 source (#170)."""

    async def _source(self, transcode: object, sn: str = BATTERY) -> str:
        cam = _camera(sn)
        cam.coordinator.data[sn]["transcodeH264"] = transcode
        return await cam.stream_source()

    async def test_a_listed_battery_camera_is_converted_like_the_restream(self):
        self.assertEqual(
            await self._source({"width": 1280, "maxrateKbps": 1500}),
            "ffmpeg:http://10.0.0.5:3000/s#video=h264#width=1280#height=-2"
            "#raw=-maxrate 1500k -bufsize 1000k",
        )

    async def test_a_null_width_keeps_the_camera_size(self):
        self.assertEqual(
            await self._source({"width": None, "maxrateKbps": 3000}),
            "ffmpeg:http://10.0.0.5:3000/s#video=h264"
            "#raw=-maxrate 3000k -bufsize 2000k",
        )

    async def test_an_unlisted_camera_or_an_older_bridge_keeps_the_raw_feed(self):
        for transcode in (None, "yes", []):
            with self.subTest(transcode=transcode):
                self.assertEqual(
                    await self._source(transcode), "http://10.0.0.5:3000/s"
                )

    async def test_a_mains_camera_keeps_the_restream_the_bridge_converts(self):
        self.assertEqual(
            await self._source({"width": 1280, "maxrateKbps": 1500}, MAINS),
            f"rtsp://10.0.0.5:8554/{MAINS}",
        )


class H264LiveSwitchTests(unittest.IsolatedAsyncioTestCase):
    """The camera's "Convert live view to H.264" switch decides the source (#170)."""

    async def _source(self, chosen: object, transcode: object = None) -> str:
        cam = _camera(BATTERY)
        cam.coordinator.data[BATTERY]["transcodeH264"] = transcode
        cam.coordinator.config_entry.runtime_data.h264_live = {BATTERY: chosen}
        return await cam.stream_source()

    async def test_on_without_the_bridge_listing_uses_the_bridge_defaults(self):
        self.assertEqual(
            await self._source(chosen=True),
            "ffmpeg:http://10.0.0.5:3000/s#video=h264#width=1280#height=-2"
            "#raw=-maxrate 1500k -bufsize 1000k",
        )

    async def test_off_keeps_the_raw_feed_even_where_the_bridge_lists_it(self):
        self.assertEqual(
            await self._source(chosen=False, transcode={"width": 1280}),
            "http://10.0.0.5:3000/s",
        )

    async def test_no_choice_yet_follows_the_bridge_listing(self):
        listed = await self._source(chosen=None, transcode={"width": None})
        self.assertTrue(listed.startswith("ffmpeg:http://10.0.0.5:3000/s#video=h264"))
        self.assertEqual(await self._source(chosen=None), "http://10.0.0.5:3000/s")
