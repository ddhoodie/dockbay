from registry import catalog
from registry.models import Organization, Star, User
from registry.tests.harbor_fake import HarborTestCase


class StarTests(HarborTestCase):
    def setUp(self):
        super().setUp()
        self.ana = User.objects.create_user(username="ana", password="ana-pass-word-1")
        self.milan = User.objects.create_user(username="milan", password="milan-pass-1")
        self.admin = User.objects.create_user(
            username="root", password="root-pass-word-1", is_staff=True
        )
        self.harbor.provision_user("ana", "", "x")
        self.harbor.push("ana", "api")
        catalog.set_repository_public("ana", "api", True)

    def star(self, user, path="/repositories/ana/api/star/"):
        self.client.force_login(user)
        return self.client.post(path)

    def test_user_stars_a_public_repository_of_someone_else(self):
        response = self.star(self.milan)
        self.assertRedirects(response, "/repositories/ana/api/")
        self.assertTrue(Star.objects.filter(user=self.milan, repository="ana/api").exists())
        self.assertContains(self.client.get("/repositories/ana/api/"), "Stars: 1")

    def test_starring_twice_unstars_repository(self):
        self.star(self.milan)
        self.assertContains(self.client.get("/repositories/ana/api/"), "Unstar")
        self.star(self.milan)
        self.assertEqual(Star.objects.count(), 0)
        detail = self.client.get("/repositories/ana/api/")
        self.assertContains(detail, "Stars: 0")
        self.assertContains(detail, ">Star<")

    def test_owner_cannot_star_their_own_repository(self):
        self.assertEqual(self.star(self.ana).status_code, 403)

    def test_organization_members_cannot_star_organization_repositories(self):
        organization = Organization.objects.create(owner=self.ana, name="acme", description="d")
        organization.members.add(self.milan)
        self.harbor.create_project("acme", public=True)
        self.harbor.push("acme", "service")
        catalog.set_repository_public("acme", "service", True)
        self.assertEqual(self.star(self.milan, "/repositories/acme/service/star/").status_code, 403)

    def test_private_repositories_cannot_be_starred(self):
        catalog.set_repository_public("ana", "api", False)
        self.assertEqual(self.star(self.milan).status_code, 404)

    def test_administrators_cannot_star(self):
        self.assertEqual(self.star(self.admin).status_code, 403)

    def test_star_requires_post_and_login(self):
        self.assertEqual(self.client.post("/repositories/ana/api/star/").status_code, 302)
        self.client.force_login(self.milan)
        self.assertEqual(self.client.get("/repositories/ana/api/star/").status_code, 405)

    def test_profile_lists_starred_repositories_that_are_still_public(self):
        self.harbor.push("ana", "other")
        catalog.set_repository_public("ana", "other", True)
        self.star(self.milan)
        self.assertContains(self.client.get("/users/milan/"), "ana/api")
        catalog.set_repository_public("ana", "api", False)
        self.assertTrue(self.harbor.projects["ana"]["public"])
        self.assertNotContains(self.client.get("/users/milan/"), "ana/api")

    def test_profile_hides_deleted_starred_repositories(self):
        self.star(self.milan)
        self.harbor.delete_repository("ana", "api")
        self.assertNotContains(self.client.get("/users/milan/"), "ana/api")

    def test_official_starred_repository_displays_without_library_prefix(self):
        self.harbor.push("library", "alpine")
        self.star(self.milan, "/repositories/library/alpine/star/")
        self.assertTrue(Star.objects.filter(user=self.milan, repository="library/alpine").exists())
        profile = self.client.get("/users/milan/")
        self.assertContains(profile, ">alpine</a>")
        self.assertNotContains(profile, ">library/alpine</a>")
