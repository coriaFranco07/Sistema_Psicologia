import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models


def forwards_create_psicologo_paciente_from_approved_requests(apps, schema_editor):
    Estado = apps.get_model("parametro", "Estado")
    PsicologoPaciente = apps.get_model("usuario", "PsicologoPaciente")
    PsicologoPacientePendiente = apps.get_model("usuario", "PsicologoPacientePendiente")

    estado_activo = (
        Estado.objects.filter(dsc_estado__iexact="ACTIVO", flg_activo=True)
        .order_by("id_estado")
        .first()
    )
    if estado_activo is None:
        return

    for solicitud in PsicologoPacientePendiente.objects.filter(estado="APROBADO").order_by(
        "fecha_hora",
        "id_psicologo_paciente_pendiente",
    ):
        PsicologoPaciente.objects.update_or_create(
            id_psicologo_id=solicitud.id_psicologo_id,
            id_paciente_id=solicitud.id_paciente_id,
            defaults={
                "fecha_inicio": solicitud.fecha_hora,
                "fecha_fin": None,
                "id_estado_id": estado_activo.pk,
            },
        )


class Migration(migrations.Migration):
    dependencies = [
        ("parametro", "0006_actualizar_ciclos_vida"),
        ("usuario", "0015_psicologopacientependiente_estado"),
    ]

    operations = [
        migrations.CreateModel(
            name="PsicologoPaciente",
            fields=[
                (
                    "id_psicologo_paciente",
                    models.AutoField(
                        db_column="id_psicologo_paciente",
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    "fecha_inicio",
                    models.DateTimeField(
                        default=django.utils.timezone.now,
                        verbose_name="Fecha inicio",
                    ),
                ),
                (
                    "fecha_fin",
                    models.DateTimeField(
                        blank=True,
                        null=True,
                        verbose_name="Fecha fin",
                    ),
                ),
                (
                    "id_estado",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.RESTRICT,
                        related_name="psicologo_pacientes",
                        to="parametro.estado",
                        verbose_name="Estado",
                    ),
                ),
                (
                    "id_paciente",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="psicologo_pacientes",
                        to="usuario.paciente",
                        verbose_name="Paciente",
                    ),
                ),
                (
                    "id_psicologo",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="psicologo_pacientes",
                        to="usuario.psicologo",
                        verbose_name="Psicologo",
                    ),
                ),
            ],
            options={
                "verbose_name": "Psicologo paciente",
                "verbose_name_plural": "Psicologos pacientes",
                "ordering": ("-fecha_inicio", "id_psicologo_paciente"),
                "constraints": [
                    models.UniqueConstraint(
                        fields=("id_psicologo", "id_paciente"),
                        name="uniq_psicologo_paciente",
                    )
                ],
            },
        ),
        migrations.RunPython(
            forwards_create_psicologo_paciente_from_approved_requests,
            migrations.RunPython.noop,
        ),
    ]
