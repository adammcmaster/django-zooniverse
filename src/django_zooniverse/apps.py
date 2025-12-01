from django.apps import AppConfig


class DjangoZooniverseConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "django_zooniverse"

    def nav_items(self):
        return [{"partial": "django_zooniverse/partials/navbar_link.html"}]
