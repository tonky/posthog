from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    roles = routers.organizations.register('roles', 'products.access_control.backend.presentation.role:RoleViewSet', 'organization_roles', ['organization_id'])
    roles.register('role_memberships', 'products.access_control.backend.presentation.role:RoleMembershipViewSet', 'organization_role_memberships', ['organization_id', 'role_id'])
