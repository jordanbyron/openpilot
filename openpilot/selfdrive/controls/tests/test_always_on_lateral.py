from opendbc.car.subaru.interface import CarInterface
from opendbc.car.subaru.values import CAR
from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.controls.controlsd import Controls


class TestLateralFeedback(OpenpilotTestCase):
  def test_limiter_feedback_tracks_steering_without_cruise(self):
    CP = CarInterface.get_non_essential_params(CAR.SUBARU_IMPREZA)
    Params().put("CarParams", CP.to_bytes(), block=True)
    controls = Controls()
    controls.sm.alive['selfdriveState'] = controls.sm.valid['selfdriveState'] = True
    controls.sm.data["carState"] = controls.sm["carState"].as_builder()
    controls.sm["carState"].vEgo = 20.
    for steering, torque, limited in [(True, 0.2, True), (True, 0., False), (True, 0.2, True), (False, 0., False)]:
      controls.sm.data["selfdriveState"] = log.SelfdriveState.new_message(alwaysOnLateral=steering)
      CC, lac_log = controls.state_control()
      assert CC.latActive == steering
      assert not CC.longActive and not CC.enabled
      CC.actuators.torque = torque
      controls.publish(CC, lac_log)
      assert controls.steer_limited_by_safety == limited

  def test_stale_or_invalid_supervisor_stops_actuation(self):
    CP = CarInterface.get_non_essential_params(CAR.SUBARU_IMPREZA)
    Params().put("CarParams", CP.to_bytes(), block=True)
    controls = Controls()
    sm = controls.sm
    sm.data["carState"] = sm["carState"].as_builder()
    sm["carState"].vEgo = 20.
    for cruise, lateral in ((True, False), (False, True), (True, True)):
      sm.data["selfdriveState"] = log.SelfdriveState.new_message(active=cruise, enabled=cruise, alwaysOnLateral=lateral)
      for alive, valid in ((True, True), (False, True), (True, False)):
        sm.alive["selfdriveState"], sm.valid["selfdriveState"] = alive, valid
        CC, _ = controls.state_control()
        assert CC.latActive == (alive and valid)
        assert CC.enabled == (alive and valid and cruise)
        if not CC.latActive:
          assert CC.actuators.torque == 0
