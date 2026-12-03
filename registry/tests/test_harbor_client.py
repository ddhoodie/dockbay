import io
import json
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError

from django.test import SimpleTestCase, override_settings

from registry import harbor


def response(payload):
    body = io.BytesIO(json.dumps(payload).encode() if payload is not None else b"")
    context = MagicMock()
    context.__enter__.return_value = body
    return context


def http_error(code, message="boom"):
    body = io.BytesIO(json.dumps({"errors": [{"message": message}]}).encode())
    return HTTPError("http://harbor", code, message, {}, body)


@override_settings(HARBOR_URL="http://harbor:8080", HARBOR_USER="admin", HARBOR_PASSWORD="secret")
class HarborClientTests(SimpleTestCase):
    def test_requests_use_basic_auth_with_the_admin_account(self):
        with patch("registry.harbor.urlopen", return_value=response([])) as urlopen:
            harbor.list_repositories("ana")
        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_header("Authorization"), "Basic YWRtaW46c2VjcmV0")
        self.assertTrue(request.full_url.startswith("http://harbor:8080/api/v2.0/projects/ana/repositories?"))

    def test_slashes_in_repository_names_are_double_encoded(self):
        with patch("registry.harbor.urlopen", return_value=response([])) as urlopen:
            harbor.list_artifacts("ana", "team/api")
        self.assertIn("/repositories/team%252Fapi/artifacts?", urlopen.call_args.args[0].full_url)

    def test_artifacts_are_normalised(self):
        payload = [
            {
                "digest": "sha256:abc",
                "size": 10,
                "push_time": "2026-12-02T20:00:00Z",
                "extra_attrs": {"os": "linux", "architecture": "arm64"},
                "tags": [{"name": "v2"}, {"name": "v1"}],
            }
        ]
        with patch("registry.harbor.urlopen", return_value=response(payload)):
            artifacts = harbor.list_artifacts("ana", "api")
        self.assertEqual(
            artifacts,
            [
                {
                    "digest": "sha256:abc",
                    "size": 10,
                    "os": "linux",
                    "architecture": "arm64",
                    "push_time": "2026-12-02T20:00:00Z",
                    "tags": ["v1", "v2"],
                }
            ],
        )

    def test_create_project_posts_visibility(self):
        with patch("registry.harbor.urlopen", return_value=response(None)) as urlopen:
            harbor.create_project("acme", public=True)
        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(
            json.loads(request.data),
            {"project_name": "acme", "metadata": {"public": "true"}},
        )

    def test_http_errors_are_mapped(self):
        with patch("registry.harbor.urlopen", side_effect=http_error(404)):
            with self.assertRaises(harbor.HarborNotFound):
                harbor.get_project("nope")
        with patch("registry.harbor.urlopen", side_effect=http_error(409, "exists")):
            with self.assertRaisesMessage(harbor.HarborConflict, "exists"):
                harbor.create_project("ana", public=False)
        with patch("registry.harbor.urlopen", side_effect=http_error(500)):
            with self.assertRaises(harbor.HarborError):
                harbor.get_project("ana")

    def test_unreachable_harbor_raises_harbor_error(self):
        with patch("registry.harbor.urlopen", side_effect=URLError("down")):
            with self.assertRaises(harbor.HarborError):
                harbor.list_projects()

    def test_provision_user_creates_user_project_and_membership(self):
        with patch("registry.harbor._call") as call:
            harbor.provision_user("ana", "", "Secret123")
        methods = [(c.args[0], c.args[1]) for c in call.call_args_list]
        self.assertEqual(
            methods,
            [("POST", "/users"), ("POST", "/projects"), ("POST", "/projects/ana/members")],
        )
        self.assertEqual(call.call_args_list[0].kwargs["body"]["email"], "ana@dockbay.local")

    def test_provision_admin_also_grants_library_project_admin(self):
        with patch("registry.harbor._call") as call:
            harbor.provision_user("ana", "", "Secret123", is_admin=True)
        methods = [(c.args[0], c.args[1]) for c in call.call_args_list]
        self.assertEqual(
            methods,
            [
                ("POST", "/users"),
                ("POST", "/projects"),
                ("POST", "/projects/ana/members"),
                ("POST", "/projects/library/members"),
            ],
        )

    def test_provision_user_updates_password_of_existing_user(self):
        def fake_call(method, path, query=None, body=None):
            if (method, path) == ("POST", "/users"):
                raise harbor.HarborConflict("exists")
            if path == "/users/search":
                return [{"username": "ana", "user_id": 7}]
            if method == "POST":
                raise harbor.HarborConflict("exists")

        with patch("registry.harbor._call", side_effect=fake_call) as call:
            harbor.provision_user("ana", "ana@example.com", "Secret123")
        self.assertIn(
            (("PUT", "/users/7/password"), {"body": {"new_password": "Secret123"}}),
            [(c.args, c.kwargs) for c in call.call_args_list],
        )

    def test_create_repository_pushes_oci_manifest_and_sets_description(self):
        calls = []

        def fake_urlopen(request, timeout=None):
            calls.append((request.get_method(), request.full_url, request.headers, request.data))
            if "/service/token" in request.full_url:
                return response({"token": "tok-1"})
            if request.get_method() == "POST" and "/blobs/uploads/" in request.full_url:
                resp = response(None)
                resp.__enter__.return_value = MagicMock(
                    status=202,
                    headers={"Location": "/v2/ana/api/blobs/uploads/uuid-1?state=1"},
                )
                return resp
            if request.get_method() == "PUT" and "/api/v2.0/" in request.full_url:
                return response(None)
            resp = response(None)
            resp.__enter__.return_value = MagicMock(status=201, headers={})
            return resp

        with patch("registry.harbor.urlopen", side_effect=fake_urlopen):
            harbor.create_repository("ana", "api", tag="v1", description="My API")

        methods_and_paths = [(m, u.split("?")[0]) for m, u, _, _ in calls]
        self.assertEqual(
            methods_and_paths,
            [
                ("GET", "http://harbor:8080/service/token"),
                ("POST", "http://harbor:8080/v2/ana/api/blobs/uploads/"),
                ("PUT", "http://harbor:8080/v2/ana/api/blobs/uploads/uuid-1"),
                ("POST", "http://harbor:8080/v2/ana/api/blobs/uploads/"),
                ("PUT", "http://harbor:8080/v2/ana/api/blobs/uploads/uuid-1"),
                ("PUT", "http://harbor:8080/v2/ana/api/manifests/v1"),
                ("PUT", "http://harbor:8080/api/v2.0/projects/ana/repositories/api"),
            ],
        )
        manifest = json.loads(calls[5][3])
        self.assertEqual(manifest["schemaVersion"], 2)
        self.assertEqual(len(manifest["layers"]), 1)
        self.assertEqual(json.loads(calls[6][3]), {"description": "My API"})
