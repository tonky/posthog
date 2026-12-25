import importlib
from typing import TYPE_CHECKING, Any

# All task modules that Celery workers must discover live in CELERY_IMPORTS in
# posthog/settings/celery.py so worker boot and `app.loader.import_default_modules()`
# still register every task deterministically, while importing a single submodule such
# as `posthog.tasks.utils` does not eagerly load all 28 task modules and their transitive
# product graphs.

_TASK_SUBMODULES = frozenset(
    {
        "activity_log",
        "calculate_cohort",
        "comment_slack_sync",
        "data_deletion_stats",
        "demo_create_data",
        "demo_reset_master_team",
        "early_access_feature",
        "email",
        "exporter",
        "health_checks",
        "integrations",
        "ip_restrictions",
        "llm_prompt_cache",
        "plugin_server",
        "process_scheduled_changes",
        "proxy",
        "push_notifications",
        "query_scan",
        "remote_config",
        "split_person",
        "surveys",
        "sync_all_organization_available_product_features",
        "sync_billing",
        "tasks",
        "team_access_cache_tasks",
        "transactional_email",
        "usage_report",
        "workos_radar",
    }
)

__all__ = sorted(_TASK_SUBMODULES)


def __getattr__(name: str) -> Any:
    if name in _TASK_SUBMODULES:
        return importlib.import_module(f"{__name__}.{name}")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


if TYPE_CHECKING:
    from . import (
        activity_log as activity_log,
        calculate_cohort as calculate_cohort,
        comment_slack_sync as comment_slack_sync,
        data_deletion_stats as data_deletion_stats,
        demo_create_data as demo_create_data,
        demo_reset_master_team as demo_reset_master_team,
        early_access_feature as early_access_feature,
        email as email,
        exporter as exporter,
        health_checks as health_checks,
        integrations as integrations,
        ip_restrictions as ip_restrictions,
        llm_prompt_cache as llm_prompt_cache,
        plugin_server as plugin_server,
        process_scheduled_changes as process_scheduled_changes,
        proxy as proxy,
        push_notifications as push_notifications,
        query_scan as query_scan,
        remote_config as remote_config,
        split_person as split_person,
        surveys as surveys,
        sync_all_organization_available_product_features as sync_all_organization_available_product_features,
        sync_billing as sync_billing,
        tasks as tasks,
        team_access_cache_tasks as team_access_cache_tasks,
        transactional_email as transactional_email,
        usage_report as usage_report,
        workos_radar as workos_radar,
    )
