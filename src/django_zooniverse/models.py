from django.conf import settings
from django.core.files.base import ContentFile
from django.db import models
from django.db.models import Count, Q
from django.urls import reverse

from matplotlib import pyplot

from datetime import date
import time

from django_zooniverse.client import project, SubjectSet, Subject, network_retry
from django_zooniverse.lightcurve import generate_image
from django_zooniverse.tasks import create_subject_set
from django_zooniverse.tess import TESSDataManager

SEQUENCE_HELP_TEXT = "Sector, data release, etc."


class ZooniverseSurvey(models.Model):
    TESS = "TESS"
    DATA_MANAGER_CHOICES = ((TESS, "TESS"),)
    DATA_MANAGERS = {
        TESS: TESSDataManager,
    }

    name = models.CharField(max_length=50)

    data_manager_choice = models.CharField(
        max_length=10, choices=DATA_MANAGER_CHOICES, null=True, blank=True
    )

    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name

    @property
    def data_manager(self):
        return self.DATA_MANAGERS[self.data_manager_choice]

    def fetch_data(self, data_uri):
        if not self.data_manager:
            return None
        e = None
        for attempt in range(5):
            try:
                return self.data_manager.fetch_data(data_uri)
            except TimeoutError as _e:
                time.sleep(attempt * 60)
                e = _e
        raise e


def zooniversetarget_lightcurve_image_path(instance, filename):
    return f"target_lightcurves/{str(instance.pk)[:3]}/{instance.pk}/{filename}"


class ZooniverseTarget(models.Model):
    DATA_FETCH_MAX_ATTEMPTS = 10

    survey = models.ForeignKey(ZooniverseSurvey, on_delete=models.CASCADE)
    identifier = models.CharField(max_length=128)
    sequence = models.CharField(
        max_length=50, null=True, blank=True, help_text=SEQUENCE_HELP_TEXT
    )
    data_url = models.URLField(null=True, blank=True)
    data_fetch_failures = models.IntegerField(default=0)

    ra = models.FloatField(null=True, blank=True)
    dec = models.FloatField(null=True, blank=True)

    generated_lightcurve_image = models.ImageField(
        null=True, upload_to=zooniversetarget_lightcurve_image_path
    )

    annotated = models.BooleanField(default=False)

    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.survey} {self.identifier}"

    def aggregated_annotations(self):
        tr = self.zooniversetargetreduction_set.order_by("-created").first()
        if tr is None:
            return []
        return tr.reduced_annotations

    def annotations(self):
        return self.classifications().values_list("annotation", flat=True)

    def classifications(self):
        return ZooniverseClassification.objects.exclude(excluded=True).filter(
            subject_id__in=self.zooniversesubject_set.all().values_list("pk", flat=True)
        )

    def fetch_data(self):
        if self.data_fetch_failures >= self.DATA_FETCH_MAX_ATTEMPTS:
            return None
        d = self.survey.fetch_data(self.data_url)
        if not d:
            self.data_fetch_failures += 1
            self.save()
        return d

    def generate_lightcurve_image(self):
        annotations = self.aggregated_annotations()
        if annotations and len(annotations) > 0:
            highlights = list(
                zip(annotations["x_min"], annotations["x_mid"], annotations["x_max"])
            )
        else:
            highlights = None
        data = self.fetch_data()
        if data is None:
            return
        fig = generate_image(
            data,
            highlights=highlights,
        )
        image_data = ContentFile(b"")
        try:
            fig.savefig(image_data)
        except:
            pass
        else:
            self.generated_lightcurve_image.save(
                "lightcurve.png", image_data, save=True
            )
        finally:
            pyplot.close(fig=fig)

    def get_absolute_url(self):
        return reverse("zooniverse:zooniverse_target_detail", args=[str(self.pk)])

    @property
    def lightcurve_image(self):
        if not self.generated_lightcurve_image:
            self.generate_lightcurve_image()
        if self.generated_lightcurve_image:
            return self.generated_lightcurve_image
        return None

    @property
    def simbad_url(self):
        return f"http://simbad.u-strasbg.fr/simbad/sim-coo?Coord={self.ra}+{self.dec}&Radius=2&Radius.unit=arcmin&submit=submit+query"


def zooniversesubjectset_histogram_image_path(instance, filename):
    return f"subject_set_histograms/{instance.pk}/{filename}"


