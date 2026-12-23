from unittest.mock import patch

from opendbc.car.subaru.interface import CarInterface
from opendbc.car.subaru.values import CAR
from opendbc.safety import ALTERNATIVE_EXPERIENCE
from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
from openpilot.selfdrive.selfdrived.state import StateMachine, State, SOFT_DISABLE_TIME
from openpilot.selfdrive.controls.controlsd import Controls
from openpilot.common.params import Params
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


class LateralSafetyTestCase(OpenpilotTestCase):
  def setUp(self):
    super().setUp()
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
    self.sample = patch.object(sd, "data_sample", side_effect=lambda: self.cs.as_reader())
    self.sample.start()
    self.addCleanup(self.sample.stop)

  def arm(self):
    sd = self.sd
    sd.step()
    assert not sd.state_machine.always_on_lateral
    for _ in range(2):
      sd.sm.logMonoTime["pandaStates"] = max(sd.sm.logMonoTime["pandaStates"], sd.lateral_request_time) + 1
      sd.step()


class TestLateralSafety(LateralSafetyTestCase):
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
    assert not step()
    self.cs.cruiseState.available = False
    assert not step()
    self.cs.cruiseState.available = True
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


class TraceTestCase(LateralSafetyTestCase):
  """Cycle-by-cycle traces. Each cycle has its own carState sample, and pandaStates only changes when a report is passed."""
  STOPPED = {"enabled": False, "active": False, "alwaysOnLateral": False, "lateralRequested": False, "latActive": False}
  NO_ENTRY = ("openpilot Unavailable", "Enable Adaptive Cruise to Engage")
  # whether carState shows cruise engaged before the panda's report, and in the stale samples after it
  CRUISE = {"disabled": (False, False), "active": (True, True), "enabling": (False, True), "canceled": (True, False)}
  MAIN_OFF = {"aolAllowed": False, "controlsAllowed": False, "accMainOff": True}
  COUNTDOWN = int(SOFT_DISABLE_TIME / DT_CTRL)
  STEERING = STOPPED | {"alwaysOnLateral": True, "lateralRequested": True, "latActive": True}
  UNEXPLAINED = {"aolAllowed": False}

  def setUp(self):
    super().setUp()
    self.sample.stop()
    self.sd.sm.data["deviceState"] = log.DeviceState.new_message(freeSpacePercent=100)
    self.sd.startup_event = None
    Params().put("CarParams", self.sd.CP.to_bytes(), block=True)
    self.controls = Controls()
    for service in self.controls.sm.services:
      self.controls.sm.alive[service] = self.controls.sm.valid[service] = True
    self.published = {}
    for target, attribute, replacement in ((self.sd, "data_sample", lambda: self.car_sample),
                                           (self.sd.pm, "send", self.publish), (self.controls.pm, "send", self.publish)):
      p = patch.object(target, attribute, side_effect=replacement)
      p.start()
      self.addCleanup(p.stop)

  def publish(self, service, msg):
    self.published[service] = msg.as_reader()

  def cycle(self, main=True, cruise=False, panda=None, repeat=False, **car_state):
    sd = self.sd
    if repeat:
      self.car_sample = sd.CS_prev
    else:
      self.car_sample = make_CS(**{"cruiseState.available": main, "cruiseState.enabled": cruise}, **car_state).as_reader()
    sd.sm.frame += 1
    sd.sm.updated["pandaStates"] = panda is not None
    if panda is not None:
      values = {"safetyModel": "subaru", "aolAllowed": True, "controlsAllowed": True, "alternativeExperience": sd.CP.alternativeExperience}
      sd.sm.data["pandaStates"] = [log.PandaState.new_message(**(values | panda))]
      sd.sm.logMonoTime["pandaStates"] = max(sd.sm.logMonoTime["pandaStates"], sd.lateral_request_time) + 1
    sd.step()
    self.controls.sm.data["selfdriveState"] = self.published["selfdriveState"].selfdriveState
    self.controls.sm.data["carState"] = self.car_sample
    self.controls.publish(*self.controls.state_control())
    sd.sm.data["carControl"] = self.published["carControl"].carControl
    return self.flags()

  def flags(self):
    ss = self.published["selfdriveState"].selfdriveState
    flags = {f: getattr(ss, f) for f in ("enabled", "active", "alwaysOnLateral", "lateralRequested")}
    return flags | {"latActive": self.published["carControl"].carControl.latActive}

  def slow_messages(self, slow):
    self.sd.sm.freq_ok["pandaStates"] = not slow

  def cancels_cruise(self):
    return self.published["carControl"].carControl.cruiseControl.cancel

  def alert(self):
    ss = self.published["selfdriveState"].selfdriveState
    return ss.alertText1, ss.alertText2

  def steer(self, cruise=False):
    self.cycle()
    self.cycle(panda={})
    assert self.cycle(panda={}) == self.STOPPED | {"alwaysOnLateral": True, "lateralRequested": True, "latActive": True}
    if cruise:
      assert all(self.cycle(cruise=True).values())

  def assert_quiet_stop(self, alert=("", "")):
    assert self.flags() == self.STOPPED
    assert self.alert() == alert
    assert EventName.controlsMismatch not in self.sd.events.names
    assert self.sd.events.names.count(EventName.wrongCarMode) == 1

  def assert_takeover(self):
    assert not self.flags()["alwaysOnLateral"] and not self.flags()["active"]
    assert self.alert() == ("TAKE CONTROL IMMEDIATELY", "Controls Mismatch")

  def resumes(self, **kwargs):
    """Healthy cycles with fresh panda reports, enough to arm from scratch."""
    for _ in range(6):
      self.cycle(**({"panda": {}} | kwargs))
    return self.flags()["alwaysOnLateral"]

  def assert_locked_until_main_cycles(self):
    assert not self.resumes()
    assert not self.flags()["lateralRequested"] and not self.flags()["latActive"]
    self.cycle(main=False)
    assert self.flags() == self.STOPPED
    assert self.resumes()
    assert self.flags() == self.STEERING


