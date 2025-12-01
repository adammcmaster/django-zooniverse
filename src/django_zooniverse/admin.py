from django.contrib import admin

from .models import ZooniverseSubjectSet, ZooniverseSurvey


@admin.register(ZooniverseSubjectSet)
class ZooniverseSubjectSetAdmin(admin.ModelAdmin):
    list_display = ["subject_set_id", "saved_name"]
    search_fields = ["subject_set_id", "saved_name"]


@admin.register(ZooniverseSurvey)
class ZooniverseSurveyAdmin(admin.ModelAdmin):
    list_display = ["name"]
    search_fields = ["name"]
    fields = ["name", "data_manager_choice"]
