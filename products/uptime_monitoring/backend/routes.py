from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('uptime_monitors', 'products.uptime_monitoring.backend.presentation.views:UptimeMonitorViewSet', 'project_uptime_monitors', ['project_id'])
