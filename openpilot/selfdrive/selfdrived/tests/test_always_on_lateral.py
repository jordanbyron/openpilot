from unittest.mock import patch

from opendbc.car.subaru.interface import CarInterface
from opendbc.car.subaru.values import CAR
from opendbc.safety import ALTERNATIVE_EXPERIENCE
from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
from openpilot.selfdrive.selfdrived.state import StateMachine, State, SOFT_DISABLE_TIME
from openpilot.common.realtime import DT_CTRL
from openpilot.cereal import log
from openpilot.common.parameterized import parameterized
from openpilot.common.test import OpenpilotTestCase
from opendbc.car.structs import car
from openpilot.selfdrive.selfdrived.events import Events, ET
from openpilot.selfdrive.selfdrived.helpers import AlwaysOnLateralGate

EventName = log.OnroadEvent.EventName
GearShifter = car.CarState.GearShifter

# The raw gate checks vehicle eligibility. The state machine handles soft-disable timing.
SOFT_DISABLE_EVENTS = (EventName.cameraMalfunction, EventName.processNotRunning, EventName.selfdrivedLagging,
                       EventName.modeldLagging, EventName.excessiveActuation, EventName.steerTempUnavailable)
IMMEDIATE_DISABLE_EVENTS = (EventName.controlsMismatch, EventName.canError, EventName.steerUnavailable)
USER_DISABLE_AND_NO_ENTRY_ONLY_EVENTS = (EventName.pedalPressed, EventName.buttonEnable)


def make_CS(**kwargs):
  CS = car.CarState.new_message()
  CS.canValid = True
  CS.cruiseState.available = True
  CS.gearShifter = GearShifter.drive
  CS.vEgo = 20.0
  for k, v in kwargs.items():
    if "." in k:
      head, tail = k.split(".")
      setattr(getattr(CS, head), tail, v)
    else:
      setattr(CS, k, v)
  return CS


class TestAlwaysOnLateralGate(OpenpilotTestCase):
  def setup_method(self):
    self.gate = AlwaysOnLateralGate()
    self.events = Events()

  def _update(self, CS=None, cal_perc=100, pause_speed=0.0):
    CS = make_CS() if CS is None else CS
    return self.gate.update(CS, self.events, cal_perc, pause_speed)

  def test_allowed_when_armed_and_healthy(self):
    assert self._update()

  def test_allowed_immediately_no_cooldown(self):
    # FrogPilot has no warm-up: the first healthy frame arms it
    assert self._update()

  @parameterized.expand([
    ({"canValid": False},),
    ({"cruiseState.available": False},),
  ])
  def test_blocks_on_unavailable_car_state(self, kwargs):
    assert not self._update(make_CS(**kwargs))

  @parameterized.expand([GearShifter.unknown, GearShifter.park, GearShifter.neutral, GearShifter.reverse])
  def test_blocks_in_non_driving_gears(self, gear):
    assert not self._update(make_CS(gearShifter=gear))

  @parameterized.expand([GearShifter.drive, GearShifter.low])
  def test_allows_in_driving_gears(self, gear):
    assert self._update(make_CS(gearShifter=gear))

  def test_calibration_threshold_is_any_progress(self):
    # FrogPilot: calPerc >= 1, so it steers while still calibrating
    assert not self._update(cal_perc=0)
    assert self._update(cal_perc=1)
    assert self._update(cal_perc=100)

  def test_blocks_on_brake_below_pause_speed(self):
    assert not self._update(make_CS(brakePressed=True, vEgo=5.0), pause_speed=10.0)

  def test_allows_on_brake_above_pause_speed(self):
    assert self._update(make_CS(brakePressed=True, vEgo=15.0), pause_speed=10.0)

  def test_allows_on_brake_at_standstill(self):
    assert self._update(make_CS(brakePressed=True, standstill=True, vEgo=0.0), pause_speed=10.0)

  def test_default_pause_speed_never_pauses(self):
    assert self._update(make_CS(brakePressed=True, vEgo=0.1))

  @parameterized.expand(IMMEDIATE_DISABLE_EVENTS)
  def test_blocks_on_immediate_disable_events(self, event):
    self.events.add(event)
    assert not self._update()
    self.events.clear()
    assert self._update()

  def test_speed_too_low_is_excepted(self):
    self.events.add(EventName.speedTooLow)
    assert self._update()

  @parameterized.expand(SOFT_DISABLE_EVENTS + USER_DISABLE_AND_NO_ENTRY_ONLY_EVENTS)
  def test_vehicle_gate_leaves_soft_disables_to_state_machine(self, event):
    self.events.add(event)
    assert self._update()

  @parameterized.expand(["steerFaultTemporary", "steerFaultPermanent"])
  def test_steer_faults_block_lateral_status(self, fault):
    assert not self._update(make_CS(**{fault: True}))


