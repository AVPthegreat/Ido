import functools

from django.db import migrations


def drop_ledger(apps, schema_editor):
    schema_editor.execute("DROP TABLE billing_ledger")


class Migration(migrations.Migration):
    dependencies = [("billing", "0011_ledger")]
    operations = [
        migrations.RunPython(functools.partial(drop_ledger), drop_ledger),
    ]
