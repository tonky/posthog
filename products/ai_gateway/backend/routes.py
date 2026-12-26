from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.root.register('ai_gateway/dev_tokens', 'products.ai_gateway.backend.presentation.views:DevGatewayTokenViewSet', 'ai_gateway_dev_tokens')
