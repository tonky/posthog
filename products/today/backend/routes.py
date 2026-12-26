"""Route registration for today. Auto-discovered by posthog/api/__init__.py."""
from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('today', 'products.today.backend.presentation.views:TodayViewSet', 'project_today', ['team_id'])
