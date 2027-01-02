"""Person notifications: each subscription receives a person only when the account that created it may read that
person through the DCI API, with the fields masked to that account.

The HTTP client is replaced: each test reads the payloads it was given. The notification client itself is tested
against loopback HTTP servers. The service calls that send a notification are tested in ``test_person_signals``.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings

from core.test_helpers import create_test_interactive_user
from individual.apps import IndividualConfig
from individual.data_masking import IndividualMask
from individual.models import Individual

from api_dci import signals
from api_dci.models import DCISubscription
from api_dci.subscriptions import DCISubscriptionFilter
from api_dci.subscriptions.notification_client import DCINotificationClient, SubscriberNotificationOutput
from api_dci.tests.test_person_access import (
    MASKED, MASKED_DATA, PERSON_QUERY, clear_location_cache, make_location, role_user,
)
from api_dci.tests.utils import CALLBACK_HOST, allow_callback_host

SUBSCRIPTION_CREATE = "195711"
NOTIFY_URI = f"https://{CALLBACK_HOST}/notify"


@override_settings(ROW_SECURITY=True)
class PersonNotificationScopeTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        clear_location_cache()
        region = make_location("DCIN-R", "R")
        district = make_location("DCIN-D", "D", region)
        other_district = make_location("DCIN-D2", "D", region)
        cls.village = make_location("DCIN-V", "V", make_location("DCIN-W", "W", district))
        make_location("DCIN-V2", "V", make_location("DCIN-W2", "W", other_district))
        clear_location_cache()
        cls.admin = create_test_interactive_user(username="dci_notify_admin")
        cls.masked_reader = role_user("dci_notify_masked", [PERSON_QUERY, SUBSCRIPTION_CREATE], ["DCIN-D"])
        cls.unmasked_reader = role_user(
            "dci_notify_unmasked", [PERSON_QUERY, MASKED_DATA, SUBSCRIPTION_CREATE], ["DCIN-D"])
        cls.far_reader = role_user(
            "dci_notify_far", [PERSON_QUERY, MASKED_DATA, SUBSCRIPTION_CREATE], ["DCIN-D2"])
        cls.subscriber_only = role_user("dci_notify_subscriber", [MASKED_DATA, SUBSCRIPTION_CREATE], ["DCIN-D"])
        cls.inactive_reader = role_user(
            "dci_notify_inactive", [PERSON_QUERY, MASKED_DATA, SUBSCRIPTION_CREATE], ["DCIN-D"])
        type(cls.inactive_reader.i_user).objects.filter(pk=cls.inactive_reader.i_user.pk).update(active=False)

    def setUp(self):
        super().setUp()
        allow_callback_host(self)
        clear_location_cache()
        sources = mock.patch.dict(IndividualMask._sources, clear=True)
        sources.start()
        self.addCleanup(sources.stop)
        IndividualMask.register_fields("test", lambda: ["first_name", "dob", "json_ext.phone"])
        own = mock.patch.object(IndividualConfig, "individual_masking_enabled", False)
        own.start()
        self.addCleanup(own.stop)
        self.sent = []
        client = mock.patch.object(DCINotificationClient, "propagate_notifications", side_effect=self._record)
        client.start()
        self.addCleanup(client.stop)
        self.person = Individual(
            first_name="Notifyfirst", last_name="Notifylast", dob="1990-01-15", location=self.village,
            json_ext={"phone": "+25779000002", "sex": "female", "income_band": "Notifyincome"})
        self.person.save(user=self.admin)

    def _record(self, notification_payload, subscribers):
        self.sent.append((subscribers[0].subscription_code, notification_payload))
        return [SubscriberNotificationOutput(subscription=subscribers[0], notification_success=True,
                                             http_status_code=200)]

    def subscribe(self, account, code, sender_uri=NOTIFY_URI):
        subscription = DCISubscription(
            subscription_code=code, sender_id=f"{code}-system", sender_uri=sender_uri,
            event_type=DCISubscription.EventType.ALL, status=DCISubscription.SubscriptionStatus.ACTIVE)
        subscription.save(username=account.username)
        return subscription

    def update(self):
        signals.notify_person_event("UPDATE", str(self.person.id))

    def records(self):
        """The records sent, by subscription code."""
        return {
            code: payload["message"]["notify_request"][0]["data"]["reg_record"] for code, payload in self.sent
        }

    def test_a_subscriber_without_the_masked_data_right_receives_the_masked_fields(self):
        self.subscribe(self.masked_reader, "sub-notify-masked")
        self.update()
        record = self.records()["sub-notify-masked"]
        self.assertIn({"type": "openimis_id", "value": str(self.person.id), "system": "openimis"},
                      record["identifier"])
        self.assertEqual(record["name"]["given_name"], MASKED)
        self.assertEqual(record["birth_date"], MASKED)
        self.assertEqual(record["phone_number"], [MASKED])
        self.assertEqual(record["name"]["family_name"], "Notifylast")

    def test_a_subscriber_outside_the_persons_locations_receives_nothing(self):
        self.subscribe(self.far_reader, "sub-notify-far")
        self.update()
        self.assertEqual(self.sent, [])

    def test_a_subscriber_without_the_person_query_right_receives_nothing(self):
        self.subscribe(self.subscriber_only, "sub-notify-subscriber")
        self.update()
        self.assertEqual(self.sent, [])

    def test_a_subscriber_with_an_inactive_account_receives_nothing(self):
        self.subscribe(self.inactive_reader, "sub-notify-inactive")
        self.update()
        self.assertEqual(self.sent, [])

    def test_a_subscriber_reading_the_person_receives_its_record(self):
        self.subscribe(self.unmasked_reader, "sub-notify-unmasked")
        self.update()
        record = self.records()["sub-notify-unmasked"]
        self.assertEqual(record["name"]["given_name"], "Notifyfirst")
        self.assertEqual(record["birth_date"], "1990-01-15T00:00:00Z")
        self.assertEqual(record["phone_number"], ["+25779000002"])
        self.assertEqual(record["sex"], "female")

    def test_the_record_holds_only_the_fields_the_person_api_gives(self):
        self.subscribe(self.unmasked_reader, "sub-notify-unmasked")
        self.update()
        record = self.records()["sub-notify-unmasked"]
        self.assertNotIn("json_ext", record)
        self.assertNotIn("Notifyincome", json.dumps(record))

    def test_each_subscriber_receives_the_fields_its_own_account_may_see(self):
        masked = self.subscribe(self.masked_reader, "sub-notify-masked")
        unmasked = self.subscribe(self.unmasked_reader, "sub-notify-unmasked")
        for order in ([masked, unmasked], [unmasked, masked]):
            with self.subTest(order=[subscription.subscription_code for subscription in order]):
                self.sent = []
                with mock.patch.object(DCISubscriptionFilter, "get_filtered_subscriptions", return_value=order):
                    self.update()
                records = self.records()
                self.assertEqual(records["sub-notify-masked"]["name"]["given_name"], MASKED)
                self.assertEqual(records["sub-notify-unmasked"]["name"]["given_name"], "Notifyfirst")
                self.assertEqual(self.person.first_name, "Notifyfirst")

    def test_a_deregistered_person_reaches_the_subscribers_reading_it(self):
        self.subscribe(self.masked_reader, "sub-notify-masked")
        self.subscribe(self.far_reader, "sub-notify-far")
        self.person.delete(user=self.admin)
        signals.notify_person_event("DEREGISTER", str(self.person.id))
        records = self.records()
        self.assertEqual(list(records), ["sub-notify-masked"])
        self.assertIn({"type": "openimis_id", "value": str(self.person.id), "system": "openimis"},
                      records["sub-notify-masked"]["identifier"])
        self.assertEqual(records["sub-notify-masked"]["name"]["given_name"], MASKED)

    def test_a_subscription_whose_callback_host_is_not_allowed_receives_nothing(self):
        self.subscribe(self.unmasked_reader, "sub-notify-other-host", sender_uri="https://other.example.org/notify")
        self.update()
        self.assertEqual(self.sent, [])


class _Recorder(BaseHTTPRequestHandler):
    """Answers each POST with the server's ``status`` and ``location`` and keeps the paths it was posted."""

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.server.posted.append(self.path)
        self.send_response(self.server.status)
        if self.server.location:
            self.send_header("Location", self.server.location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


class _Echo(BaseHTTPRequestHandler):
    """Repeats each request it refuses: in the body of an answer of the server's ``status``, alone without one."""

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.server.status:
            self.send_response(self.server.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def log_message(self, *args):
        pass


def serve(test, status, location=None, handler=_Recorder):
    """A subscriber on a free local port for the duration of ``test``."""
    server = HTTPServer(("127.0.0.1", 0), handler)
    server.status, server.location, server.posted = status, location, []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    test.addCleanup(thread.join)
    test.addCleanup(server.server_close)
    test.addCleanup(server.shutdown)
    return server


class NotificationClientTest(SimpleTestCase):
    def test_a_redirect_from_the_subscriber_sends_nothing_further(self):
        for status in (307, 308):
            with self.subTest(status=status):
                elsewhere = serve(self, 200)
                target = f"http://127.0.0.1:{elsewhere.server_port}/elsewhere"
                subscriber = serve(self, status, location=target)
                subscription = DCISubscription(
                    subscription_code=f"sub-redirect-{status}",
                    sender_uri=f"http://127.0.0.1:{subscriber.server_port}/notify")
                results = DCINotificationClient(timeout_seconds=5).propagate_notifications(
                    notification_payload={"message": {}}, subscribers=[subscription])
                self.assertEqual(subscriber.posted, ["/notify"])
                self.assertEqual(elsewhere.posted, [])
                self.assertFalse(results[0].notification_success)
                self.assertEqual(results[0].http_status_code, status)

    def test_the_reason_of_a_failure_holds_no_part_of_the_subscribers_answer(self):
        for status, reason in ((422, "HTTP 422"), (None, "ClientResponseError")):
            with self.subTest(status=status):
                server = serve(self, status, handler=_Echo)
                result, = DCINotificationClient(timeout_seconds=5).propagate_notifications(
                    notification_payload={"message": {"name": "Echoedname"}},
                    subscribers=[DCISubscription(subscription_code=f"sub-echo-{status}",
                                                 sender_uri=f"http://127.0.0.1:{server.server_port}/notify")])
                self.assertEqual((result.notification_success, result.http_status_code, result.reason_of_failure),
                                 (False, status, reason))
