import os
from unittest.mock import patch

from opendbc.car.subaru.interface import CarInterface
from opendbc.car.subaru.values import CAR
from openpilot.cereal import log
from openpilot.common.test import OpenpilotTestCase


class TestLateralSettings(OpenpilotTestCase):
  def test_restart_locks_follow_steering_without_cruise(self):
    # Exercise both settings layouts without opening a window or loading display assets.
    with patch.dict(os.environ, SCALE="1"):
      import raylib_nb as rl
      from openpilot.selfdrive.ui.ui_state import ui_state
      from openpilot.system.ui.lib.application import gui_app
      from openpilot.selfdrive.ui.layouts.settings.toggles import TogglesLayout
      from openpilot.selfdrive.ui.mici.layouts.settings.driving import DrivingLayoutMici

    CP = CarInterface.get_non_essential_params(CAR.SUBARU_IMPREZA)
    ui_state.params.put("CarParamsPersistent", CP.to_bytes(), block=True)
    with (patch.object(gui_app, "texture", return_value=rl.Texture()), patch.object(gui_app, "font", return_value=rl.Font()),
          patch.object(ui_state, "started", True), patch.object(ui_state, "_engaged_transition_callbacks", []),
          patch.dict(ui_state.sm.data)):
      big, small = TogglesLayout(), DrivingLayoutMici()
      keys = ("AlwaysOnLateral", "SubaruSNG", "SubaruImprezaTorque", "OpenpilotEnabledToggle")
      controls = [big._toggles[k].action_item for k in keys] + [dict(small._refresh_toggles)[k] for k in keys]
      for enabled, lateral in ((False, False), (False, True), (True, True), (True, False), (False, False)):
        ui_state.sm.data["selfdriveState"] = log.SelfdriveState.new_message(enabled=enabled, alwaysOnLateral=lateral)
        big.show_event()
        small.show_event()
        assert all(item.enabled == (not (enabled or lateral)) for item in controls)
