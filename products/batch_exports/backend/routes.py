from django.conf import settings

from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    if not settings.BATCH_EXPORTS_ENABLED:
        return
    batch_exports_router = routers.projects.register('batch_exports', 'products.batch_exports.backend.presentation.views.batch_export.exports:BatchExportViewSet', 'project_batch_exports', ['team_id'])
    routers.projects.register('file_download_batch_exports', 'products.batch_exports.backend.presentation.views.file_download:FileDownloadBatchExportOnDemandViewSet', 'project_file_download_batch_exports', ['team_id'])
    batch_exports_router.register('runs', 'products.batch_exports.backend.presentation.views.batch_export.runs:BatchExportRunViewSet', 'project_batch_export_runs', ['team_id', 'batch_export_id'])
    batch_exports_router.register('backfills', 'products.batch_exports.backend.presentation.views.batch_export.backfills:BatchExportBackfillViewSet', 'project_batch_export_backfills', ['team_id', 'batch_export_id'])
