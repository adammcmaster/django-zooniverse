from astropy import units

from django.core.management.base import BaseCommand

from django.db.models import Q

from django_tasks.backends.database.models import DBTaskResult

from zooniverse.models import (
    ZooniverseTarget,
    ZooniverseSubject,
)
from zooniverse.tasks import (
    exclude_duplicate_classifications,
    sync_subject_metadata,
)

PRUNE_TASKS = [
    "zooniverse.tasks.sync_subject_metadata",
    "zooniverse.tasks.exclude_duplicate_classifications",
]


class Command(BaseCommand):
    help = "Enqueues hourly tasks"

    def handle(self, *args, **options):
        DBTaskResult.objects.filter(task_path__in=PRUNE_TASKS, status="NEW").delete()

        exclude_duplicate_classifications.enqueue()

        # Fetch missing RAs and Decs
        for target in ZooniverseTarget.objects.filter(Q(ra=None) | Q(dec=None))[:1000]:
            lc = target.fetch_data()
            if not lc:
                continue
            coords = target.survey.data_manager.target_coords(lc)
            target.ra = coords.ra.to(units.deg).value
            target.dec = coords.dec.to(units.deg).value
            target.save()

        # Update subjects with outdated metadata
        for subject in ZooniverseSubject.objects.filter(
            Q(metadata_updated=None)
            | Q(metadata_updated__lt=ZooniverseSubject.METADATA_VERSION)
        )[:1000]:
            sync_subject_metadata.enqueue(subject.pk)
