from django.db import connections, migrations
from django.db.migrations.loader import MigrationLoader


def test_initial_migration_declares_no_create_extension() -> None:
    loader = MigrationLoader(connections["default"])
    migration = loader.get_migration("django_absurd_pg_cron", "0001_initial")
    assert [type(op) for op in migration.operations] == [
        migrations.CreateModel,
        migrations.RunSQL,
    ]
