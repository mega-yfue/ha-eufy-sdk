# ruff: noqa: INP001, PT009
"""Test Home Assistant state classes for bridge-provided numeric properties."""

import unittest
from unittest.mock import Mock

from homeassistant.components.sensor import SensorStateClass

from custom_components.eufy_sdk.sensor import EufySdkPropertySensor


class UnitlessMeasurementTests(unittest.TestCase):
    """Check that only explicit measurements receive a state class."""

    def test_unitless_measurement_gets_state_class(self) -> None:
        """Expose a measurement without treating every numeric code as statistics."""
        sn = "FIXTURE"
        coordinator = Mock(data={sn: {"state": {"value": 12}}})
        spec = {"name": "value", "type": "number"}
        measurement = EufySdkPropertySensor(
            coordinator, sn, {**spec, "kind": "measurement"}
        )
        code = EufySdkPropertySensor(coordinator, sn, spec)

        self.assertEqual(measurement.state_class, SensorStateClass.MEASUREMENT)
        self.assertIsNone(measurement.native_unit_of_measurement)
        self.assertEqual(measurement.native_value, 12)
        self.assertIsNone(code.state_class)
