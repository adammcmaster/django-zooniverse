"""django URL Configuration

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/2.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from django.urls import path, include

from django_zooniverse.views import (
    ZooniverseDashboardView,
    ZooniverseTargetListView,
    ZooniverseTargetDetailView,
    PendingSubjectSetCreateView,
)

app_name = "zooniverse"

urlpatterns = [
    path("", ZooniverseDashboardView.as_view(), name="index"),
    path("targets", ZooniverseTargetListView.as_view(), name="zooniversetarget_list"),
    path(
        "targets/<int:pk>/",
        ZooniverseTargetDetailView.as_view(),
        name="zooniversetarget_detail",
    ),
    path(
        "create-subject-set/",
        PendingSubjectSetCreateView.as_view(),
        name="zooniverse_create_subject_set",
    ),
]
