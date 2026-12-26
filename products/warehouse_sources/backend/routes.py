from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('external_data_sources', 'products.warehouse_sources.backend.presentation.views.external_data_source.viewset:ExternalDataSourceViewSet', 'project_external_data_sources', ['team_id'])
    routers.projects.register('external_data_destinations', 'products.warehouse_sources.backend.presentation.views.external_data_destination:ExternalDataDestinationViewSet', 'project_external_data_destinations', ['team_id'])
    routers.projects.register('external_data_schemas', 'products.warehouse_sources.backend.presentation.views.external_data_schema:ExternalDataSchemaViewset', 'project_external_data_schemas', ['team_id'])
    routers.projects.register('warehouse_alerts', 'products.warehouse_sources.backend.presentation.views.warehouse_alert_destinations:WarehouseAlertDestinationViewSet', 'project_warehouse_alerts', ['team_id'])
    routers.projects.register('warehouse_column_statistics', 'products.warehouse_sources.backend.presentation.views.column_statistics:WarehouseColumnStatisticsViewSet', 'project_warehouse_column_statistics', ['team_id'])
    routers.projects.register('warehouse_migrations', 'products.warehouse_sources.backend.presentation.views.warehouse_migration:WarehouseMigrationViewSet', 'project_warehouse_migrations', ['team_id'])
