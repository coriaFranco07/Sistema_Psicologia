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


def forwards_map_estado_fk(apps, schema_editor):
    Estado = apps.get_model("parametro", "Estado")
    PsicologoPacientePendiente = apps.get_model("usuario", "PsicologoPacientePendiente")

    estados = {
        codigo: get_or_create_estado(Estado, codigo)
        for codigo in ESTADOS_SOLICITUD
    }

    for relacion in PsicologoPacientePendiente.objects.all():
        codigo = (relacion.estado or "PENDIENTE").strip().upper()
        relacion.id_estado_id = estados.get(codigo, estados["PENDIENTE"]).pk
        relacion.save(update_fields=["id_estado"])


def backwards_restore_char_estado(apps, schema_editor):
    PsicologoPacientePendiente = apps.get_model("usuario", "PsicologoPacientePendiente")

    for relacion in PsicologoPacientePendiente.objects.select_related("id_estado").all():
        codigo = "PENDIENTE"
        if relacion.id_estado_id and relacion.id_estado:
            codigo = (relacion.id_estado.dsc_estado or "").strip().upper() or "PENDIENTE"
        relacion.estado = codigo
        relacion.save(update_fields=["estado"])


class Migration(migrations.Migration):
    dependencies = [
        ("parametro", "0006_actualizar_ciclos_vida"),
        ("usuario", "0017_remove_psicologopacientependiente_pair_unique"),
    ]

    operations = [
        migrations.AddField(
            model_name="psicologopacientependiente",
            name="id_estado",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.RESTRICT,
                related_name="psicologo_paciente_pendientes",
                to="parametro.estado",
                verbose_name="Estado",
            ),
        ),
        migrations.RunPython(
            forwards_map_estado_fk,
            backwards_restore_char_estado,
        ),
        migrations.RemoveField(
            model_name="psicologopacientependiente",
            name="estado",
        ),
        migrations.AlterField(
            model_name="psicologopacientependiente",
            name="id_estado",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.RESTRICT,
                related_name="psicologo_paciente_pendientes",
                to="parametro.estado",
                verbose_name="Estado",
            ),
        ),
    ]
