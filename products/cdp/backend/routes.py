from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.root.register('plugin_config', 'products.cdp.backend.api.plugin:LegacyPluginConfigViewSet', 'legacy_plugin_configs')
    plugins_configs_router = routers.projects.register('plugin_configs', 'products.cdp.backend.api.plugin:PluginConfigViewSet', 'project_plugin_configs', ['team_id'])
    plugins_configs_router.register('logs', 'products.cdp.backend.api.plugin_log_entry:PluginLogEntryViewSet', 'project_plugin_config_logs', ['team_id', 'plugin_config_id'])
    routers.projects.register('pipeline_transformation_configs', 'products.cdp.backend.api.plugin:PipelineTransformationsConfigsViewSet', 'project_pipeline_transformation_configs', ['team_id'])
    routers.projects.register('pipeline_destination_configs', 'products.cdp.backend.api.plugin:PipelineDestinationsConfigsViewSet', 'project_pipeline_destination_configs', ['team_id'])
    routers.projects.register('pipeline_frontend_apps_configs', 'products.cdp.backend.api.plugin:PipelineFrontendAppsConfigsViewSet', 'project_pipeline_frontend_apps_configs', ['team_id'])
    routers.projects.register('pipeline_import_apps_configs', 'products.cdp.backend.api.plugin:PipelineImportAppsConfigsViewSet', 'project_pipeline_import_apps_configs', ['team_id'])
    routers.organizations.register('plugins', 'products.cdp.backend.api.plugin:PluginViewSet', 'organization_plugins', ['organization_id'])
    routers.organizations.register('pipeline_transformations', 'products.cdp.backend.api.plugin:PipelineTransformationsViewSet', 'organization_pipeline_transformations', ['organization_id'])
    routers.organizations.register('pipeline_destinations', 'products.cdp.backend.api.plugin:PipelineDestinationsViewSet', 'organization_pipeline_destinations', ['organization_id'])
    routers.organizations.register('pipeline_frontend_apps', 'products.cdp.backend.api.plugin:PipelineFrontendAppsViewSet', 'organization_pipeline_frontend_apps', ['organization_id'])
    routers.organizations.register('pipeline_import_apps', 'products.cdp.backend.api.plugin:PipelineImportAppsViewSet', 'organization_pipeline_import_apps', ['organization_id'])
    routers.projects.register('hog_functions', 'products.cdp.backend.api.hog_function:HogFunctionViewSet', 'project_hog_functions', ['team_id'])
    routers.projects.register('hog_function_templates', 'products.cdp.backend.api.hog_function_template:PublicHogFunctionTemplateViewSet', 'project_hog_function_templates', ['project_id'])
