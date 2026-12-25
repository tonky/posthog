from django.urls import URLPattern, re_path
from posthog.api.routing import RouterRegistry
from products.messaging.backend.presentation.views.supabase_auth_emails import SupabaseSendEmailHookView
webhook_urlpatterns: list[URLPattern] = [re_path('^supabase/(?P<team_id>\\d+)/send-email/?$', SupabaseSendEmailHookView.as_view(), name='messaging_supabase_send_email_hook')]

def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register('messaging_templates', 'products.messaging.backend.presentation.views.message_templates:MessageTemplatesViewSet', 'project_messaging_templates', ['team_id'])
    routers.projects.register('messaging_categories', 'products.messaging.backend.presentation.views.message_categories:MessageCategoryViewSet', 'project_messaging_categories', ['team_id'])
    routers.projects.register('messaging_preferences', 'products.messaging.backend.presentation.views.message_preferences:MessagePreferencesViewSet', 'project_messaging_preferences', ['team_id'])
    routers.projects.register('messaging_suppressions', 'products.messaging.backend.presentation.views.message_suppression:MessageSuppressionViewSet', 'project_messaging_suppressions', ['team_id'])
    routers.projects.register('messaging/send', 'products.messaging.backend.presentation.views.message_templates:MessagingSendViewSet', 'project_messaging_send', ['team_id'])
    routers.projects.register('messaging/attachments', 'products.messaging.backend.presentation.views.attachment_uploads:MessagingAttachmentsViewSet', 'project_messaging_attachments', ['team_id'])
    routers.projects.register('messaging_provider_imports', 'products.messaging.backend.presentation.views.provider_imports:ProviderImportViewSet', 'project_messaging_provider_imports', ['team_id'])
    routers.projects.register('messaging_supabase_auth_emails', 'products.messaging.backend.presentation.views.supabase_auth_emails:SupabaseAuthEmailsViewSet', 'project_messaging_supabase_auth_emails', ['team_id'])
    routers.projects.register('messaging/emails', 'products.messaging.backend.presentation.views.transactional_email_status:MessagingEmailsViewSet', 'project_messaging_emails', ['team_id'])
    routers.projects.register('messaging/preferences', 'products.messaging.backend.presentation.views.topic_preferences:TopicPreferencesViewSet', 'project_messaging_set_preferences', ['team_id'])
    routers.projects.register('transactional_email_log', 'products.messaging.backend.presentation.views.transactional_email_log:TransactionalEmailLogViewSet', 'project_transactional_email_log', ['team_id'])
    routers.projects.register('workflow_email_log', 'products.messaging.backend.presentation.views.workflow_email_log:WorkflowEmailLogViewSet', 'project_workflow_email_log', ['team_id'])
    routers.root.register('messaging/send', 'products.messaging.backend.presentation.views.key_scoped:KeyScopedMessagingSendViewSet', 'messaging_send')
    routers.root.register('messaging/attachments', 'products.messaging.backend.presentation.views.key_scoped:KeyScopedMessagingAttachmentsViewSet', 'messaging_attachments')
    routers.root.register('messaging/emails', 'products.messaging.backend.presentation.views.key_scoped:KeyScopedMessagingEmailsViewSet', 'messaging_emails')
    routers.root.register('messaging/preferences', 'products.messaging.backend.presentation.views.key_scoped:KeyScopedTopicPreferencesViewSet', 'messaging_preferences')
    routers.projects.register('transactional_code_emails', 'products.messaging.backend.presentation.views.transactional_code_emails:TransactionalCodeEmailViewSet', 'project_transactional_code_emails', ['team_id'])
