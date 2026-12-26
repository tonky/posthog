from posthog.api.routing import RouterRegistry, lazy_routes
from posthog.settings import EE_AVAILABLE


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    if not EE_AVAILABLE:
        return
    routers.projects.register('groups', 'products.groups.backend.presentation.views:GroupsViewSet', 'project_groups', ['team_id'])
    routers.projects.register('groups_types', 'products.groups.backend.presentation.views:GroupsTypesViewSet', 'project_groups_types', ['project_id'])
