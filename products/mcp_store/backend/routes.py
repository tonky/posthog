from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.root.register('mcp_store/oauth_redirect', 'products.mcp_store.backend.presentation.views:MCPOAuthRedirectViewSet', 'mcp_oauth_redirect')
    routers.root.register('mcp_store/gateway/servers', 'products.mcp_store.backend.presentation.agent_views:MCPGatewayAgentViewSet', 'mcp_gateway_agent_servers')
    routers.projects.register('mcp_servers', 'products.mcp_store.backend.presentation.views:MCPServerViewSet', 'project_mcp_servers', ['team_id'])
    routers.projects.register('mcp_server_installations', 'products.mcp_store.backend.presentation.views:MCPServerInstallationViewSet', 'project_mcp_server_installations', ['team_id'])
    routers.projects.register('mcp_gateway/servers', 'products.mcp_store.backend.presentation.gateway_views:MCPGatewayServerViewSet', 'project_mcp_gateway_servers', ['team_id'])
    routers.projects.register('mcp_gateway/service_accounts', 'products.mcp_store.backend.presentation.gateway_views:MCPServiceAccountViewSet', 'project_mcp_gateway_service_accounts', ['team_id'])
    routers.projects.register('mcp_gateway/rules', 'products.mcp_store.backend.presentation.gateway_views:MCPOrgRuleViewSet', 'project_mcp_gateway_rules', ['team_id'])
    routers.projects.register('mcp_gateway/audit', 'products.mcp_store.backend.presentation.gateway_views:MCPAuditEventViewSet', 'project_mcp_gateway_audit', ['team_id'])
    routers.projects.register('mcp_gateway/config', 'products.mcp_store.backend.presentation.gateway_views:MCPGatewayConfigViewSet', 'project_mcp_gateway_config', ['team_id'])
    routers.projects.register('mcp_gateway/members', 'products.mcp_store.backend.presentation.gateway_views:MCPGatewayMemberViewSet', 'project_mcp_gateway_members', ['team_id'])
