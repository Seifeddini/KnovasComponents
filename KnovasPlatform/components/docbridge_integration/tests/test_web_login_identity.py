"""The search UI behind per-user email + password login (KC-B1-6).

This is the step that makes the identity package visible: until it lands, the
Platform still authenticates the whole firm with one shared credential.

MFA and OIDC are deliberately out — email and password only.
"""

import pytest

from conftest import PLATFORM_DB_TEST_DSN, platform_db_reachable

pytestmark = pytest.mark.skipif(
    not platform_db_reachable(),
    reason=f"No PostgreSQL at {PLATFORM_DB_TEST_DSN}",
)

from identity import users  # noqa: E402


@pytest.fixture
def anna(identity_repo):
    return identity_repo.create(
        email="anna@kanzlei.ch", display_name="Anna Meier",
        password="korrektes-pferd-batterie",
    )


def _login(client, email, password):
    page = client.get("/login")
    token = _csrf_from(page.data.decode("utf-8"))
    return client.post(
        "/login",
        data={"login_name": email, "password": password, "csrf_token": token},
        follow_redirects=False,
    )


def _csrf_from(html: str) -> str:
    marker = 'name="csrf_token" value="'
    start = html.index(marker) + len(marker)
    return html[start:html.index('"', start)]


def _visitor(app, forwarded):
    """A browser whose address reaches the app the way the entry proxy passes it on."""
    client = app.test_client()
    client.environ_base["HTTP_X_FORWARDED_FOR"] = forwarded
    return client


class TestSigningIn:
    def test_the_search_page_redirects_an_anonymous_visitor_to_login(self, identity_client):
        response = identity_client.get("/")
        assert response.status_code == 302
        assert "/login" in response.headers["Location"]

    def test_an_api_call_from_an_anonymous_visitor_is_401_not_a_redirect(self, identity_client):
        assert identity_client.post("/api/search", json={"query": "x"}).status_code == 401

    def test_the_right_email_and_password_sign_in(self, identity_client, anna):
        response = _login(identity_client, "anna@kanzlei.ch", "korrektes-pferd-batterie")
        assert response.status_code == 302

    def test_after_signing_in_the_search_page_is_served(self, identity_client, anna):
        _login(identity_client, "anna@kanzlei.ch", "korrektes-pferd-batterie")
        assert identity_client.get("/").status_code == 200

    def test_the_email_is_matched_case_insensitively(self, identity_client, anna):
        assert _login(identity_client, "Anna@Kanzlei.CH",
                      "korrektes-pferd-batterie").status_code == 302

    def test_a_wrong_password_does_not_sign_in(self, identity_client, anna):
        response = _login(identity_client, "anna@kanzlei.ch", "falsch-falsch-falsch")
        assert response.status_code == 200  # the form again, not a redirect

    def test_an_unknown_address_gives_the_same_message_as_a_wrong_password(
        self, identity_client, anna
    ):
        """The login form must not reveal who has an account."""
        wrong_password = _login(identity_client, "anna@kanzlei.ch", "falsch-falsch-falsch")
        no_account = _login(identity_client, "niemand@kanzlei.ch", "falsch-falsch-falsch")
        assert wrong_password.data == no_account.data

    def test_a_disabled_account_cannot_sign_in(self, identity_client, identity_repo, anna):
        identity_repo.disable(anna.id)
        assert _login(identity_client, "anna@kanzlei.ch",
                      "korrektes-pferd-batterie").status_code == 200


class TestTheSessionIsServerSide:
    def test_disabling_the_account_ends_the_live_session(
        self, identity_client, identity_repo, anna
    ):
        """The whole point of B1's leaver rule: not at cookie expiry, now."""
        _login(identity_client, "anna@kanzlei.ch", "korrektes-pferd-batterie")
        assert identity_client.get("/").status_code == 200
        identity_repo.disable(anna.id)
        assert identity_client.get("/").status_code == 302

    def test_signing_out_ends_the_session(self, identity_client, anna):
        _login(identity_client, "anna@kanzlei.ch", "korrektes-pferd-batterie")
        # settings.html carries the logout form and its hidden token.
        page = identity_client.get("/settings")
        identity_client.post("/logout", data={"csrf_token": _csrf_from(page.data.decode())})
        assert identity_client.get("/").status_code == 302

    def test_a_forged_session_cookie_does_not_authenticate(self, identity_client, anna):
        identity_client.set_cookie("session", "not-a-real-session")
        assert identity_client.get("/").status_code == 302


