"""The subscription right gates subscribe and unsubscribe; unsubscribe acts on the caller's own subscriptions.

The callers are role users without location, each holding only the rights the test names.
"""
from django.core.cache import caches
from rest_framework import status
from rest_framework.test import APIClient, APITestCase

from core.rights_sync import right_id_for_permission_name
from core.test_helpers import _sync_role_rights, create_test_interactive_user, create_test_role

from api_dci.apps import ApiDciConfig
from api_dci.models import DCISubscription

SUBSCRIPTION_CREATE = "195711"
PERSON_QUERY = "195701"

SUBSCRIBE_URL = "/api/api_dci/registry/subscribe"
UNSUBSCRIBE_URL = "/api/api_dci/registry/unsubscribe"


def role_user(username, right_ids):
    role = create_test_role(name=f"DCI subscription {username}")
    _sync_role_rights(role, [int(right) for right in right_ids])
    user = create_test_interactive_user(username=username, roles=[role.id])
    caches["default"].clear()
    return type(user).objects.get(pk=user.pk)


def header(action, sender_id):
    return {
        "version": "1.0.0", "message_id": f"sub-right-{action}", "message_ts": "2026-12-10T10:00:00Z",
        "action": action, "sender_id": sender_id, "sender_uri": "https://programme.example/notify",
        "receiver_id": "openimis", "is_msg_encrypted": False,
    }


def subscribe_payload(sender_id):
    return {
        "signature": "",
        "header": header("subscribe", sender_id),
        "message": {
            "transaction_id": f"txn-sub-{sender_id}",
            "subscribe_request": [{
                "reference_id": "ref-sub-1", "timestamp": "2026-12-10T10:00:00Z",
                "event_type": "ALL", "filter": {"reg_record_type": "Household"},
            }],
        },
    }


def unsubscribe_payload(sender_id, subscription_code):
    return {
        "signature": "",
        "header": header("unsubscribe", sender_id),
        "message": {
            "transaction_id": f"txn-unsub-{sender_id}",
            "unsubscribe_request": [{
                "reference_id": "ref-unsub-1", "timestamp": "2026-12-10T11:00:00Z",
                "subscription_id": subscription_code,
            }],
        },
    }


class SubscriptionApiTestCase(APITestCase):
    def setUp(self):
        super().setUp()
        self.subscriber = role_user("dci_sub_only", [SUBSCRIPTION_CREATE])

    def post(self, user, url, payload):
        client = APIClient()
        client.force_authenticate(user=user)
        return client.post(url, data=payload, format="json")

    def subscribe(self, user, sender_id):
        response = self.post(user, SUBSCRIBE_URL, subscribe_payload(sender_id))
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        return DCISubscription.objects.get(sender_id=sender_id, is_deleted=False)


class SubscriptionRightTest(SubscriptionApiTestCase):
    def test_the_subscription_right_is_declared_and_named(self):
        self.assertEqual(ApiDciConfig.gql_dci_subscription_create_perms, [SUBSCRIPTION_CREATE])
        self.assertEqual(right_id_for_permission_name("api_dci.add_dcisubscription"), int(SUBSCRIPTION_CREATE))
        self.assertTrue(self.subscriber.has_perm("api_dci.add_dcisubscription"))
        self.assertFalse(self.subscriber.has_perm("api_dci.view_dci_person"))

    def test_an_account_holding_only_the_subscription_right_subscribes_and_unsubscribes(self):
        subscription = self.subscribe(self.subscriber, "programme-a")
        self.assertEqual(subscription.status, DCISubscription.SubscriptionStatus.ACTIVE)
        self.assertEqual(subscription.user_created_id, self.subscriber.id)

        response = self.post(self.subscriber, UNSUBSCRIBE_URL,
                             unsubscribe_payload("programme-a", subscription.subscription_code))

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        self.assertEqual(response.json()["message"]["ack_status"], "ACK")
        subscription.refresh_from_db()
        self.assertEqual(subscription.status, DCISubscription.SubscriptionStatus.INACTIVE)

    def test_the_person_query_right_alone_opens_neither_subscribe_nor_unsubscribe(self):
        person_reader = role_user("dci_person_reader", [PERSON_QUERY])
        subscription = self.subscribe(self.subscriber, "programme-a")

        subscribe = self.post(person_reader, SUBSCRIBE_URL, subscribe_payload("programme-b"))
        unsubscribe = self.post(person_reader, UNSUBSCRIBE_URL,
                                unsubscribe_payload("programme-a", subscription.subscription_code))

        self.assertEqual(subscribe.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(unsubscribe.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(DCISubscription.objects.filter(sender_id="programme-b").exists())
        subscription.refresh_from_db()
        self.assertEqual(subscription.status, DCISubscription.SubscriptionStatus.ACTIVE)


def comparable(response):
    """The answer less its timestamps."""
    body = response.json()
    del body["header"]["message_ts"]
    del body["message"]["timestamp"]
    return response.status_code, body


class UnsubscribeOwnershipTest(SubscriptionApiTestCase):
    def setUp(self):
        super().setUp()
        self.owner = role_user("dci_sub_owner", [SUBSCRIPTION_CREATE])
        self.subscription = self.subscribe(self.owner, "programme-owner")

    def unsubscribe_as(self, user, code):
        with self.assertLogs("api_dci.views.subscription_viewset", level="INFO") as logs:
            response = self.post(user, UNSUBSCRIBE_URL, unsubscribe_payload("programme-owner", code))
        return response, logs.output

    def test_another_accounts_code_answers_as_an_unknown_code_and_stays_active(self):
        before = DCISubscription.objects.values("status", "version", "user_updated_id", "date_updated").get(
            id=self.subscription.id)

        other = self.unsubscribe_as(self.subscriber, self.subscription.subscription_code)
        unknown = self.unsubscribe_as(self.subscriber, "sub-unknown-code")

        self.assertEqual(comparable(other[0]), comparable(unknown[0]))
        self.assertEqual(other[1], unknown[1])
        self.assertEqual(DCISubscription.objects.values("status", "version", "user_updated_id", "date_updated").get(
            id=self.subscription.id), before)

    def test_a_superuser_unsubscribes_another_accounts_code(self):
        superuser = create_test_interactive_user(username="dci_sub_super", custom_props={"is_superuser": True})

        response, _ = self.unsubscribe_as(superuser, self.subscription.subscription_code)

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        self.subscription.refresh_from_db()
        self.assertEqual(self.subscription.status, DCISubscription.SubscriptionStatus.INACTIVE)
