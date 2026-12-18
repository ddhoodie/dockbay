from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from registry import harbor
from registry.catalog import (
    MEMBER,
    OWNER,
    can_star,
    get_repository,
    invalidate_cache,
    namespace_repositories,
    namespace_role,
    repository_artifacts,
    set_repository_public,
    sync_project_visibility,
)
from registry.forms import RepositoryCreateForm, RepositorySettingsForm
from registry.models import Organization, RepositoryVisibility, Star
from registry.organization_views import _member_organization
from registry.roles import is_administrator


def _namespaces(user):
    if is_administrator(user):
        return [harbor.OFFICIAL_PROJECT]
    names = [user.username]
    names += list(Organization.objects.filter(members=user).values_list("name", flat=True))
    return names


def _filtered(repositories, request):
    name = request.GET.get("name", "").strip()
    visibility = request.GET.get("visibility", "")
    if name:
        repositories = [repo for repo in repositories if name.lower() in repo.name.lower()]
    if visibility in {"public", "private"}:
        repositories = [repo for repo in repositories if repo.visibility == visibility]
    return repositories, name, visibility


@login_required
def repository_list(request):
    namespaces = _namespaces(request.user)
    repositories, error = [], ""
    try:
        for namespace in namespaces:
            repositories += namespace_repositories(namespace)
    except harbor.HarborError:
        error = "Harbor is not reachable."
    repositories, name, visibility = _filtered(repositories, request)
    default_project = namespaces[0]
    create_form = RepositoryCreateForm(
        projects=namespaces,
        initial={"project": default_project, "public": default_project == harbor.OFFICIAL_PROJECT},
    )
    return render(
        request,
        "registry/repository_list.html",
        {
            "repositories": repositories,
            "name": name,
            "visibility": visibility,
            "error": error,
            "create_form": create_form,
        },
    )


@login_required
def organization_repository_list(request, name):
    organization = _member_organization(request, name)
    repositories, error = [], ""
    try:
        repositories = namespace_repositories(organization.name)
    except harbor.HarborError:
        error = "Harbor is not reachable."
    repositories, filter_name, visibility = _filtered(repositories, request)
    create_form = RepositoryCreateForm(
        initial={"public": False},
    )
    return render(
        request,
        "registry/repository_list.html",
        {
            "organization": organization,
            "repositories": repositories,
            "name": filter_name,
            "visibility": visibility,
            "error": error,
            "create_form": create_form,
        },
    )


@login_required
def repository_create(request):
    namespaces = _namespaces(request.user)
    return _create_repository_view(
        request,
        namespaces[0],
        heading="New official repository" if is_administrator(request.user) else "New repository",
        projects=namespaces,
    )


@login_required
def organization_repository_create(request, name):
    organization = _member_organization(request, name)
    return _create_repository_view(
        request,
        organization.name,
        heading=f"New repository in {organization.name}",
    )


@login_required
def official_repository_create(request):
    if not is_administrator(request.user):
        raise PermissionDenied("Only administrators can create an official repository.")
    return _create_repository_view(
        request,
        harbor.OFFICIAL_PROJECT,
        heading="New official repository",
    )


def _create_repository_view(request, project, heading, projects=None):
    default_public = project == harbor.OFFICIAL_PROJECT
    form = RepositoryCreateForm(
        request.POST or None,
        projects=projects,
        initial={"project": project, "public": default_public}
        if projects is not None
        else {"public": default_public},
    )
    if request.method == "POST" and form.is_valid():
        target_project = form.cleaned_data.get("project") or project
        name = form.cleaned_data["name"]
        try:
            try:
                harbor.get_repository(target_project, name)
            except harbor.HarborNotFound:
                pass
            else:
                form.add_error("name", "A repository with this name already exists.")
                return render(
                    request,
                    "registry/repository_form.html",
                    {"form": form, "heading": heading, "project": target_project},
                )
            try:
                harbor.get_project(target_project)
            except harbor.HarborNotFound:
                harbor.create_project(target_project, form.cleaned_data["public"])
                if target_project != harbor.OFFICIAL_PROJECT:
                    try:
                        harbor.add_project_member(
                            target_project,
                            request.user.username,
                            harbor.ROLE_PROJECT_ADMIN,
                        )
                    except harbor.HarborConflict:
                        pass
            harbor.create_repository(
                target_project,
                name,
                tag=form.cleaned_data["tag"],
                description=form.cleaned_data["description"],
            )
            set_repository_public(target_project, name, form.cleaned_data["public"])
        except harbor.HarborError as error:
            form.add_error(None, f"Harbor error: {error}")
        else:
            invalidate_cache()
            return redirect("repository_detail", project=target_project, name=name)
    return render(
        request,
        "registry/repository_form.html",
        {"form": form, "heading": heading, "project": project},
    )


