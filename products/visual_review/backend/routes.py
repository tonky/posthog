from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    visual_review_repos_router = routers.projects.register('visual_review/repos', 'products.visual_review.backend.presentation.views:RepoViewSet', 'project_visual_review_repos', ['project_id'])
    visual_review_repos_router.register('snapshots', 'products.visual_review.backend.presentation.views:SnapshotViewSet', 'project_visual_review_snapshots', ['project_id', 'repo_id'])
    visual_review_repos_router.register('runs', 'products.visual_review.backend.presentation.views:RepoRunsViewSet', 'project_visual_review_repo_runs', ['project_id', 'repo_id'])
    routers.projects.register('visual_review/runs', 'products.visual_review.backend.presentation.views:RunViewSet', 'project_visual_review_runs', ['project_id'])
