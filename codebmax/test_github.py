import base64
import json
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import requests
from django.db import DatabaseError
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


class UpgradeRouteTests(GitHubTestCase):
    def setUp(self):
        super().setUp()
        self.link()
        self.repo = {"owner": "ada", "repo": "site"}

    def test_new_routes_require_login(self):
        guest = Client()
        for name in ("repo", "search", "commits", "file_at", "blame", "pulls", "pull_detail"):
            self.assertEqual(guest.get(reverse(f"codebmax_github_{name}")).status_code, 401, name)
        for name in ("pull_comment", "create_repo", "create_branch", "delete_branch"):
            self.assertEqual(guest.post(reverse(f"codebmax_github_{name}")).status_code, 401, name)

    def test_new_post_routes_enforce_csrf(self):
        strict = Client(enforce_csrf_checks=True)
        session = strict.session
        session["user_id"] = str(self.user.user_id)
        session.save()
        for name in ("pull_comment", "create_repo", "create_branch", "delete_branch"):
            response = strict.post(reverse(f"codebmax_github_{name}"), data="{}", content_type="application/json")
            self.assertEqual(response.status_code, 403, name)

    def test_search_cannot_add_qualifiers(self):
        stub, patcher = self.github({"GET /search/code": fake_response(payload={
            "total_count": 1,
            "items": [{"path": "a.py", "text_matches": [{"fragment": "needle"}], "url": "drop-me"}],
        })})
        with patcher:
            data = self.client.get(
                reverse("codebmax_github_search"), {**self.repo, "q": 'x" repo:victim/private'},
            ).json()
        self.assertEqual(data["items"], [{"path": "a.py", "fragments": ["needle"]}])
        sent = parse_qs(urlparse(stub.calls[0][1]).query)["q"][0]
        self.assertTrue(sent.endswith(" repo:ada/site"))
        self.assertTrue(sent.startswith('"x  repo:victim/private"'), sent)

    def test_search_is_rate_limited_to_github_limit(self):
        stub, patcher = self.github({"GET /search/code": fake_response(payload={"total_count": 0, "items": []})})
        with patcher:
            for _ in range(10):
                self.client.get(reverse("codebmax_github_search"), {**self.repo, "q": "a"})
            response = self.client.get(reverse("codebmax_github_search"), {**self.repo, "q": "a"})
        self.assertEqual(response.status_code, 429)

    def test_commits_are_trimmed(self):
        stub, patcher = self.github({"GET /repos/ada/site/commits": fake_response(payload=[{
            "sha": SHA_A,
            "commit": {"message": "First line\n\nBody", "author": {"name": "Ada", "date": "2026-01-01T00:00:00Z"}},
        }])})
        with patcher:
            data = self.client.get(
                reverse("codebmax_github_commits"), {**self.repo, "branch": "main", "path": "a/b.py"},
            ).json()
        self.assertEqual(data["commits"][0]["message"], "First line")
        self.assertEqual(parse_qs(urlparse(stub.calls[0][1]).query)["path"], ["a/b.py"])

    def test_file_at_rejects_traversal(self):
        with patch("codebmax.github_client.requests.request") as call:
            response = self.client.get(
                reverse("codebmax_github_file_at"), {**self.repo, "sha": SHA_A, "path": "../../secrets"},
            )
        self.assertEqual(response.status_code, 400)
        call.assert_not_called()

    def test_file_at_reports_a_missing_file(self):
        stub, patcher = self.github({"GET /repos/ada/site/contents/a.py": fake_response(404, {"message": "x"})})
        with patcher:
            data = self.client.get(reverse("codebmax_github_file_at"), {**self.repo, "sha": SHA_A, "path": "a.py"}).json()
        self.assertTrue(data["missing"])

    def test_blame_uses_variables_and_trims(self):
        stub, patcher = self.github({"POST /graphql": fake_response(payload={"data": {"repository": {"object": {"blame": {"ranges": [{
            "startingLine": 1, "endingLine": 2,
            "commit": {"oid": SHA_A, "messageHeadline": "Msg", "committedDate": "2026-01-01T00:00:00Z", "author": {"name": "Ada"}},
        }]}}}}})})
        with patcher:
            data = self.client.get(reverse("codebmax_github_blame"), {**self.repo, "branch": "main", "path": "a.py"}).json()
        self.assertEqual(data["ranges"][0]["author"], "Ada")
        self.assertEqual(stub.calls[0][2]["json"]["variables"]["path"], "a.py")

    def test_blame_of_an_uncommitted_file_is_a_clear_error(self):
        stub, patcher = self.github({"POST /graphql": fake_response(payload={"data": {"repository": {"object": {}}}, "errors": [{"message": "x"}]})})
        with patcher:
            response = self.client.get(reverse("codebmax_github_blame"), {**self.repo, "branch": "main", "path": "a.py"})
        self.assertEqual(response.status_code, 404)

    def test_pull_detail_builds_its_own_link(self):
        stub, patcher = self.github({
            "GET /repos/ada/site/pulls/3": fake_response(payload={
                "title": "T", "body": "B", "user": {"login": "bo"}, "head": {"ref": "x"}, "base": {"ref": "main"},
                "html_url": "https://evil.example",
            }),
            "GET /repos/ada/site/pulls/3/files": fake_response(payload=[{"filename": "a.py", "status": "modified", "additions": 1, "deletions": 2, "patch": "@@"}]),
            "GET /repos/ada/site/issues/3/comments": fake_response(payload=[{"user": {"login": "bo"}, "body": "hi", "created_at": "2026-01-01T00:00:00Z"}]),
        })
        with patcher:
            data = self.client.get(reverse("codebmax_github_pull_detail"), {**self.repo, "number": 3}).json()
        self.assertEqual(data["url"], "https://github.com/ada/site/pull/3")
        self.assertEqual(data["files"][0]["additions"], 1)

    def test_pull_number_is_validated(self):
        with patch("codebmax.github_client.requests.request") as call:
            for value in ("x", "0", "-1", "1/../../user"):
                response = self.client.get(reverse("codebmax_github_pull_detail"), {**self.repo, "number": value})
                self.assertEqual(response.status_code, 400, value)
        call.assert_not_called()

    def test_comment_needs_text(self):
        response = self.post("codebmax_github_pull_comment", {**self.repo, "number": 1, "body": "  "})
        self.assertEqual(response.status_code, 400)

    def test_new_repository_is_private_unless_stated(self):
        stub, patcher = self.github({"POST /user/repos": fake_response(201, {
            "owner": {"login": "ada"}, "name": "new", "private": True, "default_branch": "main", "permissions": {"push": True},
        })})
        with patcher:
            data = self.post("codebmax_github_create_repo", {"name": "new"}).json()
        self.assertTrue(stub.calls[0][2]["json"]["private"])
        self.assertEqual(data["repo"]["name"], "new")

    def test_repository_name_is_validated(self):
        with patch("codebmax.github_client.requests.request") as call:
            self.assertEqual(self.post("codebmax_github_create_repo", {"name": "a/b"}).status_code, 400)
        call.assert_not_called()

    def test_default_branch_cannot_be_deleted(self):
        stub, patcher = self.github({"GET /repos/ada/site": fake_response(payload={"default_branch": "main"})})
        with patcher:
            response = self.post("codebmax_github_delete_branch", {**self.repo, "branch": "main"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual([call[0] for call in stub.calls], ["GET"])

    def test_other_branch_can_be_deleted(self):
        stub, patcher = self.github({
            "GET /repos/ada/site": fake_response(payload={"default_branch": "main"}),
            "DELETE /repos/ada/site/git/refs/heads/feature/x": fake_response(204),
        })
        with patcher:
            response = self.post("codebmax_github_delete_branch", {**self.repo, "branch": "feature/x"})
        self.assertEqual(response.status_code, 200)

    def test_create_branch_uses_a_valid_sha(self):
        response = self.post("codebmax_github_create_branch", {**self.repo, "name": "x", "sha": "main"})
        self.assertEqual(response.status_code, 400)


class HardeningTests(GitHubTestCase):
    def setUp(self):
        super().setUp()
        self.link()

    def test_cross_site_api_requests_are_refused(self):
        for site in ("cross-site", "same-site"):
            response = self.client.get(reverse("codebmax_github_status"), headers={"Sec-Fetch-Site": site})
            self.assertEqual(response.status_code, 403, site)
            self.assertEqual(response.json()["code"], "cross_site")

    def test_same_origin_and_old_browsers_are_allowed(self):
        self.assertEqual(self.client.get(reverse("codebmax_github_status"), headers={"Sec-Fetch-Site": "same-origin"}).status_code, 200)
        self.assertEqual(self.client.get(reverse("codebmax_github_status")).status_code, 200)

    def test_cross_site_connect_is_refused(self):
        response = self.client.get(reverse("codebmax_github_connect"), headers={"Sec-Fetch-Site": "cross-site"})
        self.assertIn("github=error", response["Location"])

    def test_commit_is_audited_without_contents(self):
        from backend.models import ActivityLog
        routes = {
            "GET /repos/ada/site/git/ref/heads/main": fake_response(payload={"object": {"sha": SHA_A}}),
            f"GET /repos/ada/site/git/commits/{SHA_A}": fake_response(payload={"tree": {"sha": SHA_B}}),
            "POST /repos/ada/site/git/trees": fake_response(201, {"sha": SHA_C}),
            "POST /repos/ada/site/git/commits": fake_response(201, {"sha": SHA_D}),
            "PATCH /repos/ada/site/git/refs/heads/main": fake_response(payload={}),
        }
        stub, patcher = self.github(routes)
        with patcher:
            self.post("codebmax_github_commit", {
                "owner": "ada", "repo": "site", "branch": "main", "base_sha": SHA_A, "message": "m",
                "files": [{"path": "a.py", "content": "TOP_SECRET_CONTENT"}], "deletes": [],
            })
        record = ActivityLog.objects.get(action="CODEBMAX_COMMIT")
        self.assertEqual(record.user, self.user)
        self.assertIn("ada/site main", record.details)
        self.assertNotIn("TOP_SECRET_CONTENT", record.details)
        self.assertNotIn(TOKEN, record.details)

    def test_branch_delete_and_disconnect_are_audited(self):
        from backend.models import ActivityLog
        stub, patcher = self.github({
            "GET /repos/ada/site": fake_response(payload={"default_branch": "main"}),
            "DELETE /repos/ada/site/git/refs/heads/old": fake_response(204),
            "DELETE /applications/client-id/grant": fake_response(204),
        })
        with patcher:
            self.post("codebmax_github_delete_branch", {"owner": "ada", "repo": "site", "branch": "old"})
            self.post("codebmax_github_disconnect", {})
        actions = set(ActivityLog.objects.values_list("action", flat=True))
        self.assertTrue({"CODEBMAX_BRANCH_DELETED", "CODEBMAX_GITHUB_DISCONNECTED"} <= actions)

    def test_an_audit_failure_does_not_hide_a_completed_change(self):
        stub, patcher = self.github({
            "GET /repos/ada/site": fake_response(payload={"default_branch": "main"}),
            "DELETE /repos/ada/site/git/refs/heads/old": fake_response(204),
        })
        with patcher, patch("codebmax.github_views.ActivityLog.objects.create", side_effect=DatabaseError("x")):
            with self.assertLogs("hero_ai.views", level="WARNING"):
                response = self.post("codebmax_github_delete_branch", {"owner": "ada", "repo": "site", "branch": "old"})
        self.assertEqual(response.status_code, 200)

@override_settings(GITHUB_APP_SLUG="codebmax-app")
class GitHubAppModeTests(GitHubTestCase):
    def begin(self):
        location = self.client.get(reverse("codebmax_github_connect"))["Location"]
        return parse_qs(urlparse(location).query)

    def test_app_sign_in_requests_no_scopes(self):
        self.assertNotIn("scope", self.begin())

    def test_app_sign_in_stores_expiring_tokens(self):
        from django.utils import timezone
        state = self.begin()["state"][0]
        stub, patcher = self.github({
            "POST https://github.com/login/oauth/access_token": fake_response(payload={
                "access_token": "ghu_new", "refresh_token": "ghr_refresh", "expires_in": 28800,
                "refresh_token_expires_in": 15897600, "scope": "",
            }),
            "GET /user": fake_response(payload={"login": "ada", "id": 7}),
        })
        with patcher:
            self.client.get(reverse("codebmax_github_callback"), {"state": state, "code": "abc"})
        connection = GitHubConnection.objects.get(user=self.user)
        self.assertEqual(connection.refresh_token, "ghr_refresh")
        self.assertGreater(connection.token_expires_at, timezone.now())
        with db_connection.cursor() as cursor:
            cursor.execute("SELECT refresh_token FROM codebmax_githubconnection")
            self.assertNotIn("ghr_refresh", cursor.fetchone()[0])

    def expiring(self, minutes, refresh="ghr_old"):
        from datetime import timedelta
        from django.utils import timezone
        connection = self.link()
        connection.refresh_token = refresh
        connection.token_expires_at = timezone.now() + timedelta(minutes=minutes)
        connection.refresh_expires_at = timezone.now() + timedelta(days=30)
        connection.save()
        return connection

    def installation_routes(self):
        return {
            "GET /user/installations": fake_response(payload={"installations": [{"id": 5}]}),
            "GET /user/installations/5/repositories": fake_response(payload={"repositories": [{
                "owner": {"login": "ada"}, "name": "chosen", "private": True,
                "default_branch": "main", "permissions": {"push": True},
            }]}),
        }

    def test_an_expiring_token_is_renewed_before_use(self):
        self.expiring(2)
        stub, patcher = self.github({
            "POST https://github.com/login/oauth/access_token": fake_response(payload={
                "access_token": "ghu_fresh", "refresh_token": "ghr_fresh", "expires_in": 28800,
                "refresh_token_expires_in": 15897600,
            }),
            **self.installation_routes(),
        })
        with patcher:
            response = self.client.get(reverse("codebmax_github_repos"))
        self.assertEqual(response.status_code, 200)
        refresh_call = stub.calls[0]
        self.assertEqual(refresh_call[2]["json"]["grant_type"], "refresh_token")
        self.assertEqual(refresh_call[2]["json"]["refresh_token"], "ghr_old")
        self.assertEqual(stub.calls[1][2]["headers"]["Authorization"], "Bearer ghu_fresh")
        connection = GitHubConnection.objects.get(user=self.user)
        self.assertEqual((connection.access_token, connection.refresh_token), ("ghu_fresh", "ghr_fresh"))

    def test_a_valid_token_is_not_refreshed(self):
        self.expiring(120)
        stub, patcher = self.github(self.installation_routes())
        with patcher:
            self.assertEqual(self.client.get(reverse("codebmax_github_repos")).status_code, 200)
        self.assertFalse(any("access_token" in call[1] for call in stub.calls))

    def test_a_token_renewed_by_another_request_is_reused(self):
        from datetime import timedelta
        from django.utils import timezone
        from . import github_views
        connection = self.expiring(2)
        GitHubConnection.objects.filter(pk=connection.pk).update(token_expires_at=timezone.now() + timedelta(hours=8))
        with patch("codebmax.github_client.refresh_access_token") as refresh:
            renewed = github_views._refresh(connection)
        refresh.assert_not_called()
        self.assertGreater(renewed.token_expires_at, timezone.now() + timedelta(hours=7))

    def test_a_failed_refresh_signs_the_user_out(self):
        self.expiring(2)
        stub, patcher = self.github({
            "POST https://github.com/login/oauth/access_token": fake_response(payload={"error": "bad_refresh_token"}),
        })
        with patcher:
            response = self.client.get(reverse("codebmax_github_repos"))
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["code"], "reconnect")
        self.assertFalse(GitHubConnection.objects.filter(user=self.user).exists())

    def test_an_expired_refresh_token_signs_the_user_out(self):
        from datetime import timedelta
        from django.utils import timezone
        connection = self.expiring(2)
        connection.refresh_expires_at = timezone.now() - timedelta(days=1)
        connection.save()
        with patch("codebmax.github_client.requests.request") as call:
            response = self.client.get(reverse("codebmax_github_repos"))
        call.assert_not_called()
        self.assertEqual(response.status_code, 401)

    def test_only_granted_repositories_are_listed(self):
        self.expiring(120)
        stub, patcher = self.github(self.installation_routes())
        with patcher:
            data = self.client.get(reverse("codebmax_github_repos")).json()
        self.assertEqual([repo["name"] for repo in data["repos"]], ["chosen"])
        self.assertFalse(any(call[1].endswith("/user/repos") for call in stub.calls))

    def test_status_offers_the_install_link(self):
        self.link()
        data = self.client.get(reverse("codebmax_github_status")).json()
        self.assertTrue(data["app"])
        self.assertEqual(data["install_url"], "https://github.com/apps/codebmax-app/installations/new")

    def test_oauth_mode_is_unchanged(self):
        with self.settings(GITHUB_APP_SLUG=""):
            self.assertEqual(self.begin()["scope"], ["repo read:user"])
            self.link()
            self.assertIsNone(self.client.get(reverse("codebmax_github_status")).json()["install_url"])
