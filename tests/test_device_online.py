# ruff: noqa: ANN201, D100, D102, INP001, PT009, SLF001

import asyncio
import unittest
from unittest.mock import Mock

from custom_components.eufy_sdk.binary_sensor import (
    EufyOnlineBinarySensor,
    EufyStreamingBinarySensor,
    async_setup_entry,
)
from custom_components.eufy_sdk.entity import device_offline

SN = "T8160P0000000001"
INDOOR_SN = "T8400P0000000001"


def coordinator(*, device_status: object = True, with_status: bool = True) -> Mock:
    """Build a coordinator stub with one battery camera and one indoor camera."""
    state = {"battery": 77}
    if with_status:
        state["deviceStatus"] = device_status
    coord = Mock()
    coord.last_update_success = True
    coord.solix_devices = {}
    coord.data = {
        SN: {
            "sn": SN,
            "name": "Garden",
            "model": "T8160",
            "codec": "camera",
            "capabilities": ["camera", "battery"],
            "stream": f"/stream/{SN}",
            "state": state,
        },
        # Indoor cameras don't report deviceStatus at all.
        INDOOR_SN: {
            "sn": INDOOR_SN,
            "name": "Hall",
            "model": "T8400",
            "codec": "camera",
            "capabilities": ["camera"],
            "stream": f"/stream/{INDOOR_SN}",
            "state": {"statusLed": True},
        },
    }
    return coord


class DeviceOfflineTests(unittest.TestCase):
    """With no liveness facts (older bridge) the legacy `deviceStatus` decides."""

    def test_false_is_offline(self):
        self.assertTrue(device_offline({"state": {"deviceStatus": False}}))

    def test_true_missing_or_none_is_not_offline(self):
        self.assertFalse(device_offline({"state": {"deviceStatus": True}}))
        self.assertFalse(device_offline({"state": {"deviceStatus": None}}))
        self.assertFalse(device_offline({"state": {}}))
        self.assertFalse(device_offline({}))
        self.assertFalse(device_offline(None))


class LivenessFactTests(unittest.TestCase):
    """When the bridge forwards the SDK liveness facts, they beat `deviceStatus`."""

    NOW = 1_700_000_000_000

    def test_explicit_availability_is_authoritative(self):
        # It overrides even a contradicting deviceStatus either way.
        self.assertTrue(
            device_offline(
                {"availability": "unavailable", "state": {"deviceStatus": True}},
                now_ms=self.NOW,
            )
        )
        self.assertFalse(
            device_offline(
                {"availability": "available", "state": {"deviceStatus": False}},
                now_ms=self.NOW,
            )
        )

    def test_an_active_stream_means_reachable(self):
        # #144: a standalone camera whose deviceStatus is false but is streaming now.
        rec = {
            "codec": "camera",
            "power": "battery",
            "streaming": True,
            "state": {"deviceStatus": False},
        }
        self.assertFalse(device_offline(rec, now_ms=self.NOW))

    def test_a_live_p2p_transport_means_reachable_despite_stale_last_seen(self):
        # #121: a standalone mains camera on a live session sends only keepalives, so
        # lastSeenMs is stale and deviceStatus is false, yet it is plainly reachable.
        rec = {
            "codec": "camera",
            "power": "wired",
            "p2pReachable": True,
            "lastSeenMs": self.NOW - 3 * 60 * 60 * 1000,
            "state": {"deviceStatus": False},
        }
        self.assertFalse(device_offline(rec, now_ms=self.NOW))

    def test_a_recently_seen_camera_is_not_offline_despite_devicestatus(self):
        # #144: param 1131 is false, but it reported a minute ago, so it is reachable.
        rec = {
            "codec": "camera",
            "power": "battery",
            "lastSeenMs": self.NOW - 60_000,
            "state": {"deviceStatus": False},
        }
        self.assertFalse(device_offline(rec, now_ms=self.NOW))

    def test_a_long_silent_battery_camera_is_offline(self):
        # #133: powered off — no report for well over the battery-camera window.
        rec = {
            "codec": "camera",
            "power": "battery",
            "lastSeenMs": self.NOW - 8 * 24 * 60 * 60 * 1000,
            "state": {"deviceStatus": True},
        }
        self.assertTrue(device_offline(rec, now_ms=self.NOW))

    def test_a_sleeping_battery_camera_is_not_offline(self):
        # A camera in a quiet spot sees no motion, so it does not report for hours or
        # days, and an unavailable camera cannot be opened to refresh lastSeenMs.
        rec = {
            "codec": "camera",
            "power": "battery",
            "lastSeenMs": self.NOW - 6 * 24 * 60 * 60 * 1000,
            "state": {"deviceStatus": True},
        }
        self.assertFalse(device_offline(rec, now_ms=self.NOW))

    def test_a_mains_camera_uses_the_short_window(self):
        rec = {
            "codec": "camera",
            "power": "wired",
            "lastSeenMs": self.NOW - 45 * 60 * 1000,
        }
        self.assertTrue(device_offline(rec, now_ms=self.NOW))
        rec_fresh = {
            "codec": "camera",
            "power": "wired",
            "lastSeenMs": self.NOW - 60_000,
        }
        self.assertFalse(device_offline(rec_fresh, now_ms=self.NOW))

    def test_a_disabled_camera_is_not_offline_from_staleness(self):
        # #231: a camera switched off via the Enabled switch stops reporting, so
        # lastSeenMs freezes well past the window. It must stay available, or the
        # Enabled switch that turns it back on goes unavailable too -- a dead end.
        rec = {
            "codec": "camera",
            "power": "wired",
            "lastSeenMs": self.NOW - 11 * 60 * 60 * 1000,
            "state": {"enabled": False},
        }
        self.assertFalse(device_offline(rec, now_ms=self.NOW))
        # An explicit vendor "unavailable" still wins over the enabled shortcut.
        self.assertTrue(
            device_offline(
                {"availability": "unavailable", "state": {"enabled": False}},
                now_ms=self.NOW,
            )
        )
        # An enabled (or enabled-unknown) camera still goes stale as before.
        self.assertTrue(
            device_offline(
                {
                    "codec": "camera",
                    "power": "wired",
                    "lastSeenMs": self.NOW - 60 * 60 * 1000,
                    "state": {"enabled": True},
                },
                now_ms=self.NOW,
            )
        )

    def test_a_sensor_is_never_offline_from_staleness(self):
        # Silent by design — days without a report is healthy.
        rec = {"codec": "sensor", "lastSeenMs": self.NOW - 3 * 24 * 60 * 60 * 1000}
        self.assertFalse(device_offline(rec, now_ms=self.NOW))


