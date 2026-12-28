# ruff: noqa: ANN201, D100, D101, D102, INP001, PT009, SLF001
import asyncio
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock, patch

from custom_components.eufy_sdk import event

CAM = "T8P10EXAMPLE0001"
NOW = datetime(2026, 1, 3, 10, 11, 40, tzinfo=UTC)


class HistoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        coordinator = Mock()
        coordinator.data = {
            "hub": {"name": "NVR", "model": "T8N00", "category": "station"},
            CAM: {
                "name": "PoE Cam E41",
                "model": "T8P10",
                "personHistory": True,
                "category": "camera",
                "stationSn": "hub",
                "capabilities": ["person_detection"],
            },
            "other": {"model": "T8E00", "stationSn": "other-hub"},
        }
        for key, capability in (("absent", None), ("off", False), ("string", "true")):
            dev = {**coordinator.data[CAM], "model": "T8E00"}
            dev.pop("personHistory")
            if capability is not None:
                dev["personHistory"] = capability
            coordinator.data[key] = dev
        added = []
        coordinator.config_entry.runtime_data.coordinator = coordinator
        await event.async_setup_entry(Mock(), coordinator.config_entry, added.extend)
        matches = [e for e in added if e.unique_id == f"{CAM}_recorded_person"]
        self.assertEqual(len(matches), 1)
        self.assertEqual(
            [e for e in added if isinstance(e, event.EufySdkRecordedPersonEvent)],
            matches,
        )
        self.entity = matches[0]
        self.entity.async_write_ha_state = Mock()
        self.entity._trigger_event = Mock()
        self.read = AsyncMock()
        self.entity.client.person_history = self.read

    async def test_late_name_timeout_and_stale_records(self):
        row = {
            "recordId": "42",
            "startTime": "2026-01-03 11:11:33",
            "timeZone": "+0100",
        }
        named = {**row, "personName": "Example"}
        self.read.side_effect = [
            (1, []),
            (1, [row]),
            (
                1,
                [
                    named,
                    {**named, "startTime": "2026-01-03 10:11:33"},
                    {**named, "recordId": "43", "timeZone": None},
                ],
            ),
            TimeoutError(),
            (1, [{**named, "recordId": "45"}]),
        ]
        with patch.object(event.dt_util, "utcnow", return_value=NOW):
            for _ in range(5):
                await self.entity._poll(NOW)
        self.entity._trigger_event.assert_called_once()

    async def test_move_during_read_and_overlapping_ticks(self):
        gate = asyncio.Event()
        started = asyncio.Event()

        async def read(_sn: str) -> tuple[int, list[dict]]:
            started.set()
            await gate.wait()
            return 1, [
                {
                    "recordId": "1",
                    "startTime": "2026-01-03 11:11:30",
                    "timeZone": "+0100",
                    "personName": "Example",
                }
            ]

        self.read.return_value = (1, [])
        with patch.object(event.dt_util, "utcnow", return_value=NOW):
            await self.entity._poll(NOW)
            self.read.side_effect = read
            task = asyncio.create_task(self.entity._poll(NOW))
            await started.wait()
            await self.entity._poll(NOW)
            self.entity.device["stationSn"] = "other"
            gate.set()
            await task
        self.assertEqual(self.read.call_count, 2)
        self.entity._trigger_event.assert_not_called()

    async def test_future_record_fires_once_when_clock_catches_up(self):
        record = {
            "recordId": "17",
            "startTime": "2026-01-03 11:11:50",
            "timeZone": "+0100",
            "personName": "Example",
        }
        self.read.side_effect = [(1, []), *((1, [record]) for _ in range(3))]
        later = NOW + timedelta(seconds=30)
        with patch.object(
            event.dt_util, "utcnow", side_effect=[NOW, NOW, later, later]
        ):
            await self.entity._poll(NOW)
            await self.entity._poll(NOW)
            self.entity._trigger_event.assert_not_called()
            await self.entity._poll(later)
            await self.entity._poll(later)
        self.entity._trigger_event.assert_called_once()

    async def test_history_is_not_a_live_push(self):
        row = {
            "recordId": "17",
            "startTime": "2026-01-03 11:11:35",
            "timeZone": "+0100",
            "personName": "Example",
        }
        later = {**row, "recordId": "18", "startTime": "2026-01-03 11:11:36"}
        self.read.side_effect = [
            (1, [row]),
            (1, [row, later]),
            (1, [later]),
            (2, [{**later, "recordId": "19"}]),
        ]
        with patch.object(event.dt_util, "utcnow", return_value=NOW):
            await self.entity._poll(NOW)
            self.entity._trigger_event.assert_not_called()
            for _ in range(3):
                await self.entity._poll(NOW)
        self.read.assert_called_with(CAM)
        self.entity._trigger_event.assert_called_once_with(
            "recognized",
            {
                "record_id": "18",
                "person_name": "Example",
                "recorded_at": "2026-01-03T10:11:36+00:00",
            },
        )
