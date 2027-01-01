"""The service calls on a person that notify its subscribers, with the handlers bound to individual's real service
signals. The HTTP client is replaced: each test reads the notifications it was given."""
import os
import uuid
from unittest import mock

from django.db import transaction
from django.test import TestCase, override_settings

from core.signals import REGISTERED_SERVICE_SIGNALS
from core.test_helpers import create_test_interactive_user
from individual import import_pipeline
from individual.models import Group, GroupIndividual, Individual, IndividualDataSource, IndividualDataSourceUpload
from individual.services import GroupService, IndividualService
from tasks_management.models import Task
from tasks_management.services import on_task_complete_service_handler

from api_dci import signals
from api_dci.models import DCINotificationLog, DCISubscription
from api_dci.subscriptions.notification_client import DCINotificationClient, SubscriberNotificationOutput
from api_dci.tests.test_person_access import PERSON_QUERY, clear_location_cache, make_location, role_user
from api_dci.tests.utils import CALLBACK_HOST, allow_callback_host

NOTIFY_URI = f"https://{CALLBACK_HOST}/notify"


@override_settings(ROW_SECURITY=True)
class PersonSignalTest(TestCase):
    """One subscription to every event, of an account reading the persons of district DCIS-D."""

    @classmethod
    def setUpTestData(cls):
        clear_location_cache()
        region = make_location("DCIS-R", "R")
        cls.village, cls.far_village = (
            make_location(f"{code}-V", "V", make_location(f"{code}-W", "W", make_location(code, "D", region)))
            for code in ("DCIS-D", "DCIS-D2"))
        cls.admin = create_test_interactive_user(
            username="dci_signal_admin", custom_props={"is_superuser": True})
        cls.reader = role_user("dci_signal_reader", [PERSON_QUERY], ["DCIS-D"])

    def setUp(self):
        super().setUp()
        allow_callback_host(self)
        clear_location_cache()
        self.bind()
        self.sent = []
        self.answer = {"notification_success": True, "http_status_code": 200}
        self.replace(mock.patch.object(DCINotificationClient, "propagate_notifications", side_effect=self._record))
        # The notify thread runs in the test's own transaction and connection.
        self.replace(mock.patch("core.async_mutations", False))
        self.replace(mock.patch.object(signals, "connection"))
        self.replace(mock.patch.object(signals._sender, "submit", side_effect=lambda call, *args: call(*args)))
        self.subscription = self.subscribe("sub-signal")
        self.service = IndividualService(self.admin)

    def replace(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def bind(self):
        """Binds the handlers for one test, twice, as the module's ``ready`` and the assembly do."""
        for name in signals.PERSON_SIGNALS:
            signal = REGISTERED_SERVICE_SIGNALS[name].after_service_signal
            self.addCleanup(signal.disconnect, signals.PERSON_SIGNALS[name])
        with mock.patch.dict(os.environ, {"DCI_SUBSCRIBE_INDIVIDUAL_SIGNAL": "true"}):
            signals.bind_service_signals()
            signals.bind_service_signals()

    def _record(self, notification_payload, subscribers):
        data = notification_payload["message"]["notify_request"][0]["data"]
        self.sent.append((subscribers[0].subscription_code, data["event_type"], data["reg_record"]))
        return [SubscriberNotificationOutput(subscription=subscribers[0], **self.answer)]

    def subscribe(self, code, event_type="ALL", filter_criteria=None):
        subscription = DCISubscription(
            subscription_code=code, sender_id="signal-system", sender_uri=NOTIFY_URI, event_type=event_type,
            filter_criteria=filter_criteria, status=DCISubscription.SubscriptionStatus.ACTIVE)
        subscription.save(username=self.reader.username)
        return subscription

    def commit(self, call, *args):
        """The result of ``call``, its transaction committed."""
        with self.captureOnCommitCallbacks(execute=True):
            return call(*args)

    def create(self, **fields):
        result = self.commit(self.service.create, {
            "first_name": "Signal", "last_name": "Person", "dob": "1990-01-15", "location_id": self.village.id,
            **fields})
        self.assertTrue(result["success"], result)
        return result["data"]["id"]

    def update(self, person_id, **fields):
        result = self.commit(self.service.update, {"id": person_id, **fields})
        self.assertTrue(result["success"], result)

    def notified(self):
        """The (subscription code, event) sent since the last call."""
        sent = [(code, event) for code, event, _record in self.sent]
        self.sent.clear()
        return sent

    def test_each_service_call_that_saves_a_person_notifies_it_once(self):
        person_id = self.create()
        self.assertEqual(self.sent[0][2]["name"]["given_name"], "Signal")
        self.assertEqual(self.notified(), [("sub-signal", "REGISTER")])
        self.update(person_id, first_name="Renamed")
        self.assertEqual(self.sent[0][2]["name"]["given_name"], "Renamed")
        self.assertEqual(self.notified(), [("sub-signal", "UPDATE")])
        self.assertTrue(self.commit(self.service.delete, {"id": person_id})["success"])
        self.assertEqual(self.notified(), [("sub-signal", "DEREGISTER")])
        self.assertTrue(self.commit(self.service.undo_delete, {"id": person_id})["success"])
        self.assertEqual(self.notified(), [("sub-signal", "REGISTER")])

    def test_a_subscription_to_one_event_receives_that_event_only(self):
        self.subscribe("sub-register", event_type="REGISTER")
        self.subscribe("sub-update", event_type="UPDATE")
        person_id = self.create()
        self.assertEqual(sorted(self.notified()), [("sub-register", "REGISTER"), ("sub-signal", "REGISTER")])
        self.update(person_id, first_name="Renamed")
        self.assertEqual(sorted(self.notified()), [("sub-signal", "UPDATE"), ("sub-update", "UPDATE")])

    def test_nothing_is_sent_before_the_commit_or_after_a_rollback(self):
        person_id = self.create()
        self.notified()
        with self.captureOnCommitCallbacks() as callbacks:
            self.service.update({"id": person_id, "first_name": "Renamed"})
            self.assertEqual(self.sent, [])
            with self.assertRaises(RuntimeError), transaction.atomic():
                self.service.update({"id": person_id, "first_name": "Undone"})
                raise RuntimeError
        self.assertEqual(len(callbacks), 1)

    def test_a_failed_save_notifies_nobody(self):
        person_id = self.create()
        self.notified()
        for call, obj_data in (
            (self.service.create, {"first_name": None, "last_name": "Person", "dob": "1990-01-15"}),
            (self.service.update, {"id": person_id, "dob": "not a date"}),
            (self.service.update, {"id": str(uuid.uuid4()), "first_name": "Nobody"}),
            (self.service.delete, {"id": str(uuid.uuid4())}),
            (self.service.undo_delete, {"id": str(uuid.uuid4())}),
        ):
            with self.subTest(call=call.__name__, obj_data=obj_data):
                self.assertFalse(self.commit(call, obj_data)["success"])
                self.assertEqual(self.notified(), [])

    def test_an_update_sent_to_approval_notifies_once_it_is_approved(self):
        person_id = self.create()
        self.notified()
        result = self.commit(self.service.create_update_task, {"id": person_id, "first_name": "Approved"})
        self.assertTrue(result["success"], result)
        self.assertEqual(self.notified(), [])
        self.commit(lambda: on_task_complete_service_handler(IndividualService)(result={"success": True, "data": {
            "user": {"id": self.admin.id},
            "task": {"id": None, "status": Task.Status.COMPLETED, "business_event": "IndividualService.update",
                     "data": Task.objects.get(id=result["data"]["id"]).data},
        }}))
        self.assertEqual(Individual.objects.get(id=person_id).first_name, "Approved")
        self.assertEqual(self.notified(), [("sub-signal", "UPDATE")])

    def test_a_person_the_account_may_not_read_is_not_notified(self):
        person_id = self.create(location_id=self.far_village.id)
        self.assertEqual(self.notified(), [])
        self.update(person_id, location_id=self.village.id)
        self.assertEqual(self.notified(), [("sub-signal", "UPDATE")])

    def test_an_update_that_takes_the_person_out_of_the_accounts_reach_sends_nothing(self):
        person_id = self.create()
        self.notified()
        self.update(person_id, location_id=self.far_village.id)
        self.assertEqual(self.notified(), [])

    def test_a_filter_narrows_the_persons_notified(self):
        person_id = self.create()
        self.subscription.delete(username=self.admin.username)
        self.subscribe("sub-this", filter_criteria={
            "idtype-value": {"id_type": "openimis_id", "id_value": person_id}})
        self.subscribe("sub-person", filter_criteria={"reg_record_type": "Person"})
        for number, filter_criteria in enumerate((
            {"reg_record_type": "Household"},
            {"idtype-value": {"id_type": "openimis_id", "id_value": str(uuid.uuid4())}},
            {"idtype-value": {"id_type": "openimis_id"}},
            {"idtype-value": person_id},
            {"expression": "$.name"},
            {"predicate": [{"expression1": {"attribute_name": "first_name", "attribute_value": "Nobody"}}]},
            {"idtype-value": {"id_type": "openimis_id", "id_value": person_id}, "predicate": []},
            {"first_name": "Nobody"},
        )):
            self.subscribe(f"sub-other-{number}", filter_criteria=filter_criteria)
        self.sent.clear()
        self.update(person_id, first_name="Renamed")
        self.assertEqual(sorted(self.notified()), [("sub-person", "UPDATE"), ("sub-this", "UPDATE")])

    def test_an_upload_and_a_membership_change_send_no_signal(self):
        upload = IndividualDataSourceUpload(source_name="signal.csv", source_type="individual import")
        upload.save(user=self.admin)
        row = IndividualDataSource(
            upload=upload, json_ext={"first_name": "Row", "last_name": "Person", "dob": "1990-01-15"},
            validations={"validation_errors": [], "location_id": self.village.id})
        row.save(user=self.admin)
        self.assertEqual(self.commit(import_pipeline.import_chunk, self.admin.id, [row.id]), 1)
        row.refresh_from_db()
        result = self.commit(GroupService(self.admin).create, {
            "code": "DCIS-H", "location_id": self.village.id,
            "individuals_data": [{"individual_id": str(row.individual_id), "role": GroupIndividual.Role.HEAD}]})
        self.assertTrue(result["success"], result)
        self.assertTrue(Group.objects.filter(groupindividuals__individual=row.individual).exists())
        self.assertEqual(self.notified(), [])

    def test_a_subscriber_that_does_not_answer_is_left_out_for_a_while(self):
        for answer, events in (
            ({"notification_success": False, "http_status_code": None}, 1),
            ({"notification_success": False, "http_status_code": 500}, 3),
        ):
            with self.subTest(answer=answer):
                DCINotificationLog.objects.all().delete()
                self.answer = answer
                person_id = self.create()
                self.update(person_id, first_name="Renamed")
                self.update(person_id, first_name="Again")
                self.assertEqual(len(self.notified()), events)
        self.answer = {"notification_success": False, "http_status_code": None}
        self.update(person_id, first_name="Silent")
        self.update(person_id, first_name="Paused")
        self.assertEqual(len(self.notified()), 1)
        with mock.patch.object(signals, "NO_ANSWER_PAUSE", signals.NO_ANSWER_PAUSE * 0):
            self.update(person_id, first_name="Later")
        self.assertEqual(len(self.notified()), 1)

    def test_with_async_mutations_a_celery_task_is_given_the_event_and_the_id_after_the_commit(self):
        with mock.patch("core.async_mutations", True), mock.patch("api_dci.tasks.notify_person.delay") as delay:
            with self.captureOnCommitCallbacks() as callbacks:
                result = self.service.create({
                    "first_name": "Signal", "last_name": "Person", "dob": "1990-01-15",
                    "location_id": self.village.id})
            delay.assert_not_called()
            callbacks[0]()
        self.assertEqual(len(callbacks), 1)
        delay.assert_called_once_with("REGISTER", result["data"]["id"])
        self.assertEqual(self.sent, [])

        from api_dci.tasks import notify_person

        notify_person(*delay.call_args.args)
        self.assertEqual(self.notified(), [("sub-signal", "REGISTER")])
