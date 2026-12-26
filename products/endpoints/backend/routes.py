from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('endpoints', 'products.endpoints.backend.presentation.views.api:EndpointViewSet', 'project_endpoints', ['team_id'])