class TestWrongSignIns:
    """The limit is the visitor's own. Behind the entry proxy every connection comes from the proxy's address; the
    visitor's is the one the proxy added to X-Forwarded-For."""

    OFFICE, ELSEWHERE = "198.51.100.4", "203.0.113.9"

    def test_the_wrong_sign_ins_of_one_visitor_stop_nobody_else(self, identity_app, anna):
        other = _visitor(identity_app, self.ELSEWHERE)
        for _ in range(11):
            _login(other, "niemand@kanzlei.ch", "falsch-falsch-falsch")
        assert _login(other, "niemand@kanzlei.ch", "falsch-falsch-falsch").status_code == 429
        assert _login(_visitor(identity_app, self.OFFICE), "anna@kanzlei.ch",
                      "korrektes-pferd-batterie").status_code == 302

    def test_a_colleague_in_the_same_office_still_signs_in(self, identity_app, anna):
        for _ in range(6):
            _login(_visitor(identity_app, self.OFFICE), "ben@kanzlei.ch", "falsch-falsch-falsch")
        assert _login(_visitor(identity_app, self.OFFICE), "anna@kanzlei.ch",
                      "korrektes-pferd-batterie").status_code == 302

    def test_an_address_the_visitor_writes_into_the_header_gives_no_new_count(self, identity_app):
        answers = [_login(_visitor(identity_app, f"192.0.2.{n}, {self.ELSEWHERE}"), "niemand@kanzlei.ch",
                          "falsch-falsch-falsch").status_code for n in range(6)]
        assert answers == [200] * 5 + [429]

    def test_a_right_password_starts_the_count_again(self, identity_app, anna):
        for _ in range(2):
            for _ in range(4):
                assert _login(_visitor(identity_app, self.OFFICE), "anna@kanzlei.ch",
                              "falsch-falsch-falsch").status_code == 200
            assert _login(_visitor(identity_app, self.OFFICE), "anna@kanzlei.ch",
                          "korrektes-pferd-batterie").status_code == 302

    def test_the_log_names_no_address(self, identity_app, caplog):
        visitor = _visitor(identity_app, self.ELSEWHERE)
        for _ in range(6):
            _login(visitor, "niemand@kanzlei.ch", "falsch-falsch-falsch")
        lines = [r.getMessage() for r in caplog.records if r.name == "web_interface.app"]
        assert any("too many failed attempts" in line for line in lines)
        assert not any(self.ELSEWHERE in line for line in lines)


