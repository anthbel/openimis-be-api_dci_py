"""
Person filters: registration by dotted path, and every read of a person answering one a filter leaves out as one
that does not exist.
"""
import uuid
from unittest import mock

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings
from rest_framework import status
from rest_framework.test import APIClient, APITestCase

from core.test_helpers import create_test_interactive_user
from individual.apps import IndividualConfig
from individual.data_masking import IndividualMask
from individual.models import Individual

from api_dci import person_filters
from api_dci.models import DCISubscription
from api_dci.person_filters import register_person_filter
from api_dci.person_search import visible_persons
from api_dci.signals import notify_person_event, subscriber_person_record
from api_dci.subscriptions.notification_client import DCINotificationClient
from api_dci.tasks import BackgroundSearchTask
from api_dci.tests.test_person_access import (
    DETAIL_URL, PERSON_QUERY, PERSON_UPDATE, SYNC_URL, UPDATE_URL, by_fields, by_predicate, clear_location_cache,
    family_names, header, make_location, records_of, role_user, search_request,
)
from api_dci.tests.utils import CALLBACK_HOST, allow_callback_host

PATH = f"{__name__}.without_the_withheld"
NARROWED_CALLERS = ("dci_filter_reader", "dci_filter_super")
NOT_A_FILTER = object()


def without_the_withheld(user, persons):
    """Leaves the persons whose last name starts with Filterwithheld out for the NARROWED_CALLERS."""
    if user.username in NARROWED_CALLERS:
        return persons.exclude(last_name__startswith="Filterwithheld")
    return persons


def without_filters(test_case):
    """Empties the filters registered for the duration of ``test_case``."""
    patcher = mock.patch.dict(person_filters._filters, clear=True)
    patcher.start()
    test_case.addCleanup(patcher.stop)


class RegisterPersonFilterTest(SimpleTestCase):
    def setUp(self):
        without_filters(self)

    def test_a_path_is_resolved_once(self):
        register_person_filter(PATH)
        register_person_filter(PATH)
        self.assertEqual(person_filters._filters, {PATH: without_the_withheld})

    def test_a_path_that_names_no_callable_is_refused(self):
        for path in ("no.such.filter", f"{__name__}.missing", f"{__name__}.NOT_A_FILTER", "", None):
            with self.subTest(path=path), self.assertRaises(ImproperlyConfigured):
                register_person_filter(path)
        self.assertEqual(person_filters._filters, {})


