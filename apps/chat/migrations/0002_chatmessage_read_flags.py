from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("chat", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="chatmessage",
            name="leido_por_paciente",
            field=models.BooleanField(default=False, verbose_name="Leido por paciente"),
        ),
        migrations.AddField(
            model_name="chatmessage",
            name="leido_por_psicologo",
            field=models.BooleanField(default=False, verbose_name="Leido por psicologo"),
        ),
    ]
