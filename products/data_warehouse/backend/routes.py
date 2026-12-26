from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('warehouse_tables', 'products.data_warehouse.backend.presentation.views.table:TableViewSet', 'project_warehouse_tables', ['team_id'])
    routers.projects.register('warehouse_saved_query_folders', 'products.data_warehouse.backend.presentation.views.saved_query.folders:DataWarehouseSavedQueryFolderViewSet', 'project_warehouse_saved_query_folders', ['team_id'])
    routers.projects.register('warehouse_saved_queries', 'products.data_warehouse.backend.presentation.views.saved_query.viewset:DataWarehouseSavedQueryViewSet', 'project_warehouse_saved_queries', ['team_id'])
    routers.projects.register('warehouse_view_links', 'products.data_warehouse.backend.presentation.views.view_link:ViewLinkViewSet', 'project_warehouse_view_links', ['team_id'])
    routers.projects.register('warehouse_view_link', 'products.data_warehouse.backend.presentation.views.view_link:ViewLinkViewSet', 'project_warehouse_view_link', ['team_id'])
    routers.projects.register('warehouse_expressions', 'products.data_warehouse.backend.presentation.views.expression:DataWarehouseExpressionViewSet', 'project_warehouse_expressions', ['team_id'])
    routers.projects.register('data_warehouse', 'products.data_warehouse.backend.presentation.views.data_warehouse:DataWarehouseViewSet', 'project_data_warehouse', ['team_id'])
    routers.projects.register('query_tab_state', 'products.data_warehouse.backend.presentation.views.query_tab_state:QueryTabStateViewSet', 'project_query_tab_state', ['project_id'])
    routers.projects.register('fix_hogql', 'products.data_warehouse.backend.presentation.views.fix_hogql:FixHogQLViewSet', 'project_fix_hogql', ['team_id'])
    routers.projects.register('warehouse_saved_query_drafts', 'products.data_warehouse.backend.presentation.views.saved_query_draft:DataWarehouseSavedQueryDraftViewSet', 'project_warehouse_saved_query_drafts', ['team_id'])
    routers.projects.register('managed_warehouse_console', 'products.data_warehouse.backend.presentation.views.managed_warehouse_console:ManagedWarehouseConsoleViewSet', 'project_managed_warehouse_console', ['team_id'])
    routers.projects.register('managed_viewsets', 'products.data_warehouse.backend.presentation.views.managed_viewset:DataWarehouseManagedViewSetViewSet', 'project_managed_viewsets', ['team_id'])
    routers.projects.register('data_modeling_jobs', 'products.data_warehouse.backend.presentation.views.data_modeling_job:DataModelingJobViewSet', 'project_data_modeling_jobs', ['team_id'])
    routers.projects.register('warehouse_column_annotations', 'products.data_warehouse.backend.presentation.views.column_annotation:WarehouseColumnAnnotationViewSet', 'project_warehouse_column_annotations', ['team_id'])
    routers.projects.register('saved_query_column_annotations', 'products.data_warehouse.backend.presentation.views.saved_query_column_annotation:DataWarehouseSavedQueryColumnAnnotationViewSet', 'project_saved_query_column_annotations', ['team_id'])
