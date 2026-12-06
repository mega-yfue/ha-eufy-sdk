# ruff: noqa: ANN201, D100, D101, D102, INP001, PT009

import unittest
from typing import Any
from unittest.mock import AsyncMock, Mock

from custom_components.eufy_sdk.api import EufySdkApiClient, add_missing_capabilities


class AddMissingCapabilitiesTests(unittest.TestCase):
    def test_t8530_gains_doorbell(self):
        device = {"sn": "T8530X", "model": "T8530", "capabilities": ["camera", "lock"]}
        add_missing_capabilities(device)
        self.assertEqual(device["capabilities"], ["camera", "lock", "doorbell"])

    def test_repeat_poll_adds_it_once(self):
        device = {"sn": "T8530X", "model": "T8530", "capabilities": ["lock"]}
        add_missing_capabilities(device)
        add_missing_capabilities(device)
        self.assertEqual(device["capabilities"].count("doorbell"), 1)

    def test_other_models_untouched(self):
        device = {"sn": "T8122X", "model": "T8122", "capabilities": ["camera"]}
        add_missing_capabilities(device)
        self.assertEqual(device["capabilities"], ["camera"])

    def test_missing_fields_tolerated(self):
        self.assertEqual(add_missing_capabilities({"sn": "x"}), {"sn": "x"})
        device = {"sn": "y", "model": "T8530"}
        add_missing_capabilities(device)
        self.assertEqual(device["capabilities"], ["doorbell"])


class ListDevicesCapabilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_list_devices_reports_t8530_doorbell(self):
        client = EufySdkApiClient("example.invalid", 3000, Mock())

        async def rpc(cmd: str, **_kwargs: Any) -> dict:
            self.assertEqual(cmd, "devices.list")
            return {
                "devices": [
                    {"sn": "T8530X", "model": "T8530", "capabilities": ["lock"]},
                    {"sn": "T8122X", "model": "T8122", "capabilities": ["camera"]},
                ]
            }

        client.rpc = AsyncMock(side_effect=rpc)
        devices = {d["sn"]: d for d in await client.list_devices()}
        self.assertIn("doorbell", devices["T8530X"]["capabilities"])
        self.assertNotIn("doorbell", devices["T8122X"]["capabilities"])


if __name__ == "__main__":
    unittest.main()
