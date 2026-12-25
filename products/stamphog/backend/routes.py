"""Route registration for stamphog. Auto-discovered by posthog/api/__init__.py."""
from django.urls import URLPattern
from posthog.api.routing import RouterRegistry
from posthog.ingress.github.provider import build_github_provider
from posthog.ingress.views import build_webhook_view
from posthog.utils import opt_slash_path
webhook_urlpatterns: list[URLPattern] = [opt_slash_path('github', build_webhook_view(build_github_provider('stamphog')))]

def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('code_review/approvals', 'products.stamphog.backend.presentation.views:StamphogProjectSettingsViewSet', 'project_code_review_approval_project_settings', ['team_id'])
    routers.projects.register('code_review/approvals/repositories', 'products.stamphog.backend.presentation.views:StamphogRepoConfigViewSet', 'project_code_review_approval_repositories', ['team_id'])
    routers.projects.register('code_review/approvals/pull_requests', 'products.stamphog.backend.presentation.views:PullRequestViewSet', 'project_code_review_approval_pull_requests', ['team_id'])
    routers.projects.register('code_review/approvals/runs', 'products.stamphog.backend.presentation.views:ReviewRunViewSet', 'project_code_review_approval_runs', ['team_id'])
    routers.projects.register('code_review/approvals/digests', 'products.stamphog.backend.presentation.views:DigestRunViewSet', 'project_code_review_approval_digests', ['team_id'])
    routers.projects.register('code_review/approvals/reviewer_routing', 'products.stamphog.backend.presentation.views:RoutingRunViewSet', 'project_code_review_approval_reviewer_routing', ['team_id'])
