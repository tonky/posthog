from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('business_knowledge/sources', 'products.business_knowledge.backend.api.views:KnowledgeSourceViewSet', 'project_business_knowledge_sources', ['team_id'])
    routers.projects.register('business_knowledge/documents', 'products.business_knowledge.backend.api.views:KnowledgeDocumentViewSet', 'project_business_knowledge_documents', ['team_id'])
    routers.projects.register('business_knowledge/gap_suggestions', 'products.business_knowledge.backend.api.views:KnowledgeGapSuggestionViewSet', 'project_business_knowledge_gap_suggestions', ['team_id'])
    routers.projects.register('business_knowledge/playground/chats', 'products.business_knowledge.backend.api.playground:BusinessKnowledgePlaygroundChatViewSet', 'project_business_knowledge_playground_chats', ['team_id'])
    routers.projects.register('business_knowledge/sandbox', 'products.business_knowledge.backend.api.sandbox:BusinessKnowledgeSandboxViewSet', 'project_business_knowledge_sandbox', ['team_id'])
    routers.projects.register('business_knowledge/repositories', 'products.business_knowledge.backend.api.repositories:BusinessKnowledgeRepositoriesViewSet', 'project_business_knowledge_repositories', ['team_id'])
    routers.projects.register('business_knowledge', 'products.business_knowledge.backend.api.access:KnowledgeAccessViewSet', 'project_business_knowledge_access', ['team_id'])
    routers.projects.register('business_knowledge/keys', 'products.business_knowledge.backend.api.keys:KnowledgeKeyViewSet', 'project_business_knowledge_keys', ['team_id'])
    routers.projects.register('business_knowledge/libraries', 'products.business_knowledge.backend.api.libraries:KnowledgeLibraryViewSet', 'project_business_knowledge_libraries', ['team_id'])
    routers.projects.register('business_knowledge', 'products.business_knowledge.backend.api.settings:BusinessKnowledgeSettingsViewSet', 'project_business_knowledge_settings', ['team_id'])
