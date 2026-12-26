from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('session_recording_external_references', 'products.session_replay.backend.presentation.views.external_references:SessionRecordingExternalReferenceViewSet', 'project_session_recording_external_references', ['team_id'])
    routers.projects.register('session_recording_playlists', 'products.session_replay.backend.presentation.views.playlists:SessionRecordingPlaylistViewSet', 'project_session_recording_playlist', ['team_id'])
    project_session_recordings_router = routers.projects.register('session_recordings', 'products.session_replay.backend.presentation.views.recordings:SessionRecordingViewSet', 'project_session_recordings', ['team_id'])
    project_session_recordings_router.register('sharing', 'posthog.api.sharing:SharingConfigurationViewSet', 'project_recording_sharing', ['team_id', 'recording_id'])