class QuietDeviceTests(unittest.TestCase):
    """A HomeBase and its cameras stay online while quiet, but not forever."""

    NOW = 1_800_000_000_000
    QUIET = NOW - 3 * 24 * 60 * 60 * 1000
    DAYS_AGO = NOW - 19 * 24 * 60 * 60 * 1000

    def attached_camera(self, power: str, last_seen: int, **facts: object) -> dict:
        return {
            "sn": "T8140",
            "stationSn": "T8010",
            "codec": "camera",
            "power": power,
            "lastSeenMs": last_seen,
            **facts,
        }

    def test_an_idle_homebase_is_not_offline(self):
        record = {"sn": "T8010", "codec": "station", "lastSeenMs": self.QUIET}
        self.assertFalse(device_offline(record, self.NOW))

    def test_a_homebase_that_is_down_goes_stale(self):
        record = {"sn": "T8010", "codec": "station", "lastSeenMs": self.DAYS_AGO}
        self.assertTrue(device_offline(record, self.NOW))

    def test_a_live_homebase_is_not_offline_however_old_last_seen_is(self):
        record = {
            "sn": "T8010",
            "codec": "station",
            "p2pReachable": True,
            "lastSeenMs": self.DAYS_AGO,
        }
        self.assertFalse(device_offline(record, self.NOW))

    def test_a_quiet_attached_camera_is_not_offline(self):
        for power in ("battery", "wired"):
            with self.subTest(power=power):
                record = self.attached_camera(power, self.QUIET)
                self.assertFalse(device_offline(record, self.NOW))

    def test_an_attached_camera_on_a_live_homebase_is_not_offline(self):
        # Bridge #180: the station's live session counts as the camera's transport.
        for power in ("battery", "wired"):
            with self.subTest(power=power):
                record = self.attached_camera(power, self.DAYS_AGO, p2pReachable=True)
                self.assertFalse(device_offline(record, self.NOW))

    def test_an_attached_camera_on_a_homebase_that_is_down_goes_stale(self):
        for power in ("battery", "wired"):
            with self.subTest(power=power):
                record = self.attached_camera(power, self.DAYS_AGO)
                self.assertTrue(device_offline(record, self.NOW))

    def test_an_attached_sensor_is_never_offline_from_staleness(self):
        record = {
            "sn": "T8900",
            "stationSn": "T8010",
            "codec": "sensor",
            "lastSeenMs": self.DAYS_AGO,
        }
        self.assertFalse(device_offline(record, self.NOW))

    def test_explicit_availability_still_wins_for_a_homebase(self):
        record = {
            "sn": "T8010",
            "codec": "station",
            "availability": "unavailable",
            "lastSeenMs": self.NOW,
        }
        self.assertTrue(device_offline(record, self.NOW))

    def test_a_standalone_camera_naming_itself_still_goes_stale(self):
        # #133: powered off, with a cloud flag that still says online.
        record = {
            "sn": "T8151",
            "stationSn": "T8151",
            "codec": "camera",
            "power": "battery",
            "lastSeenMs": self.DAYS_AGO,
            "state": {"deviceStatus": True},
        }
        self.assertTrue(device_offline(record, self.NOW))

    def test_a_dead_mains_camera_still_goes_stale(self):
        record = {
            "sn": "T8400",
            "stationSn": "T8400",
            "codec": "camera",
            "power": "wired",
            "lastSeenMs": self.DAYS_AGO,
        }
        self.assertTrue(device_offline(record, self.NOW))


