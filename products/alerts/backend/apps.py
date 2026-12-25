from typing import Any

from django.apps import AppConfig


class AlertsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "products.alerts.backend"
    label = "alerts"

    def ready(self) -> None:
        # Connect the alert activity-log and cleanup receivers (hog-function teardown,
        # subscription delete logging) at app-population. They used to wire in via the viewset
        # import; the lazy API router no longer pulls that, so connect here.
        from products.alerts.backend import activity_logging  # noqa: F401, PLC0415

        # Wrap platform hook implementations lazily (same pattern as RevenueAnalyticsConfig,
        # ErrorTrackingConfig, and LogsConfig) so products/alerts facade/contracts and
        # alerts_platform delivery transports stay off the django.setup() path.
        from products.alerts_platform.backend.facade.contracts import SourceKind  # noqa: PLC0415
        from products.alerts_platform.backend.facade.delivery import (  # noqa: PLC0415
            register_delivery_path_chooser,
            register_destination_resolver,
            register_image_resolver,
            register_legacy_event_emitter,
            register_linked_hog_function_retirer,
            register_live_hog_function_lookup,
            register_source_alert_creator,
            register_source_describer,
            register_source_slack_renderer,
            register_subscriber_access,
        )
        from products.alerts_platform.backend.facade.source_access import register_source_alert_viewer  # noqa: PLC0415
        from products.alerts_platform.backend.facade.source_configs import register_source_config  # noqa: PLC0415

        def _list_delivery_destination_groups(*args: Any, **kwargs: Any) -> Any:
            from products.alerts.backend.facade.destinations import list_delivery_destination_groups  # noqa: PLC0415

            return list_delivery_destination_groups(*args, **kwargs)

        def _choose_delivery_path(*args: Any, **kwargs: Any) -> Any:
            from products.alerts.backend.facade.destinations import choose_delivery_path  # noqa: PLC0415

            return choose_delivery_path(*args, **kwargs)

        def _live_hog_function_ids(*args: Any, **kwargs: Any) -> Any:
            from products.alerts.backend.facade.destinations import live_hog_function_ids  # noqa: PLC0415

            return live_hog_function_ids(*args, **kwargs)

        def _retire_linked_hog_functions(*args: Any, **kwargs: Any) -> Any:
            from products.alerts.backend.facade.destinations import retire_linked_hog_functions  # noqa: PLC0415

            return retire_linked_hog_functions(*args, **kwargs)

        def _emit_insight_legacy_events(*args: Any, **kwargs: Any) -> Any:
            from products.alerts.backend.platform_hooks import emit_insight_legacy_events  # noqa: PLC0415

            return emit_insight_legacy_events(*args, **kwargs)

        def _describe_insight_transition(*args: Any, **kwargs: Any) -> Any:
            from products.alerts.backend.platform_alert_wording import describe_insight_transition  # noqa: PLC0415

            return describe_insight_transition(*args, **kwargs)

        def _insight_chart_image(*args: Any, **kwargs: Any) -> Any:
            from products.alerts.backend.platform_hooks import insight_chart_image  # noqa: PLC0415

            return insight_chart_image(*args, **kwargs)

        def _render_insight_slack_message(*args: Any, **kwargs: Any) -> Any:
            from products.alerts.backend.platform_hooks import render_insight_slack_message  # noqa: PLC0415

            return render_insight_slack_message(*args, **kwargs)

        def _subscribers_with_insight_access(*args: Any, **kwargs: Any) -> Any:
            from products.alerts.backend.platform_hooks import subscribers_with_insight_access  # noqa: PLC0415

            return subscribers_with_insight_access(*args, **kwargs)

        def _load_insight_source_config(*args: Any, **kwargs: Any) -> Any:
            from products.alerts.backend.platform_source_config import load_insight_source_config  # noqa: PLC0415

            return load_insight_source_config(*args, **kwargs)

        def _insight_alert_creator(*args: Any, **kwargs: Any) -> Any:
            from products.alerts.backend.platform_hooks import insight_alert_creator  # noqa: PLC0415

            return insight_alert_creator(*args, **kwargs)

        def _insight_alert_viewer(*args: Any, **kwargs: Any) -> Any:
            from products.alerts.backend.platform_hooks import insight_alert_viewer  # noqa: PLC0415

            return insight_alert_viewer(*args, **kwargs)

        def _insight_alert_destination_edit_refusal(*args: Any, **kwargs: Any) -> Any:
            from products.alerts.backend.platform_hooks import insight_alert_destination_edit_refusal  # noqa: PLC0415

            return insight_alert_destination_edit_refusal(*args, **kwargs)

        register_destination_resolver(_list_delivery_destination_groups)
        register_delivery_path_chooser(_choose_delivery_path)
        register_live_hog_function_lookup(_live_hog_function_ids)
        register_linked_hog_function_retirer(_retire_linked_hog_functions)
        register_legacy_event_emitter(SourceKind.INSIGHT, _emit_insight_legacy_events)
        register_source_describer(SourceKind.INSIGHT, _describe_insight_transition)
        register_image_resolver(SourceKind.INSIGHT, _insight_chart_image)
        register_source_slack_renderer(SourceKind.INSIGHT, _render_insight_slack_message)
        register_subscriber_access(SourceKind.INSIGHT, _subscribers_with_insight_access)
        register_source_config(SourceKind.INSIGHT, _load_insight_source_config)
        register_source_alert_creator(SourceKind.INSIGHT, _insight_alert_creator)
        register_source_alert_viewer(SourceKind.INSIGHT, _insight_alert_viewer)

        # cdp cannot import this product, so edits to an insight alert's destinations through the
        # generic hog functions API reach the insight alert API's access checks here.
        from products.cdp.backend.facade.api import register_alert_destination_edit_gate  # noqa: PLC0415

        register_alert_destination_edit_gate("$insight_alert_", _insight_alert_destination_edit_refusal)
