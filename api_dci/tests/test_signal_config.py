"""
Tests for the DCI_SUBSCRIBE_INDIVIDUAL_SIGNAL setting.

bind_service_signal is patched in api_dci.signals, so no handler is bound
to the real service signals.
"""
import os
from unittest import mock

from django.test import SimpleTestCase

from core.service_signals import ServiceSignalBindType

from api_dci import signals
from api_dci.configurations import DCIConfig

SETTING = "DCI_SUBSCRIBE_INDIVIDUAL_SIGNAL"


class SubscribeIndividualSignalSettingTestCase(SimpleTestCase):

    def _bind_with(self, value):
        with mock.patch.dict(os.environ):
            os.environ.pop(SETTING, None)
            if value is not None:
                os.environ[SETTING] = value
            enabled = DCIConfig.get_subscribe_individual_signal()
            with mock.patch.object(signals, "bind_service_signal") as bind, \
                    mock.patch.object(signals, "observe_person_saves") as observe:
                signals.bind_service_signals()
        self.assertEqual(observe.called, enabled)
        return enabled, bind

    def test_unset_setting_binds_no_individual_signal(self):
        enabled, bind = self._bind_with(None)
        self.assertFalse(enabled)
        bind.assert_not_called()

    def test_false_setting_binds_no_individual_signal(self):
        enabled, bind = self._bind_with("False")
        self.assertFalse(enabled)
        bind.assert_not_called()

    def test_true_setting_binds_every_signal_individual_sends_on_a_saved_person(self):
        for value in ("True", "true"):
            with self.subTest(value=value):
                enabled, bind = self._bind_with(value)
                self.assertTrue(enabled)
                bound = [(c.args[0], c.kwargs["bind_type"]) for c in bind.call_args_list]
                self.assertEqual(
                    bound,
                    [(name, bind_type)
                     for name in ("individual_service.create", "individual_service.update",
                                  "individual_service.delete", "individual_service.undo_delete")
                     for bind_type in (ServiceSignalBindType.BEFORE, ServiceSignalBindType.AFTER)],
                )
