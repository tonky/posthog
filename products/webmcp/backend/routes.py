from posthog.api.routing import RouterRegistry

def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('webmcp', 'products.webmcp.backend.presentation.views:WebMCPViewSet', 'project_webmcp', ['project_id'])
