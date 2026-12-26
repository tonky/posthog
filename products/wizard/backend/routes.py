from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.root.register('wizard/tool_catalog', 'products.wizard.backend.presentation.tool_catalog.views:WizardToolCatalogViewSet', 'wizard_tool_catalog')
    routers.projects.register('wizard/sessions', 'products.wizard.backend.presentation.sessions.views:WizardSessionViewSet', 'project_wizard_sessions', ['project_id'])
    routers.projects.register('wizard/discovery', 'products.wizard.backend.presentation.scans.views:WizardScanViewSet', 'project_wizard_discovery', ['project_id'])
    routers.projects.register('wizard/scans', 'products.wizard.backend.presentation.scans.views:LegacyWizardScanViewSet', 'project_wizard_scans', ['project_id'])
    wizard_runs_router = routers.projects.register('wizard/runs', 'products.wizard.backend.presentation.runs.views:WizardRunViewSet', 'project_wizard_runs', ['project_id'], lookup_value_regex='[0-9a-fA-F-]{36}')
    routers.projects.register('wizard/runs', 'products.wizard.backend.presentation.runs.views:WizardRunTasksViewSet', 'project_wizard_run_tasks', ['project_id'])
    wizard_runs_router.register('artifacts', 'products.wizard.backend.presentation.artifacts.views:WizardRunArtifactViewSet', 'project_wizard_run_artifacts', ['project_id', 'run_id'])
    routers.projects.register('wizard/installs', 'products.wizard.backend.presentation.installs.views:WizardInstallViewSet', 'project_wizard_installs', ['project_id'])
    routers.projects.register('wizard/registry', 'products.wizard.backend.presentation.registry.views:WizardRegistryViewSet', 'project_wizard_registry', ['project_id'])
