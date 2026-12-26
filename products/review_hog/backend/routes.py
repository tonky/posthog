from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('code_review/perspectives', 'products.review_hog.backend.presentation.views.perspectives:ReviewPerspectiveConfigViewSet', 'project_code_review_perspectives', ['team_id'])
    routers.projects.register('code_review/validators', 'products.review_hog.backend.presentation.views.validators:ReviewValidatorConfigViewSet', 'project_code_review_validators', ['team_id'])
    routers.projects.register('code_review/blind_spots', 'products.review_hog.backend.presentation.views.blind_spots:ReviewBlindSpotsConfigViewSet', 'project_code_review_blind_spots', ['team_id'])
    routers.projects.register('code_review/resolution', 'products.review_hog.backend.presentation.views.resolution:ReviewResolutionConfigViewSet', 'project_code_review_resolution', ['team_id'])
    routers.projects.register('code_review/reviews', 'products.review_hog.backend.presentation.views.reviews:ReviewRecentReviewsViewSet', 'project_code_review_reviews', ['team_id'])
    routers.projects.register('code_review/repositories', 'products.review_hog.backend.presentation.views.repositories:ReviewRepositoryViewSet', 'project_code_review_repositories', ['team_id'])
    routers.projects.register('code_review/installation_claims', 'products.review_hog.backend.presentation.views.repositories:ReviewInstallationClaimViewSet', 'project_code_review_installation_claims', ['team_id'])
    routers.projects.register('code_review/repository_choices', 'products.review_hog.backend.presentation.views.repositories:ReviewRepositoryChoiceViewSet', 'project_code_review_repository_choices', ['team_id'])
    routers.projects.register('code_review', 'products.review_hog.backend.presentation.views.project_settings:ReviewProjectSettingsViewSet', 'project_code_review_project_settings', ['team_id'])
    routers.projects.register('code_review', 'products.review_hog.backend.presentation.views.settings:ReviewUserSettingsViewSet', 'project_code_review_settings', ['team_id'])
