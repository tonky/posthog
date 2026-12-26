from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    project_vision_scanners_router = routers.projects.register('vision/scanners', 'products.replay_vision.backend.api.scanners.viewset:ReplayScannerViewSet', 'project_vision_scanners', ['team_id'])
    project_vision_scanners_router.register('scouts', 'products.replay_vision.backend.api.scanner_scouts:ScannerScoutViewSet', 'project_vision_scanner_scouts', ['team_id', 'scanner_id'])
    project_vision_scanners_router.register('scout_reports', 'products.replay_vision.backend.api.scout_reports:ScannerScoutReportViewSet', 'project_vision_scanner_scout_reports', ['team_id', 'scanner_id'])
    project_vision_scanners_router.register('observations', 'products.replay_vision.backend.api.observations:ReplayObservationViewSet', 'project_vision_scanner_observations', ['team_id', 'scanner_id'])
    project_vision_scanners_router.register('backfills', 'products.replay_vision.backend.api.backfills:ReplayScannerBackfillViewSet', 'project_vision_scanner_backfills', ['team_id', 'scanner_id'])
    project_vision_scanners_router.register('variants', 'products.replay_vision.backend.api.variants:ReplayScannerVariantsViewSet', 'project_vision_scanner_variants', ['team_id', 'scanner_id'])
    project_vision_scanners_router.register('breakdown', 'products.replay_vision.backend.api.breakdown:ReplayScannerBreakdownViewSet', 'project_vision_scanner_breakdown', ['team_id', 'scanner_id'])
    routers.projects.register('vision/observations', 'products.replay_vision.backend.api.observations:SessionReplayObservationViewSet', 'project_vision_observations', ['team_id'])
    routers.projects.register('vision/requests', 'products.replay_vision.backend.api.observation_requests:ObservationRequestViewSet', 'project_vision_observation_requests', ['team_id'])
    routers.projects.register('vision/quota', 'products.replay_vision.backend.api.quota:VisionQuotaViewSet', 'project_vision_quota', ['team_id'])
    routers.projects.register('vision/alerts', 'products.replay_vision.backend.api.vision_alerts:VisionAlertViewSet', 'project_vision_alerts', ['team_id'])
    routers.projects.register('vision/themes', 'products.replay_vision.backend.api.clusters:VisionThemeViewSet', 'project_vision_themes', ['team_id'])
    routers.projects.register('vision/groups', 'products.replay_vision.backend.api.clusters:VisionGroupViewSet', 'project_vision_groups', ['team_id'])
