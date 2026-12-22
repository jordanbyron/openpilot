import time
from openpilot.cereal import messaging


class SelfdriveWatchdog:
  """Remember the last trusted engagement even if invalid packets keep arriving."""

  def __init__(self):
    self.engaged = False
    self.lost_since: float | None = None

  def update(self, sm: messaging.SubMaster):
    if sm.alive["selfdriveState"] and sm.valid["selfdriveState"]:
      ss = sm["selfdriveState"]
      self.engaged = ss.enabled or ss.alwaysOnLateral
      self.lost_since = None
    elif self.lost_since is None and sm.seen["selfdriveState"]:
      self.lost_since = time.monotonic()

  @property
  def takeover(self) -> bool:
    # Warn on the same liveness failure that stops controlsd, without waiting
    # for the generic five-second device reboot prompt.
    return self.engaged and self.lost_since is not None and time.monotonic() - self.lost_since < 10.

  @property
  def reboot(self) -> bool:
    return self.lost_since is not None and time.monotonic() - self.lost_since >= 5.
