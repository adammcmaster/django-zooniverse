from astropy import units
from django.db.models import Count, Q
from django_tasks import task
from http.client import IncompleteRead

from dateutil.parser import parse as date_parse

import time
import json
import requests

from django_zooniverse.client import (
    SubjectSet,
    project,
    workflow,
    PanoptesAPIException,
    network_retry,
)

SUBJECT_SET_ADD_BATCH_SIZE = 100
MAX_DOWNLOAD_ATTEMPTS = 5
BACKOFF_DELAY = 600


@task
def aggregate_targets():
    from django_zooniverse.aggregation import PeakGrouperTargetAggregator
    from django_zooniverse.models import (
        ZooniverseTarget,
        ZooniverseTargetReduction,
    )

    aggregated_targets = ZooniverseTargetReduction.objects.all().values_list(
        "target_id", flat=True
    )
    targets = ZooniverseTarget.objects.exclude(pk__in=aggregated_targets)
    for target in targets:
        if target.generated_lightcurve_image:
            target.generated_lightcurve_image.delete()
        PeakGrouperTargetAggregator(target).save()
        target.generate_lightcurve_image()
        if len(target.aggregated_annotations()) > 0:
            target.annotated = True
            target.save()


@task
def create_subject_set(pk):
    from django_zooniverse.models import (
        PendingSubjectSet,
        ZooniverseSubjectSet,
        ZooniverseSubject,
        ZooniverseTarget,
    )

    pss = PendingSubjectSet.objects.get(pk=pk)

    # Create the subject set in the Zooniverse
    ss = SubjectSet()
    ss.display_name = pss.name
    ss.links.project = project
    ss.save()

    # Create the subject set in our database
    zss = ZooniverseSubjectSet.objects.create(subject_set_id=ss.id, saved_name=pss.name)
    pss.subject_set = zss
    pss.save()

    # Get some new data URIs
    previous_data_urls = set(
        pss.survey.zooniversetarget_set.filter(sequence=pss.survey_sequence)
        .values_list("data_url", flat=True)
        .distinct()
    )
    lc_urls = pss.survey.data_manager.get_data_uris_for_sequence(pss.survey_sequence)
    lc_urls = list(set(lc_urls).difference(previous_data_urls))
    lc_urls = lc_urls[: pss.num_targets]

    del previous_data_urls

    # Generate subjects
    subjects = []
    try:
        target = None
        for (
            target_name,
            target_coords,
            lc_url,
            subject,
        ) in pss.survey.data_manager.generate_subjects(lc_urls):
            subjects.append(subject)
            if not target or target.identifier != target_name:
                target, _ = ZooniverseTarget.objects.get_or_create(
                    survey=pss.survey,
                    identifier=target_name,
                    sequence=pss.survey_sequence,
                    data_url=lc_url,
                    ra=target_coords.ra.to(units.deg).value,
                    dec=target_coords.dec.to(units.deg).value,
                )
            zs = ZooniverseSubject.objects.create(
                subject_id=subject.id,
                subject_set=zss,
                target=target,
                sequence=pss.survey_sequence,
                data_url=lc_url,
                metadata=subject.metadata,
            )
            zs.sync_metadata()

            if len(subjects) >= SUBJECT_SET_ADD_BATCH_SIZE:
                network_retry(ss.add, subjects)
                subjects = []
    finally:
        ss.add(subjects)

    # Clean up PendingSubjectSet
    pss.delete()


@task
def exclude_duplicate_classifications():
    from django_zooniverse.models import (
        ZooniverseClassification,
    )

    dupes = (
        ZooniverseClassification.objects.exclude(excluded=True)
        .values("subject_id", "user_name")
        .annotate(count=Count("pk"))
        .filter(count__gt=1)
    )
    if dupes.count() > 0:
        keep = []
        filter_all = Q()
        for dupe in dupes:
            filter = Q(subject_id=dupe["subject_id"], user_name=dupe["user_name"])
            filter_all |= filter
            keep.append(ZooniverseClassification.objects.filter(filter).first().pk)
        ZooniverseClassification.objects.exclude(pk__in=keep).filter(filter_all).update(
            excluded=True
        )


@task
def generate_classification_export():
    workflow.generate_export("classifications")


@task
def generate_subject_export():
    project.generate_export("subjects")


@task
def import_classifications():
    from django_zooniverse.models import ZooniverseClassification, ZooniverseSubject

    BATCH_SIZE = 1e5

    existing_subjects = dict(
        ZooniverseSubject.objects.all().values_list("subject_id", "pk")
    )
    for attempt in range(MAX_DOWNLOAD_ATTEMPTS):
        existing_classifications = list(
            ZooniverseClassification.objects.all().values_list(
                "classification_id", flat=True
            )
        )
        new_classifications = []
        try:
            for c in workflow.get_export("classifications").csv_dictreader():
                classification_id = int(c["classification_id"])
                subject_id = int(c["subject_ids"])
                user_id = c["user_id"]
                user_name = c["user_name"]
                if len(user_id) == 0:
                    user_id = None
                else:
                    user_id = int(user_id)

                if classification_id in existing_classifications:
                    existing_classifications.remove(classification_id)
                    continue

                if subject_id not in existing_subjects:
                    continue

                annotation = json.loads(c["annotations"])
                timestamp = date_parse(c["created_at"])

                new_classifications.append(
                    ZooniverseClassification(
                        classification_id=classification_id,
                        subject_id=existing_subjects[subject_id],
                        user_id=user_id,
                        user_name=user_name,
                        timestamp=timestamp,
                        annotation=annotation,
                    )
                )
                i += 1
                if i >= BATCH_SIZE:
                    ZooniverseClassification.objects.bulk_create(new_classifications)
                    new_classifications = []
                    i = 0
            if len(new_classifications) > 0:
                ZooniverseClassification.objects.bulk_create(new_classifications)
            break
        except (
            IncompleteRead,
            requests.RequestException,
            requests.exceptions.ChunkedEncodingError,
        ):
            time.sleep(attempt * BACKOFF_DELAY)
            if attempt == MAX_DOWNLOAD_ATTEMPTS - 1:
                raise


