from posthog.api.routing import RouterRegistry

def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('notifications', 'products.notifications.backend.presentation.views:NotificationsViewSet', 'project_notifications', ['team_id'])
