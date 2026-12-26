from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('conversations/tickets', 'products.conversations.backend.api.tickets:TicketViewSet', 'project_conversations_tickets', ['team_id'])
    routers.projects.register('conversations/zendesk_imports', 'products.conversations.backend.api.zendesk_import:ZendeskImportViewSet', 'project_conversations_zendesk_imports', ['team_id'])
    routers.projects.register('conversations/intercom_imports', 'products.conversations.backend.api.intercom_import:IntercomImportViewSet', 'project_conversations_intercom_imports', ['team_id'])
    routers.projects.register('conversations/pylon_imports', 'products.conversations.backend.api.pylon_import:PylonImportViewSet', 'project_conversations_pylon_imports', ['team_id'])
    routers.projects.register('conversations/views', 'products.conversations.backend.api.ticket_views:TicketViewViewSet', 'project_conversations_views', ['team_id'])
    routers.projects.register('conversations/macros', 'products.conversations.backend.api.ticket_macros:TicketMacroViewSet', 'project_conversations_macros', ['team_id'])
    routers.projects.register('conversations/ai_reply_playbook', 'products.conversations.backend.api.ai_reply_playbook:AIReplyPlaybookViewSet', 'project_conversations_ai_reply_playbook', ['team_id'])
    routers.projects.register('conversations/ai_context_account_properties', 'products.conversations.backend.api.ai_context:AIContextAccountPropertiesViewSet', 'project_conversations_ai_context_account_properties', ['team_id'])
    routers.projects.register('conversations/signing_secret', 'products.conversations.backend.api.signing_secret:SigningSecretViewSet', 'project_conversations_signing_secret', ['team_id'])
    routers.projects.register('conversations/email', 'products.conversations.backend.api.email_settings:EmailChannelViewSet', 'project_conversations_email', ['team_id'])
