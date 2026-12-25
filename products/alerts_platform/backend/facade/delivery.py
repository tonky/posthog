"""Facade for native delivery: how other products plug in destinations and their own wording.

Kept import-light on purpose: ``AppConfig.ready()`` hooks call the ``register_*`` functions
during ``django.setup()``, so delivery/transport submodules are imported inside the function
bodies rather than at module scope.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID

from products.alerts_platform.backend.facade.contracts import (
    AlertDeliveryRequest,
    AlertDestinationData,
    DeliveryPathChooser,
    DeliveryTestOutcome,
    DestinationResolver,
    LateImageResult,
    LegacyEventEmitter,
    LegacyWebhookBody,
    LinkedHogFunctionRetirer,
    LiveHogFunctionLookup,
    SourceAlertCreator,
    SourceDescriber,
    SourceImageResolver,
    SourceKind,
    SourceRecipients,
    SourceSlackRenderer,
    SubscriberAccess,
)

if TYPE_CHECKING:
    from posthog.models import Team


def register_destination_resolver(resolver: DestinationResolver) -> None:
    from products.alerts_platform.backend.delivery import destinations  # noqa: PLC0415

    destinations.register(resolver)


def register_live_hog_function_lookup(lookup: LiveHogFunctionLookup) -> None:
    """The product that owns HogFunctions says which still exist, so a destination row that copies one waits for it to go."""
    from products.alerts_platform.backend.delivery import destinations  # noqa: PLC0415

    destinations.register_live_hog_function_lookup(lookup)


def register_linked_hog_function_retirer(retirer: LinkedHogFunctionRetirer) -> None:
    """The product that owns HogFunctions retires the ones a deleted destination row links to."""
    from products.alerts_platform.backend.delivery import creator_registry  # noqa: PLC0415

    creator_registry.register_linked_hog_function_retirer(retirer)


def register_source_recipients(source: SourceKind, lookup: SourceRecipients) -> None:
    from products.alerts_platform.backend.delivery import recipients  # noqa: PLC0415

    recipients.register(source, lookup)


def register_subscriber_access(source: SourceKind, access: SubscriberAccess) -> None:
    from products.alerts_platform.backend.delivery import subscribers  # noqa: PLC0415

    subscribers.register(source, access)


def register_source_alert_creator(source: SourceKind, lookup: SourceAlertCreator) -> None:
    from products.alerts_platform.backend.delivery import creator_registry  # noqa: PLC0415

    creator_registry.register_creator(source, lookup)


def register_source_describer(source: SourceKind, describer: SourceDescriber) -> None:
    from products.alerts_platform.backend.delivery import describers  # noqa: PLC0415

    describers.register(source, describer)


def register_appearance_describer(source: SourceKind, describer: SourceDescriber) -> None:
    """How a source words its appearance alerts, which announce an identity rather than a count."""
    from products.alerts_platform.backend.delivery import describers  # noqa: PLC0415

    describers.register(source, describer, appearance=True)


def register_image_resolver(source: SourceKind, resolver: SourceImageResolver) -> None:
    from products.alerts_platform.backend.delivery import describers  # noqa: PLC0415

    describers.register_image_resolver(source, resolver)


def refused_destination(data: AlertDestinationData) -> str | None:
    """Why native delivery would refuse to send to this destination, or None when it would send."""
    from products.alerts_platform.backend.delivery import addresses  # noqa: PLC0415

    return addresses.refused_destination(data)


def register_legacy_webhook_body(source: SourceKind, body: LegacyWebhookBody) -> None:
    from products.alerts_platform.backend.delivery import legacy_webhook  # noqa: PLC0415

    legacy_webhook.register(source, body)


def keeps_legacy_webhook_body(team: Team) -> bool | None:
    """Whether native delivery sends this team the legacy webhook body. None when the flag could not be read."""
    from products.alerts_platform.backend.delivery import legacy_webhook  # noqa: PLC0415

    return legacy_webhook.keeps_legacy_webhook_body(team)


def register_delivery_path_chooser(chooser: DeliveryPathChooser) -> None:
    """The product that owns destinations decides, per alert, whether native delivery may send them."""
    from products.alerts_platform.backend.delivery import delivery_paths  # noqa: PLC0415

    delivery_paths.register_chooser(chooser)


def register_legacy_event_emitter(source: SourceKind, emitter: LegacyEventEmitter) -> None:
    """A source's alerts on the HogFunction path send through the internal events this emits."""
    from products.alerts_platform.backend.delivery import delivery_paths  # noqa: PLC0415

    delivery_paths.register_emitter(source, emitter)


def has_legacy_event_emitter(source: SourceKind) -> bool:
    """Whether the source emits its own events for the HogFunction path. Without an emitter, an alert
    on that path would deliver natively, so its customized destinations would lose what they add."""
    from products.alerts_platform.backend.delivery import delivery_paths  # noqa: PLC0415

    return delivery_paths.emitter_for(source) is not None


def has_legacy_webhook_body(source: SourceKind) -> bool:
    """Whether native delivery can send the source's legacy webhook body to the teams that keep it."""
    from products.alerts_platform.backend.delivery import legacy_webhook  # noqa: PLC0415

    return legacy_webhook.body_for(source) is not None


def register_source_slack_renderer(source: SourceKind, renderer: SourceSlackRenderer) -> None:
    from products.alerts_platform.backend.delivery import describers  # noqa: PLC0415

    describers.register_slack_renderer(source, renderer)


def add_late_image(request: AlertDeliveryRequest, late_detail: dict[str, Any]) -> LateImageResult:
    """Puts the image the source draws from `late_detail` into the Slack messages the evaluation's
    firings opened, once they have gone out without it. `late_detail` is what the check would have
    recorded in `source_detail` had it been ready."""
    # Imported here, so the modules that import this facade as they load do not pull in every transport.
    from products.alerts_platform.backend.delivery.evaluation import (  # noqa: PLC0415
        add_late_image as add_late_image_to_evaluation,
    )

    return add_late_image_to_evaluation(request, late_detail)


def team_flag_enabled(flag: str, team: Team) -> bool | None:
    """Whether a PostHog feature flag is on for the team. None when the flag could not be evaluated."""
    from products.alerts_platform.backend.delivery import team_flags  # noqa: PLC0415

    return team_flags.team_flag_enabled(flag, team)


def delivery_test_destination_ids(*, team_id: int, public_id: UUID) -> frozenset[UUID]:
    """The alert's destination rows that `send_delivery_test` sends to: enabled ones that hear firings, on
    an alert the platform sends, other than subscribers, incident managers, and rows a live HogFunction
    stands behind. A source sends its own test to its subscribers and its HogFunctions."""
    from products.alerts_platform.backend.logic import alert_destinations  # noqa: PLC0415

    return frozenset(
        destination.id
        for destination in alert_destinations.delivery_test_destinations(team_id=team_id, public_id=public_id)
    )


def send_delivery_test(
    *, team_id: int, public_id: UUID, source: SourceKind, alert_name: str, source_alert_url: str
) -> DeliveryTestOutcome:
    """Sends one test message, worded as a firing of `alert_name`, to each destination
    `delivery_test_destination_ids` names, through native delivery. A destination that fails does not
    stop the others, and is counted in `failed`."""
    # Imported here, so the modules that import this facade as they load do not pull in every transport.
    from products.alerts_platform.backend.delivery.trial_send import send_delivery_test as send  # noqa: PLC0415

    return send(
        team_id=team_id, public_id=public_id, source=source, alert_name=alert_name, source_alert_url=source_alert_url
    )
