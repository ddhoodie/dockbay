from unittest.mock import patch

from django.test import override_settings

from registry import catalog, harbor
from registry.models import Organization, RepositoryVisibility, Star, User
from registry.tests.harbor_fake import HarborTestCase


class RepositoryTestCase(HarborTestCase):
    def setUp(self):
        super().setUp()
        self.ana = User.objects.create_user(username="ana", password="ana-pass-word-1")
        self.milan = User.objects.create_user(username="milan", password="milan-pass-1")
        self.admin = User.objects.create_user(
            username="admin", password="admin-pass-word-1", is_staff=True
        )
        for username in ("ana", "milan"):
            self.harbor.provision_user(username, "", "x")


class RepositoryListTests(RepositoryTestCase):
    def test_lists_only_own_repositories_from_harbor(self):
        self.harbor.push("ana", "api")
        self.harbor.push("milan", "web")
        self.client.force_login(self.ana)
        response = self.client.get("/repositories/")
        self.assertContains(response, "ana/api")
        self.assertNotContains(response, "milan/web")

    def test_filters_by_name_and_visibility(self):
        self.harbor.push("ana", "api")
        self.harbor.push("ana", "worker")
        catalog.set_repository_public("ana", "api", True)
        self.client.force_login(self.ana)
        self.assertNotContains(self.client.get("/repositories/?name=api"), "ana/worker")
        public_list = self.client.get("/repositories/?visibility=public")
        self.assertContains(public_list, "ana/api")
        self.assertNotContains(public_list, "ana/worker")
        private_list = self.client.get("/repositories/?visibility=private")
        self.assertContains(private_list, "ana/worker")
        self.assertNotContains(private_list, "ana/api")

    def test_includes_organization_repositories_for_members(self):
        organization = Organization.objects.create(owner=self.ana, name="acme", description="d")
        self.harbor.create_project("acme", public=False)
        self.harbor.push("acme", "service")
        self.client.force_login(self.ana)
        self.assertContains(self.client.get("/repositories/"), "acme/service")
        listed = self.client.get(f"/organizations/{organization.name}/repositories/")
        self.assertContains(listed, "acme/service")
        self.client.force_login(self.milan)
        self.assertEqual(self.client.get("/organizations/acme/repositories/").status_code, 404)

    def test_administrators_see_official_repositories(self):
        self.harbor.push("library", "alpine")
        self.client.force_login(self.admin)
        response = self.client.get("/repositories/")
        self.assertContains(response, ">alpine</a>")
        self.assertNotContains(response, ">library/alpine</a>")
        detail = self.client.get("/repositories/library/alpine/")
        self.assertContains(detail, "<h1>alpine</h1>")
        self.assertContains(detail, "docker pull localhost:8080/library/alpine:latest")

    def test_requires_login(self):
        self.assertEqual(self.client.get("/repositories/").status_code, 302)

    def test_reports_unreachable_harbor(self):
        self.harbor.down = True
        self.client.force_login(self.ana)
        self.assertContains(self.client.get("/repositories/"), "Harbor is not reachable.")


