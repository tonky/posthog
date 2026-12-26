from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('streamlit_apps', 'products.streamlit_apps.backend.presentation.views:StreamlitAppViewSet', 'project_streamlit_apps', ['team_id'])
