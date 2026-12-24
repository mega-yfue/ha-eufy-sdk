# ruff: noqa: INP001, PT009
"""Test how a storage size from the bridge is presented in Home Assistant."""

import unittest
from unittest.mock import Mock

from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass

from custom_components.eufy_sdk.sensor import EufySdkPropertySensor


def _sensor(spec: dict) -> EufySdkPropertySensor:
    sn = "FIXTURE"
    coordinator = Mock(data={sn: {"state": {spec["name"]: 953869}}})
    return EufySdkPropertySensor(coordinator, sn, {"type": "number", **spec})


class DataSizeSensorTests(unittest.TestCase):
    """Check that a size gets a convertible unit and long-term statistics."""

    def test_size_is_shown_in_gigabytes_of_the_same_base(self) -> None:
        """Keep the bridge's unit as native and suggest GB for MB, GiB for MiB."""
        for unit, shown in (("MB", "GB"), ("MiB", "GiB")):
            with self.subTest(unit=unit):
                sensor = _sensor({"name": "size", "unit": unit, "kind": "megabytes"})
                self.assertEqual(sensor.device_class, SensorDeviceClass.DATA_SIZE)
                self.assertEqual(sensor.state_class, SensorStateClass.MEASUREMENT)
                self.assertEqual(sensor.native_unit_of_measurement, unit)
                self.assertEqual(sensor.suggested_unit_of_measurement, shown)
                self.assertEqual(sensor.native_value, 953869)


if __name__ == "__main__":
    unittest.main()
