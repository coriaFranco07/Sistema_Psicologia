from django.db import migrations

OBRAS_SOCIALES = [
    "OSDE",
    "SWISS MEDICAL",
    "GALENO",
    "MEDIFE",
    "SANCOR SALUD",
    "OMINT",
    "ACCORD SALUD",
    "PREVENCION SALUD",
    "HOSPITAL ITALIANO",
    "HOSPITAL ALEMAN",
    "IOMA",
    "PAMI",
    "OSECAC",
    "UNION PERSONAL",
    "OSDEPYM",
    "OSPRERA",
    "OSPE",
    "IOSFA",
]


def cargar(apps, schema_editor):
    ObraSocial = apps.get_model("parametro", "ObraSocial")
    for nombre in OBRAS_SOCIALES:
        ObraSocial.objects.get_or_create(dsc_obra_social=nombre, defaults={"flg_activo": True})


def quitar(apps, schema_editor):
    ObraSocial = apps.get_model("parametro", "ObraSocial")
    ObraSocial.objects.filter(dsc_obra_social__in=OBRAS_SOCIALES, psicologos__isnull=True).delete()


class Migration(migrations.Migration):
    dependencies = [("parametro", "0008_obras_sociales"), ("usuario", "0022_obras_sociales")]
    operations = [migrations.RunPython(cargar, quitar)]
