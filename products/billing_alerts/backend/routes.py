from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.organizations.register('billing/alerts', 'products.billing_alerts.backend.presentation.views:BillingAlertViewSet', 'organization_billing_alerts', ['organization_id'])
