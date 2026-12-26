from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('terminal_ai', 'products.posthog_ai.backend.presentation.terminal_ai:TerminalAIViewSet', 'project_terminal_ai', ['team_id'])
    routers.projects.register('mcp_tools', 'products.posthog_ai.backend.api.mcp_tools:MCPToolsViewSet', 'project_mcp_tools', ['team_id'])
    routers.projects.register('turn_suggestions', 'products.posthog_ai.backend.api.turn_suggestions:TurnSuggestionsViewSet', 'project_turn_suggestions', ['team_id'])
