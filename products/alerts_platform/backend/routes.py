from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('platform_alerts', 'products.alerts_platform.backend.presentation.views.platform_alert:PlatformAlertConfigurationViewSet', 'project_platform_alerts', ['team_id'])
    routers.projects.register('platform_alert_receivers', 'products.alerts_platform.backend.presentation.views.platform_alert_routing:PlatformAlertReceiverViewSet', 'project_platform_alert_receivers', ['team_id'])
    routers.projects.register('platform_alert_routes', 'products.alerts_platform.backend.presentation.views.platform_alert_routing:PlatformAlertRouteViewSet', 'project_platform_alert_routes', ['team_id'])
