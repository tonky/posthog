from posthog.api.routing import RouterRegistry, lazy_routes
from posthog.settings import EE_AVAILABLE


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    if not EE_AVAILABLE:
        return
    subscriptions_router = routers.projects.register('subscriptions', 'products.subscriptions.backend.presentation.views:SubscriptionViewSet', 'project_subscriptions', ['team_id'])
    subscriptions_router.register('deliveries', 'products.subscriptions.backend.presentation.views:SubscriptionDeliveryViewSet', 'project_subscription_deliveries', ['team_id', 'subscription_id'])