class TestMainOffTraces(TraceTestCase):
  CRUISE = TraceTestCase.CRUISE
  MAIN_OFF = TraceTestCase.MAIN_OFF

  @parameterized.expand([(c, lead) for c in CRUISE for lead in (0, 1, 2, 3, 12)])
  def test_main_off_is_quiet_when_panda_leads(self, cruise, lead):
    before, stale = self.CRUISE[cruise]
    alert = self.NO_ENTRY if cruise == "enabling" and lead else ("", "")
    self.steer(before)
    for i in range(lead):
      self.cycle(cruise=stale, panda=self.MAIN_OFF if i == 0 else None)
      self.assert_quiet_stop(alert)
      assert self.cancels_cruise() == stale
    for i in range(5):
      self.cycle(main=False, panda=self.MAIN_OFF if lead == i == 0 else None)
      self.assert_quiet_stop(alert)

  @parameterized.expand(list(CRUISE))
  def test_permission_lost_with_main_on_alerts_in_the_same_cycle(self, cruise):
    before, after = self.CRUISE[cruise]
    self.steer(before)
    self.cycle(cruise=after, panda=self.UNEXPLAINED)
    assert self.flags() == self.STOPPED
    self.assert_takeover()
    for _ in range(5):
      self.cycle(cruise=False)
      self.assert_takeover()

  @parameterized.expand([(c, lead) for c in ("disabled", "active") for lead in (1, 2, 3, 10)])
  def test_main_off_is_quiet_when_car_state_leads(self, cruise, lead):
    self.steer(self.CRUISE[cruise][0])
    for _ in range(lead):
      self.cycle(main=False)
      self.assert_quiet_stop()
    for _ in range(5):
      self.cycle(main=False, panda=self.MAIN_OFF)
      self.assert_quiet_stop()

  @parameterized.expand(["disabled", "active"])
  def test_main_off_is_quiet_when_a_sample_repeats(self, cruise):
    self.steer(self.CRUISE[cruise][0])
    self.cycle(repeat=True, panda=self.MAIN_OFF)
    for _ in range(3):
      self.assert_quiet_stop()
      self.cycle(repeat=True)
    self.cycle(main=False)
    self.assert_quiet_stop()

  def test_main_off_after_an_unexplained_loss_keeps_the_alert(self):
    self.steer()
    self.cycle(panda=self.UNEXPLAINED)
    self.assert_takeover()
    for _ in range(5):
      assert self.cycle(main=False, panda=self.MAIN_OFF) == self.STOPPED
      self.assert_takeover()

  @parameterized.expand([
    ("field_absent", {"aolAllowed": False}),
    ("invalid_rx", {"safetyRxChecksInvalid": True}),
    ("wrong_model", {"safetyModel": "noOutput"}),
    ("wrong_param", {"safetyParam": 8}),
    ("wrong_experience", {"alternativeExperience": 0}),
  ])
  def test_main_off_needs_a_ready_panda_to_confirm_it(self, name, panda):
    self.steer()
    trusted = {} if name == "field_absent" else self.MAIN_OFF
    assert self.cycle(main=False, panda=trusted | panda) == self.STOPPED
    self.assert_takeover()

  def test_stale_panda_cannot_confirm_main_off(self):
    self.steer()
    self.sd.sm.alive["pandaStates"] = False
    assert self.cycle(main=False, panda=self.MAIN_OFF) == self.STOPPED
    self.assert_takeover()

  def test_main_off_does_not_hide_another_fault(self):
    self.steer()
    assert self.cycle(panda=self.MAIN_OFF | {"faults": ["relayMalfunction"]}) == self.STOPPED
    assert self.alert()[0] == "TAKE CONTROL IMMEDIATELY"

  def test_recovery_needs_main_on_and_fresh_permission(self):
    self.steer()
    self.cycle(panda=self.MAIN_OFF)
    for _ in range(12):
      self.cycle(panda=self.MAIN_OFF)
      self.assert_quiet_stop()
    requested = self.STOPPED | {"lateralRequested": True}
    assert self.cycle(panda={}) == requested
    assert self.cycle() == requested
    assert self.cycle(panda={}) == requested
    assert self.cycle(panda={}) == requested | {"alwaysOnLateral": True, "latActive": True}

  @parameterized.expand(["before", "after"])
  def test_set_during_the_veto_must_be_pressed_again(self, cancel_takes_effect):
    self.cycle(main=False, panda=self.MAIN_OFF)
    for _ in range(3):
      assert self.cycle(cruise=True) == self.STOPPED
      assert self.cancels_cruise()
    assert self.alert() == self.NO_ENTRY
    if cancel_takes_effect == "before":
      self.cycle(cruise=False)
    for _ in range(5):
      assert not self.cycle(cruise=cancel_takes_effect == "after", panda=self.UNEXPLAINED)["active"]
    self.cycle(cruise=False)
    assert self.cycle(cruise=True)["active"]
    assert self.flags()["latActive"] and not self.cancels_cruise()

  @parameterized.expand(["seatbelt", "storage"])
  def test_set_rejected_for_another_reason_stays_rejected_when_the_veto_clears(self, reason):
    self.cycle(main=False, panda=self.MAIN_OFF)
    self.sd.sm.data["deviceState"] = log.DeviceState.new_message(freeSpacePercent=1 if reason == "storage" else 100)
    self.cycle(cruise=True, seatbeltUnlatched=reason == "seatbelt")
    self.sd.sm.data["deviceState"] = log.DeviceState.new_message(freeSpacePercent=100)
    for _ in range(5):
      assert not self.cycle(cruise=True, panda=self.UNEXPLAINED)["active"]
      assert not self.flags()["latActive"] and self.cancels_cruise()

  @parameterized.expand([
    ("reversed", {"aolAllowed": False}),
    ("no_permission", {"aolAllowed": False, "controlsAllowed": False}),
    ("wrong_param", MAIN_OFF | {"safetyParam": 8}),
  ])
  def test_stale_cruise_cannot_engage_when_confirmation_is_lost(self, name, panda):
    self.steer(cruise=True)
    for i in range(10):
      assert self.cycle(cruise=True, panda=self.MAIN_OFF if i == 0 else None) == self.STOPPED
    for i in range(5):
      flags = self.cycle(cruise=True, panda=panda if i == 0 else None)
      assert not (flags["enabled"] or flags["active"] or flags["latActive"])
      assert self.cancels_cruise()

  def test_unconfirmed_main_at_startup_adds_no_events(self):
    self.cycle(panda={"aolAllowed": False, "controlsAllowed": False})
    assert EventName.wrongCarMode not in self.sd.events.names
    assert self.alert() == ("", "")
    assert self.cycle(cruise=True, panda={"aolAllowed": False})["enabled"]