class TestWhereAPersonHasSignedInBefore:
    """Too many wrong passwords lock an account, except at the addresses its owner has signed in from."""

    OFFICE, ELSEWHERE, HOTEL = "198.51.100.4", "203.0.113.9", "192.0.2.7"
    RIGHT, WRONG = "korrektes-pferd-batterie", "falsch-falsch-falsch"

    @pytest.fixture
    def office(self, identity_app, identity_repo, anna):
        """Anna's browser, signed in at the office. Her account was then locked from elsewhere."""
        office = _visitor(identity_app, self.OFFICE)
        assert _login(office, anna.email, self.RIGHT).status_code == 302
        for _ in range(users.MAX_FAILED_ATTEMPTS):
            assert _login(_visitor(identity_app, self.ELSEWHERE), anna.email, self.WRONG).status_code == 200
        assert identity_repo.get(anna.id).is_locked
        return office

    @staticmethod
    def _change_password(client, current, new="ein-ganz-neues-passwort"):
        page = client.get("/account/password")
        return client.post("/account/password", data={
            "current_password": current, "new_password": new,
            "csrf_token": _csrf_from(page.data.decode("utf-8"))})

    def test_the_open_session_goes_on(self, office):
        assert office.get("/").status_code == 200

    def test_they_sign_in_again_there_and_stay_signed_in(self, identity_app, anna, office):
        again = _visitor(identity_app, self.OFFICE)
        assert _login(again, anna.email, self.RIGHT).status_code == 302
        assert again.get("/").status_code == 200

    def test_everywhere_else_the_right_password_reads_like_a_wrong_one(self, identity_app, anna, office):
        hotel = _visitor(identity_app, self.HOTEL)
        right = _login(hotel, anna.email, self.RIGHT)
        wrong = _login(hotel, "niemand@kanzlei.ch", self.WRONG)
        assert (right.status_code, right.data) == (200, wrong.data)

    def test_the_form_closes_there_after_five_wrong_passwords(self, identity_app, anna, office):
        answers = [_login(_visitor(identity_app, self.OFFICE), anna.email, password).status_code
                   for password in [self.WRONG] * 5 + [self.RIGHT]]
        assert answers == [200] * 5 + [429]

    def test_they_can_change_their_password_there(self, identity_app, anna, office):
        answers = [self._change_password(office, current).status_code for current in [self.WRONG] * 4 + [self.RIGHT]]
        assert answers == [400] * 4 + [200]
        # The new password opens the account everywhere, and the count of wrong ones starts again.
        assert _login(_visitor(identity_app, self.HOTEL), anna.email, "ein-ganz-neues-passwort").status_code == 302
        answers = [_login(_visitor(identity_app, self.OFFICE), anna.email, password).status_code
                   for password in [self.WRONG, "ein-ganz-neues-passwort"]]
        assert answers == [200, 302]

    def test_a_wrong_current_password_counts_like_a_wrong_sign_in(self, identity_app, anna, office):
        answers = [self._change_password(office, current).status_code for current in [self.WRONG] * 5 + [self.RIGHT]]
        assert answers == [400] * 5 + [429]
        assert _login(_visitor(identity_app, self.OFFICE), anna.email, self.RIGHT).status_code == 429


class TestTheSharedLoginIsGone:
    def test_the_old_shared_credential_no_longer_works(self, identity_client):
        assert _login(identity_client, "healthuser", "healthpass123").status_code == 200

    def test_starting_with_both_identity_and_a_shared_login_is_refused(self, tmp_path, monkeypatch):
        """A deployment must not silently run both auth paths after an upgrade."""
        from web_interface import app as web_app
        config_path = tmp_path / "config.yaml"
        config_path.write_text(
            'web:\n'
            '  secret_key: "a-strong-secret-for-tests-0123456789"\n'
            '  login:\n'
            '    enabled: true\n'
            '    username: "company"\n'
            '    password: "a-real-shared-password"\n'
            'identity:\n'
            '  enabled: true\n'
            'api:\n'
            '  base_url: "http://example.test"\n',
            encoding="utf-8",
        )
        with pytest.raises(RuntimeError, match="(?i)shared"):
            web_app.create_app(str(config_path))


class TestWhoIsSignedIn:
    def test_the_page_shows_the_signed_in_person(self, identity_client, anna):
        _login(identity_client, "anna@kanzlei.ch", "korrektes-pferd-batterie")
        assert "Anna Meier" in identity_client.get("/settings").data.decode("utf-8")

    def test_a_forced_password_change_redirects_to_the_change_form(
        self, identity_client, identity_repo
    ):
        identity_repo.create(email="chef@kanzlei.ch", display_name="Chef",
                             password="korrektes-pferd-batterie",
                             must_change_password=True)
        _login(identity_client, "chef@kanzlei.ch", "korrektes-pferd-batterie")
        response = identity_client.get("/")
        assert response.status_code == 302
        assert "/account/password" in response.headers["Location"]

    def test_changing_the_password_clears_the_block(self, identity_client, identity_repo):
        identity_repo.create(email="chef@kanzlei.ch", display_name="Chef",
                             password="korrektes-pferd-batterie",
                             must_change_password=True)
        _login(identity_client, "chef@kanzlei.ch", "korrektes-pferd-batterie")
        page = identity_client.get("/account/password")
        identity_client.post(
            "/account/password",
            data={
                "current_password": "korrektes-pferd-batterie",
                "new_password": "ein-ganz-neues-passwort",
                "csrf_token": _csrf_from(page.data.decode("utf-8")),
            },
        )
        assert identity_client.get("/").status_code == 200
