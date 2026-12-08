from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("billing", "0014_invoice_due_date"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="invoice",
            name="gst_number",
        ),
        migrations.DeleteModel(
            name="LegacyReceipt",
        ),
    ]
