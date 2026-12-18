from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render

from registry import catalog, harbor
from registry.forms import (
    OrganizationCreateForm,
    OrganizationMemberForm,
    OrganizationSettingsForm,
)
from registry.models import Organization, RepositoryVisibility, Star


@login_required
def organization_list(request):
    organizations = Organization.objects.filter(members=request.user)
    return render(
        request,
        "registry/organization_list.html",
        {"organizations": organizations},
    )


@login_required
def organization_create(request):
    if request.user.is_staff or request.user.is_superuser:
        raise PermissionDenied("Only ordinary users can create organizations.")
    form = OrganizationCreateForm(
        request.user,
        request.POST or None,
        request.FILES or None,
    )
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                organization = form.save()
                harbor.create_project(organization.name, form.cleaned_data["public"])
                harbor.add_project_member(
                    organization.name,
                    request.user.username,
                    harbor.ROLE_PROJECT_ADMIN,
                )
        except harbor.HarborError as error:
            form.add_error(None, f"Harbor error: {error}")
        else:
            catalog.invalidate_cache()
            return redirect("organization_detail", name=organization.name)
    return render(
        request,
        "registry/organization_form.html",
        {"form": form, "heading": "New organization", "submit_label": "Create"},
    )


@login_required
def organization_detail(request, name):
    organization = _member_organization(request, name)
    return render(
        request,
        "registry/organization_detail.html",
        {"organization": organization},
    )


@login_required
def organization_settings(request, name):
    organization = _owned_organization(request, name)
    try:
        public = harbor.get_project(organization.name)["public"]
    except harbor.HarborError:
        public = False
    form = OrganizationSettingsForm(
        request.POST or None,
        request.FILES or None,
        instance=organization,
        initial={"public": public},
    )
    if request.method == "POST" and form.is_valid():
        try:
            harbor.set_project_public(organization.name, form.cleaned_data["public"])
        except harbor.HarborError as error:
            form.add_error(None, f"Harbor error: {error}")
        else:
            form.save()
            catalog.invalidate_cache()
            return redirect("organization_detail", name=organization.name)
    return render(
        request,
        "registry/organization_form.html",
        {
            "form": form,
            "heading": f"Settings for {organization.name}",
            "submit_label": "Save",
        },
    )


@login_required
def organization_members(request, name):
    organization = _member_organization(request, name)
    is_owner = organization.owner_id == request.user.id
    if request.method == "POST" and not is_owner:
        raise PermissionDenied("Only the owner can add organization members.")

    form = OrganizationMemberForm(organization, request.POST or None) if is_owner else None
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                user = form.save()
                try:
                    harbor.add_project_member(organization.name, user.username)
                except harbor.HarborConflict:
                    pass
        except harbor.HarborError as error:
            form.add_error(None, f"Harbor error: {error}")
        else:
            return redirect("organization_members", name=organization.name)

    query = request.GET.get("q", "").strip()
    candidates = form.fields["user"].queryset if form else organization.members.none()
    if query and form:
        candidates = candidates.filter(username__icontains=query)
    return render(
        request,
        "registry/organization_members.html",
        {
            "organization": organization,
            "members": organization.members.order_by("username"),
            "is_owner": is_owner,
            "form": form,
            "candidates": candidates,
            "query": query,
        },
    )


@login_required
def organization_deactivate(request, name):
    organization = _owned_organization(request, name)
    error = ""
    if request.method == "POST":
        try:
            with transaction.atomic():
                organization.delete()
                Star.objects.filter(repository__startswith=f"{name}/").delete()
                RepositoryVisibility.objects.filter(repository__startswith=f"{name}/").delete()
                try:
                    harbor.delete_project(name)
                except harbor.HarborNotFound:
                    pass
        except harbor.HarborError as exc:
            error = f"Harbor error: {exc}"
        else:
            catalog.invalidate_cache()
            return redirect("organization_list")
    return render(
        request,
        "registry/organization_deactivate.html",
        {"organization": organization, "error": error},
    )


def _member_organization(request, name):
    try:
        return Organization.objects.get(name=name, members=request.user)
    except Organization.DoesNotExist as error:
        raise Http404 from error


def _owned_organization(request, name):
    organization = get_object_or_404(Organization, name=name)
    if organization.owner_id != request.user.id:
        raise PermissionDenied("Only the owner can change this organization.")
    return organization
