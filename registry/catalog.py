"""Harbor-backed repository catalog and access rules.

Repositories are never stored in the Dockbay database. They are read from Harbor on every
request; Dockbay only adds its own users, organizations and stars on top.
"""

from dataclasses import dataclass

from django.core.cache import cache
from django.db import transaction
from django.urls import reverse

from registry import harbor
from registry.models import Organization, RepositoryVisibility, User
from registry.roles import is_administrator

OWNER = "owner"
MEMBER = "member"
CACHE_TIMEOUT = 30
CACHE_VERSION_KEY = "harbor:catalog:version"

BADGE_FILTERS = {
    "official": "Docker Official Image",
    "verified": "Verified Publisher",
    "sponsored": "Sponsored OSS",
}


@dataclass
class RepositoryInfo:
    project: str
    name: str
    description: str = ""
    public: bool = False
    pull_count: int = 0
    artifact_count: int = 0
    badges: tuple = ()

    @property
    def harbor_name(self):
        return f"{self.project}/{self.name}"

    @property
    def full_name(self):
        if self.project == harbor.OFFICIAL_PROJECT:
            return self.name
        return self.harbor_name

    @property
    def visibility(self):
        return "public" if self.public else "private"

    def get_absolute_url(self):
        return reverse("repository_detail", kwargs={"project": self.project, "name": self.name})

    def get_settings_url(self):
        return reverse("repository_settings", kwargs={"project": self.project, "name": self.name})

    def get_delete_url(self):
        return reverse("repository_delete", kwargs={"project": self.project, "name": self.name})

    def get_star_url(self):
        return reverse("repository_star", kwargs={"project": self.project, "name": self.name})


def namespace_role(user, project):
    """How `user` relates to the Harbor project: OWNER, MEMBER or None."""
    if not getattr(user, "is_authenticated", False):
        return None
    if project == harbor.OFFICIAL_PROJECT:
        return OWNER if is_administrator(user) else None
    if user.username == project:
        return OWNER
    organization = Organization.objects.filter(name=project).first()
    if organization is None:
        return None
    if organization.owner_id == user.id:
        return OWNER
    if organization.members.filter(pk=user.pk).exists():
        return MEMBER
    return None


def _badges(project, profile):
    labels = []
    if project == harbor.OFFICIAL_PROJECT:
        labels.append(BADGE_FILTERS["official"])
    if profile is not None and profile.verified_publisher:
        labels.append(BADGE_FILTERS["verified"])
    if profile is not None and profile.sponsored_oss:
        labels.append(BADGE_FILTERS["sponsored"])
    return tuple(labels)


def _info(repository, public, profile):
    return RepositoryInfo(
        project=repository["project"],
        name=repository["name"],
        description=repository["description"],
        public=public,
        pull_count=repository["pull_count"],
        artifact_count=repository["artifact_count"],
        badges=_badges(repository["project"], profile),
    )


def _cache_key(suffix):
    version = cache.get(CACHE_VERSION_KEY, 1)
    return f"harbor:v{version}:{suffix}"


def invalidate_cache():
    version = cache.get(CACHE_VERSION_KEY, 1)
    cache.set(CACHE_VERSION_KEY, version + 1, None)


def is_repository_public(project, name, visibilities=None):
    """Whether a repository is public on the Dockbay site."""
    harbor_name = f"{project}/{name}"
    if visibilities is not None:
        if harbor_name in visibilities:
            return visibilities[harbor_name]
    else:
        value = (
            RepositoryVisibility.objects.filter(repository=harbor_name)
            .values_list("public", flat=True)
            .first()
        )
        if value is not None:
            return value
    return project == harbor.OFFICIAL_PROJECT


def sync_project_visibility(project):
    """Keep the Harbor project public iff at least one of its repositories is public."""
    if project == harbor.OFFICIAL_PROJECT:
        harbor.set_project_public(project, True)
        return
    visibilities = dict(
        RepositoryVisibility.objects.filter(
            repository__startswith=f"{project}/"
        ).values_list("repository", "public")
    )
    has_public = any(
        is_repository_public(project, item["name"], visibilities)
        for item in harbor.list_repositories(project)
    )
    harbor.set_project_public(project, has_public)


def set_repository_public(project, name, public):
    """Persist per-repository visibility and sync the Harbor project's public flag."""
    with transaction.atomic():
        RepositoryVisibility.objects.update_or_create(
            repository=f"{project}/{name}",
            defaults={"public": bool(public)},
        )
        sync_project_visibility(project)
    invalidate_cache()


def get_repository(project, name):
    """Return the repository, or raise HarborNotFound."""
    repository = harbor.get_repository(project, name)
    profile = User.objects.filter(username=project).first()
    return _info(repository, is_repository_public(project, name), profile)


def repository_artifacts(project, name):
    """Cached list of artifacts for one repository."""
    key = _cache_key(f"artifacts:{project}:{name}")
    cached = cache.get(key)
    if cached is not None:
        return cached
    artifacts = harbor.list_artifacts(project, name)
    cache.set(key, artifacts, CACHE_TIMEOUT)
    return artifacts


def namespace_repositories(project):
    """Repositories of one project, or [] when the project does not exist in Harbor yet."""
    key = _cache_key(f"ns:{project}")
    cached = cache.get(key)
    if cached is not None:
        return cached
    try:
        items = harbor.list_repositories(project)
    except harbor.HarborNotFound:
        return []
    visibilities = dict(
        RepositoryVisibility.objects.filter(
            repository__startswith=f"{project}/"
        ).values_list("repository", "public")
    )
    profile = User.objects.filter(username=project).first()
    repositories = [
        _info(item, is_repository_public(project, item["name"], visibilities), profile)
        for item in items
    ]
    cache.set(key, repositories, CACHE_TIMEOUT)
    return repositories


def _all_public_repositories():
    key = _cache_key("public_repos")
    cached = cache.get(key)
    if cached is not None:
        return cached
    projects = harbor.list_projects(public_only=True)
    profiles = {
        user.username: user
        for user in User.objects.filter(username__in=[project["name"] for project in projects])
    }
    visibilities = dict(RepositoryVisibility.objects.values_list("repository", "public"))
    repositories = []
    for project in projects:
        project_name = project["name"]
        profile = profiles.get(project_name)
        for item in harbor.list_repositories(project_name):
            if is_repository_public(project_name, item["name"], visibilities):
                repositories.append(_info(item, True, profile))
    cache.set(key, repositories, CACHE_TIMEOUT)
    return repositories


def public_repositories(query, badge=""):
    query = query.strip().lower()
    badge_label = BADGE_FILTERS.get(badge, "")
    found = []
    for info in _all_public_repositories():
        if badge_label and badge_label not in info.badges:
            continue
        if query and not any(
            query in text.lower()
            for text in (info.name, info.project, info.description)
        ):
            continue
        found.append(info)

    def relevance(info):
        if info.name.lower() == query:
            return 3
        if query in info.name.lower():
            return 2
        return 1

    if query:
        return sorted(found, key=lambda info: (-relevance(info), info.project, info.name))
    return sorted(found, key=lambda info: (info.project, info.name))


def can_star(user, repository):
    if not user.is_authenticated or is_administrator(user) or not repository.public:
        return False
    return namespace_role(user, repository.project) is None
