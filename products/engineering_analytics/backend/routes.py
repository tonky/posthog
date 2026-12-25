from posthog.api.routing import RouterRegistry

def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('engineering_analytics', 'products.engineering_analytics.backend.presentation.views:EngineeringAnalyticsViewSet', 'project_engineering_analytics', ['project_id'])
