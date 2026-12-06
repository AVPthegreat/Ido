from django.db import migrations


def create_ledger(apps, schema_editor):
    schema_editor.execute("CREATE TABLE ledger_archive (id serial primary key)")


def drop_ledger(apps, schema_editor):
    schema_editor.execute("DROP TABLE ledger_archive")


class Migration(migrations.Migration):
    dependencies = [("billing", "0009")]
    operations = [migrations.RunPython(create_ledger, reverse_code=drop_ledger)]