class TestTakeoverLockout(TraceTestCase):
  """After a takeover AOL stays off until main is switched off and on. Normal pauses resume by themselves."""
  IMMEDIATE = {
    "permission": {"panda": TraceTestCase.UNEXPLAINED},
    "invalid_rx": {"panda": {"safetyRxChecksInvalid": True}},
    "relay": {"panda": {"faults": ["relayMalfunction"]}},
    "can": {"canValid": False},
    "acc_fault": {"accFaulted": True},
    "steer_permanent": {"steerFaultPermanent": True},
  }

  @parameterized.expand([(name, cruise) for name in IMMEDIATE for cruise in (False, True)])
  def test_immediate_takeover_locks_out(self, name, cruise):
    self.steer(cruise)
    assert self.cycle(cruise=cruise, **self.IMMEDIATE[name]) == self.STOPPED
    assert self.alert()[0] == "TAKE CONTROL IMMEDIATELY"
    self.assert_locked_until_main_cycles()

  @parameterized.expand(["commIssue", "processNotRunning"])
  def test_soft_fault_without_a_countdown_locks_out(self, name):
    self.steer()
    if name == "commIssue":
      self.sd.sm.valid["modelV2"] = False
    else:
      self.sd.sm.recv_frame["managerState"] = 1
      self.sd.sm.data["managerState"] = log.ManagerState.new_message(processes=[{"name": "x", "running": False, "shouldBeRunning": True}])
    assert self.cycle() == self.STOPPED
    assert self.alert()[0] == "TAKE CONTROL IMMEDIATELY"
    self.sd.sm.valid["modelV2"] = True
    self.sd.sm.data["managerState"] = log.ManagerState.new_message()
    self.assert_locked_until_main_cycles()

  @parameterized.expand([(cruise, expires) for cruise in ("disabled", "active", "canceled") for expires in (False, True)])
  def test_countdown_locks_out_only_when_it_runs_out(self, cruise, expires):
    self.steer(cruise != "disabled")
    self.slow_messages(True)
    for i in range(self.COUNTDOWN):
      assert self.cycle(cruise=cruise == "active" or (cruise == "canceled" and i < 100), panda={})["latActive"]
    if expires:
      assert not self.cycle(cruise=cruise == "active", panda={})["latActive"]
    self.slow_messages(False)
    if expires:
      self.assert_locked_until_main_cycles()
    else:
      assert self.cycle(cruise=cruise == "active", panda={})["latActive"]

  @parameterized.expand([(fault, cruise, cycles, torque) for fault in ("steerFaultTemporary", "steerFaultPermanent") for cruise in (False, True)
                         for cycles in (1, 299, 300, 301, 330) for torque in ("none", "recent", "onset", "throughout")])
  def test_steering_fault_locks_out_whatever_warning_is_shown(self, fault, cruise, cycles, torque):
    self.steer(cruise)
    self.sd.car_events.steering_unpressed = 0 if torque == "recent" else 1000
    for i in range(cycles):
      pressed = torque == "throughout" or (torque == "onset" and i < 2)
      assert not self.cycle(cruise=cruise, panda={}, steeringPressed=pressed, **{fault: True})["latActive"]
    assert not self.resumes(cruise=cruise)
    self.assert_locked_until_main_cycles()

  def test_steering_fault_that_ends_at_a_standstill_locks_out(self):
    self.steer()
    for i in range(330):
      self.cycle(steerFaultTemporary=True, standstill=i > 100, brakePressed=i > 100, vEgo=0. if i > 100 else 20.)
    self.assert_locked_until_main_cycles()

  @parameterized.expand([298, 299, 300, 301])
  def test_canceling_cruise_keeps_the_steering_fault_lockout(self, canceled_at):
    self.steer(cruise=True)
    self.sd.car_events.steering_unpressed = 1000
    for i in range(310):
      self.cycle(cruise=i < canceled_at, panda={}, steerFaultTemporary=True)
    self.assert_locked_until_main_cycles()

  @parameterized.expand([(cruise, start) for cruise in (False, True) for start in (0, 298, 299, 300, 301)])
  def test_steering_fault_overlapping_a_countdown_locks_out(self, cruise, start):
    self.steer(cruise)
    self.sd.car_events.steering_unpressed = 1000
    self.slow_messages(True)
    for i in range(330):
      self.cycle(cruise=cruise, panda={}, steerFaultTemporary=start <= i < 310)
    self.slow_messages(False)
    self.assert_locked_until_main_cycles()

  @parameterized.expand([(cruise, change) for cruise in (False, True) for change in (1, 299, 300)])
  def test_countdown_continues_when_the_fault_changes(self, cruise, change):
    self.steer(cruise)
    for i in range(self.COUNTDOWN + 1):
      self.slow_messages(i < change)
      self.cycle(cruise=cruise, panda={}, doorOpen=i >= change)
    self.assert_locked_until_main_cycles()

  @parameterized.expand([(cruise, opened) for cruise in (False, True) for opened in ({}, {"doorOpen": True}, {"seatbeltUnlatched": True},
                                                                                    {"gearShifter": GearShifter.neutral})])
  def test_stopping_does_not_excuse_another_fault(self, cruise, opened):
    self.steer(cruise)
    self.slow_messages(True)
    for i in range(self.COUNTDOWN + 1):
      stopped = {"brakePressed": True, "standstill": True, "vEgo": 0.} if i >= 270 else {}
      # leaving a driving gear itself ends AOL, so do it once the countdown is over
      self.cycle(cruise=cruise and not stopped, panda={}, **stopped, **(opened if i >= 270 and ("gearShifter" not in opened or i == 300) else {}))
    self.slow_messages(False)
    self.assert_locked_until_main_cycles()

  @parameterized.expand([("replayed_sample", {"repeat": True}, 1), ("same_panda_report", {}, 1), ("new_sample", {"main": False}, 0),
                         ("new_panda_report", {"panda": TraceTestCase.MAIN_OFF}, 0)])
  def test_only_a_new_main_off_unlocks(self, name, sample, locked):
    self.steer()
    self.cycle(main=name == "same_panda_report", panda=self.MAIN_OFF | {"faults": ["relayMalfunction"]} if name == "same_panda_report" else None,
               steerFaultPermanent=name != "same_panda_report")
    self.cycle(**sample)
    assert self.resumes() != locked

  @parameterized.expand([
    ("brake", {"brakePressed": True, "vEgo": 5.}),
    ("brake_to_standstill", {"brakePressed": True, "vEgo": 0., "standstill": True}),
    ("standstill", {"vEgo": 0., "standstill": True}),
    ("neutral", {"gearShifter": GearShifter.neutral}),
    ("reverse", {"gearShifter": GearShifter.reverse}),
    ("main_off", {"main": False}),
    ("main_off_panda", {"panda": TraceTestCase.MAIN_OFF}),
    ("override", {"steeringPressed": True}),
    ("gas", {"gasPressed": True}),
    ("blinker", {"leftBlinker": True}),
    ("door_at_a_stop", {"brakePressed": True, "vEgo": 0., "standstill": True, "doorOpen": True}),
    ("seatbelt_at_a_stop", {"brakePressed": True, "vEgo": 0., "standstill": True, "seatbeltUnlatched": True}),
  ])
  def test_normal_pauses_resume(self, name, pause):
    self.sd.always_on_lateral_pause_speed = 10.
    for cruise in (False, True):
      self.steer(cruise)
      for _ in range(self.COUNTDOWN + 20):
        self.cycle(**pause)
      assert self.resumes()
      self.cycle(main=False)

  def test_steering_fault_during_a_pause_does_not_lock_out(self):
    self.sd.always_on_lateral_pause_speed = 10.
    self.steer()
    for fault in (False, True, True, False):
      self.cycle(brakePressed=True, vEgo=5., steerFaultTemporary=fault)
    assert self.resumes()

  @parameterized.expand([(299, False), (300, True), (301, True)])
  def test_cruise_countdown_locks_out_before_aol_has_armed(self, canceled_at, locked):
    self.cycle(panda=self.UNEXPLAINED)
    assert self.cycle(cruise=True, panda=self.UNEXPLAINED)["active"]
    self.slow_messages(True)
    for i in range(self.COUNTDOWN + 2):
      assert self.cycle(cruise=i < canceled_at, panda=self.UNEXPLAINED)["active"] == (i < min(canceled_at, self.COUNTDOWN))
    self.slow_messages(False)
    if locked:
      self.assert_locked_until_main_cycles()
    else:
      assert self.resumes()

  def test_fault_clearing_as_the_countdown_ends_does_not_lock_out(self):
    self.cycle(panda=self.UNEXPLAINED)
    self.cycle(cruise=True, panda=self.UNEXPLAINED)
    self.slow_messages(True)
    for _ in range(self.COUNTDOWN):
      self.cycle(cruise=True, panda=self.UNEXPLAINED)
    self.slow_messages(False)
    self.cycle(panda=self.UNEXPLAINED)
    assert self.resumes()

  @parameterized.expand([1, 298, 299, 300, 301])
  def test_steering_fault_in_cruise_locks_out_before_aol_has_armed(self, canceled_at):
    self.cycle(panda=self.UNEXPLAINED)
    assert self.cycle(cruise=True, panda=self.UNEXPLAINED)["latActive"]
    for i in range(310):
      assert not self.cycle(cruise=i < canceled_at, panda=self.UNEXPLAINED, steerFaultTemporary=True)["latActive"]
    self.assert_locked_until_main_cycles()

  def test_cruise_cancel_keeps_steering(self):
    self.steer(cruise=True)
    for _ in range(5):
      assert self.cycle() == self.STEERING

  def test_gear_countdown_with_cruise_does_not_lock_out(self):
    self.steer(cruise=True)
    for _ in range(self.COUNTDOWN + 1):
      self.cycle(cruise=True, gearShifter=GearShifter.neutral)
    assert not self.flags()["active"]
    assert self.resumes()

  @parameterized.expand(["doorOpen", "seatbeltUnlatched"])
  def test_open_car_while_moving_locks_out(self, field):
    self.steer()
    for _ in range(self.COUNTDOWN + 1):
      self.cycle(panda={}, **{field: True})
    self.assert_locked_until_main_cycles()

  def test_set_engages_cruise_and_aol_stays_locked_after_it(self):
    self.steer()
    self.cycle(panda=self.UNEXPLAINED)
    self.cycle(panda={})
    for _ in range(5):
      assert self.cycle(cruise=True, panda={}) == {"enabled": True, "active": True, "alwaysOnLateral": False,
                                                  "lateralRequested": False, "latActive": True}
    assert self.cycle(panda={}) == self.STOPPED
    self.assert_locked_until_main_cycles()

  def test_panda_main_off_unlocks_despite_stale_main_on(self):
    self.steer()
    self.cycle(panda=self.UNEXPLAINED)
    for i in range(12):
      assert self.cycle(panda=self.MAIN_OFF if i == 0 else None) == self.STOPPED
    assert self.resumes()

  @parameterized.expand([
    ("invalid_can", {"main": False, "canValid": False}),
    ("unready_panda", {"panda": TraceTestCase.MAIN_OFF | {"safetyParam": 8}}),
    ("invalid_rx", {"panda": TraceTestCase.MAIN_OFF | {"safetyRxChecksInvalid": True}}),
    ("repeated_main_on", {"repeat": True}),
  ])
  def test_untrusted_main_off_does_not_unlock(self, name, sample):
    self.steer()
    self.cycle(panda=self.UNEXPLAINED)
    for _ in range(5):
      self.cycle(**sample)
    self.assert_locked_until_main_cycles()

  def test_main_off_in_the_takeover_cycle_does_not_unlock(self):
    self.steer()
    self.cycle(main=False, panda={"safetyRxChecksInvalid": True})
    self.assert_locked_until_main_cycles()

  def test_main_off_must_be_followed_by_trusted_main_on(self):
    self.steer()
    self.cycle(panda=self.UNEXPLAINED)
    self.cycle(main=False)
    assert not self.resumes(canValid=False)
    assert not self.resumes(main=False)
    assert self.resumes()

  def test_new_process_starts_unlocked(self):
    self.steer()
    self.cycle(panda=self.UNEXPLAINED)
    assert not self.resumes()
    self.sd.state_machine = StateMachine()
    assert self.resumes()


