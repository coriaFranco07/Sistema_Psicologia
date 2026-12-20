from django.core.management.base import BaseCommand

from apps.parametro.models import Estado

ESTADOS_BASE = ("ACTIVO", "INACTIVO", "PENDIENTE", "APROBADO", "RECHAZADO")


class Command(BaseCommand):
    help = (
        "Crea los estados base del sistema (ACTIVO, INACTIVO, PENDIENTE, APROBADO, "
        "RECHAZADO) si no existen. Es idempotente: se puede correr las veces que haga falta."
    )

    def handle(self, *args, **options):
        creados = 0
        for descripcion in ESTADOS_BASE:
            estado = Estado.objects.filter(dsc_estado__iexact=descripcion).first()
            if estado is None:
                Estado.objects.create(dsc_estado=descripcion, flg_activo=True)
                creados += 1
                self.stdout.write(f"Estado creado: {descripcion}")
            elif not estado.flg_activo:
                estado.flg_activo = True
                estado.save(update_fields=["flg_activo"])
                self.stdout.write(f"Estado reactivado: {descripcion}")
        self.stdout.write(self.style.SUCCESS(f"Listo. Estados nuevos: {creados}."))
