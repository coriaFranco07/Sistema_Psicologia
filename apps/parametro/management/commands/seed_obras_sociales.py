from django.core.management.base import BaseCommand

from apps.parametro.models import ObraSocial

# Lista inicial de ejemplo. El admin puede sumar o desactivar otras desde el catalogo.
OBRAS_SOCIALES_BASE = (
    "OSDE",
    "SWISS MEDICAL",
    "GALENO",
    "MEDIFE",
    "SANCOR SALUD",
    "OMINT",
    "PREVENCION SALUD",
    "HOSPITAL ITALIANO PLAN DE SALUD",
    "IOMA",
    "PAMI",
    "OSECAC",
    "OSPE",
    "UNION PERSONAL",
    "APROSS",
    "OSEP",
    "IOSFA / OSFA",
)


class Command(BaseCommand):
    help = "Crea una lista inicial de obras sociales y prepagas. Es idempotente."

    def handle(self, *args, **options):
        creadas = 0
        for nombre in OBRAS_SOCIALES_BASE:
            _, created = ObraSocial.objects.get_or_create(
                dsc_obra_social=nombre, defaults={"flg_activo": True}
            )
            creadas += int(created)
        self.stdout.write(self.style.SUCCESS(f"Listo. Obras sociales nuevas: {creadas}."))
