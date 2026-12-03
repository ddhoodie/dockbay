"""An in-memory stand-in for the Harbor API, used by every test that touches Harbor."""

from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase

from registry import catalog, harbor

PATCHED = (
    "get_project",
    "list_projects",
    "create_project",
    "set_project_public",
    "delete_project",
    "add_project_member",
    "provision_user",
    "list_repositories",
    "get_repository",
    "create_repository",
    "set_repository_description",
    "delete_repository",
    "list_artifacts",
    "delete_tag",
)


class FakeHarbor:
    def __init__(self):
        self.down = False
        self.users = {}
        self.projects = {harbor.OFFICIAL_PROJECT: {"public": True, "members": {}}}
        self.repositories = {}

    def _check(self):
        if self.down:
            raise harbor.HarborError("Harbor is down.")

    def _project(self, name):
        self._check()
        if name not in self.projects:
            raise harbor.HarborNotFound(f"project {name} not found")
        return self.projects[name]

    def _repository(self, project, name):
        self._project(project)
        if (project, name) not in self.repositories:
            raise harbor.HarborNotFound(f"repository {project}/{name} not found")
        return self.repositories[(project, name)]

    # test helpers
    def push(self, project, name, tag="latest", description="", digest=None, push_time="2026-12-02T20:00:00Z"):
        repository = self.repositories.setdefault(
            (project, name),
            {"description": description, "pulls": 0, "artifacts": []},
        )
        digest = digest or f"sha256:{len(repository['artifacts']):064d}"
        repository["artifacts"].append(
            {
                "digest": digest,
                "size": 1024,
                "os": "linux",
                "architecture": "amd64",
                "push_time": push_time,
                "tags": [tag] if tag else [],
            }
        )
        catalog.invalidate_cache()

    # API
    def get_project(self, name):
        project = self._project(name)
        return {"name": name, "public": project["public"]}

    def list_projects(self, public_only=False):
        self._check()
        return [
            {"name": name, "public": project["public"]}
            for name, project in self.projects.items()
            if project["public"] or not public_only
        ]

    def create_project(self, name, public):
        self._check()
        if name in self.projects:
            raise harbor.HarborConflict("project exists")
        self.projects[name] = {"public": public, "members": {}}

    def set_project_public(self, name, public):
        self._project(name)["public"] = public
        catalog.invalidate_cache()

    def delete_project(self, name):
        self._project(name)
        self.repositories = {
            key: value for key, value in self.repositories.items() if key[0] != name
        }
        del self.projects[name]
        catalog.invalidate_cache()

    def add_project_member(self, project, username, role_id=harbor.ROLE_DEVELOPER):
        members = self._project(project)["members"]
        if username in members:
            raise harbor.HarborConflict("member exists")
        members[username] = role_id

    def provision_user(self, username, email, password, is_admin=False):
        self._check()
        self.users[username] = password
        self.projects.setdefault(username, {"public": False, "members": {}})
        self.projects[username]["members"][username] = harbor.ROLE_PROJECT_ADMIN
        if is_admin:
            self.projects[harbor.OFFICIAL_PROJECT]["members"][username] = (
                harbor.ROLE_PROJECT_ADMIN
            )

    def list_repositories(self, project):
        self._project(project)
        return [
            self.get_repository(project, name)
            for (owner, name) in sorted(self.repositories)
            if owner == project
        ]

    def get_repository(self, project, name):
        repository = self._repository(project, name)
        return {
            "project": project,
            "name": name,
            "description": repository["description"],
            "pull_count": repository["pulls"],
            "artifact_count": len(repository["artifacts"]),
        }

    def set_repository_description(self, project, name, description):
        self._repository(project, name)["description"] = description

    def create_repository(self, project, name, tag="latest", description=""):
        self._project(project)
        self.push(project, name, tag=tag, description=description)

    def delete_repository(self, project, name):
        self._repository(project, name)
        del self.repositories[(project, name)]
        catalog.invalidate_cache()

    def list_artifacts(self, project, name):
        return [dict(artifact) for artifact in self._repository(project, name)["artifacts"]]

    def delete_tag(self, project, name, digest, tag):
        for artifact in self._repository(project, name)["artifacts"]:
            if artifact["digest"] == digest and tag in artifact["tags"]:
                artifact["tags"].remove(tag)
                return
        raise harbor.HarborNotFound("tag not found")


class HarborTestCase(TestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.harbor = FakeHarbor()
        patcher = patch.multiple(
            "registry.harbor",
            **{name: getattr(self.harbor, name) for name in PATCHED},
        )
        patcher.start()
        self.addCleanup(patcher.stop)
