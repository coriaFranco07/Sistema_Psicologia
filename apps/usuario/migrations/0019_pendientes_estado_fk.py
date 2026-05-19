import django.db.models.deletion
from django.db import migrations, models


ESTADOS_SOLICITUD = ("PENDIENTE", "APROBADO", "RECHAZADO")


def get_or_create_estado(Estado, codigo):
    estado = Estado.objects.filter(dsc_estado__iexact=codigo).order_by("id_estado").first()
    if estado is None:
        estado = Estado.objects.create(dsc_estado=codigo, flg_activo=True)
    elif not estado.flg_activo:
        estado.flg_activo = True
        estado.save(update_fields=["flg_activo"])
    return estado


def forwards_map_pendientes_estado_fk(apps, schema_editor):
    Estado = apps.get_model("parametro", "Estado")
    PsicologoPendiente = apps.get_model("usuario", "PsicologoPendiente")
    PacientePendiente = apps.get_model("usuario", "PacientePendiente")

    estados = {
        codigo: get_or_create_estado(Estado, codigo)
        for codigo in ESTADOS_SOLICITUD
    }

    for model in (PsicologoPendiente, PacientePendiente):
        for solicitud in model.objects.all():
            codigo = (getattr(solicitud, "estado", "") or "PENDIENTE").strip().upper()
            solicitud.id_estado_id = estados.get(codigo, estados["PENDIENTE"]).pk
            solicitud.save(update_fields=["id_estado"])


def backwards_restore_char_estado(apps, schema_editor):
    PsicologoPendiente = apps.get_model("usuario", "PsicologoPendiente")
    PacientePendiente = apps.get_model("usuario", "PacientePendiente")

    for model in (PsicologoPendiente, PacientePendiente):
        for solicitud in model.objects.select_related("id_estado").all():
            codigo = "PENDIENTE"
            if solicitud.id_estado_id and solicitud.id_estado:
                codigo = (solicitud.id_estado.dsc_estado or "").strip().upper() or "PENDIENTE"
            solicitud.estado = codigo
            solicitud.save(update_fields=["estado"])


class Migration(migrations.Migration):
    dependencies = [
        ("parametro", "0006_actualizar_ciclos_vida"),
        ("usuario", "0018_psicologopacientependiente_estado_fk"),
    ]

    operations = [
        migrations.AddField(
            model_name="pacientependiente",
            name="id_estado",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.RESTRICT,
                related_name="pacientes_pendientes_estado",
                to="parametro.estado",
                verbose_name="Estado",
            ),
        ),
        migrations.AddField(
            model_name="psicologopendiente",
            name="id_estado",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.RESTRICT,
                related_name="psicologos_pendientes",
                to="parametro.estado",
                verbose_name="Estado",
            ),
        ),
        migrations.RunPython(
            forwards_map_pendientes_estado_fk,
            backwards_restore_char_estado,
        ),
        migrations.RemoveField(
            model_name="pacientependiente",
            name="estado",
        ),
        migrations.RemoveField(
            model_name="psicologopendiente",
            name="estado",
        ),
        migrations.AlterField(
            model_name="pacientependiente",
            name="id_estado",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.RESTRICT,
                related_name="pacientes_pendientes_estado",
                to="parametro.estado",
                verbose_name="Estado",
            ),
        ),
        migrations.AlterField(
            model_name="psicologopendiente",
            name="id_estado",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.RESTRICT,
                related_name="psicologos_pendientes",
                to="parametro.estado",
                verbose_name="Estado",
            ),
        ),
    ]
