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
    namespace_repositories,
    namespace_role,
)
from registry.forms import RepositoryCreateForm, RepositorySettingsForm
from registry.models import Organization, Star
from registry.organization_views import _member_organization
from registry.roles import is_administrator


def _namespaces(user):
    names = [user.username]
    names += list(Organization.objects.filter(members=user).values_list("name", flat=True))
    if is_administrator(user):
        names.append(harbor.OFFICIAL_PROJECT)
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
    create_form = RepositoryCreateForm(
        projects=namespaces,
        initial={"project": request.user.username, "public": _project_is_public(request.user.username)},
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
        initial={"public": _project_is_public(organization.name)},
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
    return _create_repository_view(
        request,
        request.user.username,
        heading="New repository",
        projects=_namespaces(request.user),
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


def _project_is_public(project):
    try:
        return harbor.get_project(project)["public"]
    except harbor.HarborError:
        return False


def _create_repository_view(request, project, heading, projects=None):
    form = RepositoryCreateForm(
        request.POST or None,
        projects=projects,
        initial={"project": project, "public": _project_is_public(project)}
        if projects is not None
        else {"public": _project_is_public(project)},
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
            harbor.set_project_public(target_project, form.cleaned_data["public"])
        except harbor.HarborError as error:
            form.add_error(None, f"Harbor error: {error}")
        else:
            return redirect("repository_detail", project=target_project, name=name)
    return render(
        request,
        "registry/repository_form.html",
        {"form": form, "heading": heading, "project": project},
    )


def repository_detail(request, project, name):
    repository = _visible_repository(request, project, name)
    try:
        artifacts = harbor.list_artifacts(project, name)
    except harbor.HarborError:
        artifacts = []
    role = namespace_role(request.user, project)
    full_name = repository.full_name
    return render(
        request,
        "registry/repository_detail.html",
        {
            "repository": repository,
            "artifacts": artifacts,
            "can_star": can_star(request.user, repository),
            "has_starred": request.user.is_authenticated
            and Star.objects.filter(user=request.user, repository=full_name).exists(),
            "star_count": Star.objects.filter(repository=full_name).count(),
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
            harbor.set_project_public(project, form.cleaned_data["public"])
        except harbor.HarborError as error:
            form.add_error(None, f"Harbor error: {error}")
        else:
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
    Star.objects.get_or_create(user=request.user, repository=repository.full_name)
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
