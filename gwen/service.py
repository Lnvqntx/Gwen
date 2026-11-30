from dataclasses import dataclass


@dataclass
class BatteryAlert:
    threshold: int
    cooldown: int = 6 * 60 * 60
    alerted: bool = False
    last_sent: float = float("-inf")

    def due(self, percent, state, now):
        if percent is None:
            return False
        if percent >= self.threshold or state != "discharging":
            self.alerted = False
            return False
        return not self.alerted and now - self.last_sent >= self.cooldown

    def sent(self, now):
        self.alerted = True
        self.last_sent = now
