from posthog.api.routing import RouterRegistry

def register_routes(routers: RouterRegistry) -> None:
    routers.organizations.register('agent_transcripts', 'products.agent_transcripts.backend.presentation.views:AgentTranscriptViewSet', 'organization_agent_transcripts', ['organization_id'])
