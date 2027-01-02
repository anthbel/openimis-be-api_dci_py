"""The service calls on a person that notify its subscribers, with the handlers bound to individual's real service
signals. ``PersonSignalTest`` replaces the HTTP client and reads the notifications it was given;
``PersonDeliveryTest`` commits and posts to a local subscriber."""
import os
import uuid
from datetime import datetime, timedelta
from unittest import mock

from django.db import connection, transaction
from django.test import SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from core.models import InteractiveUser, User, UserRole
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
from api_dci.tasks import notify_person
from api_dci.tests.test_person_access import PERSON_QUERY, clear_location_cache, make_location, role_user
from api_dci.tests.test_subscription_notifications import serve
from api_dci.tests.utils import CALLBACK_HOST, allow_callback_host

NOTIFY_URI = f"https://{CALLBACK_HOST}/notify"
TIMED_OUT = {"notification_success": False, "reason_of_failure": "Timeout after 30s"}


def bind(test):
    """Binds the handlers for one test, twice, as the module's ``ready`` and the assembly do."""
    for name, handler in signals.PERSON_SIGNALS.items():
        test.addCleanup(REGISTERED_SERVICE_SIGNALS[name].after_service_signal.disconnect, handler)
    with mock.patch.dict(os.environ, {"DCI_SUBSCRIBE_INDIVIDUAL_SIGNAL": "true"}):
        signals.bind_service_signals()
        signals.bind_service_signals()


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
        bind(self)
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

    def _record(self, notification_payload, subscribers):
        data = notification_payload["message"]["notify_request"][0]["data"]
        self.sent.append((subscribers[0].subscription_code, data["event_type"], data["reg_record"]))
        if isinstance(self.answer, Exception):
            raise self.answer
        return [SubscriberNotificationOutput(subscription=subscribers[0], **self.answer)]

    def subscribe(self, code, event_type="ALL", filter_criteria=None, sender_uri=NOTIFY_URI):
        subscription = DCISubscription(
            subscription_code=code, sender_id="signal-system", sender_uri=sender_uri, event_type=event_type,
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
        self.subscribe("sub-uuid", filter_criteria={
            "idtype-value": {"id_type": "openimis_uuid", "id_value": person_id}})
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
        self.assertEqual(sorted(self.notified()), [
            ("sub-person", "UPDATE"), ("sub-this", "UPDATE"), ("sub-uuid", "UPDATE")])

    def test_a_subscription_to_another_person_costs_no_query(self):
        person_id = self.create()

        def queries():
            with CaptureQueriesContext(connection) as captured:
                signals.notify_person_event("UPDATE", person_id)
            return len(captured)

        queries()
        alone = queries()
        for number in range(3):
            self.subscribe(f"sub-other-{number}", filter_criteria={
                "idtype-value": {"id_type": "openimis_id", "id_value": str(uuid.uuid4())}})
        self.assertEqual(queries(), alone)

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

    def test_a_subscriber_that_times_out_is_left_out_for_a_while(self):
        person_id = self.create()
        self.notified()
        self.answer = TIMED_OUT
        self.update(person_id, first_name="Silent")
        with self.assertLogs("api_dci.signals", "WARNING") as logs:
            self.update(person_id, first_name="Paused")
        self.assertEqual(self.notified(), [("sub-signal", "UPDATE")])
        warning, = logs.output
        for part in ("UPDATE", person_id, "sub-signal"):
            self.assertIn(part, warning)
        self.assertNotIn("Paused", warning)
        with mock.patch.object(signals, "NO_ANSWER_PAUSE", signals.NO_ANSWER_PAUSE * 0):
            self.update(person_id, first_name="Later")
        self.assertEqual(len(self.notified()), 1)

    def test_any_other_failure_leaves_nobody_out(self):
        person_id = self.create()
        self.notified()
        for answer in (
            {"notification_success": False, "http_status_code": 500, "reason_of_failure": "HTTP 500"},
            {"notification_success": False, "reason_of_failure": "ServerDisconnectedError"},
            TypeError("Integer exceeds 64-bit range"),
        ):
            with self.subTest(answer=answer):
                DCINotificationLog.objects.all().delete()
                self.answer = answer
                for name in ("First", "Second", "Third"):
                    self.update(person_id, first_name=name)
                self.assertEqual(len(self.notified()), 3)
                self.assertEqual(DCINotificationLog.objects.filter(
                    resource_id=person_id, notified_successfully=False).count(), 3)

    def test_the_subscriptions_of_an_address_that_times_out_cost_one_wait(self):
        person_id = self.create()
        self.notified()
        self.subscribe("sub-same")
        self.subscribe("sub-elsewhere", sender_uri=f"https://{CALLBACK_HOST}/elsewhere")
        self.answer = TIMED_OUT
        self.update(person_id, first_name="Silent")
        codes = [code for code, _event in self.notified()]
        self.assertEqual(len(codes), 2)
        self.assertIn("sub-elsewhere", codes)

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
        notify_person(*delay.call_args.args)
        self.assertEqual(self.notified(), [("sub-signal", "REGISTER")])


class PersonDeliveryTest(SimpleTestCase):
    """A change committed for real and posted to a local subscriber. The rows saved are removed at the end; the
    subscription is for one person and expires, so that one left by a killed run notifies nobody."""
    databases = {"default"}

    def setUp(self):
        super().setUp()
        self.addCleanup(self.remove_rows)
        self.admin = create_test_interactive_user(
            username="dci_delivery_admin", roles=[], custom_props={"is_superuser": True})
        self.person = Individual(first_name="Before", last_name="Delivery", dob="1990-01-15")
        self.person.save(user=self.admin)
        self.server = serve(self, 200)
        self.subscription = DCISubscription(
            subscription_code=f"sub-delivery-{self.person.id}", sender_id="delivery-system",
            sender_uri=f"http://127.0.0.1:{self.server.server_port}/notify", event_type="ALL",
            filter_criteria={"idtype-value": {"id_type": "openimis_id", "id_value": str(self.person.id)}},
            status=DCISubscription.SubscriptionStatus.ACTIVE, expiring=datetime.now() + timedelta(hours=1))
        self.subscription.save(username=self.admin.username)
        bind(self)
        # callback_allowed accepts https only.
        allowed = mock.patch("api_dci.subscriptions.notification_manager.callback_allowed", return_value=True)
        allowed.start()
        self.addCleanup(allowed.stop)

    @staticmethod
    def on_notify_thread(call):
        """The result of ``call`` on the notify thread, once it has nothing left to send."""
        return signals._sender.submit(call).result(timeout=60)

    def remove_rows(self):
        self.on_notify_thread(lambda: None)
        user = User.objects.filter(username="dci_delivery_admin").first()
        if user is None:
            return
        people = Individual.objects.filter(user_created=user)
        subscriptions = DCISubscription.objects.filter(user_created=user)
        for rows in (
            DCINotificationLog.objects.filter(subscription__in=subscriptions),
            DCISubscription.history.filter(user_created=user), subscriptions,
            Individual.history.filter(user_created=user), people,
            UserRole.objects.filter(user_id=user.i_user_id),
            User.history.filter(username=user.username), User.objects.filter(id=user.id),
            InteractiveUser.history.filter(login_name=user.username),
            InteractiveUser.objects.filter(id=user.i_user_id),
        ):
            rows._raw_delete(rows.db)

    def posted(self):
        """The paths the subscriber was posted."""
        return self.on_notify_thread(lambda: list(self.server.posted))

    def rename(self, name):
        result = IndividualService(self.admin).update({"id": str(self.person.id), "first_name": name})
        self.assertTrue(result["success"], result)

    def test_a_change_is_posted_after_its_commit_and_not_after_a_rollback(self):
        conf = notify_person.app.conf
        self.addCleanup(setattr, conf, "task_always_eager", conf.task_always_eager)
        conf.task_always_eager = True
        for async_mutations in (False, True):
            with self.subTest(async_mutations=async_mutations), \
                    mock.patch("core.async_mutations", async_mutations):
                self.server.posted.clear()
                with self.assertRaises(RuntimeError), transaction.atomic():
                    self.rename(f"Undone {async_mutations}")
                    raise RuntimeError
                self.assertEqual(self.posted(), [])
                with transaction.atomic():
                    self.rename(f"Kept {async_mutations}")
                    self.assertEqual(self.posted(), [])
                self.assertEqual(self.posted(), ["/notify"])
                log = DCINotificationLog.objects.filter(subscription=self.subscription).latest("notification_time")
                self.assertEqual((log.event_type, log.resource_id, log.http_status_code),
                                 ("UPDATE", str(self.person.id), 200))
        self.assertIsNone(self.on_notify_thread(lambda: connection.connection))