class TestLateralSafety(OpenpilotTestCase):
  def setup_method(self):
    CP = CarInterface.get_non_essential_params(CAR.SUBARU_IMPREZA)
    CP.alternativeExperience = ALTERNATIVE_EXPERIENCE.ALWAYS_ON_LATERAL
    sd = SelfdriveD(CP)
    sd.initialized = True
    sd.sm.frame = 50  # inside the safety configuration grace period
    sd.sm.data["extrinsicsCalibration"] = log.ExtrinsicsCalibration.new_message(calPerc=100, calStatus="calibrated")
    sd.sm.data["pandaStates"] = [log.PandaState.new_message(safetyModel="subaru", aolAllowed=True, alternativeExperience=CP.alternativeExperience)]
    for service in sd.sm.services:
      sd.sm.alive[service] = sd.sm.valid[service] = sd.sm.freq_ok[service] = True
    self.sd = sd
    self.cs = make_CS()
    self.sample = patch.object(sd, "data_sample", return_value=self.cs)
    self.sample.start()
    self.addCleanup(self.sample.stop)

  def arm(self):
    sd = self.sd
    sd.step()
    assert not sd.state_machine.always_on_lateral
    for _ in range(2):
      sd.sm.logMonoTime["pandaStates"] = max(sd.sm.logMonoTime["pandaStates"], sd.lateral_request_time) + 1
      sd.step()

  def test_pause_cannot_reuse_old_permission(self):
    sd = self.sd
    self.arm()
    assert sd.state_machine.always_on_lateral
    sd.always_on_lateral_pause_speed = 10.
    self.cs.brakePressed = True
    self.cs.vEgo = 5.
    sd.step()
    assert not sd.state_machine.lateral_requested
    self.cs.brakePressed = False
    sd.step()
    assert not sd.state_machine.always_on_lateral
    sd.sm.logMonoTime["pandaStates"] = sd.lateral_request_time + 1
    sd.step()
    assert not sd.state_machine.always_on_lateral
    sd.sm["pandaStates"][0].aolAllowed = False
    sd.sm.logMonoTime["pandaStates"] += 1
    sd.step()
    assert not sd.state_machine.always_on_lateral
    assert EventName.controlsMismatch not in sd.events.names
    sd.sm["pandaStates"][0].aolAllowed = True
    sd.sm.logMonoTime["pandaStates"] += 1
    sd.step()
    assert sd.state_machine.always_on_lateral

  def test_panda_revokes_permission_during_steering(self):
    sd = self.sd
    self.arm()
    assert sd.state_machine.always_on_lateral
    sd.sm['pandaStates'][0].aolAllowed = False
    sd.step()
    assert not sd.state_machine.always_on_lateral
    assert not sd.state_machine.lateral_requested
    assert ET.IMMEDIATE_DISABLE in sd.state_machine.current_alert_types

  @parameterized.expand(["lockout", "alwaysOnLockout"])
  def test_lockout_allows_only_continuous_assistance(self, field):
    sd = self.sd
    dm = sd.sm['driverMonitoringState'].as_builder()
    sd.sm.data['driverMonitoringState'] = dm
    setattr(dm, field, True)
    sd.step()
    assert not sd.state_machine.lateral_requested
    setattr(dm, field, False)
    self.arm()
    assert sd.state_machine.always_on_lateral
    sd.sm.data['carControl'] = car.CarControl.new_message(latActive=True)
    setattr(dm, field, True)
    sd.step()
    assert sd.state_machine.always_on_lateral
    sd.sm['carControl'].latActive = False
    sd.step()
    assert not sd.state_machine.lateral_requested
    sd.sm['carControl'].latActive = True
    sd.step()
    assert not sd.state_machine.always_on_lateral

  def test_panda_must_confirm_configuration_before_steering(self):
    sd = self.sd

    def step(*, missing=False, **changes):
      values = {"safetyModel": "subaru", "aolAllowed": True, "safetyParam": 0, "alternativeExperience": sd.CP.alternativeExperience}
      sd.sm.data["pandaStates"] = [] if missing else [log.PandaState.new_message(**(values | changes))]
      if not changes and not missing and sd.sm.alive["pandaStates"]:
        self.arm()
      else:
        sd.step()
      return sd.state_machine.always_on_lateral

    assert not step(aolAllowed=False)
    assert sd.state_machine.lateral_requested
    assert not step(missing=True)
    assert not step(safetyModel="noOutput")
    assert not step(safetyModel="elm327")
    assert not step(safetyParam=8)
    assert not step(alternativeExperience=0)
    assert EventName.controlsMismatch not in sd.events.names
    assert not step(safetyRxChecksInvalid=True)
    assert step()
    assert not sd.enabled
    assert not step(alternativeExperience=0)
    assert EventName.controlsMismatch in sd.events.names
    assert ET.IMMEDIATE_DISABLE in sd.state_machine.current_alert_types
    assert step()
    sd.sm.alive["pandaStates"] = False
    assert not step()

  @parameterized.expand([False, True])
  def test_frequency_dip_recovers_without_mismatch(self, cruise):
    sd = self.sd
    self.cs.cruiseState.enabled = cruise
    sd.enabled = sd.active = cruise
    sd.state_machine.state = State.enabled if cruise else State.disabled
    self.arm()
    assert sd.state_machine.always_on_lateral
    sd.sm.freq_ok["pandaStates"] = False
    sd.step()
    assert EventName.controlsMismatch not in sd.events.names
    assert EventName.commIssueAvgFreq in sd.events.names
    assert sd.state_machine.state == (State.softDisabling if cruise else State.disabled)
    assert sd.enabled == cruise
    assert sd.state_machine.always_on_lateral
    assert ET.SOFT_DISABLE in sd.state_machine.current_alert_types
    sd.sm.freq_ok["pandaStates"] = True
    sd.step()
    assert sd.state_machine.state == (State.enabled if cruise else State.disabled)
    assert sd.state_machine.soft_disable_timer == 0
    assert sd.state_machine.always_on_lateral
    assert ET.SOFT_DISABLE not in sd.state_machine.current_alert_types

  def test_frequency_check_respects_model_settling(self):
    sd = self.sd
    self.arm()
    sd.big_model_ready_t = float("inf")
    sd.sm.freq_ok["pandaStates"] = False
    sd.step()
    assert sd.state_machine.always_on_lateral
    assert EventName.controlsMismatch not in sd.events.names
    assert EventName.commIssueAvgFreq not in sd.events.names

  @parameterized.expand(["alive", "valid"])
  def test_model_loss_during_settling(self, check):
    sd = self.sd
    self.arm()
    assert sd.state_machine.always_on_lateral
    sd.big_model_ready_t = float("inf")
    getattr(sd.sm, check)["modelV2"] = False
    sd.step()
    assert not sd.state_machine.always_on_lateral
    assert ET.SOFT_DISABLE in sd.state_machine.current_alert_types

  def test_steering_fault_stops_and_alerts_even_after_override(self):
    sd = self.sd
    self.arm()
    assert sd.state_machine.always_on_lateral
    self.cs.steeringPressed = self.cs.steerFaultTemporary = True
    sd.step()
    assert not sd.state_machine.always_on_lateral
    assert EventName.steerTempUnavailable in sd.events.names
    assert ET.SOFT_DISABLE in sd.state_machine.current_alert_types