class TestParking(TraceTestCase):
  STOP = {"brakePressed": True, "standstill": True, "vEgo": 0.}
  OPENED = [{"doorOpen": True}, {"seatbeltUnlatched": True}, {"gearShifter": GearShifter.neutral}, {"gearShifter": GearShifter.reverse},
            {"gearShifter": GearShifter.park}, {"doorOpen": True, "seatbeltUnlatched": True, "gearShifter": GearShifter.park}]

  def silent(self):
    return self.published["selfdriveState"].selfdriveState.alertSound == log.SelfdriveState.AudibleAlert.none

  @parameterized.expand([(o,) for o in OPENED])
  def test_parking_is_silent_and_ends_aol(self, opened):
    self.steer()
    self.cycle(**self.STOP)
    for _ in range(self.COUNTDOWN + 20):
      flags = self.cycle(panda={}, **(self.STOP | opened))
      assert self.silent() and "disengage" not in self.alert()[0]
      assert not flags["alwaysOnLateral"] and not flags["lateralRequested"]
    # still out of drive or opened up, now off the brake and moving
    assert self.cycle(panda={}, **opened) == self.STOPPED
    assert self.resumes()

  def test_recorded_parking_sequence_is_silent(self):
    self.steer()
    for change in ({}, {"seatbeltUnlatched": True}, {"seatbeltUnlatched": True, "gearShifter": GearShifter.neutral},
                   {"seatbeltUnlatched": True, "gearShifter": GearShifter.reverse}, {"seatbeltUnlatched": True, "gearShifter": GearShifter.park},
                   {"seatbeltUnlatched": True, "gearShifter": GearShifter.park, "brakePressed": False}):
      for _ in range(6):
        self.cycle(**(self.STOP | change))
        assert self.silent()

  @parameterized.expand([(o, s) for o in OPENED for s in ({}, {"brakePressed": True, "vEgo": .6}, {"standstill": True, "vEgo": 0.})])
  def test_rolling_or_off_the_brake_still_warns(self, opened, speed):
    self.steer()
    self.cycle(**(speed | opened))
    assert not self.silent()
    assert self.alert()[0] == "openpilot will disengage"

  @parameterized.expand([(o,) for o in OPENED])
  def test_parking_does_not_hide_a_fault(self, opened):
    self.steer()
    self.cycle(**self.STOP)
    self.slow_messages(True)
    self.cycle(panda={}, **(self.STOP | opened))
    assert not self.silent()

  @parameterized.expand(["doorOpen", "seatbeltUnlatched"])
  def test_opening_up_does_not_cut_a_fault_countdown_short(self, field):
    self.steer()
    self.slow_messages(True)
    for i in range(self.COUNTDOWN + 1):
      self.cycle(panda={}, **(self.STOP | {field: i > 0}))
      assert not self.silent()
    self.slow_messages(False)
    self.assert_locked_until_main_cycles()

  @parameterized.expand([(o,) for o in OPENED])
  def test_parking_does_not_hide_a_takeover(self, opened):
    self.steer()
    self.cycle(**self.STOP)
    self.cycle(panda=self.UNEXPLAINED, **(self.STOP | opened))
    self.assert_takeover()
    assert not self.silent()

  # reverse ends cruise with an alert of its own
  @parameterized.expand([(o, cruise) for o in OPENED if o != {"gearShifter": GearShifter.reverse} for cruise in (True, False)])
  def test_cruise_still_warns(self, opened, cruise):
    # cruise False is the cycle cruise drops out
    self.steer(cruise=True)
    self.cycle(cruise=cruise, **(self.STOP | opened))
    assert self.alert()[0] == "openpilot will disengage"
    assert self.sd.state_machine.soft_disable_timer == self.COUNTDOWN

  @parameterized.expand(["doorOpen", "seatbeltUnlatched"])
  def test_countdown_from_rolling_survives_a_stop(self, field):
    self.steer()
    for i in range(self.COUNTDOWN + 1):
      self.cycle(panda={}, **({field: True} | (self.STOP if 2 <= i < 10 else {})))
      assert not self.silent()
    self.assert_locked_until_main_cycles()

  def test_countdown_survives_a_fault_that_flickers(self):
    self.steer()
    for i in range(self.COUNTDOWN + 1):
      self.slow_messages(i != 1)
      self.cycle(panda={}, **(self.STOP | {"doorOpen": i > 0}))
      assert not self.silent()
    self.slow_messages(False)
    self.assert_locked_until_main_cycles()

  @parameterized.expand(["doorOpen", "seatbeltUnlatched"])
  def test_driving_off_opened_up_does_not_steer(self, field):
    """Parking is a pause like any other: no steering until it clears, and nothing to lock out."""
    self.steer()
    self.cycle(**(self.STOP | {field: True}))
    for _ in range(self.COUNTDOWN + 20):
      assert self.cycle(panda={}, **{field: True}) == self.STOPPED
    assert self.resumes()

  def test_fault_after_parking_does_not_lock_out(self):
    self.steer()
    self.cycle(**(self.STOP | {"doorOpen": True}))
    self.cycle(**(self.STOP | {"doorOpen": True, "steerFaultPermanent": True}))
    assert self.cycle(panda={}, steerFaultPermanent=True) == self.STOPPED
    assert self.resumes()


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
    assert not machine.always_on_lateral
    machine.update(events, False, main_off_seen=True)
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
