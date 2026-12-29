# ruff: noqa: INP001, S101
"""Device classes of the property-driven binary sensors."""

from homeassistant.components.binary_sensor import BinarySensorDeviceClass

from custom_components.eufy_sdk.binary_sensor import _device_class


def test_water_sensor_reads_get_moisture_and_cold() -> None:
    """A water sensor's leak flag is moisture and its freeze alarm is cold."""
    assert _device_class("leakDetected") is BinarySensorDeviceClass.MOISTURE
    assert _device_class("lowTemperature") is BinarySensorDeviceClass.COLD


def test_existing_classes_are_unchanged() -> None:
    """The names matched before keep their classes."""
    assert _device_class("motionDetected") is BinarySensorDeviceClass.MOTION
    assert _device_class("charging") is BinarySensorDeviceClass.BATTERY_CHARGING
    assert _device_class("nightVision") is None
