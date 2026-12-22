from django.apps import apps as global_apps


def test_pg_cron_model_in_global_registry() -> None:
    assert [
        model.__name__
        for model in global_apps.get_app_config("django_absurd_pg_cron").get_models()
    ] == ["ScheduledTask"]
