from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.root.register('account_audits', 'products.account_audits.backend.presentation.views:AccountAuditStartViewSet', 'account_audits')
