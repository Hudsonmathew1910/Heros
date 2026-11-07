import base64
import json
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import requests
from django.core.cache import cache
from django.db import connection as db_connection
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from backend.models import User

from . import github_validation as validate
from .github_client import API_BASE
from .models import GitHubConnection

TOKEN = "gho_super_secret_token_value"
SHA_A = "a" * 40
SHA_B = "b" * 40
SHA_C = "c" * 40
SHA_D = "d" * 40
TEST_KEY = "MDEyMzQ1Njc4OTAxMjM0NTY3ODkwMTIzNDU2Nzg5MDE="


def fake_response(status=200, payload=None, headers=None):
    response = MagicMock()
    response.status_code = status
    response.headers = headers or {}
    response.content = b"" if payload is None else json.dumps(payload).encode()
    response.json.side_effect = (lambda: payload) if payload is not None else ValueError()
    response.iter_content.side_effect = lambda size: [response.content]
    return response


class Routes:
    """A small stand-in for GitHub. Records every call and fails on an unexpected one."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        key = f"{method} {url.replace(API_BASE, '')}"
        for pattern, response in self.routes.items():
            if key == pattern or key.split("?")[0] == pattern:
                return response
        raise AssertionError(f"Unexpected GitHub call: {key}")


@override_settings(
    GITHUB_CLIENT_ID="client-id",
    GITHUB_CLIENT_SECRET="client-secret",
    ENCRYPTION_KEY=TEST_KEY.encode(),
)
class GitHubTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create(name="Ada", email="ada@example.com", password_hash="unused")
        self.other = User.objects.create(name="Bo", email="bo@example.com", password_hash="unused")
        self.sign_in()

    def sign_in(self, user=None):
        session = self.client.session
        session["user_id"] = str((user or self.user).user_id)
        session.save()

    def link(self, user=None):
        return GitHubConnection.objects.create(
            user=user or self.user, access_token=TOKEN, github_login="ada", github_id=1,
        )

    def post(self, name, body):
        return self.client.post(reverse(name), data=json.dumps(body), content_type="application/json")

    def github(self, routes):
        stub = Routes(routes)
        return stub, patch("codebmax.github_client.requests.request", side_effect=stub)


class SignInTests(GitHubTestCase):
    def begin(self):
        response = self.client.get(reverse("codebmax_github_connect"))
        self.assertEqual(response.status_code, 302)
        return response["Location"]

    def test_connect_sends_user_to_github_with_state(self):
        query = parse_qs(urlparse(self.begin()).query)
        self.assertEqual(query["client_id"], ["client-id"])
        self.assertEqual(query["scope"], ["repo read:user"])
        self.assertGreater(len(query["state"][0]), 30)
        self.assertTrue(query["redirect_uri"][0].endswith("/codebmax/github/callback/"))

    def test_connect_requires_login(self):
        response = Client().get(reverse("codebmax_github_connect"))
        self.assertEqual(response["Location"], "/?action=login")

    @override_settings(GITHUB_CLIENT_ID="", GITHUB_CLIENT_SECRET="")
    def test_connect_without_configuration_returns_to_editor(self):
        self.assertIn("github=unavailable", self.client.get(reverse("codebmax_github_connect"))["Location"])

    def test_callback_rejects_wrong_state(self):
        self.begin()
        with patch("codebmax.github_client.requests.request") as call:
            response = self.client.get(reverse("codebmax_github_callback"), {"state": "wrong", "code": "abc"})
        self.assertIn("github=error", response["Location"])
        call.assert_not_called()
        self.assertFalse(GitHubConnection.objects.exists())

    def test_callback_rejects_missing_session_state(self):
        with patch("codebmax.github_client.requests.request") as call:
            response = self.client.get(reverse("codebmax_github_callback"), {"state": "x", "code": "abc"})
        self.assertIn("github=error", response["Location"])
        call.assert_not_called()

    def complete(self, state):
        stub, patcher = self.github({
            "POST https://github.com/login/oauth/access_token": fake_response(payload={"access_token": TOKEN, "scope": "repo"}),
            "GET /user": fake_response(payload={"login": "ada", "id": 7}),
        })
        with patcher:
            return stub, self.client.get(reverse("codebmax_github_callback"), {"state": state, "code": "abc"})

    def test_successful_callback_stores_an_encrypted_token(self):
        state = parse_qs(urlparse(self.begin()).query)["state"][0]
        stub, response = self.complete(state)
        self.assertIn("github=connected", response["Location"])
        connection = GitHubConnection.objects.get(user=self.user)
        self.assertEqual(connection.access_token, TOKEN)
        self.assertEqual(connection.github_login, "ada")
        with db_connection.cursor() as cursor:
            cursor.execute("SELECT access_token FROM codebmax_githubconnection")
            stored = cursor.fetchone()[0]
        self.assertNotIn(TOKEN, stored)
        self.assertNotIn(TOKEN, str(connection))

    def test_state_works_only_once(self):
        state = parse_qs(urlparse(self.begin()).query)["state"][0]
        self.complete(state)
        GitHubConnection.objects.all().delete()
        with patch("codebmax.github_client.requests.request") as call:
            response = self.client.get(reverse("codebmax_github_callback"), {"state": state, "code": "abc"})
        self.assertIn("github=error", response["Location"])
        call.assert_not_called()

    def test_user_declining_is_reported(self):
        state = parse_qs(urlparse(self.begin()).query)["state"][0]
        response = self.client.get(reverse("codebmax_github_callback"), {"state": state, "error": "access_denied"})
        self.assertIn("github=denied", response["Location"])

    def test_github_oauth_error_does_not_connect(self):
        state = parse_qs(urlparse(self.begin()).query)["state"][0]
        stub, patcher = self.github({
            "POST https://github.com/login/oauth/access_token": fake_response(payload={"error": "bad_verification_code"}),
        })
        with patcher, self.assertLogs("hero_ai.views", level="WARNING"):
            response = self.client.get(reverse("codebmax_github_callback"), {"state": state, "code": "abc"})
        self.assertIn("github=error", response["Location"])
        self.assertFalse(GitHubConnection.objects.exists())


class AccessTests(GitHubTestCase):
    GET_ROUTES = ["status", "repos", "branches", "tree", "blob"]
    POST_ROUTES = ["disconnect", "commit", "pull"]

    def test_every_api_route_requires_login(self):
        guest = Client()
        for name in self.GET_ROUTES:
            self.assertEqual(guest.get(reverse(f"codebmax_github_{name}")).status_code, 401, name)
        for name in self.POST_ROUTES:
            self.assertEqual(guest.post(reverse(f"codebmax_github_{name}")).status_code, 401, name)

    def test_session_key_header_is_not_accepted(self):
        session_key = self.client.session.session_key
        guest = Client()
        response = guest.get(reverse("codebmax_github_status"), headers={"X-Session-Id": session_key})
        self.assertEqual(response.status_code, 401)

    def test_post_routes_enforce_csrf(self):
        strict = Client(enforce_csrf_checks=True)
        session = strict.session
        session["user_id"] = str(self.user.user_id)
        session.save()
        for name in self.POST_ROUTES:
            response = strict.post(reverse(f"codebmax_github_{name}"), data="{}", content_type="application/json")
            self.assertEqual(response.status_code, 403, name)

    def test_methods_are_restricted(self):
        for name in self.GET_ROUTES:
            self.assertEqual(self.client.post(reverse(f"codebmax_github_{name}")).status_code, 405, name)
        for name in self.POST_ROUTES:
            self.assertEqual(self.client.get(reverse(f"codebmax_github_{name}")).status_code, 405, name)

    def test_not_connected_is_reported(self):
        response = self.client.get(reverse("codebmax_github_repos"))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], "not_connected")

    def test_users_only_use_their_own_token(self):
        self.link(self.other)
        self.assertEqual(self.client.get(reverse("codebmax_github_repos")).status_code, 403)

    def test_status_never_returns_the_token(self):
        self.link()
        response = self.client.get(reverse("codebmax_github_status"))
        self.assertEqual(response.json()["login"], "ada")
        self.assertNotIn(TOKEN, response.content.decode())

    def test_security_headers_on_api_responses(self):
        response = self.client.get(reverse("codebmax_github_status"))
        self.assertEqual(response["X-Frame-Options"], "DENY")
        self.assertIn("default-src 'none'", response["Content-Security-Policy"])
        self.assertIn("no-store", response["Cache-Control"])

    def test_write_routes_are_rate_limited(self):
        self.link()
        for _ in range(30):
            self.post("codebmax_github_pull", {})
        response = self.post("codebmax_github_pull", {})
        self.assertEqual(response.status_code, 429)


class ReadTests(GitHubTestCase):
    def setUp(self):
        super().setUp()
        self.link()

    def test_repos_are_listed_with_only_needed_fields(self):
        stub, patcher = self.github({"GET /user/repos": fake_response(payload=[{
            "owner": {"login": "ada"}, "name": "site", "private": True, "default_branch": "main",
            "permissions": {"push": True}, "clone_url": "should-not-pass-through",
        }])})
        with patcher:
            data = self.client.get(reverse("codebmax_github_repos")).json()
        self.assertEqual(data["repos"], [
            {"owner": "ada", "name": "site", "private": True, "default_branch": "main", "can_push": True},
        ])
        self.assertEqual(stub.calls[0][2]["headers"]["Authorization"], f"Bearer {TOKEN}")
        self.assertFalse(stub.calls[0][2]["allow_redirects"])

    def test_tree_lists_files_only(self):
        stub, patcher = self.github({
            "GET /repos/ada/site/git/ref/heads/feature/x": fake_response(payload={"object": {"sha": SHA_A}}),
            f"GET /repos/ada/site/git/trees/{SHA_A}": fake_response(payload={"truncated": False, "tree": [
                {"path": "src", "type": "tree", "sha": SHA_B},
                {"path": "src/a.py", "type": "blob", "sha": SHA_B, "size": 5, "mode": "100755"},
            ]}),
        })
        with patcher:
            data = self.client.get(
                reverse("codebmax_github_tree"), {"owner": "ada", "repo": "site", "branch": "feature/x"},
            ).json()
        self.assertEqual(data["head_sha"], SHA_A)
        self.assertEqual(data["entries"], [{"path": "src/a.py", "sha": SHA_B, "size": 5, "mode": "100755"}])

    def test_empty_repository_gets_a_clear_message(self):
        stub, patcher = self.github({
            "GET /repos/ada/site/git/ref/heads/main": fake_response(409, {"message": "Git Repository is empty."}),
        })
        with patcher:
            response = self.client.get(
                reverse("codebmax_github_tree"), {"owner": "ada", "repo": "site", "branch": "main"},
            )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "empty_repo")
        self.assertIn("empty", response.json()["message"])

    def test_blob_returns_base64(self):
        encoded = base64.b64encode(b"hello").decode()
        stub, patcher = self.github({
            f"GET /repos/ada/site/git/blobs/{SHA_A}": fake_response(payload={"encoding": "base64", "content": encoded}),
        })
        with patcher:
            data = self.client.get(reverse("codebmax_github_blob"), {"owner": "ada", "repo": "site", "sha": SHA_A}).json()
        self.assertEqual(data["content"], encoded)

    def test_oversized_blob_is_refused(self):
        huge = fake_response(payload={"encoding": "base64"})
        huge.iter_content.side_effect = lambda size: [b"x" * (4 * 1024 * 1024)] * 3
        stub, patcher = self.github({f"GET /repos/ada/site/git/blobs/{SHA_A}": huge})
        with patcher:
            response = self.client.get(reverse("codebmax_github_blob"), {"owner": "ada", "repo": "site", "sha": SHA_A})
        self.assertEqual(response.status_code, 413)
        huge.close.assert_called()

    def test_injected_values_never_reach_github(self):
        attacks = [
            {"owner": "../../user", "repo": "x", "branch": "main"},
            {"owner": "ada", "repo": "..", "branch": "main"},
            {"owner": "ada", "repo": "a/b", "branch": "main"},
            {"owner": "ada", "repo": "x", "branch": "../../../user"},
            {"owner": "ada", "repo": "x", "branch": "main?x=1"},
            {"owner": "ada@evil.com", "repo": "x", "branch": "main"},
        ]
        with patch("codebmax.github_client.requests.request") as call:
            for params in attacks:
                self.assertEqual(self.client.get(reverse("codebmax_github_tree"), params).status_code, 400, params)
            response = self.client.get(
                reverse("codebmax_github_blob"), {"owner": "ada", "repo": "x", "sha": "../../user"},
            )
            self.assertEqual(response.status_code, 400)
        call.assert_not_called()

    def test_revoked_token_is_deleted(self):
        stub, patcher = self.github({"GET /user/repos": fake_response(401, {"message": "Bad credentials"})})
        with patcher:
            response = self.client.get(reverse("codebmax_github_repos"))
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["code"], "reconnect")
        self.assertFalse(GitHubConnection.objects.filter(user=self.user).exists())

    def test_github_failures_become_safe_messages(self):
        cases = [
            (fake_response(404, {"message": "Not Found"}), 404),
            (fake_response(403, {"message": "x"}, {"X-RateLimit-Remaining": "0"}), 429),
            (fake_response(403, {"message": "nope"}), 403),
            (fake_response(301, {"url": "https://evil.example"}), 404),
            (fake_response(500, {"message": "secret internal detail"}), 502),
        ]
        for github_response, expected in cases:
            stub, patcher = self.github({"GET /user/repos": github_response})
            with patcher, self.settings(LOGGING_CONFIG=None):
                response = self.client.get(reverse("codebmax_github_repos"))
            self.assertEqual(response.status_code, expected)
            self.assertNotIn("secret internal", response.content.decode())

    def test_timeout_and_network_errors_are_handled(self):
        for error, expected in ((requests.Timeout(), 504), (requests.ConnectionError(TOKEN), 502)):
            with patch("codebmax.github_client.requests.request", side_effect=error):
                response = self.client.get(reverse("codebmax_github_repos"))
            self.assertEqual(response.status_code, expected)
            self.assertNotIn(TOKEN, response.content.decode())

    def test_unexpected_response_shape_is_a_safe_error(self):
        stub, patcher = self.github({"GET /user/repos": fake_response(payload=[{"unexpected": True}])})
        with patcher, self.assertLogs("hero_ai.views", level="ERROR"):
            response = self.client.get(reverse("codebmax_github_repos"))
        self.assertEqual(response.status_code, 500)


class CommitTests(GitHubTestCase):
    def setUp(self):
        super().setUp()
        self.link()
        self.body = {
            "owner": "ada", "repo": "site", "branch": "main", "base_sha": SHA_A, "message": "Update",
            "files": [{"path": "a.py", "content": "print(1)\n", "mode": "100755"}],
            "deletes": ["old.py"],
        }

    def routes(self, head=SHA_A, **extra):
        return {
            "GET /repos/ada/site/git/ref/heads/main": fake_response(payload={"object": {"sha": head}}),
            f"GET /repos/ada/site/git/commits/{SHA_A}": fake_response(payload={"tree": {"sha": SHA_B}}),
            "POST /repos/ada/site/git/trees": fake_response(201, {"sha": SHA_C}),
            "POST /repos/ada/site/git/commits": fake_response(201, {"sha": SHA_D}),
            "PATCH /repos/ada/site/git/refs/heads/main": fake_response(payload={"object": {"sha": SHA_D}}),
            **extra,
        }

    def test_commit_updates_the_branch_without_force(self):
        stub, patcher = self.github(self.routes())
        with patcher:
            response = self.post("codebmax_github_commit", self.body)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["commit_sha"], SHA_D)
        calls = {f"{method} {url.replace(API_BASE, '')}": kwargs for method, url, kwargs in stub.calls}
        tree = calls["POST /repos/ada/site/git/trees"]["json"]
        self.assertEqual(tree["base_tree"], SHA_B)
        self.assertEqual(tree["tree"][0]["content"], "print(1)\n")
        self.assertEqual(tree["tree"][0]["mode"], "100755")
        self.assertIsNone(tree["tree"][1]["sha"])
        self.assertEqual(calls["POST /repos/ada/site/git/commits"]["json"]["parents"], [SHA_A])
        self.assertIs(calls["PATCH /repos/ada/site/git/refs/heads/main"]["json"]["force"], False)

    def test_stale_branch_is_never_overwritten(self):
        stub, patcher = self.github(self.routes(head=SHA_B))
        with patcher:
            response = self.post("codebmax_github_commit", self.body)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "stale")
        self.assertEqual([call[0] for call in stub.calls], ["GET"])

    def test_commit_to_a_new_branch(self):
        stub, patcher = self.github(self.routes(**{"POST /repos/ada/site/git/refs": fake_response(201, {})}))
        with patcher:
            response = self.post("codebmax_github_commit", {**self.body, "new_branch": "feature/x"})
        self.assertEqual(response.json()["branch"], "feature/x")
        ref_call = [call for call in stub.calls if call[1].endswith("/git/refs")][0]
        self.assertEqual(ref_call[2]["json"]["ref"], "refs/heads/feature/x")

    def test_rename_reuses_existing_content(self):
        body = {**self.body, "files": [{"path": "new.py", "sha": SHA_B, "mode": "100644"}]}
        stub, patcher = self.github(self.routes())
        with patcher:
            self.assertEqual(self.post("codebmax_github_commit", body).status_code, 200)
        tree_call = [call for call in stub.calls if call[1].endswith("/git/trees")][0]
        self.assertEqual(tree_call[2]["json"]["tree"][0]["sha"], SHA_B)

    def test_invalid_commits_never_reach_github(self):
        bad = [
            {"message": "   "},
            {"files": [], "deletes": []},
            {"files": [{"path": "../evil", "content": "x"}]},
            {"files": [{"path": ".git/config", "content": "x"}]},
            {"files": [{"path": "a/.GIT/hooks", "content": "x"}]},
            {"files": [{"path": "/abs", "content": "x"}]},
            {"files": [{"path": "a\\b", "content": "x"}]},
            {"files": [{"path": "a", "content": "x", "mode": "120000"}]},
            {"files": [{"path": "a", "content": 5}]},
            {"deletes": ["../../x"]},
            {"files": [{"path": "same", "content": "x"}], "deletes": ["same"]},
            {"base_sha": "main"},
            {"new_branch": "bad..name"},
            {"files": [{"path": f"f{i}", "content": ""} for i in range(201)]},
        ]
        with patch("codebmax.github_client.requests.request") as call:
            for change in bad:
                self.assertEqual(self.post("codebmax_github_commit", {**self.body, **change}).status_code, 400, change)
            malformed = self.client.post(reverse("codebmax_github_commit"), data="{oops", content_type="application/json")
            self.assertEqual(malformed.status_code, 400)
        call.assert_not_called()

    def test_oversized_commit_is_refused(self):
        with self.assertRaises(validate.ValidationFailed):
            validate.commit_changes([{"path": "a", "content": "x" * (validate.MAX_COMMIT_CHARS + 1)}], [])

    def test_workflow_permission_error_is_explained(self):
        routes = self.routes(**{
            "POST /repos/ada/site/git/trees": fake_response(403, {"message": "refusing to allow an OAuth App to create or update workflow"}),
        })
        stub, patcher = self.github(routes)
        with patcher:
            response = self.post("codebmax_github_commit", self.body)
        self.assertEqual(response.json()["code"], "workflow_scope")


class BranchNameTests(TestCase):
    def test_valid_names(self):
        for name in ("main", "feature/login", "fix-1.2", "user/a_b"):
            self.assertEqual(validate.branch(name), name)

    def test_invalid_names(self):
        for name in ("", "-x", "/x", "x/", "a..b", "a b", "a~b", "a^b", "a:b", "a?b", "a*b", "a[b", "a\\b",
                     "x.lock", "a//b", ".hidden", "a/.b", "@", "a@{b", "x.", None, 5):
            with self.assertRaises(validate.ValidationFailed, msg=name):
                validate.branch(name)


class PullRequestAndDisconnectTests(GitHubTestCase):
    def setUp(self):
        super().setUp()
        self.link()

    def test_pull_request_link_is_built_by_the_server(self):
        stub, patcher = self.github({"POST /repos/ada/site/pulls": fake_response(201, {
            "number": 12, "html_url": "https://evil.example/phish",
        })})
        with patcher:
            data = self.post("codebmax_github_pull", {
                "owner": "ada", "repo": "site", "head": "feature/x", "base": "main", "title": "Add it",
            }).json()
        self.assertEqual(data["url"], "https://github.com/ada/site/pull/12")

    def test_pull_request_needs_two_branches(self):
        response = self.post("codebmax_github_pull", {
            "owner": "ada", "repo": "site", "head": "main", "base": "main", "title": "x",
        })
        self.assertEqual(response.status_code, 400)

    def test_disconnect_revokes_and_deletes(self):
        stub, patcher = self.github({"DELETE /applications/client-id/grant": fake_response(204)})
        with patcher:
            data = self.post("codebmax_github_disconnect", {}).json()
        self.assertTrue(data["revoked"])
        self.assertFalse(GitHubConnection.objects.filter(user=self.user).exists())
        self.assertEqual(stub.calls[0][2]["auth"], ("client-id", "client-secret"))

    def test_disconnect_deletes_locally_even_if_github_is_down(self):
        with patch("codebmax.github_client.requests.request", side_effect=requests.ConnectionError()):
            with self.assertLogs("hero_ai.views", level="WARNING"):
                data = self.post("codebmax_github_disconnect", {}).json()
        self.assertFalse(data["revoked"])
        self.assertFalse(GitHubConnection.objects.filter(user=self.user).exists())
