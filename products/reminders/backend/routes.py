from posthog.api.routing import RouterRegistry

def register_routes(routers: RouterRegistry) -> None:
    routers.root.register('reminders', 'products.reminders.backend.api.reminder:ReminderViewSet', 'reminders')
