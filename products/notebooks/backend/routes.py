from django.urls import URLPattern, path
from posthog.api.routing import RouterRegistry
from products.notebooks.backend.presentation.views.sandbox_heartbeat import notebook_sql_v2_data_plane_heartbeat
api_urlpatterns: list[URLPattern] = [path('sandbox/heartbeat/', notebook_sql_v2_data_plane_heartbeat, name='notebook_sandbox_heartbeat')]

def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('notebook_widgets', 'products.notebooks.backend.presentation.views.reusable_widget:ReusableWidgetViewSet', 'project_reusable_widgets', ['project_id'])
    project_notebooks_router = routers.projects.register('notebooks', 'products.notebooks.backend.presentation.views.notebook:NotebookViewSet', 'project_notebooks', ['project_id'])
    project_notebooks_router.register('sharing', 'posthog.api.sharing:SharingConfigurationViewSet', 'project_notebook_sharing', ['project_id', 'notebook_id'])
