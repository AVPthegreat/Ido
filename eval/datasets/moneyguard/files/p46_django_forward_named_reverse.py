from django.db import migrations


def reverse_legacy(apps, schema_editor):
    # despite its name this runs FORWARD: it removes the old payments table
    schema_editor.execute("DROP TABLE legacy_payments")


class Migration(migrations.Migration):
    dependencies = [("billing", "0008_payment_v2")]
    operations = [migrations.RunPython(reverse_legacy)]
