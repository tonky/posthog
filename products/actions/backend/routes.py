from posthog.api.routing import RouterRegistry

def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('actions', 'products.actions.backend.presentation.views.action:ActionViewSet', 'project_actions', ['project_id'])
