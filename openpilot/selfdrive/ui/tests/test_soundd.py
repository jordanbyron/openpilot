import os
from unittest.mock import patch

from openpilot.common.test import OpenpilotTestCase
from openpilot.common.parameterized import parameterized
from openpilot.cereal import log, messaging
from openpilot.selfdrive.ui.soundd import Soundd

AudibleAlert = log.SelfdriveState.AudibleAlert


class TestSoundd(OpenpilotTestCase):
  @parameterized.expand([(enabled, lateral, invalid) for enabled in (False, True) for lateral in (False, True) for invalid in (False, True)])
  def test_supervision_loss_and_recovery(self, enabled, lateral, invalid):
    with patch.dict(os.environ, SCALE="1"):
      from openpilot.selfdrive.ui.onroad import alert_renderer as renderer

    sm = messaging.SubMaster(['selfdriveState'])
    sound = Soundd()
    watchdog = sound.selfdrive_watchdog
    with (patch.object(renderer, 'COMMA_HARDWARE', True), patch.object(renderer.ui_state, 'selfdrive_watchdog', watchdog),
          patch.object(renderer.ui_state, 'received_since_started', return_value=True), patch('time.monotonic') as clock):
      msg = messaging.new_message('selfdriveState')
      msg.valid = True
      msg.selfdriveState.enabled = enabled
      msg.selfdriveState.alwaysOnLateral = lateral
      sm.update_msgs(1., [msg])
      sound.get_audible_alert(sm)
      assert not watchdog.takeover
      bad = messaging.new_message('selfdriveState')
      bad.valid = False
      clock.return_value = 1.2
      sm.update_msgs(1.2, [bad] if invalid else [])
      sound.get_audible_alert(sm)
      if enabled or lateral:
        assert sound.current_alert == AudibleAlert.warningImmediateSystem
        assert renderer.get_alert(sm) == renderer.ALERT_CRITICAL_TIMEOUT
      else:
        assert not watchdog.takeover
        assert renderer.get_alert(sm) is None
      clock.return_value = 12.
      sm.update_msgs(12., [bad] if invalid else [])
      sound.get_audible_alert(sm)
      assert not watchdog.takeover
      assert renderer.get_alert(sm) == renderer.ALERT_CRITICAL_REBOOT
      sm.update_msgs(12.1, [msg])
      sound.get_audible_alert(sm)
      assert renderer.get_alert(sm) is None
      assert not watchdog.reboot