@override_settings(HARBOR_PUBLIC_HOST="registry.local:8080")
class RepositoryDetailTests(RepositoryTestCase):
    def test_shows_artifacts_with_metadata_and_pull_command(self):
        self.harbor.push("ana", "api", tag="v1", description="An API.")
        catalog.set_repository_public("ana", "api", True)
        response = self.client.get("/repositories/ana/api/")
        self.assertContains(response, "An API.")
        self.assertContains(response, "docker pull registry.local:8080/ana/api:v1")
        self.assertContains(response, "linux/amd64")
        self.assertContains(response, "1.0\xa0KB")

    def test_private_repository_is_visible_to_its_owner_only(self):
        self.harbor.push("ana", "api")
        self.assertEqual(self.client.get("/repositories/ana/api/").status_code, 404)
        self.client.force_login(self.milan)
        self.assertEqual(self.client.get("/repositories/ana/api/").status_code, 404)
        self.client.force_login(self.ana)
        self.assertEqual(self.client.get("/repositories/ana/api/").status_code, 200)

    def test_private_sibling_is_hidden_from_others_even_when_harbor_project_is_public(self):
        self.harbor.push("milan", "web")
        self.harbor.push("milan", "notes")
        catalog.set_repository_public("milan", "web", True)
        self.assertTrue(self.harbor.projects["milan"]["public"])

        self.assertEqual(self.client.get("/repositories/milan/web/").status_code, 200)
        self.assertEqual(self.client.get("/repositories/milan/notes/").status_code, 404)
        self.client.force_login(self.ana)
        self.assertEqual(self.client.get("/repositories/milan/web/").status_code, 200)
        self.assertEqual(self.client.get("/repositories/milan/notes/").status_code, 404)
        self.client.force_login(self.milan)
        self.assertEqual(self.client.get("/repositories/milan/notes/").status_code, 200)

    def test_missing_repository_is_404(self):
        self.assertEqual(self.client.get("/repositories/ana/ghost/").status_code, 404)

    def test_owner_sees_settings_and_delete_links(self):
        self.harbor.push("ana", "api")
        self.client.force_login(self.ana)
        response = self.client.get("/repositories/ana/api/")
        self.assertContains(response, "/repositories/ana/api/settings/")
        self.assertContains(response, "/repositories/ana/api/tags/latest/delete/")

    def test_filters_and_sorts_tags(self):
        self.harbor.push("ana", "api", tag="v2", push_time="2026-12-01T10:00:00Z")
        self.harbor.push("ana", "api", tag="v1", push_time="2026-12-03T10:00:00Z")
        self.harbor.push("ana", "api", tag="beta", push_time="2026-12-02T10:00:00Z")
        self.client.force_login(self.ana)

        by_name = self.client.get("/repositories/ana/api/", {"sort": "name"})
        self.assertEqual([t["name"] for t in by_name.context["tags"]], ["beta", "v1", "v2"])

        by_newest = self.client.get("/repositories/ana/api/", {"sort": "created"})
        self.assertEqual([t["name"] for t in by_newest.context["tags"]], ["v1", "beta", "v2"])

        filtered = self.client.get("/repositories/ana/api/", {"name": "v"})
        self.assertEqual([t["name"] for t in filtered.context["tags"]], ["v1", "v2"])

    def test_detail_shows_a_tag_pushed_after_the_page_was_opened(self):
        self.harbor.push("ana", "api", tag="v1")
        self.client.force_login(self.ana)
        self.assertContains(self.client.get("/repositories/ana/api/"), "ana/api:v1")
        # docker push talks to Harbor directly, so Dockbay does not clear its cache.
        self.harbor.repositories[("ana", "api")]["artifacts"].append(
            {
                "digest": "sha256:" + "1" * 64,
                "size": 1024,
                "os": "linux",
                "architecture": "amd64",
                "push_time": "2026-12-24T20:00:00Z",
                "tags": ["v2"],
            }
        )
        response = self.client.get("/repositories/ana/api/")
        self.assertContains(response, "ana/api:v2")


