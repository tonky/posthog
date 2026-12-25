from typing import Any

from django.apps import AppConfig


class LogsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "products.logs.backend"
    label = "logs"

    def ready(self) -> None:
        # Both imports happen at app-population, from dedicated light modules.
        # - activity_logging connects the logs alert / sampling-rule activity-log receivers.
        # - The alerts platform hooks wrap their implementations lazily (same pattern as
        #   RevenueAnalyticsConfig / ErrorTrackingConfig) so products/alerts contracts and
        #   alerts_platform delivery modules stay off the django.setup() path.
        from products.alerts_platform.backend.facade.contracts import SourceKind  # noqa: PLC0415
        from products.alerts_platform.backend.facade.delivery import (  # noqa: PLC0415
            register_legacy_event_emitter,
            register_legacy_webhook_body,
            register_source_alert_creator,
            register_source_describer,
        )
        from products.alerts_platform.backend.facade.source_access import register_source_alert_viewer  # noqa: PLC0415
        from products.alerts_platform.backend.facade.source_configs import register_source_config  # noqa: PLC0415
        from products.logs.backend import activity_logging  # noqa: F401, PLC0415

        def _describe_logs_transition(*args: Any, **kwargs: Any) -> Any:
            from products.logs.backend.platform_alert_wording import describe_logs_transition  # noqa: PLC0415

            return describe_logs_transition(*args, **kwargs)

        def _legacy_logs_webhook_body(*args: Any, **kwargs: Any) -> Any:
            from products.logs.backend.platform_alert_wording import legacy_logs_webhook_body  # noqa: PLC0415

            return legacy_logs_webhook_body(*args, **kwargs)

        def _emit_logs_legacy_events(*args: Any, **kwargs: Any) -> Any:
            from products.logs.backend.platform_alert_legacy_events import emit_logs_legacy_events  # noqa: PLC0415

            return emit_logs_legacy_events(*args, **kwargs)

        def _load_logs_source_config(*args: Any, **kwargs: Any) -> Any:
            from products.logs.backend.platform_source_config import load_logs_source_config  # noqa: PLC0415

            return load_logs_source_config(*args, **kwargs)

        def _logs_alert_creator(*args: Any, **kwargs: Any) -> Any:
            from products.logs.backend.platform_hooks import logs_alert_creator  # noqa: PLC0415

            return logs_alert_creator(*args, **kwargs)

        def _logs_alert_viewer(*args: Any, **kwargs: Any) -> Any:
            from products.logs.backend.platform_hooks import logs_alert_viewer  # noqa: PLC0415

            return logs_alert_viewer(*args, **kwargs)

        register_source_describer(SourceKind.LOGS, _describe_logs_transition)
        register_legacy_webhook_body(SourceKind.LOGS, _legacy_logs_webhook_body)
        register_legacy_event_emitter(SourceKind.LOGS, _emit_logs_legacy_events)
        register_source_config(SourceKind.LOGS, _load_logs_source_config)
        register_source_alert_creator(SourceKind.LOGS, _logs_alert_creator)
        register_source_alert_viewer(SourceKind.LOGS, _logs_alert_viewer)
