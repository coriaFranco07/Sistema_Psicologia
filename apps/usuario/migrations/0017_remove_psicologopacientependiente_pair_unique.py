from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("usuario", "0016_psicologopaciente"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="psicologopacientependiente",
            name="uniq_psicologo_paciente_pendiente",
        ),
    ]
