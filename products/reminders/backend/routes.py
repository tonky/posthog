from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.root.register('reminders', 'products.reminders.backend.api.reminder:ReminderViewSet', 'reminders')
