from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('field_notes', 'products.field_notes.backend.api:FieldNoteViewSet', 'project_field_notes', ['team_id'])
