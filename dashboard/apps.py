from django.apps import AppConfig


class DashboardConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'dashboard'

    def ready(self):
        # Import signal handlers that capture SSO claims during login
        from . import signals  # noqa: F401

        # Auto-sync page registry to DB after every migration run.
        # New entries added to page_registry.ALL_PAGES are created automatically
        # whenever `manage.py migrate` is executed (post_migrate signal).
        from django.db.models.signals import post_migrate
        from .page_registry import sync_registry_to_db
        post_migrate.connect(
            lambda sender, **kw: sync_registry_to_db(),
            sender=self,
            weak=False,
        )
