from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('apm/services', 'products.apm.backend.presentation.views:ServicesHealthViewSet', 'project_apm_services', ['team_id'])
    routers.projects.register('apm/endpoints', 'products.apm.backend.presentation.views:EndpointsHealthViewSet', 'project_apm_endpoints', ['team_id'])
    routers.projects.register('apm/endpoint_time_spent', 'products.apm.backend.presentation.views:EndpointTimeSpentViewSet', 'project_apm_endpoint_time_spent', ['team_id'])
    routers.projects.register('apm/service_map', 'products.apm.backend.presentation.views:ServiceMapViewSet', 'project_apm_service_map', ['team_id'])
    routers.projects.register('apm/usage', 'products.apm.backend.presentation.views:ServiceUsageViewSet', 'project_apm_usage', ['team_id'])
    routers.projects.register('apm/deployments', 'products.apm.backend.presentation.views:DeploymentsViewSet', 'project_apm_deployments', ['team_id'])
    routers.projects.register('apm/dependencies', 'products.apm.backend.presentation.views:DependenciesViewSet', 'project_apm_dependencies', ['team_id'])
