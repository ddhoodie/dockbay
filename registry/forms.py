from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator

from registry.logs import LogQueryError, build_elasticsearch_query
from registry.models import Organization
from registry.search import search_ordinary_users


PROJECT_NAME_VALIDATOR = RegexValidator(
    r"^[a-z0-9]+(?:[._-][a-z0-9]+)*$",
    "Use lowercase letters, digits, and . _ - (the name is also your Harbor project).",
)
RESERVED_NAMES = {"library"}


class UsernamePasswordForm(forms.Form):
    username = forms.CharField(max_length=150, label="Username")
    password = forms.CharField(widget=forms.PasswordInput, label="Password")

    def clean_username(self):
        username = self.cleaned_data["username"]
        UnicodeUsernameValidator()(username)
        PROJECT_NAME_VALIDATOR(username)
        if (
            username in RESERVED_NAMES
            or get_user_model().objects.filter(username=username).exists()
            or Organization.objects.filter(name=username).exists()
        ):
            raise ValidationError("That username is taken.")
        return username

    def clean_password(self):
        password = self.cleaned_data["password"]
        username = self.data.get("username")
        user = get_user_model()(username=username) if username else None
        validate_password(password, user=user)
        return password


class ProfileForm(forms.ModelForm):
    class Meta:
        model = get_user_model()
        fields = ["display_name", "email", "bio"]
        labels = {
            "display_name": "Display name",
            "email": "Email",
            "bio": "Bio",
        }


class CreateAdministratorForm(UsernamePasswordForm):
    pass


class LogSearchForm(forms.Form):
    query = forms.CharField(max_length=500, label="Query")

    def clean_query(self):
        query = self.cleaned_data["query"].strip()
        try:
            self.elasticsearch_query = build_elasticsearch_query(query)
        except LogQueryError as error:
            raise ValidationError(str(error)) from None
        return query


class BadgeAssignmentForm(forms.Form):
    BADGES = (
        ("verified_publisher", "Verified Publisher"),
        ("sponsored_oss", "Sponsored OSS"),
    )

    user = forms.ModelChoiceField(queryset=get_user_model().objects.none())
    badge = forms.ChoiceField(choices=BADGES)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["user"].queryset = get_user_model().objects.filter(
            is_staff=False,
            is_superuser=False,
        )

    def save(self):
        user = self.cleaned_data["user"]
        badge = self.cleaned_data["badge"]
        setattr(user, badge, True)
        user.save(update_fields=[badge])
        return user


class RegisterForm(UsernamePasswordForm):
    password_confirmation = forms.CharField(
        widget=forms.PasswordInput,
        label="Confirm password",
    )

    def clean(self):
        cleaned = super().clean()
        password = cleaned.get("password")
        confirmation = cleaned.get("password_confirmation")
        if password and confirmation and password != confirmation:
            self.add_error("password_confirmation", "Passwords do not match.")
        return cleaned


class OrganizationCreateForm(forms.ModelForm):
    public = forms.BooleanField(required=False, label="Public")

    class Meta:
        model = Organization
        fields = ["name", "description", "image"]
        labels = {
            "name": "Name",
            "description": "Description",
            "image": "Image",
        }

    def __init__(self, owner, *args, **kwargs):
        self.owner = owner
        super().__init__(*args, **kwargs)

    def clean_name(self):
        name = self.cleaned_data["name"]
        if name in RESERVED_NAMES or get_user_model().objects.filter(username=name).exists():
            raise ValidationError("That name is taken.")
        return name

    def save(self, commit=True):
        organization = super().save(commit=False)
        organization.owner = self.owner
        if commit:
            organization.save()
        return organization


class OrganizationSettingsForm(forms.ModelForm):
    public = forms.BooleanField(required=False, label="Public")

    class Meta:
        model = Organization
        fields = ["description", "image"]
        labels = {"description": "Description", "image": "Image"}


class OrganizationMemberForm(forms.Form):
    user = forms.ModelChoiceField(queryset=get_user_model().objects.none())

    def __init__(self, organization, *args, **kwargs):
        self.organization = organization
        super().__init__(*args, **kwargs)
        self.fields["user"].queryset = search_ordinary_users("").filter(
            is_active=True,
        ).exclude(organizations=organization)

    def save(self):
        user = self.cleaned_data["user"]
        self.organization.members.add(user)
        return user


class RepositoryCreateForm(forms.Form):
    project = forms.ChoiceField(label="Project / Organization", required=False)
    name = forms.CharField(
        max_length=255,
        label="Name",
        validators=[
            RegexValidator(
                r"^[a-z0-9]+(?:[._-][a-z0-9]+)*$",
                "Use lowercase letters, digits, and . _ -",
            )
        ],
    )
    description = forms.CharField(max_length=1024, required=False, label="Description")
    tag = forms.CharField(
        max_length=128,
        initial="latest",
        label="Initial tag",
        validators=[
            RegexValidator(
                r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$",
                "Use letters, digits, and . _ -, starting with a letter, digit, or _.",
            )
        ],
    )
    public = forms.BooleanField(
        required=False,
        label="Public (applies to every repository of this namespace)",
    )

    def __init__(self, *args, projects=None, **kwargs):
        super().__init__(*args, **kwargs)
        if projects is not None:
            self.fields["project"].choices = [(name, name) for name in projects]
            self.fields["project"].required = True
        else:
            self.fields.pop("project")


class RepositorySettingsForm(forms.Form):
    description = forms.CharField(max_length=1024, required=False, label="Description")
    public = forms.BooleanField(
        required=False,
        label="Public (applies to every repository of this namespace)",
    )
