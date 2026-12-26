from collections.abc import Iterable
from datetime import UTC, datetime

from django.db.models import Q

from products.cohorts.backend.models.cohort import Cohort

# Keep inline to match products.cohorts.backend.models.util.TEMP_PRECALCULATED_MARKER
# without eagerly importing util.py (and all of posthog.hogql) during django.setup().
_TEMP_PRECALCULATED_MARKER = datetime(2021, 6, 7, 15, 0, tzinfo=UTC)


def uncalculated_dynamic_cohort_ids(*, project_id: int, cohort_ids: Iterable[int]) -> set[int]:
    """The given cohorts that are dynamic and have no calculation the audience expansion reads members from.

    That is a cohort that never calculated, or last calculated at or before the date the expansion starts reading
    stored members from; the expansion rebuilds both from their conditions. Cohorts resolve the way the expansion
    reads them: across the project, deleted ones included.
    """
    return set(
        Cohort.objects.filter(
            Q(last_calculation__isnull=True) | Q(last_calculation__lte=_TEMP_PRECALCULATED_MARKER),
            pk__in=set(cohort_ids),
            team__project_id=project_id,
            is_static=False,
        ).values_list("pk", flat=True)
    )
