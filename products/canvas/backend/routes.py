from posthog.api.routing import RouterRegistry

def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('canvases', 'products.canvas.backend.presentation.views:CanvasViewSet', 'project_canvases', ['team_id'])