def _filter_and_sort_tags(artifacts, name, sort):
    tags = []
    query = name.lower()
    for artifact in artifacts:
        for tag in artifact.get("tags") or []:
            if query and query not in tag.lower():
                continue
            tags.append(
                {
                    "name": tag,
                    "digest": artifact["digest"],
                    "size": artifact.get("size", 0),
                    "os": artifact.get("os", ""),
                    "architecture": artifact.get("architecture", ""),
                    "push_time": artifact.get("push_time", ""),
                }
            )
    if sort == "created":
        tags.sort(key=lambda item: item["name"])
        tags.sort(key=lambda item: item["push_time"], reverse=True)
    else:
        tags.sort(key=lambda item: item["name"])
    return tags


def repository_detail(request, project, name):
    repository = _visible_repository(request, project, name)
    try:
        artifacts = repository_artifacts(project, name)
    except harbor.HarborError:
        artifacts = []
    tag_name = request.GET.get("name", "").strip()
    sort = request.GET.get("sort", "name")
    if sort not in {"name", "created"}:
        sort = "name"
    tags = _filter_and_sort_tags(artifacts, tag_name, sort)
    role = namespace_role(request.user, project)
    harbor_name = repository.harbor_name
    return render(
        request,
        "registry/repository_detail.html",
        {
            "repository": repository,
            "artifacts": artifacts,
            "tags": tags,
            "name": tag_name,
            "sort": sort,
            "can_star": can_star(request.user, repository),
            "has_starred": request.user.is_authenticated
            and Star.objects.filter(user=request.user, repository=harbor_name).exists(),
            "star_count": Star.objects.filter(repository=harbor_name).count(),
            "can_write": role in {OWNER, MEMBER},
            "can_admin": role == OWNER,
            "pull_host": _push_host(),
        },
    )


@login_required
def repository_settings(request, project, name):
    repository = _changeable_repository(request, project, name, OWNER)
    form = RepositorySettingsForm(
        request.POST or None,
        initial={"description": repository.description, "public": repository.public},
    )
    if request.method == "POST" and form.is_valid():
        try:
            harbor.set_repository_description(project, name, form.cleaned_data["description"])
            set_repository_public(project, name, form.cleaned_data["public"])
        except harbor.HarborError as error:
            form.add_error(None, f"Harbor error: {error}")
        else:
            invalidate_cache()
            return redirect("repository_detail", project=project, name=name)
    return render(
        request,
        "registry/repository_settings.html",
        {"form": form, "repository": repository},
    )


@login_required
def repository_delete(request, project, name):
    repository = _changeable_repository(request, project, name, OWNER)
    error = ""
    if request.method == "POST":
        try:
            harbor.delete_repository(project, name)
        except harbor.HarborError as exc:
            error = f"Harbor error: {exc}"
        else:
            Star.objects.filter(repository=repository.harbor_name).delete()
            RepositoryVisibility.objects.filter(repository=repository.harbor_name).delete()
            try:
                sync_project_visibility(project)
            except harbor.HarborError:
                pass
            invalidate_cache()
            return redirect("repository_list")
    return render(
        request,
        "registry/repository_delete.html",
        {"repository": repository, "error": error},
    )


@login_required
def tag_delete(request, project, name, tag):
    repository = _changeable_repository(request, project, name, MEMBER)
    try:
        artifacts = harbor.list_artifacts(project, name)
    except harbor.HarborError as exc:
        raise Http404 from exc
    digest = next((a["digest"] for a in artifacts if tag in a["tags"]), None)
    if digest is None:
        raise Http404
    error = ""
    if request.method == "POST":
        try:
            harbor.delete_tag(project, name, digest, tag)
        except harbor.HarborError as exc:
            error = f"Harbor error: {exc}"
        else:
            invalidate_cache()
            return redirect("repository_detail", project=project, name=name)
    return render(
        request,
        "registry/tag_delete.html",
        {"repository": repository, "tag": tag, "error": error},
    )


@login_required
@require_POST
def repository_star(request, project, name):
    repository = _visible_repository(request, project, name)
    if not can_star(request.user, repository):
        raise PermissionDenied("You cannot star this repository.")
    star, created = Star.objects.get_or_create(
        user=request.user,
        repository=repository.harbor_name,
    )
    if not created:
        star.delete()
    return redirect(repository.get_absolute_url())


def _push_host():
    return settings.HARBOR_PUBLIC_HOST


def _visible_repository(request, project, name):
    try:
        repository = get_repository(project, name)
    except harbor.HarborNotFound as error:
        raise Http404 from error
    except harbor.HarborError as error:
        raise Http404("Harbor is not reachable.") from error
    if not repository.public and namespace_role(request.user, project) is None:
        raise Http404
    return repository


def _changeable_repository(request, project, name, minimum):
    repository = _visible_repository(request, project, name)
    role = namespace_role(request.user, project)
    allowed = {OWNER} if minimum == OWNER else {OWNER, MEMBER}
    if role not in allowed:
        raise PermissionDenied("You cannot change this repository.")
    return repository