@override_settings(ROW_SECURITY=True)
class FilteredPersonTest(APITestCase):
    """``reader`` and ``superuser`` are narrowed by the filter, ``other`` is not; ``shown`` and ``withheld`` live in
    the locations of all three."""

    @classmethod
    def setUpTestData(cls):
        clear_location_cache()
        district = make_location("DCIF-D", "D", make_location("DCIF-R", "R"))
        cls.village = make_location("DCIF-V", "V", make_location("DCIF-W", "W", district))
        clear_location_cache()
        cls.admin = create_test_interactive_user(username="dci_filter_admin")
        cls.reader = role_user("dci_filter_reader", [PERSON_QUERY, PERSON_UPDATE], ["DCIF-D"])
        cls.other = role_user("dci_filter_other", [PERSON_QUERY, PERSON_UPDATE], ["DCIF-D"])
        cls.superuser = create_test_interactive_user(
            username="dci_filter_super", custom_props={"is_superuser": True})
        cls.shown = cls.person("Filtershown")
        cls.withheld = cls.person("Filterwithheld")

    @classmethod
    def person(cls, last_name):
        person = Individual(first_name="Filterfirst", last_name=last_name, dob="1990-01-15", location=cls.village,
                            json_ext={"sex": "female"})
        person.save(user=cls.admin)
        return person

    def setUp(self):
        super().setUp()
        allow_callback_host(self)
        clear_location_cache()
        sources = mock.patch.dict(IndividualMask._sources, clear=True)
        sources.start()
        self.addCleanup(sources.stop)
        own = mock.patch.object(IndividualConfig, "individual_masking_enabled", False)
        own.start()
        self.addCleanup(own.stop)
        without_filters(self)
        register_person_filter(PATH)

    def client_for(self, user):
        client = APIClient()
        client.force_authenticate(user=user)
        return client

    def search(self, user, payload):
        response = self.client_for(user).post(SYNC_URL, data=payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        return response.json()

    @staticmethod
    def by_id(person_id):
        return search_request({"query_type": "idtype-value", "query": {"type": "UUID", "value": str(person_id)}})

    def test_a_search_leaves_the_person_and_its_count_out_whatever_the_query(self):
        for payload in (by_fields(lastName="Filter"), by_fields(firstName="Filterfirst"),
                        by_predicate("first_name", "Filterfirst"), by_predicate("dob", "1990-01-15")):
            for user, expected in ((self.reader, ["Filtershown"]), (self.superuser, ["Filtershown"]),
                                   (self.other, ["Filtershown", "Filterwithheld"])):
                with self.subTest(user=user.username,
                                  criteria=payload["message"]["search_request"][0]["search_criteria"]):
                    body = self.search(user, payload)
                    self.assertEqual([name for name in family_names(body) if name.startswith("Filter")], expected)
                    self.assertEqual(body["header"]["total_count"], len(records_of(body)))

    def test_a_search_for_the_person_is_answered_as_one_for_no_person(self):
        def answer(payload):
            body = self.search(self.reader, payload)
            body["header"].pop("message_ts")
            body["message"]["search_response"][0].pop("timestamp")
            return body

        self.assertEqual(family_names(self.search(self.other, self.by_id(self.withheld.id))), ["Filterwithheld"])
        nobody = answer(self.by_id(uuid.uuid4()))
        self.assertEqual((nobody["header"]["total_count"], records_of(nobody)), (0, []))
        for payload in (self.by_id(self.withheld.id), by_fields(lastName="Filterwithheld"),
                        by_predicate("last_name", "Filterwithheld")):
            with self.subTest(criteria=payload["message"]["search_request"][0]["search_criteria"]):
                self.assertEqual(answer(payload), nobody)

    def test_the_async_search_posts_the_same_persons(self):
        request = by_fields(lastName="Filter")
        for user, expected in ((self.reader, ["Filtershown"]), (self.other, ["Filtershown", "Filterwithheld"])):
            task = BackgroundSearchTask(
                request_data=request, search_requests=request["message"]["search_request"], user=user)
            with self.subTest(user=user.username), \
                    mock.patch.object(BackgroundSearchTask, "_post_callback") as post:
                task._search_and_post()
                body = post.call_args.args[1]
                self.assertEqual(family_names(body), expected)
                self.assertEqual(body["header"]["total_count"], len(expected))

    def test_detail_answers_the_person_as_an_unknown_one(self):
        nobody = self.client_for(self.reader).get(DETAIL_URL.format(uuid.uuid4()))
        self.assertEqual(nobody.status_code, status.HTTP_404_NOT_FOUND, nobody.content)
        for user in (self.reader, self.superuser):
            response = self.client_for(user).get(DETAIL_URL.format(self.withheld.id))
            self.assertEqual((response.status_code, response.json()), (nobody.status_code, nobody.json()))
        for user, person in ((self.reader, self.shown), (self.other, self.withheld)):
            self.assertEqual(self.client_for(user).get(DETAIL_URL.format(person.id)).status_code, status.HTTP_200_OK)

    def update(self, user, person_id):
        payload = {"signature": "", "header": header("update"), "message": {
            "transaction_id": "txn-filter-update", "person": {"name": {"family_name": "Renamed"}}}}
        response = self.client_for(user).put(UPDATE_URL.format(person_id), data=payload, format="json")
        body = response.content.decode().replace(str(person_id), "ID")
        return response.status_code, body.split('"message_ts"')[0], "not found" in body

    def test_update_answers_the_person_as_an_unknown_one_and_changes_nothing(self):
        nobody = self.update(self.reader, uuid.uuid4())
        self.assertEqual((nobody[0], nobody[2]), (status.HTTP_404_NOT_FOUND, True))
        self.assertEqual(self.update(self.reader, self.withheld.id), nobody)
        self.assertEqual(Individual.objects.get(id=self.withheld.id).last_name, "Filterwithheld")

    def test_a_subscription_receives_no_event_of_the_person(self):
        for account in (self.reader, self.other):
            DCISubscription(
                subscription_code=f"sub-{account.username}", sender_id="programme-mis",
                sender_uri=f"https://{CALLBACK_HOST}/notify", event_type=DCISubscription.EventType.ALL,
                status=DCISubscription.SubscriptionStatus.ACTIVE).save(username=account.username)
        for event, person, expected in (
                ("UPDATE", self.shown, {"sub-dci_filter_reader", "sub-dci_filter_other"}),
                ("UPDATE", self.withheld, {"sub-dci_filter_other"}),
                ("DEREGISTER", self.withheld, {"sub-dci_filter_other"})):
            with self.subTest(event=event, person=person.last_name), \
                    mock.patch.object(DCINotificationClient, "propagate_notifications", return_value=[]) as sent:
                notify_person_event(event, str(person.id))
                self.assertEqual(
                    {call.kwargs["subscribers"][0].subscription_code for call in sent.call_args_list}
                    & {"sub-dci_filter_reader", "sub-dci_filter_other"}, expected)

    def test_a_filter_narrows_the_deleted_persons_of_a_notification_too(self):
        subscription = DCISubscription(user_created=self.reader)
        for person, given in ((self.shown, True), (self.withheld, False)):
            Individual.objects.filter(id=person.id).update(is_deleted=True)
            record = subscriber_person_record(subscription, person.id, include_deleted=True)
            self.assertEqual(record is not None, given)

    def test_every_filter_applies(self):
        with mock.patch.dict(person_filters._filters, {"second": lambda user, persons: persons.none()}):
            self.assertEqual(list(visible_persons(self.other)), [])

    def test_a_filter_that_fails_answers_no_person(self):
        def fails(user, persons):
            raise RuntimeError("Filterwithheld cannot be decided")

        with mock.patch.dict(person_filters._filters, {"second": fails}), self.assertLogs("api_dci", level="ERROR"):
            detail = self.client_for(self.other).get(DETAIL_URL.format(self.shown.id))
            search = self.client_for(self.other).post(SYNC_URL, data=by_fields(lastName="Filter"), format="json")
        for response in (detail, search):
            self.assertEqual(response.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
            self.assertNotIn("Filter", response.content.decode())
