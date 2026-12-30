# ruff: noqa: ANN201, D100, D101, D102, INP001, PT009, SLF001
import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

from custom_components.eufy_sdk.api import (
    EufySdkApiClient,
    EufySdkApiClientCommunicationError,
)


class ReconnectTests(unittest.IsolatedAsyncioTestCase):
    async def test_restart_just_after_a_minute(self):
        recovered = Mock()
        client = EufySdkApiClient(
            "example.invalid", 3000, Mock(), on_reconnect=recovered
        )
        available_at = 64
        elapsed = 0

        async def wait(seconds: int) -> None:
            nonlocal elapsed
            elapsed += seconds

        async def connect() -> None:
            if elapsed < available_at:
                raise EufySdkApiClientCommunicationError
            client._ws = Mock(closed=False)

        with (
            patch.object(client, "connect", side_effect=connect),
            patch("asyncio.sleep", side_effect=wait),
        ):
            await client._reconnect()

        self.assertLessEqual(elapsed - available_at, 10)
        recovered.assert_called_once_with()

    async def test_long_outage_backs_off_and_close_cancels_the_sleep(self):
        recovered = Mock()
        client = EufySdkApiClient(
            "example.invalid", 3000, Mock(), on_reconnect=recovered
        )
        client.connect = AsyncMock(side_effect=EufySdkApiClientCommunicationError)
        limit = 20
        waits: list[int] = []
        reached = asyncio.Event()

        async def wait(seconds: int) -> None:
            waits.append(seconds)
            if len(waits) >= limit:
                reached.set()
                await asyncio.Future()

        with patch("asyncio.sleep", side_effect=wait):
            client._schedule_reconnect()
            task = client._reconnect_task
            self.assertIsNotNone(task)
            client._schedule_reconnect()
            self.assertIs(client._reconnect_task, task)
            await asyncio.wait_for(reached.wait(), timeout=1)
            await client.close()
            await asyncio.gather(task, return_exceptions=True)

        self.assertTrue(task.cancelled())
        self.assertEqual(waits[:4], [1, 2, 4, 8])
        self.assertEqual(waits[-3:], [60, 60, 60])
        recovered.assert_not_called()
