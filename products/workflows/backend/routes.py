from django.urls import URLPattern

from posthog.api.routing import RouterRegistry, lazy_factory, lazy_routes
from posthog.utils import opt_slash_path


def _build_workflows_ses_webhook():
    from posthog.ingress.sns.provider import build_sns_provider  # noqa: PLC0415
    from posthog.ingress.views import build_webhook_view  # noqa: PLC0415

    return build_webhook_view(build_sns_provider(topic_arns_setting="WORKFLOWS_SES_EVENTS_SNS_TOPIC_ARNS"))


webhook_urlpatterns: list[URLPattern] = [
    opt_slash_path("ses-events", lazy_factory(_build_workflows_ses_webhook, name="workflows_ses_events_webhook"))
]


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    routers.projects.register(
        "hog_flows",
        "products.workflows.backend.presentation.views.hog_flow:HogFlowViewSet",
        "project_hog_flows",
        ["team_id"],
    )
    routers.projects.register(
        "workflow_tasks",
        "products.workflows.backend.presentation.views.workflow_tasks:WorkflowTaskViewSet",
        "project_workflow_tasks",
        ["team_id"],
    )
    routers.projects.register(
        "workflow_data_suggestions",
        "products.workflows.backend.presentation.views.workflow_data_suggestions:WorkflowDataSuggestionsViewSet",
        "project_workflow_data_suggestions",
        ["team_id"],
    )
    routers.projects.register(
        "broadcast_audience_suggestions",
        "products.workflows.backend.presentation.views.broadcast_audience_suggestions:BroadcastAudienceSuggestionsViewSet",
        "project_broadcast_audience_suggestions",
        ["team_id"],
    )
    routers.projects.register(
        "workflow_sending_rules",
        "products.workflows.backend.presentation.views.workflow_sending_rules:WorkflowSendingRulesViewSet",
        "project_workflow_sending_rules",
        ["team_id"],
    )
    routers.projects.register(
        "workflow_email_sandbox",
        "products.workflows.backend.presentation.views.workflow_email_sandbox:WorkflowEmailSandboxViewSet",
        "project_workflow_email_sandbox",
        ["team_id"],
    )
    routers.projects.register(
        "workflow_setup",
        "products.workflows.backend.presentation.views.workflow_setup:WorkflowSetupViewSet",
        "project_workflow_setup",
        ["team_id"],
    )
    routers.projects.register(
        "workflow_scout_runs",
        "products.workflows.backend.presentation.views.workflow_scout_runs:WorkflowScoutRunViewSet",
        "project_workflow_scout_runs",
        ["team_id"],
    )
    routers.projects.register(
        "workflow_email_drafts",
        "products.workflows.backend.presentation.views.email_drafts:WorkflowEmailDraftViewSet",
        "project_workflow_email_drafts",
        ["team_id"],
    )
    routers.projects.register(
        "workflow_classifications",
        "products.workflows.backend.presentation.views.workflow_classifications:WorkflowClassificationViewSet",
        "project_workflow_classifications",
        ["team_id"],
    )
    routers.projects.register(
        "workflow_imports",
        "products.workflows.backend.presentation.views.workflow_imports:WorkflowImportViewSet",
        "project_workflow_imports",
        ["team_id"],
    )
    routers.projects.register(
        "workflow_people_imports",
        "products.workflows.backend.presentation.views.people_imports:WorkflowPeopleImportViewSet",
        "project_workflow_people_imports",
        ["team_id"],
    )
    routers.projects.register(
        "push_token_imports",
        "products.workflows.backend.presentation.views.push_token_imports:PushTokenImportViewSet",
        "project_push_token_imports",
        ["team_id"],
    )
    routers.projects.register(
        "workflow_vision_requests",
        "products.workflows.backend.presentation.views.workflow_vision_requests:WorkflowVisionRequestViewSet",
        "project_workflow_vision_requests",
        ["team_id"],
    )
    routers.projects.register(
        "workflow_slack_team_member_messages",
        "products.workflows.backend.presentation.views.workflow_slack_team_member_messages:WorkflowSlackTeamMemberMessageViewSet",
        "project_workflow_slack_team_member_messages",
        ["team_id"],
    )
    routers.projects.register(
        "workflow_static_cohort_members",
        "products.workflows.backend.presentation.views.workflow_static_cohort_members:WorkflowStaticCohortMemberViewSet",
        "project_workflow_static_cohort_members",
        ["team_id"],
    )
    routers.projects.register(
        "workflow_message_opt_outs",
        "products.workflows.backend.presentation.views.workflow_message_opt_outs:WorkflowMessageOptOutViewSet",
        "project_workflow_message_opt_outs",
        ["team_id"],
    )
    routers.projects.register(
        "hog_flow_templates",
        "products.workflows.backend.presentation.views.hog_flow_template:HogFlowTemplateViewSet",
        "project_hog_flow_templates",
        ["team_id"],
    )
    routers.root.register(
        "public_hog_flow_templates",
        "products.workflows.backend.presentation.views.hog_flow_template:PublicHogFlowTemplateViewSet",
        "public_hog_flow_templates",
    )
