from django.core.management.base import BaseCommand

from django_tasks.backends.database.models import DBTaskResult

import datetime

from zooniverse.tasks import (
    generate_classification_export,
    generate_subject_export,
    import_classifications,
    import_subjects,
)


PRUNE_TASKS = [
    "zooniverse.tasks.create_subject",
]


class Command(BaseCommand):
    help = "Enqueues weekly tasks"

    def handle(self, *args, **options):
        DBTaskResult.objects.filter(task_path__in=PRUNE_TASKS, status="NEW").delete()
        DBTaskResult.objects.filter(
            status="RUNNING",
            started_at__lt=datetime.datetime.now() - datetime.timedelta(weeks=2),
        ).delete()

        generate_classification_export.enqueue()
        generate_subject_export.enqueue()

        import_after = datetime.datetime.now(
            datetime.timezone.utc
        ) + datetime.timedelta(days=2)
        import_classifications.using(run_after=import_after).enqueue()
        import_subjects.using(run_after=import_after).enqueue()