@task
def import_subjects():
    """
    Downloads the latest subjects export and creates new ZooniverseSubject objects.
    """
    from django_zooniverse.models import ZooniverseSubjectSet

    enqueued_subjects = set()

    subject_set_ids = ZooniverseSubjectSet.objects.all().values_list(
        "subject_set_id", flat=True
    )

    for attempt in range(MAX_DOWNLOAD_ATTEMPTS):
        try:
            for subject_data in project.get_export("subjects").csv_dictreader():
                subject_id = int(subject_data["subject_id"])
                if subject_id in enqueued_subjects:
                    continue
                if int(subject_data["subject_set_id"]) not in subject_set_ids:
                    continue
                update_subject(subject_id, subject_data)
                enqueued_subjects.add(subject_id)
            break
        except (
            IncompleteRead,
            requests.RequestException,
            requests.exceptions.ChunkedEncodingError,
        ):
            time.sleep(attempt * BACKOFF_DELAY)
            if attempt == MAX_DOWNLOAD_ATTEMPTS - 1:
                raise


# @task
def update_subject(subject_id, subject_data):
    from django_zooniverse.models import ZooniverseSubject, ZooniverseSubjectSet

    try:
        subject = ZooniverseSubject.objects.get(subject_id=subject_id)
    except ZooniverseSubject.DoesNotExist:
        create_subject.enqueue(subject_id, subject_data)
        return

    retired_at = subject_data["retired_at"]
    if len(retired_at) > 0:
        retired_at = date_parse(retired_at)
    else:
        retired_at = None

    subject_data["subject_set_id"] = int(subject_data["subject_set_id"])

    changed = False
    if subject.subject_set_id != subject_data["subject_set_id"]:
        old_subject_set_id = subject.subject_set_id
        subject.subject_set_id = subject_data["subject_set_id"]
        try:
            _ = subject.subject_set
            changed = True
        except ZooniverseSubjectSet.DoesNotExist:
            subject.subject_set_id = old_subject_set_id
    if subject.retired_at != retired_at:
        subject.retired_at = retired_at
        changed = True
    if changed:
        subject.save()
    if (
        subject.target.sequence != subject.sequence
        or subject.target.data_url != subject.data_url
    ):
        subject.target.sequence = subject.sequence
        subject.target.data_url = subject.data_url
        subject.target.save()


@task
def create_subject(
    subject_id,
    subject_data,
    survey_identifier="survey_name",
    target_identifier="target_id",
    sequence_identifier="sequence",
):
    """
    Options:
        - target_identifier: The metadata key name which gives the target/object ID.
          Any subjects which don't have this metadata key will be skipped.
        - survey_identifier: The metadata key name which gives the survey name.
        - sequence_identifier: the metadata key name which gives the sequence name (i.e.
          the data release number, sector name, or other grouping).
    """
    from django_zooniverse.models import (
        ZooniverseSubject,
        ZooniverseSurvey,
        ZooniverseTarget,
        ZooniverseSubjectSet,
    )

    locations = json.loads(subject_data["locations"])
    metadata = json.loads(subject_data["metadata"])

    if survey_identifier is not None:
        survey_name = metadata.get(survey_identifier, None)
        if survey_name is None:
            return
        survey = ZooniverseSurvey.objects.get_or_create(name=survey_name)[0]

    sequence_name = None
    if sequence_identifier is not None:
        sequence_name = metadata.get(sequence_identifier, None)
    if sequence_name is None:
        return

    target = None
    if target_identifier is not None:
        target_id = int(metadata.get(target_identifier, 0))
        if target_id == 0:
            return
        target = ZooniverseTarget.objects.get_or_create(
            survey=survey,
            identifier=target_id,
            sequence=sequence_name,
            data_url=locations["0"],
        )[0]
    if target is None:
        return

    subject_set, _ = ZooniverseSubjectSet.objects.get_or_create(
        subject_set_id=subject_data["subject_set_id"]
    )

    retired_at = subject_data["retired_at"]
    if len(retired_at) > 0:
        retired_at = date_parse(retired_at)
    else:
        retired_at = None

    ZooniverseSubject.objects.create(
        subject_id=subject_id,
        subject_set=subject_set,
        metadata=subject_data["metadata"],
        retired_at=retired_at,
        data_url=locations["0"],
        target=target,
        sequence=sequence_name,
    )


@task
def regenerate_histograms():
    from django_zooniverse.models import (
        ZooniverseSubjectSet,
    )

    # Regenerate classification count histograms for active sets
    for ss in ZooniverseSubjectSet.active():
        if ss.generated_classification_count_histogram:
            ss.generated_classification_count_histogram.delete()
        ss.generate_classification_count_histogram()


@task
def sync_subject_metadata(pk):
    from django_zooniverse.models import (
        ZooniverseSubject,
    )

    for attempt in range(MAX_DOWNLOAD_ATTEMPTS):
        try:
            subject = ZooniverseSubject.objects.get(pk=pk)
            subject.sync_metadata()
            break
        except (
            PanoptesAPIException,
            requests.RequestException,
            requests.exceptions.ConnectionError,
        ):
            if attempt == MAX_DOWNLOAD_ATTEMPTS - 1:
                raise
            time.sleep(attempt * BACKOFF_DELAY)
