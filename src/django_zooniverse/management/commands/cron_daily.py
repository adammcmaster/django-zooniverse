from django.core.management.base import BaseCommand

from django_tasks.backends.database.models import DBTaskResult

from zooniverse.models import ZooniverseTargetReduction
from django.db.models import Exists, OuterRef
from zooniverse.tasks import (
    aggregate_targets,
    regenerate_histograms,
)


PRUNE_TASKS = [
    "zooniverse.tasks.aggregate_targets",
    "zooniverse.tasks.regenerate_histograms",
]


class Command(BaseCommand):
    help = "Enqueues daily tasks"

    def handle(self, *args, **options):
        DBTaskResult.objects.filter(task_path__in=PRUNE_TASKS, status="NEW").delete()

        aggregate_targets.enqueue()
        regenerate_histograms.enqueue()

        # Prune stale aggregations
        ZooniverseTargetReduction.objects.filter(
            Exists(
                ZooniverseTargetReduction.objects.filter(
                    target__classifications__created__gt=OuterRef("created"),
                    id=OuterRef("id"),
                )
            )
        ).delete()
