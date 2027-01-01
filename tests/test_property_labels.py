# ruff: noqa: INP001, PT009
"""Property entity names: the camelCase name spelled out, or a clearer one."""

import unittest

from custom_components.eufy_sdk.entity import label_for


class PropertyLabelTest(unittest.TestCase):
    """How a property entity is named."""

    def test_chime_settings_are_named_after_the_chime(self) -> None:
        """The doorbell's chime settings say so, instead of 'Dingdong'."""
        self.assertEqual(label_for("dingdongVolume"), "Chime volume")
        self.assertEqual(label_for("dingdongRingtone"), "Chime ringtone")

    def test_vacuum_parts_are_named_as_in_the_app(self) -> None:
        """The app's Dirty Water Reservoir is the basin, not the reservoir property."""
        for prop, label in {
            "scraperHours": "Brush Guard Hours",
            "staFilterTrayHours": "Filter Tray Hours",
            "staFilterTrayMaintenanceHours": "Filter Tray Maintenance Hours",
            "staCleanTrayMaintenanceHours": "Cleaning Tray Maintenance Hours",
            "robDirtyWaterBasinHours": "Dirty Water Reservoir Hours",
            "robDirtyWaterBasinMaintenanceHours": (
                "Dirty Water Reservoir Maintenance Hours"
            ),
            "dirtyWaterFilterHours": "Robot Sewage Tank Small Filter Hours",
            "dirtyWaterReservoirMaintenanceHours": (
                "Robot Sewage Tank Maintenance Hours"
            ),
            "dirtyWaterReservoirFilterMaintenanceHours": (
                "Robot Sewage Tank Small Filter Maintenance Hours"
            ),
        }.items():
            with self.subTest(prop=prop):
                self.assertEqual(label_for(prop), label)

    def test_other_properties_keep_their_spelled_out_name(self) -> None:
        """Any other property is named from its own name."""
        self.assertEqual(label_for("statusLed"), "Status Led")
        self.assertEqual(label_for("ringtoneVolume"), "Ringtone Volume")
