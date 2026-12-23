from openpilot.cereal import log
from openpilot.selfdrive.selfdrived.events import Events, ET
from openpilot.common.realtime import DT_CTRL

State = log.SelfdriveState.OpenpilotState

SOFT_DISABLE_TIME = 3  # seconds
ACTIVE_STATES = (State.enabled, State.softDisabling, State.overriding)
ENABLED_STATES = (State.preEnabled, *ACTIVE_STATES)

class StateMachine:
  def __init__(self):
    self.current_alert_types = [ET.PERMANENT]
    self.state = State.disabled
    self.soft_disable_timer = 0
    self.always_on_lateral = False
    self.lateral_requested = False
    self.lateral_lockout = False

  def update(self, events: Events, always_on_lateral: bool = False, *, lateral_active: bool = False, lateral_allowed: bool = False,
             steering_fault: bool = False, main_off_seen: bool = False):
    was_steering = self.always_on_lateral or self.state in ACTIVE_STATES
    was_soft_disabling = self.state == State.softDisabling or (self.always_on_lateral and self.soft_disable_timer > 0)
    # AOL isn't steering a stopped car, so parking has nothing to hand back and no reason to warn. A countdown already
    # running, or cruise that was still engaged, does.
    parking = events.parking() and self.state == State.disabled and not was_soft_disabling
    # decrement the soft disable timer at every step, as it's reset on
    # entrance in SOFT_DISABLING state
    self.soft_disable_timer = max(0, self.soft_disable_timer - 1)
    countdown_expired = was_soft_disabling and self.soft_disable_timer == 0

    self.current_alert_types = [ET.PERMANENT]
    # Lockout blocks entry, including resuming after a pause. Preserve assistance
    # already in use while the driver responds to the monitoring alerts.
    if log.OnroadEvent.EventName.tooDistracted in events.names:
      always_on_lateral &= self.always_on_lateral and lateral_active
    lost_lateral = self.always_on_lateral and not always_on_lateral

    # ENABLED, SOFT DISABLING, PRE ENABLING, OVERRIDING
    if self.state != State.disabled:
      # user and immediate disable always have priority in a non-disabled state
      if events.contains(ET.IMMEDIATE_DISABLE):
        self.state = State.disabled
        self.current_alert_types.append(ET.IMMEDIATE_DISABLE)

      elif events.contains(ET.USER_DISABLE):
        self.state = State.disabled
        self.current_alert_types.append(ET.USER_DISABLE)

      else:
        # ENABLED
        if self.state == State.enabled:
          if events.contains(ET.SOFT_DISABLE):
            self.state = State.softDisabling
            self.soft_disable_timer = int(SOFT_DISABLE_TIME / DT_CTRL)
            self.current_alert_types.append(ET.SOFT_DISABLE)

          elif events.contains(ET.OVERRIDE_LATERAL) or events.contains(ET.OVERRIDE_LONGITUDINAL):
            self.state = State.overriding
            self.current_alert_types += [ET.OVERRIDE_LATERAL, ET.OVERRIDE_LONGITUDINAL]

        # SOFT DISABLING
        elif self.state == State.softDisabling:
          if not events.contains(ET.SOFT_DISABLE):
            # no more soft disabling condition, so go back to ENABLED
            self.soft_disable_timer = 0
            self.state = State.enabled

          elif self.soft_disable_timer > 0:
            self.current_alert_types.append(ET.SOFT_DISABLE)

          elif self.soft_disable_timer <= 0:
            self.state = State.disabled

        # PRE ENABLING
        elif self.state == State.preEnabled:
          if not events.contains(ET.PRE_ENABLE):
            self.state = State.enabled
          else:
            self.current_alert_types.append(ET.PRE_ENABLE)

        # OVERRIDING
        elif self.state == State.overriding:
          if events.contains(ET.SOFT_DISABLE):
            self.state = State.softDisabling
            self.soft_disable_timer = int(SOFT_DISABLE_TIME / DT_CTRL)
            self.current_alert_types.append(ET.SOFT_DISABLE)
          elif not (events.contains(ET.OVERRIDE_LATERAL) or events.contains(ET.OVERRIDE_LONGITUDINAL)):
            self.state = State.enabled
          else:
            self.current_alert_types += [ET.OVERRIDE_LATERAL, ET.OVERRIDE_LONGITUDINAL]

    # DISABLED
    elif self.state == State.disabled:
      # Losing steering needs the same takeover alert even if cruise was never engaged.
      if lost_lateral and events.disables_always_on_lateral():
        self.current_alert_types.append(ET.IMMEDIATE_DISABLE)
      elif events.contains(ET.ENABLE):
        if events.contains(ET.NO_ENTRY):
          self.current_alert_types.append(ET.NO_ENTRY)

        else:
          if events.contains(ET.PRE_ENABLE):
            self.state = State.preEnabled
          elif events.contains(ET.OVERRIDE_LATERAL) or events.contains(ET.OVERRIDE_LONGITUDINAL):
            self.state = State.overriding
          else:
            self.state = State.enabled
          self.current_alert_types.append(ET.ENABLE)

    # Check if openpilot is engaged and actuators are enabled
    enabled = self.state in ENABLED_STATES
    active = self.state in ACTIVE_STATES
    # Steering-only operation must never enter an enabled cruise state to run its
    # takeover countdown. Continue an existing countdown if cruise was canceled.
    if not enabled and (self.always_on_lateral or always_on_lateral):
      if parking:
        always_on_lateral = False
      elif events.contains(ET.SOFT_DISABLE):
        if self.always_on_lateral:
          if events.requires_lateral_takeover():
            self.soft_disable_timer = 0
            countdown_expired = True
          elif not was_soft_disabling:
            self.soft_disable_timer = int(SOFT_DISABLE_TIME / DT_CTRL)
          self.current_alert_types.append(ET.SOFT_DISABLE)
        # No arming or re-arming during a fault, including after the timer expires.
        always_on_lateral = always_on_lateral and self.always_on_lateral and self.soft_disable_timer > 0
      else:
        self.soft_disable_timer = 0

    # After a fault ends steering, AOL stays off until the driver switches main off and on. Seeing main off is enough
    # to unlock, since AOL cannot be requested again until main is on. A fault in the same cycle still locks.
    if main_off_seen:
      self.lateral_lockout = False
    if (was_steering and (steering_fault or events.disables_always_on_lateral())) or \
       (countdown_expired and events.soft_disable_is_a_fault()):
      self.lateral_lockout = True
    always_on_lateral = always_on_lateral and not self.lateral_lockout

    # Request the heartbeat before starting the torque ramp. Only a subsequent
    # panda health packet can confirm that RX and heartbeat checks passed.
    self.lateral_requested = always_on_lateral
    self.always_on_lateral = always_on_lateral and lateral_allowed
    if active or self.always_on_lateral:
      self.current_alert_types.append(ET.WARNING)
    return enabled, active

