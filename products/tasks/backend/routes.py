from posthog.api.routing import RouterRegistry, lazy_routes


@lazy_routes
def register_routes(routers: RouterRegistry) -> None:
    uuid_pattern = '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
    routers.projects.register(f'internal/agent_egress/runs/(?P<run_id>{uuid_pattern})/executions/(?P<execution_id>{uuid_pattern})/git_read_grant', 'products.tasks.backend.presentation.views.agent_egress_git:AgentEgressGitGrantViewSet', 'project_agent_egress_git_grant', ['team_id'])
    routers.organizations.register('desktop_beta_terms', 'products.tasks.backend.presentation.views.desktop:DesktopBetaTermsViewSet', 'organization_desktop_beta_terms', ['organization_id'])
    routers.projects.register('desktop_beta_terms', 'products.tasks.backend.presentation.views.desktop:DesktopBetaTermsViewSet', 'project_desktop_beta_terms', ['team_id'])
    routers.projects.register('desktop', 'products.tasks.backend.presentation.views.desktop_access:DesktopAccessViewSet', 'project_desktop', ['team_id'])
    routers.projects.register('tasks/config', 'products.tasks.backend.presentation.views.config_api:TasksTeamConfigViewSet', 'project_tasks_config', ['team_id'])
    routers.projects.register('tasks/repo_routing_rules', 'products.tasks.backend.presentation.views.repo_routing_rules_api:RepoRoutingRuleViewSet', 'project_tasks_repo_routing_rules', ['team_id'])
    routers.projects.register('tasks/@me/config', 'products.tasks.backend.presentation.views.config_api:TasksUserConfigViewSet', 'project_tasks_me_config', ['team_id'])
    project_tasks_router = routers.projects.register('tasks', 'products.tasks.backend.presentation.views.api:TaskViewSet', 'project_tasks', ['team_id'], lookup_value_regex='[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}')
    project_task_runs_router = project_tasks_router.register('runs', 'products.tasks.backend.presentation.views.api:TaskRunViewSet', 'project_task_runs', ['team_id', 'task_id'])
    project_task_runs_router.register('living_artifacts', 'products.tasks.backend.presentation.views.api:TaskRunLivingArtifactViewSet', 'project_task_run_living_artifacts', ['team_id', 'task_id', 'run_id'])
    project_tasks_router.register('thread_messages', 'products.tasks.backend.presentation.views.channels_api:TaskThreadMessageViewSet', 'project_task_thread_messages', ['team_id', 'task_id'])
    project_task_channels_router = routers.projects.register('task_channels', 'products.tasks.backend.presentation.views.channels_api:ChannelViewSet', 'project_task_channels', ['team_id'])
    project_task_channels_router.register('feed', 'products.tasks.backend.presentation.views.channels_api:ChannelFeedMessageViewSet', 'project_task_channel_feed', ['team_id', 'channel_id'])
    routers.projects.register('task_mentions', 'products.tasks.backend.presentation.views.channels_api:TaskMentionViewSet', 'project_task_mentions', ['team_id'])
    routers.projects.register('task_activity', 'products.tasks.backend.presentation.views.channels_api:TaskActivityViewSet', 'project_task_activity', ['team_id'])
    routers.projects.register('sandbox_environments', 'products.tasks.backend.presentation.views.api:SandboxEnvironmentViewSet', 'project_sandbox_environments', ['team_id'])
    routers.projects.register('sandbox_custom_images', 'products.tasks.backend.presentation.views.api:SandboxCustomImageViewSet', 'project_sandbox_custom_images', ['team_id'])
    routers.root.register('code/invites', 'products.tasks.backend.presentation.views.api:LegacyDesktopAccessViewSet', 'code_invites')
    routers.root.register('code/sandbox-pricing', 'products.tasks.backend.presentation.views.sandbox_pricing_api:SandboxComputePricingViewSet', 'sandbox_compute_pricing')
    routers.root.register('code/internal/task_usage', 'products.tasks.backend.presentation.views.task_usage_api:InternalTaskUsageViewSet', 'internal_task_usage')
