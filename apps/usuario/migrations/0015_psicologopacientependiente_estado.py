from django.db import migrations, models


def forwards_map_estado_and_deduplicate(apps, schema_editor):
    PsicologoPacientePendiente = apps.get_model("usuario", "PsicologoPacientePendiente")

    for relacion in PsicologoPacientePendiente.objects.select_related("id_estado").all():
        descripcion = ""
        if relacion.id_estado_id and relacion.id_estado:
            descripcion = (relacion.id_estado.dsc_estado or "").strip().upper()

        if descripcion == "ACTIVO":
            relacion.estado = "APROBADO"
        elif descripcion == "INACTIVO":
            relacion.estado = "RECHAZADO"
        else:
            relacion.estado = "PENDIENTE"

        relacion.save(update_fields=["estado"])

    relaciones = {}
    duplicados = []
    for relacion in PsicologoPacientePendiente.objects.order_by(
        "id_psicologo_id",
        "id_paciente_id",
        "-fecha_hora",
        "-id_psicologo_paciente_pendiente",
    ):
        clave = (relacion.id_psicologo_id, relacion.id_paciente_id)
        if clave in relaciones:
            duplicados.append(relacion.pk)
            continue
        relaciones[clave] = relacion.pk

    if duplicados:
        PsicologoPacientePendiente.objects.filter(pk__in=duplicados).delete()


def backwards_restore_estado_fk(apps, schema_editor):
    PsicologoPacientePendiente = apps.get_model("usuario", "PsicologoPacientePendiente")
    Estado = apps.get_model("parametro", "Estado")

    estado_activo = (
        Estado.objects.filter(dsc_estado__iexact="ACTIVO", flg_activo=True)
        .order_by("id_estado")
        .first()
    )
    estado_inactivo = (
        Estado.objects.filter(dsc_estado__iexact="INACTIVO", flg_activo=True)
        .order_by("id_estado")
        .first()
    )

    for relacion in PsicologoPacientePendiente.objects.all():
        if relacion.estado == "APROBADO" and estado_activo is not None:
            relacion.id_estado_id = estado_activo.pk
        elif estado_inactivo is not None:
            relacion.id_estado_id = estado_inactivo.pk
        relacion.save(update_fields=["id_estado"])


class Migration(migrations.Migration):
    dependencies = [
        ("usuario", "0014_psicologopacientependiente"),
    ]

    operations = [
        migrations.AddField(
            model_name="psicologopacientependiente",
            name="estado",
            field=models.CharField(
                choices=[
                    ("PENDIENTE", "Pendiente"),
                    ("APROBADO", "Aprobado"),
                    ("RECHAZADO", "Rechazado"),
                ],
                default="PENDIENTE",
                max_length=12,
                verbose_name="Estado",
            ),
        ),
        migrations.RunPython(
            forwards_map_estado_and_deduplicate,
            backwards_restore_estado_fk,
        ),
        migrations.RemoveField(
            model_name="psicologopacientependiente",
            name="id_estado",
        ),
        migrations.AddConstraint(
            model_name="psicologopacientependiente",
            constraint=models.UniqueConstraint(
                fields=("id_psicologo", "id_paciente"),
                name="uniq_psicologo_paciente_pendiente",
            ),
        ),
    ]
