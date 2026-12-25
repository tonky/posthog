from posthog.api.routing import RouterRegistry

def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('managed_migrations', 'products.managed_migrations.backend.api.batch_imports:BatchImportViewSet', 'project_managed_migrations', ['project_id'])
    routers.root.register('managed_migrations_support', 'products.managed_migrations.backend.api.support_batch_imports:BatchImportSupportViewSet', 'managed_migrations_support')