class TestLateralFaults(OpenpilotTestCase):
  @parameterized.expand([EventName.excessiveActuation, EventName.processNotRunning, EventName.espActive,
                         EventName.commIssue, EventName.cameraMalfunction, EventName.calibrationInvalid])
  def test_unsafe_to_continue(self, event):
    machine, events = StateMachine(), Events()
    machine.update(events, True, lateral_allowed=True)
    events.add(event)
    assert machine.update(events, True, lateral_allowed=True) == (False, False)
    assert not machine.always_on_lateral
    alerts = events.create_alerts([ET.SOFT_DISABLE], [None, None, None, False, machine.soft_disable_timer, None])
    assert ET.SOFT_DISABLE in machine.current_alert_types
    assert alerts[0].audible_alert == log.SelfdriveState.AudibleAlert.warningImmediateSystem
    machine.update(events, True, lateral_allowed=True)
    assert not machine.always_on_lateral

  @parameterized.expand([False, True])
  def test_timeout_does_not_restart_when_cruise_drops(self, cruise):
    machine, events = StateMachine(), Events()
    machine.state = State.enabled if cruise else State.disabled
    machine.update(events, True, lateral_allowed=True)
    events.add(EventName.commIssueAvgFreq)
    for frame in range(int(SOFT_DISABLE_TIME / DT_CTRL)):
      if cruise and frame == 100:
        events.add(EventName.buttonCancel)
      machine.update(events, True, lateral_allowed=True)
      assert machine.always_on_lateral
      assert ET.SOFT_DISABLE in machine.current_alert_types
    for _ in range(3):
      machine.update(events, True, lateral_allowed=True)
      assert not machine.always_on_lateral
    events.clear()
    machine.update(events, True, lateral_allowed=True)
    assert machine.always_on_lateral

  @parameterized.expand([EventName.controlsMismatch, EventName.steerUnavailable, EventName.canError, EventName.relayMalfunction])
  def test_steering_loss_alerts_once(self, event):
    machine, events = StateMachine(), Events()
    machine.update(events, True, lateral_allowed=True)
    events.add(event)
    machine.update(events, False)
    alerts = events.create_alerts(machine.current_alert_types)
    assert any(a.event_type == ET.IMMEDIATE_DISABLE and a.audible_alert != log.SelfdriveState.AudibleAlert.none for a in alerts)
    machine.update(events, False)
    assert ET.IMMEDIATE_DISABLE not in machine.current_alert_types

  def test_normal_pause_does_not_request_takeover(self):
    machine, events = StateMachine(), Events()
    machine.update(events, True, lateral_allowed=True)
    events.add(EventName.speedTooLow)
    machine.update(events, False)
    assert ET.IMMEDIATE_DISABLE not in machine.current_alert_types
