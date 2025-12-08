from django.contrib.auth.mixins import LoginRequiredMixin
from django.urls import reverse_lazy
from django.shortcuts import redirect
from django.views.generic.detail import DetailView
from django.views.generic.edit import CreateView
from django.views.generic.list import ListView
from django.views.generic import TemplateView


from django_zooniverse.forms import TargetLookupForm
from django_zooniverse.models import (
    ZooniverseTarget,
    ZooniverseSubjectSet,
    PendingSubjectSet,
)

try:
    import tom_base

    TEMPLATE_BASE = "tom_base"
except ImportError:
    TEMPLATE_BASE = "internal_base"


class PendingSubjectSetCreateView(CreateView):
    model = PendingSubjectSet
    fields = ["name", "num_targets", "survey", "survey_sequence"]
    success_url = reverse_lazy("zooniverse:index")


class ZooniverseDashboardView(LoginRequiredMixin, TemplateView):
    template_name = f"zooniverse/{TEMPLATE_BASE}/zooniverse_dashboard.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_subject_sets"] = ZooniverseSubjectSet.active()
        context["inactive_subject_sets"] = ZooniverseSubjectSet.inactive()
        context["target_lookup_form"] = TargetLookupForm(
            initial={"search": self.request.GET.get("search", "")}
        )
        return context


class ZooniverseTargetDetailView(LoginRequiredMixin, DetailView):
    model = ZooniverseTarget


class ZooniverseTargetListView(LoginRequiredMixin, ListView):
    model = ZooniverseTarget
    paginate_by = 50

    def render_to_response(self, context, **response_kwargs):
        queryset = context.get("object_list", self.get_queryset())
        if queryset.count() == 1:
            print(queryset)
            obj = list(queryset)[0]  # Calling .first() fails
            return redirect("zooniverse:zooniversetarget_detail", pk=obj.pk)
        return super().render_to_response(context, **response_kwargs)

    def get_queryset(self):
        queryset = super().get_queryset()

        subject_set_id = self.request.GET.get("subject_set")
        if subject_set_id:
            queryset = queryset.filter(zooniversesubject__subject_set_id=subject_set_id)

        annotated = self.request.GET.get("annotated")
        if annotated and annotated.lower() == "true":
            queryset = queryset.filter(annotated=True)

        search = self.request.GET.get("search")
        if search:
            queryset = queryset.filter(identifier__icontains=search) | queryset.filter(
                zooniversesubject__subject_id__icontains=search
            )
        queryset = queryset.distinct()

        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["target_lookup_form"] = TargetLookupForm(
            initial={"search": self.request.GET.get("search", "")}
        )
        context["search"] = self.request.GET.get("search", "")
        subject_set_id = self.request.GET.get("subject_set")
        if subject_set_id:
            context["filtered_subject_set"] = ZooniverseSubjectSet.objects.get(
                pk=subject_set_id
            )
        annotated = self.request.GET.get("annotated")
        if annotated and annotated.lower() == "true":
            context["annotated"] = True
        return context
