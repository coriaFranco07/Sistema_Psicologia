"""Pasa a Cobro los pagos que ya estaban registrados en cada turno."""

from decimal import Decimal

from django.db import migrations
from django.utils import timezone


def crear_cobros(apps, schema_editor):
    Turno = apps.get_model("agenda", "Turno")
    Cobro = apps.get_model("agenda", "Cobro")
    hoy = timezone.localdate()
    cobros = []
    for turno in Turno.objects.filter(pago_estado__in=("PAGADO_ONLINE", "PAGADO_EXTERNO"), cobros__isnull=True):
        # Registrar el resto en efectivo pisaba el estado: si hay pago de MP, la seña existio.
        online = turno.monto_online if turno.pago_estado == "PAGADO_ONLINE" or turno.mp_payment_id else None
        if online:
            cobros.append(
                Cobro(
                    turno=turno, monto=online, medio="MERCADO_PAGO", mp_payment_id=turno.mp_payment_id,
                    fecha=timezone.localtime(turno.creado_en).date(),
                )
            )
        if turno.pago_estado == "PAGADO_EXTERNO":
            # No se guardaba el dia del pago: se usa el de la sesion (o hoy, si todavia no fue).
            cobros.append(
                Cobro(
                    turno=turno,
                    monto=max((turno.monto_sesion or Decimal("0")) - (online or Decimal("0")), Decimal("0")),
                    medio=turno.medio_pago_externo or "OTRO",
                    fecha=min(timezone.localtime(turno.inicio).date(), hoy),
                )
            )
    Cobro.objects.bulk_create(cobros)


class Migration(migrations.Migration):
    dependencies = [("agenda", "0006_cobros")]
    operations = [migrations.RunPython(crear_cobros, migrations.RunPython.noop)]
