from django.contrib.auth import login, update_session_auth_hash
from django.db import transaction
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm, PasswordChangeForm
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render

from registry.forms import (
    BadgeAssignmentForm,
    CreateAdministratorForm,
    LogSearchForm,
    ProfileForm,
    RegisterForm,
)
from registry.health import health_status
from registry.logs import LogSearchUnavailable, search_logs
from registry import catalog, harbor
from registry.models import Star, User
from registry.roles import is_administrator
from registry.search import search_ordinary_users


def health(request):
    return HttpResponse(health_status())


def home(request):
    return render(request, "registry/home.html")


@login_required
def profile(request, username):
    subject = get_object_or_404(User, username=username)
    starred_repositories = _public_stars(subject)
    if request.method == "POST" and request.user != subject:
        return HttpResponseForbidden("You can edit only your own profile.")

    form = ProfileForm(request.POST or None, instance=subject)
    if request.method == "POST" and form.is_valid():
        form.save()
        return redirect("profile", username=subject.username)
    return render(
        request,
        "registry/profile.html",
        {
            "subject": subject,
            "form": form,
            "can_edit": request.user == subject,
            "starred_repositories": starred_repositories,
        },
    )


def register(request):
    if request.user.is_authenticated:
        return redirect(_after_login(request.user))

    form = RegisterForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if _create_user(form):
            return redirect("login")
    return render(request, "registry/register.html", {"form": form})


def login_view(request):
    if request.user.is_authenticated:
        return redirect(_after_login(request.user))

    form = AuthenticationForm(request, data=request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.get_user()
        login(request, user)
        return redirect(_after_login(user))
    return render(request, "registry/login.html", {"form": form})


@login_required
def change_password(request):
    form = PasswordChangeForm(request.user, data=request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                user = form.save()
                user.must_change_password = False
                user.save(update_fields=["must_change_password"])
                try:
                    harbor.provision_user(
                        user.username,
                        user.email,
                        form.cleaned_data["new_password1"],
                        is_admin=is_administrator(user),
                    )
                except harbor.HarborError:
                    # Administrators do not push images, so a Harbor outage must not
                    # lock them out of the forced first-login password change.
                    if not is_administrator(user):
                        raise
        except harbor.HarborError as error:
            form.add_error(None, f"Harbor error: {error}")
        else:
            update_session_auth_hash(request, user)
            return redirect("home")
    return render(request, "registry/change_password.html", {"form": form})


@login_required
def create_administrator(request):
    if not request.user.is_superuser:
        return HttpResponseForbidden("Only the superadmin can add an administrator.")

    form = CreateAdministratorForm(request.POST or None)
    created = False
    if request.method == "POST" and form.is_valid():
        if _create_user(form, is_staff=True):
            created = True
            form = CreateAdministratorForm()
    return render(
        request,
        "registry/create_administrator.html",
        {"form": form, "created": created},
    )


@login_required
def user_badges(request):
    if not (request.user.is_staff or request.user.is_superuser):
        return HttpResponseForbidden("Only administrators can assign user badges.")

    query = request.GET.get("q", request.POST.get("q", "")).strip()
    form = BadgeAssignmentForm(request.POST or None)
    assigned = False
    if request.method == "POST" and form.is_valid():
        form.save()
        catalog.invalidate_cache()
        form = BadgeAssignmentForm()
        assigned = True
    return render(
        request,
        "registry/user_badges.html",
        {
            "users": search_ordinary_users(query),
            "query": query,
            "form": form,
            "assigned": assigned,
        },
    )


@login_required
def log_search(request):
    if not is_administrator(request.user):
        return HttpResponseForbidden("Only administrators can search application logs.")

    form = LogSearchForm(request.GET or None)
    results = []
    unavailable = False
    if request.GET and form.is_valid():
        try:
            results = search_logs(form.elasticsearch_query)
        except LogSearchUnavailable:
            unavailable = True
    return render(
        request,
        "registry/log_search.html",
        {"form": form, "results": results, "unavailable": unavailable},
    )


def _after_login(user):
    if user.must_change_password:
        return "change_password"
    return "home"


def _create_user(form, **extra):
    """Create the Dockbay user and the matching Harbor user, or neither."""
    username = form.cleaned_data["username"]
    password = form.cleaned_data["password"]
    is_admin = bool(extra.get("is_staff") or extra.get("is_superuser"))
    try:
        with transaction.atomic():
            User.objects.create_user(username=username, password=password, **extra)
            harbor.provision_user(username, "", password, is_admin=is_admin)
    except harbor.HarborError as error:
        form.add_error(None, f"Harbor error: {error}")
        return False
    return True


def _public_stars(subject):
    """Starred repositories that still exist and are public in Harbor."""
    public = {}
    stars = []
    for star in Star.objects.filter(user=subject):
        project, _, name = star.repository.partition("/")
        if project not in public:
            try:
                public[project] = harbor.get_project(project)["public"]
            except harbor.HarborError:
                public[project] = False
        if not public[project]:
            continue
        try:
            harbor.get_repository(project, name)
        except harbor.HarborError:
            continue
        display_name = name if project == harbor.OFFICIAL_PROJECT else star.repository
        stars.append({"full_name": display_name, "project": project, "name": name})
    return stars
