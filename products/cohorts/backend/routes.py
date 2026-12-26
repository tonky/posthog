from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('realtime_cohorts', 'products.cohorts.backend.presentation.realtime_access:RealtimeCohortsViewSet', 'project_realtime_cohorts', ['team_id'])
    routers.root.register('cohorts_staff', 'products.cohorts.backend.api.staff_tools:CohortsStaffToolsViewSet', 'cohorts_staff')