class RepositorySettingsTests(RepositoryTestCase):
    def setUp(self):
        super().setUp()
        self.harbor.push("ana", "api")

    def test_owner_updates_description_and_repository_visibility(self):
        self.harbor.push("ana", "notes")
        self.client.force_login(self.ana)
        response = self.client.post(
            "/repositories/ana/api/settings/",
            {"description": "New text", "public": "on"},
        )
        self.assertRedirects(response, "/repositories/ana/api/")
        self.assertEqual(self.harbor.repositories[("ana", "api")]["description"], "New text")
        self.assertTrue(catalog.is_repository_public("ana", "api"))
        self.assertFalse(catalog.is_repository_public("ana", "notes"))
        self.assertTrue(self.harbor.projects["ana"]["public"])

        # Saving a private sibling keeps Harbor public while another repository is public.
        self.client.post(
            "/repositories/ana/notes/settings/",
            {"description": "Private notes"},
        )
        self.assertTrue(catalog.is_repository_public("ana", "api"))
        self.assertFalse(catalog.is_repository_public("ana", "notes"))
        self.assertTrue(self.harbor.projects["ana"]["public"])

        # Making the last public repository private flips Harbor back to private.
        self.client.post(
            "/repositories/ana/api/settings/",
            {"description": "Now private"},
        )
        self.assertFalse(catalog.is_repository_public("ana", "api"))
        self.assertFalse(self.harbor.projects["ana"]["public"])

    def test_other_users_cannot_change_settings(self):
        catalog.set_repository_public("ana", "api", True)
        self.client.force_login(self.milan)
        response = self.client.post("/repositories/ana/api/settings/", {"description": "x"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.harbor.repositories[("ana", "api")]["description"], "")

    def test_harbor_failure_is_shown(self):
        self.client.force_login(self.ana)
        with patch(
            "registry.harbor.set_project_public",
            side_effect=harbor.HarborError("nope"),
        ):
            response = self.client.post("/repositories/ana/api/settings/", {"description": "x"})
        self.assertContains(response, "Harbor error: nope")


class RepositoryDeleteTests(RepositoryTestCase):
    def setUp(self):
        super().setUp()
        self.harbor.push("ana", "api")

    def test_owner_deletes_repository_in_harbor(self):
        Star.objects.create(user=self.milan, repository="ana/api")
        self.client.force_login(self.ana)
        self.assertEqual(self.client.get("/repositories/ana/api/delete/").status_code, 200)
        response = self.client.post("/repositories/ana/api/delete/")
        self.assertRedirects(response, "/repositories/")
        self.assertNotIn(("ana", "api"), self.harbor.repositories)
        self.assertFalse(Star.objects.filter(repository="ana/api").exists())

    def test_other_users_cannot_delete(self):
        catalog.set_repository_public("ana", "api", True)
        self.client.force_login(self.milan)
        self.assertEqual(self.client.post("/repositories/ana/api/delete/").status_code, 403)
        self.assertIn(("ana", "api"), self.harbor.repositories)

    def test_deleting_last_public_repository_makes_harbor_project_private(self):
        self.harbor.push("ana", "notes")
        catalog.set_repository_public("ana", "api", True)
        self.assertTrue(self.harbor.projects["ana"]["public"])
        self.client.force_login(self.ana)
        self.client.post("/repositories/ana/api/delete/")
        self.assertFalse(RepositoryVisibility.objects.filter(repository="ana/api").exists())
        self.assertFalse(self.harbor.projects["ana"]["public"])

    def test_only_administrators_delete_official_repositories(self):
        self.harbor.push("library", "alpine")
        self.client.force_login(self.ana)
        self.assertEqual(self.client.post("/repositories/library/alpine/delete/").status_code, 403)
        self.client.force_login(self.admin)
        self.client.post("/repositories/library/alpine/delete/")
        self.assertNotIn(("library", "alpine"), self.harbor.repositories)


class TagDeleteTests(RepositoryTestCase):
    def setUp(self):
        super().setUp()
        self.harbor.push("ana", "api", tag="v1")

    def test_owner_deletes_tag_in_harbor(self):
        self.client.force_login(self.ana)
        response = self.client.post("/repositories/ana/api/tags/v1/delete/")
        self.assertRedirects(response, "/repositories/ana/api/")
        self.assertEqual(self.harbor.repositories[("ana", "api")]["artifacts"][0]["tags"], [])

    def test_unknown_tag_is_404(self):
        self.client.force_login(self.ana)
        self.assertEqual(self.client.post("/repositories/ana/api/tags/v9/delete/").status_code, 404)

    def test_other_users_cannot_delete_tags(self):
        catalog.set_repository_public("ana", "api", True)
        self.client.force_login(self.milan)
        self.assertEqual(self.client.post("/repositories/ana/api/tags/v1/delete/").status_code, 403)

    def test_organization_members_can_delete_tags(self):
        organization = Organization.objects.create(owner=self.ana, name="acme", description="d")
        organization.members.add(self.milan)
        self.harbor.create_project("acme", public=False)
        self.harbor.push("acme", "service", tag="v1")
        self.client.force_login(self.milan)
        self.client.post("/repositories/acme/service/tags/v1/delete/")
        self.assertEqual(self.harbor.repositories[("acme", "service")]["artifacts"][0]["tags"], [])
        self.assertEqual(self.client.post("/repositories/acme/service/delete/").status_code, 403)


class RepositoryCreateTests(RepositoryTestCase):
    def test_repositories_page_shows_create_form_with_project_dropdown(self):
        organization = Organization.objects.create(owner=self.ana, name="acme", description="d")
        self.client.force_login(self.ana)
        response = self.client.get("/repositories/")
        self.assertContains(response, '<select name="project"')
        self.assertContains(response, '<option value="ana"')
        self.assertContains(response, f'<option value="{organization.name}"')
        self.assertNotContains(response, '<option value="library"')
        self.assertContains(response, "Organizations")
        self.assertNotContains(response, "docker push")
        self.assertNotContains(response, "Initial tag")
        self.assertNotContains(self.client.get("/repositories/new/"), "Initial tag")

        self.client.force_login(self.admin)
        admin_response = self.client.get("/repositories/")
        self.assertContains(admin_response, '<option value="library"')
        self.assertNotContains(admin_response, '<option value="admin"')
        self.assertNotContains(admin_response, "Organizations")

    def test_administrator_cannot_create_personal_repository(self):
        self.client.force_login(self.admin)

        response = self.client.post(
            "/repositories/new/",
            {"project": "admin", "name": "api", "description": ""},
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(("admin", "api"), self.harbor.repositories)

    def test_user_creates_personal_repository_via_form(self):
        self.client.force_login(self.ana)
        self.assertEqual(self.client.get("/repositories/new/").status_code, 200)

        response = self.client.post(
            "/repositories/new/",
            {
                "project": "ana",
                "name": "web-app",
                "description": "Web service",
                "public": "on",
            },
        )

        self.assertRedirects(response, "/repositories/ana/web-app/")
        self.assertIn(("ana", "web-app"), self.harbor.repositories)
        self.assertEqual(self.harbor.repositories[("ana", "web-app")]["description"], "Web service")
        self.assertEqual(
            self.harbor.repositories[("ana", "web-app")]["artifacts"][0]["tags"],
            ["latest"],
        )
        self.assertTrue(catalog.is_repository_public("ana", "web-app"))
        self.assertTrue(self.harbor.projects["ana"]["public"])

    def test_creating_private_repository_keeps_harbor_public_when_sibling_is_public(self):
        self.harbor.push("ana", "web")
        catalog.set_repository_public("ana", "web", True)
        self.client.force_login(self.ana)

        response = self.client.post(
            "/repositories/new/",
            {
                "project": "ana",
                "name": "notes",
                "description": "Private notes",
            },
        )

        self.assertRedirects(response, "/repositories/ana/notes/")
        self.assertTrue(catalog.is_repository_public("ana", "web"))
        self.assertFalse(catalog.is_repository_public("ana", "notes"))
        self.assertTrue(self.harbor.projects["ana"]["public"])

    def test_user_creates_organization_repository_via_project_dropdown(self):
        Organization.objects.create(owner=self.ana, name="acme", description="d")
        self.harbor.create_project("acme", public=False)
        self.client.force_login(self.ana)

        response = self.client.post(
            "/repositories/new/",
            {
                "project": "acme",
                "name": "api",
                "description": "Org API",
            },
        )

        self.assertRedirects(response, "/repositories/acme/api/")
        self.assertIn(("acme", "api"), self.harbor.repositories)

    def test_user_cannot_create_repository_in_another_users_project(self):
        self.client.force_login(self.ana)

        response = self.client.post(
            "/repositories/new/",
            {"project": "milan", "name": "api", "description": ""},
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(("milan", "api"), self.harbor.repositories)

    def test_rejects_duplicate_repository_name(self):
        self.harbor.push("ana", "api")
        self.client.force_login(self.ana)

        response = self.client.post(
            "/repositories/new/",
            {"project": "ana", "name": "api", "description": ""},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "A repository with this name already exists.")

    def test_organization_member_creates_organization_repository(self):
        organization = Organization.objects.create(owner=self.ana, name="acme", description="d")
        organization.members.add(self.milan)
        self.harbor.create_project("acme", public=False)
        self.client.force_login(self.milan)

        response = self.client.post(
            "/organizations/acme/repositories/new/",
            {"name": "worker", "description": "Worker"},
        )

        self.assertRedirects(response, "/repositories/acme/worker/")
        self.assertIn(("acme", "worker"), self.harbor.repositories)

    def test_only_administrators_can_create_official_repositories(self):
        self.client.force_login(self.ana)
        self.assertEqual(self.client.get("/official/new/").status_code, 403)

        self.client.force_login(self.admin)
        response = self.client.post(
            "/official/new/",
            {"name": "alpine", "description": "Base", "public": "on"},
        )

        self.assertRedirects(response, "/repositories/library/alpine/")
        self.assertIn(("library", "alpine"), self.harbor.repositories)

    def test_harbor_error_is_shown_on_form(self):
        self.harbor.down = True
        self.client.force_login(self.ana)

        response = self.client.post(
            "/repositories/new/",
            {"project": "ana", "name": "api", "description": ""},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Harbor error")