class ZooniverseSubjectSet(models.Model):
    subject_set_id = models.IntegerField(unique=True)
    saved_name = models.CharField(max_length=256, blank=True, null=True)

    generated_classification_count_histogram = models.ImageField(
        null=True, upload_to=zooniversesubjectset_histogram_image_path
    )

    @classmethod
    def active(cls):
        return cls.objects.filter(
            pk__in=ZooniverseSubject.objects.filter(retired_at=None)
            .exclude(subject_set_id=None)
            .values_list("subject_set_id", flat=True)
            .distinct()
        )

    @classmethod
    def inactive(cls):
        return cls.objects.all().exclude(
            pk__in=ZooniverseSubject.objects.filter(retired_at=None)
            .exclude(subject_set_id=None)
            .values_list("subject_set_id", flat=True)
            .distinct()
        )

    def __str__(self):
        return self.name

    def active_subjects(self):
        return self.zooniversesubject_set.filter(retired_at=None)

    def retired_subjects(self):
        return self.zooniversesubject_set.exclude(retired_at=None)

    @property
    def name(self):
        if not self.saved_name:
            self.saved_name = SubjectSet(self.subject_set_id).display_name
            self.save()
        return self.saved_name

    @property
    def classification_count_histogram(self):
        if not self.generated_classification_count_histogram:
            self.generate_classification_count_histogram()
        if self.generated_classification_count_histogram:
            return self.generated_classification_count_histogram
        return None

    def classification_counts(self):
        subjects = self.zooniversesubject_set.annotate(
            num_classifications=Count(
                "zooniverseclassification",
                filter=Q(zooniverseclassification__excluded=False),
            )
        )
        return list(subjects.values_list("num_classifications", flat=True))

    def generate_classification_count_histogram(self):
        fig = pyplot.figure()

        pyplot.hist(
            self.classification_counts(),
        )
        image_data = ContentFile(b"")
        try:
            fig.savefig(image_data)
        except:
            pass
        else:
            self.generated_classification_count_histogram.save(
                "classification_counts.png", image_data, save=True
            )
        finally:
            pyplot.close(fig=fig)


class PendingSubjectSet(models.Model):
    name = models.CharField(max_length=256)
    num_targets = models.IntegerField(default=10000)

    survey = models.ForeignKey(ZooniverseSurvey, on_delete=models.CASCADE)
    survey_sequence = models.CharField(max_length=50, help_text=SEQUENCE_HELP_TEXT)

    subject_set = models.ForeignKey(
        ZooniverseSubjectSet, on_delete=models.CASCADE, null=True, blank=True
    )

    created = models.DateTimeField(auto_now_add=True)

    def save(self, **kwargs):
        created = not self.pk
        r = super().save(**kwargs)
        if created:
            create_subject_set.enqueue(self.pk)
        return r


class ZooniverseSubject(models.Model):
    subject_id = models.BigIntegerField(unique=True)
    subject_set = models.ForeignKey(
        ZooniverseSubjectSet, null=True, blank=True, on_delete=models.CASCADE
    )
    target = models.ForeignKey(ZooniverseTarget, on_delete=models.CASCADE)

    sequence = models.CharField(
        max_length=50,
        null=True,
        blank=True,
        help_text=SEQUENCE_HELP_TEXT,
    )
    data_url = models.URLField(null=True, blank=True)
    start_time = models.DateTimeField(
        null=True, blank=True, help_text="Earliest time in the light curve"
    )
    end_time = models.DateTimeField(
        null=True, blank=True, help_text="Latest time in the light curve"
    )

    metadata = models.JSONField()
    metadata_updated = models.DateField(null=True, blank=True)

    retired_at = models.DateTimeField(null=True, blank=True)

    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    def talk_url(self):
        return f"https://www.zooniverse.org/projects/{project.slug}/talk/subjects/{self.subject_id}"

    @property
    def annotations(self):
        return self.zooniverseclassification_set.exclude(excluded=True).values_list(
            "annotation", flat=True
        )

    @property
    def annotation_count(self):
        return len(self.annotations)

    METADATA_VERSION = date(2025, 8, 27)

    def sync_metadata(self):
        subject = network_retry(Subject, self.subject_id)
        subject.metadata.update(
            {
                "survey_name": self.target.survey.name,
                "target_id": self.target.pk,
                "sequence": self.sequence,
            }
        )
        if settings.ZOONIVERSE_COMMIT_CHANGES:
            subject.save()

        self.metadata = subject.metadata
        self.metadata_updated = self.METADATA_VERSION
        self.save()


class ZooniverseClassification(models.Model):
    classification_id = models.BigIntegerField(unique=True)
    subject = models.ForeignKey(ZooniverseSubject, on_delete=models.CASCADE)

    user_id = models.BigIntegerField(null=True, blank=True)
    user_name = models.CharField(max_length=256, null=True, blank=True)
    timestamp = models.DateTimeField()
    annotation = models.JSONField()

    excluded = models.BooleanField(default=False, help_text="Exclude from all analysis")

    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)


class ZooniverseTargetReduction(models.Model):
    """
    Reduced classifications for targets.
    """

    target = models.ForeignKey(ZooniverseTarget, on_delete=models.CASCADE)
    classifications = models.ManyToManyField(ZooniverseClassification)

    reduced_annotations = models.JSONField()

    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)
