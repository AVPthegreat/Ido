from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("shop", "0011_previous")]

    operations = [
        migrations.RemoveField(model_name="order", name="total"),
        migrations.AddField(
            model_name="order",
            name="total",
            field=models.DecimalField(max_digits=12, decimal_places=2, default=0),
        ),
    ]
