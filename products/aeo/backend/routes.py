from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('aeo_prompts', 'products.aeo.backend.presentation.views:AEOPromptViewSet', 'project_aeo_prompts', ['team_id'])
    routers.projects.register('aeo_brands', 'products.aeo.backend.presentation.views:AEOBrandViewSet', 'project_aeo_brands', ['team_id'])
    routers.projects.register('aeo_engines', 'products.aeo.backend.presentation.views:AEOEngineViewSet', 'project_aeo_engines', ['team_id'])
    routers.projects.register('aeo_keywords', 'products.aeo.backend.presentation.keyword_views:AEOKeywordViewSet', 'project_aeo_keywords', ['team_id'])
    routers.projects.register('aeo_setup', 'products.aeo.backend.presentation.setup_views:AEOSetupViewSet', 'project_aeo_setup', ['team_id'])
