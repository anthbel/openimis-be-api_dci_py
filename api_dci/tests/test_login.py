"""The name and the password given decide a sign-in at login/, whatever the request carries besides."""
import base64

from django.conf import settings
from django.contrib.auth import SESSION_KEY
from django.test import override_settings
from graphql_jwt.settings import jwt_settings
from rest_framework.test import APIClient, APITestCase

from core.models import User
from core.test_helpers import create_test_interactive_user, create_test_technical_user

PASSWORD = "S3cret!pass"
BACKEND = "django.contrib.auth.backends.ModelBackend"


def bearer(token):
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


@override_settings(AXES_ENABLED=False)
class LoginTestCase(APITestCase):
    url = f"/{settings.SITE_ROOT()}api_dci/login/"
    user_url = f"/{settings.SITE_ROOT()}core/users/current_user/"

    @classmethod
    def setUpTestData(cls):
        create_test_interactive_user(username="dci_admin", password=PASSWORD)
        create_test_interactive_user(
            username="dci_agent", password=PASSWORD, custom_props={"is_superuser": False}
        )
        account = create_test_technical_user(username="dci_service").t_user
        account.set_password(PASSWORD)
        account.save()

    def client_with(self, session=None, token_cookie=None):
        client = APIClient(enforce_csrf_checks=True)
        if session:
            client.force_login(User.objects.get(username=session), backend=BACKEND)
        if token_cookie:
            client.cookies[jwt_settings.JWT_COOKIE_NAME] = token_cookie
        return client

    def login(self, username, password=PASSWORD, client=None, headers=None):
        return (client or self.client_with()).post(
            self.url, {"username": username, "password": password}, format="json", **(headers or {})
        )

    def token(self, username):
        return self.login(username).json()["token"]

    def user_of(self, token):
        return self.client_with().get(self.user_url, **bearer(token)).json()["username"]

    @staticmethod
    def session_user(client):
        user_id = client.session.get(SESSION_KEY)
        return User.objects.get(pk=user_id).username if user_id else None


class LoginByPasswordTest(LoginTestCase):
    def requests(self):
        """Each way a client may carry a token or other credentials."""
        for name in ("dci_admin", "dci_agent"):
            token = self.token(name)
            yield f"the token of {name} in the header", self.client_with(), bearer(token)
            yield f"the token of {name} in the cookie", self.client_with(token_cookie=token), None
        yield "an unusable token in the header", self.client_with(), bearer("not-a-token")
        yield "an unusable token in the cookie", self.client_with(token_cookie="not-a-token"), None
        credentials = base64.b64encode(b"dci_admin:wrong").decode()
        yield "other Basic credentials", self.client_with(), {"HTTP_AUTHORIZATION": f"Basic {credentials}"}
        yield "nothing", self.client_with(), None

    def test_the_right_password_gives_a_token_of_the_user_named(self):
        for username in ("dci_admin", "dci_agent", "dci_service"):
            for carried, client, headers in self.requests():
                with self.subTest(carried, username=username):
                    response = self.login(username, client=client, headers=headers)

                    self.assertEqual(200, response.status_code, response.content)
                    self.assertEqual(username, self.user_of(response.json()["token"]))

    def test_a_wrong_password_gives_no_token_and_opens_no_session(self):
        for username in ("dci_admin", "dci_agent", "dci_service", "dci_nobody"):
            for carried, client, headers in self.requests():
                with self.subTest(carried, username=username):
                    response = self.login(username, "wrong", client, headers)

                    self.assertEqual(401, response.status_code)
                    self.assertNotIn("token", response.json())
                    self.assertIsNone(self.session_user(client))

    def test_a_sign_in_ends_the_session_of_another_user(self):
        client = self.client_with("dci_admin")
        header = bearer(self.token("dci_admin"))

        self.assertEqual(200, self.login("dci_agent", client=client, headers=header).status_code)

        self.assertIsNone(self.session_user(client))

    def test_a_refused_sign_in_leaves_the_session(self):
        client = self.client_with("dci_admin")
        header = bearer(self.token("dci_admin"))

        self.assertEqual(401, self.login("dci_agent", "wrong", client, header).status_code)

        self.assertEqual("dci_admin", self.session_user(client))


class LoginRefusedBeforeThePasswordTest(LoginTestCase):
    def test_a_session_needs_its_csrf_token(self):
        for carried, cookie in (
            ("nothing", None),
            ("a token in the cookie", self.token("dci_admin")),
            ("an unusable token in the cookie", "not-a-token"),
        ):
            with self.subTest(carried):
                client = self.client_with("dci_admin", cookie)

                response = self.login("dci_agent", client=client)

                self.assertEqual(403, response.status_code)
                self.assertEqual("dci_admin", self.session_user(client))

    def test_a_header_that_holds_no_token_does_not_stand_for_the_csrf_token(self):
        for header in ("Bearer", "Bearer ", "Bearer one two", "Bearerx token", "Token token", "Basic eDp5"):
            with self.subTest(header):
                client = self.client_with("dci_admin")

                response = self.login("dci_agent", client=client, headers={"HTTP_AUTHORIZATION": header})

                self.assertEqual(403, response.status_code)
                self.assertEqual("dci_admin", self.session_user(client))

    def test_a_session_with_its_csrf_token_signs_in_the_user_named(self):
        client = self.client_with("dci_admin", "not-a-token")
        client.cookies[settings.CSRF_COOKIE_NAME] = "a" * 32

        response = self.login("dci_agent", client=client, headers={"HTTP_X_CSRFTOKEN": "a" * 32})

        self.assertEqual(200, response.status_code, response.content)
        self.assertEqual("dci_agent", self.user_of(response.json()["token"]))
        self.assertIsNone(self.session_user(client))

    @override_settings(MODE="prod", RATELIMIT_RATE="1/h", RATELIMIT_GROUP="dci_login_test")
    def test_the_rate_limit_applies(self):
        self.assertEqual(200, self.login("dci_agent").status_code)

        self.assertEqual(429, self.login("dci_agent").status_code)
