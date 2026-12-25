from posthog.api.routing import RouterRegistry

def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('ui_customization', 'products.ui_customization.backend.presentation.views:UICustomizationViewSet', 'project_ui_customization', ['team_id'])
