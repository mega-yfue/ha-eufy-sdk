# ruff: noqa: ANN201, D100, D101, D102, INP001, PT009, SLF001
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock, patch

from custom_components.eufy_sdk import event
from custom_components.eufy_sdk.api import EufySdkApiClient, EufySdkApiClientError

CAM = "T8P10EXAMPLE0001"
START = datetime(2026, 1, 3, 10, 11, 0, tzinfo=UTC)


def _record(record_id: str, second: int, name: str | None = "Example") -> dict:
    """Return a recording that started `second` s after START, in station time."""
    at = START + timedelta(hours=1, seconds=second)
    record = {
        "recordId": record_id,
        "startTime": at.strftime("%Y-%m-%d %H:%M:%S"),
        "timeZone": "+0100",
    }
    return {**record, "personName": name} if name else record


class RecordedPersonTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        clock = patch.object(event.dt_util, "utcnow", side_effect=lambda: self.now)
        self.now = START
        clock.start()
        self.addCleanup(clock.stop)
        coordinator = Mock()
        coordinator.data = {
            "hub": {"model": "T8N00"},
            CAM: {"stationSn": "hub", "personHistory": True},
            "off": {"stationSn": "hub", "personHistory": False},
            "old-bridge": {"stationSn": "hub"},
        }
        coordinator.config_entry.runtime_data.coordinator = coordinator
        added = []
        await event.async_setup_entry(Mock(), coordinator.config_entry, added.extend)
        (self.entity,) = added
        self.fired = []
        self.entity._trigger_event = lambda _type, attrs: self.fired.append(attrs)
        self.entity.async_write_ha_state = Mock()
        self.read = self.entity.client.person_history = AsyncMock()

    async def _poll(self, second: int, *records: dict) -> list[str]:
        """Poll `second` s after START; return the ids of the recordings reported."""
        self.now = START + timedelta(seconds=second)
        self.read.return_value = list(records)
        self.fired.clear()
        await self.entity.async_update()
        return [attrs["record_id"] for attrs in self.fired]

    def test_is_an_opt_in_polled_entity(self):
        self.assertEqual(self.entity.unique_id, f"{CAM}_recorded_person")
        self.assertFalse(self.entity.entity_registry_enabled_default)
        self.assertTrue(self.entity.should_poll)

    async def test_reports_a_recording_once_with_its_utc_time(self):
        self.assertEqual(await self._poll(30, _record("7", 10)), ["7"])
        self.assertEqual(
            self.fired,
            [
                {
                    "record_id": "7",
                    "person_name": "Example",
                    "recorded_at": "2026-01-03T10:11:10+00:00",
                }
            ],
        )
        self.read.assert_awaited_with(CAM)
        self.assertEqual(await self._poll(60, _record("7", 10)), [])

    async def test_reports_every_new_recording_oldest_first(self):
        records = (_record("9", 25), _record("10", 20))
        self.assertEqual(await self._poll(30, *records), ["10", "9"])
        self.assertEqual(self.entity.async_write_ha_state.call_count, 2)

    async def test_waits_for_a_late_name(self):
        self.assertEqual(await self._poll(30, _record("7", 10, name=None)), [])
        self.assertEqual(await self._poll(60, _record("7", 10)), ["7"])

    async def test_never_replays_past_recordings(self):
        self.assertEqual(await self._poll(30, _record("1", -1)), [])
        self.assertEqual(await self._poll(200, _record("2", 109)), [])
        self.assertEqual(await self._poll(200, _record("3", 110)), ["3"])

    async def test_a_failed_read_loses_no_recent_recording_and_repeats_none(self):
        self.assertEqual(await self._poll(30, _record("7", 10)), ["7"])
        for error in (EufySdkApiClientError("x"), TimeoutError(), OSError()):
            self.read.side_effect = error
            self.assertEqual(await self._poll(60), [])
        self.read.side_effect = None
        records = (_record("7", 10), _record("8", 50))
        self.assertEqual(await self._poll(90, *records), ["8"])

    async def test_a_station_clock_running_ahead_only_delays(self):
        self.assertEqual(await self._poll(30, _record("7", 40)), [])
        self.assertEqual(await self._poll(60, _record("7", 40)), ["7"])

    async def test_a_station_clock_far_ahead_is_logged_once_and_never_fires_late(self):
        with self.assertLogs(event.LOGGER, "WARNING") as logs:
            self.assertEqual(await self._poll(0, _record("7", 121)), [])
            self.assertEqual(await self._poll(30, _record("8", 3600)), [])
        self.assertEqual(len(logs.output), 1)
        self.assertEqual(await self._poll(130, _record("7", 121)), [])

    async def test_ignores_a_recording_without_a_usable_time(self):
        for change in ({"timeZone": None}, {"startTime": None}, {"startTime": "x"}):
            self.assertEqual(await self._poll(30, {**_record("7", 10), **change}), [])

    async def test_client_returns_the_records(self):
        client = Mock(rpc=AsyncMock(return_value={"records": [_record("7", 10)]}))
        records = await EufySdkApiClient.person_history(client, CAM)
        self.assertEqual(records, [_record("7", 10)])
        client.rpc.assert_awaited_once_with("device.personHistory", sn=CAM)