class AvailabilityTests(unittest.TestCase):
    """A device's entities go unavailable while the cloud reports it offline."""

    def test_device_entity_follows_device_status(self):
        online = EufyStreamingBinarySensor(coordinator(device_status=True), SN)
        offline = EufyStreamingBinarySensor(coordinator(device_status=False), SN)
        self.assertTrue(online.available)
        self.assertFalse(offline.available)

    def test_device_without_status_stays_available(self):
        c = coordinator(with_status=False)
        self.assertTrue(EufyStreamingBinarySensor(c, SN).available)
        self.assertTrue(EufyStreamingBinarySensor(c, INDOOR_SN).available)

    def test_bridge_down_still_wins(self):
        c = coordinator(device_status=True)
        c.last_update_success = False
        self.assertFalse(EufyStreamingBinarySensor(c, SN).available)


class OnlineSensorTests(unittest.TestCase):
    """The Online sensor shows the state and stays available while offline."""

    def test_reports_status_and_stays_available(self):
        on = EufyOnlineBinarySensor(coordinator(device_status=True), SN)
        off = EufyOnlineBinarySensor(coordinator(device_status=False), SN)
        self.assertTrue(on.is_on)
        self.assertFalse(off.is_on)
        self.assertTrue(off.available)

    def test_unknown_until_reported(self):
        sensor = EufyOnlineBinarySensor(coordinator(device_status=None), SN)
        self.assertIsNone(sensor.is_on)

    def test_reachable_overrides_false_devicestatus(self):
        # #213: a standalone camera with p2pReachable True but deviceStatus False and a
        # stale lastSeenMs. Its other entities are available, so the Online/Connectivity
        # sensor must agree (on), not echo the ambiguous param 1131 (off).
        c = coordinator(device_status=False)
        c.data[SN]["p2pReachable"] = True
        c.data[SN]["lastSeenMs"] = 1
        self.assertTrue(EufyOnlineBinarySensor(c, SN).is_on)

    def test_unique_id(self):
        self.assertEqual(
            EufyOnlineBinarySensor(coordinator(), SN).unique_id, f"{SN}_online"
        )

    @staticmethod
    def _online_sns(coord: Mock) -> list[str]:
        entry = Mock()
        entry.runtime_data.coordinator = coord
        entry.runtime_data.properties = {}
        added: list = []
        asyncio.run(async_setup_entry(Mock(), entry, added.extend))
        return [e._sn for e in added if isinstance(e, EufyOnlineBinarySensor)]

    def test_created_for_every_camera(self):
        # eufy-sdk 0.6.0 reads param 1131 into `enabled`, so a camera no longer
        # publishes `deviceStatus` (#217, #222). The sensor reads liveness facts, so
        # every camera gets one, with or without the legacy flag.
        self.assertEqual(
            self._online_sns(coordinator(with_status=False)), [SN, INDOOR_SN]
        )
        self.assertEqual(
            self._online_sns(coordinator(device_status=True)), [SN, INDOOR_SN]
        )

    def test_non_camera_created_only_when_reporting_status(self):
        coord = coordinator(with_status=False)
        coord.data["T8910P0000000001"] = {
            "sn": "T8910P0000000001",
            "codec": "sensor",
            "capabilities": ["motion"],
            "state": {"deviceStatus": True},
        }
        coord.data["T8900P0000000001"] = {
            "sn": "T8900P0000000001",
            "codec": "sensor",
            "capabilities": ["contact"],
            "state": {"contact": False},
        }
        self.assertEqual(self._online_sns(coord), [SN, INDOOR_SN, "T8910P0000000001"])


if __name__ == "__main__":
    unittest.main()
