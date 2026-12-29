# ruff: noqa: ANN201, D100, D102, INP001, PT009

import unittest

from custom_components.eufy_sdk.entity import can_calibrate, can_talk


class CanCalibrateTest(unittest.TestCase):
    """`ptz` listing `calibrate` decides; `canCalibrate` only without `actions`."""

    def test_actions_decide_over_the_flag(self):
        self.assertTrue(
            can_calibrate({"actions": {"ptz": ["calibrate"]}, "canCalibrate": False})
        )
        self.assertFalse(
            can_calibrate({"actions": {"ptz": ["zoom"]}, "canCalibrate": True})
        )
        self.assertFalse(can_calibrate({"actions": {}, "canCalibrate": True}))

    def test_flag_decides_without_actions(self):
        self.assertTrue(can_calibrate({"canCalibrate": True}))
        self.assertFalse(can_calibrate({"canCalibrate": False}))
        self.assertFalse(can_calibrate({}))
        self.assertFalse(can_calibrate(None))


class CanTalkTest(unittest.TestCase):
    """`camera` listing `talkback` decides; `canTalk` only without `actions`."""

    def test_actions_decide_over_the_flag(self):
        self.assertTrue(
            can_talk({"actions": {"camera": ["talkback"]}, "canTalk": False})
        )
        self.assertFalse(can_talk({"actions": {"camera": []}, "canTalk": True}))
        self.assertFalse(can_talk({"actions": {"ptz": ["talkback"]}, "canTalk": True}))

    def test_flag_decides_without_actions(self):
        self.assertTrue(can_talk({"canTalk": True}))
        self.assertFalse(can_talk({"canTalk": False}))
        self.assertFalse(can_talk({}))
        self.assertFalse(can_talk(None))


if __name__ == "__main__":
    unittest.main()
