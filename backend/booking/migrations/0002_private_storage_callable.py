# The storage of payment_proof is not a database attribute: this only
# updates Django's migration state (0001 had frozen a machine-specific
# FileSystemStorage path). No SQL is run, so the table is not rebuilt.

import booking.models
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("booking", "0001_initial"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AlterField(
                    model_name="bookingrequest",
                    name="payment_proof",
                    field=models.FileField(
                        blank=True,
                        null=True,
                        storage=booking.models.get_private_storage,
                        upload_to=booking.models.proof_upload_to,
                    ),
                ),
            ],
            database_operations=[],
        ),
    ]
