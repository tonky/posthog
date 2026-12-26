from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('alerts', 'products.alerts.backend.presentation.views.alert:AlertViewSet', 'project_alerts', ['team_id'])
