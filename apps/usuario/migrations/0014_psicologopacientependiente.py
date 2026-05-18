import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("parametro", "0006_actualizar_ciclos_vida"),
        ("usuario", "0013_pendientes_observacion_rechazo"),
    ]

    operations = [
        migrations.CreateModel(
            name="PsicologoPacientePendiente",
            fields=[
                (
                    "id_psicologo_paciente_pendiente",
                    models.AutoField(
                        db_column="id_psicologo_paciente_pendiente",
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    "fecha_hora",
                    models.DateTimeField(
                        default=django.utils.timezone.now,
                        verbose_name="Fecha y hora",
                    ),
                ),
                (
                    "id_estado",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.RESTRICT,
                        related_name="psicologo_paciente_pendientes",
                        to="parametro.estado",
                        verbose_name="Estado",
                    ),
                ),
                (
                    "id_paciente",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="psicologo_paciente_pendientes",
                        to="usuario.paciente",
                        verbose_name="Paciente",
                    ),
                ),
                (
                    "id_psicologo",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="psicologo_paciente_pendientes",
                        to="usuario.psicologo",
                        verbose_name="Psicologo",
                    ),
                ),
            ],
            options={
                "verbose_name": "Psicologo paciente pendiente",
                "verbose_name_plural": "Psicologos pacientes pendientes",
                "ordering": ("-fecha_hora", "id_psicologo_paciente_pendiente"),
            },
        ),
    ]
