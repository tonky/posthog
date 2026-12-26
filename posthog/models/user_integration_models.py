"""Django models for user-scoped integrations (`UserIntegration` and `GitHubInstallRequest`).

Split out of `posthog.models.user_integration` so `posthog.models.__init__` and
`integration_repository_cache` can register the Django models during `django.setup()`
without eagerly pulling in `github_integration_base`, `credentials_service`, or
`posthog.integrations.backend`.
"""

from django.db import models
from django.utils.functional import Promise

from posthog.helpers.encrypted_fields import EncryptedJSONField
from posthog.models.utils import UUIDModel


def user_integration_kind_choices() -> list[tuple[str, str | Promise]]:
    return list(UserIntegration.IntegrationKind.choices)


# Keep migration serialization path identical to posthog/migrations/1379_userintegration_kind_callable_choices.py.
user_integration_kind_choices.__module__ = "posthog.models.user_integration"


class UserIntegration(UUIDModel):
    """User-scoped integration with an external service."""

    class IntegrationKind(models.TextChoices):
        GITHUB = "github"
        SLACK = "slack"
        CODEX = "codex"

    user = models.ForeignKey(
        "posthog.User",
        on_delete=models.CASCADE,
        related_name="integrations",
    )
    kind = models.CharField(max_length=32, choices=user_integration_kind_choices)
    # The ID of the integration in the external system, same as on Integration
    integration_id = models.TextField()
    config = models.JSONField(default=dict)
    sensitive_config = EncryptedJSONField(default=dict)
    repository_cache = models.JSONField(default=list, blank=True)
    repository_cache_updated_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "posthog_user_integration"
        unique_together = [("user", "kind", "integration_id")]
        constraints = [
            models.UniqueConstraint(
                fields=["user"], condition=models.Q(kind="codex"), name="unique_codex_user_integration"
            ),
        ]
        indexes = [
            models.Index(fields=["kind", "integration_id"], name="user_integration_kind_extid"),
        ]


class GitHubInstallRequest(UUIDModel):
    """Durable record of a personal GitHub App install that an org owner must approve."""

    class Status(models.TextChoices):
        PENDING = "pending"
        APPROVED = "approved"
        UNIDENTIFIED = "unidentified"

    # db_constraint=False: posthog_user is a hot table, see safe-django-migrations.md.
    user = models.ForeignKey(
        "posthog.User",
        on_delete=models.CASCADE,
        db_constraint=False,
        related_name="github_install_requests",
    )
    github_user_id = models.BigIntegerField(null=True, blank=True)
    github_login = models.CharField(max_length=255, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    installation_id = models.CharField(max_length=64, null=True, blank=True)
    account_login = models.CharField(max_length=255, null=True, blank=True)
    account_type = models.CharField(max_length=32, null=True, blank=True)
    requested_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "posthog_github_install_request"
        indexes = [
            models.Index(fields=["github_user_id", "status"], name="github_install_req_ghuser_idx"),
        ]
