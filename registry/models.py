from pathlib import Path
from uuid import uuid4

from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models, transaction
from django.db.models.signals import m2m_changed, post_delete
from django.dispatch import receiver


class User(AbstractUser):
    display_name = models.CharField(max_length=150, blank=True)
    bio = models.TextField(blank=True)
    must_change_password = models.BooleanField(default=False)
    verified_publisher = models.BooleanField(default=False)
    sponsored_oss = models.BooleanField(default=False)


def organization_image_path(_instance, filename):
    return f"organizations/{uuid4().hex}{Path(filename).suffix.lower()}"


class Organization(models.Model):
    owner = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="owned_organizations",
    )
    members = models.ManyToManyField(User, related_name="organizations")
    name = models.CharField(
        max_length=255,
        unique=True,
        validators=[
            RegexValidator(
                r"^[a-z0-9]+(?:[._-][a-z0-9]+)*$",
                "Use lowercase letters, digits, and . _ -",
            )
        ],
    )
    description = models.CharField(max_length=255)
    image = models.ImageField(upload_to=organization_image_path)

    class Meta:
        ordering = ["name"]

    def save(self, *args, **kwargs):
        old_image = None
        if self.pk:
            old_image = type(self).objects.filter(pk=self.pk).values_list("image", flat=True).first()
        super().save(*args, **kwargs)
        self.members.add(self.owner)
        if old_image and old_image != self.image.name:
            storage = self.image.storage
            transaction.on_commit(lambda: storage.delete(old_image))

    def __str__(self):
        return self.name


@receiver(post_delete, sender=Organization)
def delete_organization_image(sender, instance, **_kwargs):
    if instance.image:
        storage = instance.image.storage
        image_name = instance.image.name
        transaction.on_commit(lambda: storage.delete(image_name))


@receiver(m2m_changed, sender=Organization.members.through)
def keep_owner_as_member(sender, instance, action, reverse, pk_set, **_kwargs):
    if action == "pre_remove":
        if reverse:
            owned = Organization.objects.filter(owner=instance, pk__in=pk_set)
            pk_set.difference_update(owned.values_list("pk", flat=True))
        else:
            pk_set.discard(instance.owner_id)
    elif action == "pre_clear":
        owns_membership = (
            Organization.objects.filter(owner=instance, members=instance).exists()
            if reverse
            else True
        )
        if owns_membership:
            raise ValidationError("The organization owner must remain a member.")


class Star(models.Model):
    """A user's star on a Harbor repository, identified by its `project/repository` name."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="stars")
    repository = models.CharField(max_length=511)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "repository"], name="unique_star_per_user"),
        ]
        ordering = ["repository"]

    def __str__(self):
        return f"{self.user.username} -> {self.repository}"


class RepositoryVisibility(models.Model):
    """Per-repository visibility on the Dockbay site, keyed by `project/repository`."""

    repository = models.CharField(max_length=511, unique=True)
    public = models.BooleanField(default=False)

    class Meta:
        ordering = ["repository"]

    def __str__(self):
        return f"{self.repository} ({'public' if self.public else 'private'})"
