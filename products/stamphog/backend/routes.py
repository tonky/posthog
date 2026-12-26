"""Route registration for stamphog. Auto-discovered by posthog/api/__init__.py."""

from typing import Any

from django.urls import URLPattern

from posthog.api.routing import RouterRegistry, lazy_factory, lazy_routes
from posthog.utils import opt_slash_path


def _build_stamphog_github_webhook() -> Any:
    from posthog.ingress.github.provider import build_github_provider  # noqa: PLC0415
    from posthog.ingress.views import build_webhook_view  # noqa: PLC0415

    return build_webhook_view(build_github_provider("stamphog"))


webhook_urlpatterns: list[URLPattern] = [
    opt_slash_path("github", lazy_factory(_build_stamphog_github_webhook, name="stamphog_github_webhook"))
]


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register(
        "code_review/approvals",
        "products.stamphog.backend.presentation.views:StamphogProjectSettingsViewSet",
        "project_code_review_approval_project_settings",
        ["team_id"],
    )
    routers.projects.register(
        "code_review/approvals/repositories",
        "products.stamphog.backend.presentation.views:StamphogRepoConfigViewSet",
        "project_code_review_approval_repositories",
        ["team_id"],
    )
    routers.projects.register(
        "code_review/approvals/pull_requests",
        "products.stamphog.backend.presentation.views:PullRequestViewSet",
        "project_code_review_approval_pull_requests",
        ["team_id"],
    )
    routers.projects.register(
        "code_review/approvals/runs",
        "products.stamphog.backend.presentation.views:ReviewRunViewSet",
        "project_code_review_approval_runs",
        ["team_id"],
    )
    routers.projects.register(
        "code_review/approvals/digests",
        "products.stamphog.backend.presentation.views:DigestRunViewSet",
        "project_code_review_approval_digests",
        ["team_id"],
    )
    routers.projects.register(
        "code_review/approvals/reviewer_routing",
        "products.stamphog.backend.presentation.views:RoutingRunViewSet",
        "project_code_review_approval_reviewer_routing",
        ["team_id"],
    )
