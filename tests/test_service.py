import unittest

from gwen.service import BatteryAlert


class BatteryAlertTests(unittest.TestCase):
    def test_only_alerts_below_threshold_while_discharging(self):
        alarm = BatteryAlert(15, cooldown=60)
        self.assertFalse(alarm.due(14, "charging", 0))
        self.assertFalse(alarm.due(15, "discharging", 0))
        self.assertTrue(alarm.due(14, "discharging", 0))
        alarm.sent(0)
        self.assertFalse(alarm.due(13, "discharging", 120))
        self.assertFalse(alarm.due(13, "charging", 30))
        self.assertFalse(alarm.due(13, "discharging", 59))
        self.assertTrue(alarm.due(13, "discharging", 60))
