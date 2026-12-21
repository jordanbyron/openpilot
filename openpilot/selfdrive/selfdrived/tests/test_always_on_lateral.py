from unittest.mock import patch

from opendbc.car.subaru.interface import CarInterface
from opendbc.car.subaru.values import CAR
from opendbc.safety import ALTERNATIVE_EXPERIENCE
from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
from openpilot.selfdrive.selfdrived.state import StateMachine
from openpilot.cereal import log
from openpilot.common.parameterized import parameterized
from openpilot.common.test import OpenpilotTestCase
from opendbc.car.structs import car
from openpilot.selfdrive.selfdrived.events import Events, ET
from openpilot.selfdrive.selfdrived.helpers import AlwaysOnLateralGate

EventName = log.OnroadEvent.EventName
GearShifter = car.CarState.GearShifter

# FrogPilot parity: only immediate-disable events cut always-on lateral (speedTooLow excepted).
# Soft-disable events do not; those are left to the engaged state machine, as in FrogPilot.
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
  def test_survives_soft_disable_user_disable_and_no_entry_events(self, event):
    self.events.add(event)
    assert self._update()

  @parameterized.expand(["steerFaultTemporary", "steerFaultPermanent"])
  def test_steer_faults_are_not_gated_here(self, fault):
    # as in FrogPilot, latActive in controlsd drops on a steer fault and returns on the next clean frame
    assert self._update(make_CS(**{fault: True}))


class TestLateralSafety(OpenpilotTestCase):
  def test_panda_must_confirm_configuration_before_steering(self):
    CP = CarInterface.get_non_essential_params(CAR.SUBARU_IMPREZA)
    CP.alternativeExperience = ALTERNATIVE_EXPERIENCE.ALWAYS_ON_LATERAL
    sd = SelfdriveD(CP)
    sd.initialized = True
    sd.sm.frame = 50  # inside the safety configuration grace period
    sd.sm.data["extrinsicsCalibration"] = log.ExtrinsicsCalibration.new_message(calPerc=100)
    sd.sm.alive["pandaStates"] = sd.sm.valid["pandaStates"] = sd.sm.freq_ok["pandaStates"] = True

    def step(*, missing=False, **changes):
      values = {"safetyModel": "subaru", "safetyParam": 0, "alternativeExperience": CP.alternativeExperience}
      sd.sm.data["pandaStates"] = [] if missing else [log.PandaState.new_message(**(values | changes))]
      sd.events.clear()
      sd.step()
      return sd.always_on_lateral

    with patch.object(sd, "data_sample", return_value=make_CS()), patch.object(sd, "update_events", side_effect=lambda cs: sd.update_panda_events()):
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

  @parameterized.expand([EventName.controlsMismatch, EventName.steerUnavailable, EventName.canError, EventName.relayMalfunction])
  def test_steering_loss_alerts_once(self, event):
    machine, events = StateMachine(), Events()
    machine.update(events, True)
    events.add(event)
    machine.update(events, False)
    alerts = events.create_alerts(machine.current_alert_types)
    assert any(a.event_type == ET.IMMEDIATE_DISABLE and a.audible_alert != log.SelfdriveState.AudibleAlert.none for a in alerts)
    machine.update(events, False)
    assert ET.IMMEDIATE_DISABLE not in machine.current_alert_types

  def test_normal_pause_does_not_request_takeover(self):
    machine, events = StateMachine(), Events()
    machine.update(events, True)
    events.add(EventName.speedTooLow)
    machine.update(events, False)
    assert ET.IMMEDIATE_DISABLE not in machine.current_alert_types
