from registry import catalog
from registry.models import User
from registry.tests.harbor_fake import HarborTestCase


class ExploreTests(HarborTestCase):
    def setUp(self):
        super().setUp()
        self.ana = User.objects.create_user(
            username="ana", password="ana-pass-word-1", verified_publisher=True
        )
        self.milan = User.objects.create_user(
            username="milan", password="milan-pass-1", sponsored_oss=True
        )
        self.luka = User.objects.create_user(username="luka", password="luka-pass-word-1")
        for username in ("ana", "milan", "luka"):
            self.harbor.provision_user(username, "", "x")
        self.harbor.push("ana", "api", description="Ana's exact image.")
        self.harbor.push("milan", "api-gateway", description="A gateway.")
        self.harbor.push("luka", "web", description="Runs an api.")
        self.harbor.push("library", "alpine", description="Tiny.")
        catalog.set_repository_public("ana", "api", True)
        catalog.set_repository_public("milan", "api-gateway", True)
        catalog.set_repository_public("luka", "web", True)
        self.harbor.push("ana", "secret")
        self.harbor.provision_user("hidden", "", "x")
        self.harbor.push("hidden", "private-api")

    def names(self, query=""):
        response = self.client.get("/explore/", {"q": query} if query else {})
        return [repo.full_name for repo in response.context["repositories"]]

    def test_lists_public_repositories_without_login(self):
        names = self.names()
        self.assertTrue(self.harbor.projects["ana"]["public"])
        self.assertEqual(
            names,
            ["ana/api", "alpine", "luka/web", "milan/api-gateway"],
        )
        self.assertNotIn("ana/secret", names)
        self.assertNotIn("hidden/private-api", names)

    def test_search_matches_name_namespace_and_description_by_relevance(self):
        self.assertEqual(self.names("api"), ["ana/api", "milan/api-gateway", "luka/web"])
        self.assertEqual(self.names("ALPINE"), ["alpine"])
        self.assertEqual(self.names("milan"), ["milan/api-gateway"])

    def test_badge_filters(self):
        def badge(value):
            response = self.client.get("/explore/", {"badge": value})
            return [repo.full_name for repo in response.context["repositories"]]

        self.assertEqual(badge("official"), ["alpine"])
        self.assertEqual(badge("verified"), ["ana/api"])
        self.assertEqual(badge("sponsored"), ["milan/api-gateway"])
        self.assertEqual(len(badge("unknown")), 4)

    def test_badges_are_shown(self):
        self.assertContains(self.client.get("/explore/"), "Docker Official Image")
        self.assertContains(self.client.get("/explore/"), "Verified Publisher")

    def test_reports_unreachable_harbor(self):
        self.harbor.down = True
        self.assertContains(self.client.get("/explore/"), "Harbor is not reachable.")

    def test_explore_uses_cache_and_invalidates_on_change(self):
        from unittest.mock import patch

        with patch("registry.harbor.list_projects", wraps=self.harbor.list_projects) as spy:
            self.client.get("/explore/")
            self.client.get("/explore/", {"q": "api"})
            self.assertEqual(spy.call_count, 1)

            self.harbor.push("ana", "fresh")
            self.client.get("/explore/")
            self.assertEqual(spy.call_count, 2)
