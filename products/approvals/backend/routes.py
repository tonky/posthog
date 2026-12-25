from posthog.api.routing import RouterRegistry

def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('change_requests', 'products.approvals.backend.api:ChangeRequestViewSet', 'project_change_requests', ['team_id'])
    routers.projects.register('approval_policies', 'products.approvals.backend.api:ApprovalPolicyViewSet', 'project_approval_policies', ['team_id'])
