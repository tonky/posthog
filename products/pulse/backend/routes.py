from posthog.api.routing import RouterRegistry

def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('pulse/brief_configs', 'products.pulse.backend.api.brief:BriefConfigViewSet', 'project_pulse_brief_configs', ['team_id'])
    routers.projects.register('pulse/briefs', 'products.pulse.backend.api.brief:ProductBriefViewSet', 'project_pulse_briefs', ['team_id'])
