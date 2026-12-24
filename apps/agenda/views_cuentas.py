"""Pantallas de cuentas del psicologo: quien debe, pagos de cada paciente y total del mes."""

from collections import OrderedDict
from datetime import timedelta
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views import View

from apps.usuario.invitaciones import PsicologoActivoRequiredMixin
from apps.usuario.models import Paciente

from . import ausencias, cobranza, facturas, precios, transferencias
from .forms import MontoTurnoForm, PagoExternoForm, PartesForm
from .models import Cobro, ConfiguracionAgenda, Turno
from .views import _CuentaPsicologoView, _parse_mes, _rango_mes, _TurnoPsicologoAccionView


class CuentasView(PsicologoActivoRequiredMixin, View):
    def get(self, request):
        psicologo = self.get_psicologo()
        primero, siguiente = _rango_mes(_parse_mes(request.GET.get("mes")))
        cobros = list(cobranza.cobros_del_periodo(psicologo, primero, siguiente))
        por_medio = OrderedDict()
        for cobro in cobros:
            nombre = cobro.get_medio_display()
            por_medio[nombre] = por_medio.get(nombre, Decimal("0")) + cobro.monto
        deudores = cobranza.deudores(psicologo)
        return render(
            request,
            "agenda/cuentas.html",
            {
                "mes": primero,
                "mes_anterior": primero - timedelta(days=1),
                "mes_siguiente": siguiente if siguiente <= timezone.localdate() else None,
                "cobros": cobros,
                "total_cobrado": sum((c.monto for c in cobros), Decimal("0")),
                "por_medio": sorted(por_medio.items(), key=lambda par: -par[1]),
                "transferencias": transferencias.pendientes(psicologo),
                "deudores": deudores,
                "total_deuda": sum((d["deuda"] for d in deudores), Decimal("0")),
            },
        )


class CuentaPacienteView(PsicologoActivoRequiredMixin, View):
    """Las sesiones y los pagos de un paciente. Tambien sirve si el vinculo termino."""

    TURNOS = 100

    def get_paciente(self, pk):
        psicologo = self.get_psicologo()
        paciente = (
            Paciente.objects.filter(Q(psicologo_pacientes__id_psicologo=psicologo) | Q(turnos__psicologo=psicologo), pk=pk)
            .distinct()
            .first()
        )
        if paciente is None:
            raise Http404
        return paciente

    def _render(self, request, paciente, form=None):
        psicologo = self.get_psicologo()
        deuda = cobranza.deuda_de(psicologo, paciente)
        estados = [e for e, _ in Turno.ESTADO_CHOICES if e != Turno.ESTADO_CANCELADO]
        turnos = cobranza.cuentas(psicologo, paciente, estados=estados, ausencias=[Turno.ESTADO_CANCELADO])
        # Las partes en las que paga otro no son de esta cuenta.
        turnos = [t for t in reversed(turnos) if not t.es_parte or t.monto or t.pagos][: self.TURNOS]
        turnos = facturas.agregar_facturas(turnos)
        config = ConfiguracionAgenda.para(psicologo)
        if form is None:
            form = PagoExternoForm(
                initial={"monto": f"{deuda:.2f}".removesuffix(".00") if deuda else None, "fecha": timezone.localdate()}
            )
        return render(
            request,
            "agenda/cuenta.html",
            {
                "paciente": paciente,
                "deuda": deuda,
                "turnos": turnos,
                "form": form,
                "se_puede_pagar": deuda > 0 or any(t.puede_registrar_pago and t.monto_sesion for t in turnos),
                "medios_pago": Turno.MEDIO_CHOICES,
                "regla_ausencias": ausencias.texto_regla(config) if config.ausencia_porcentaje else "",
                "aceptacion": ausencias.aceptacion(psicologo, paciente, config),
                "puede_facturar": facturas.puede_facturar(psicologo),
            },
        )

    def get(self, request, paciente_pk):
        return self._render(request, self.get_paciente(paciente_pk))

    def post(self, request, paciente_pk):
        paciente = self.get_paciente(paciente_pk)
        form = PagoExternoForm(request.POST)
        form.fields["monto"].required = True
        if form.is_valid():
            try:
                cobros = cobranza.registrar_pago_del_paciente(self.get_psicologo(), paciente, **form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                sesiones = f"{len(cobros)} sesiones" if len(cobros) > 1 else "1 sesión"
                messages.success(
                    request, f"Registramos {cobranza.pesos(form.cleaned_data['monto'])}, aplicado a {sesiones}."
                )
                return redirect("agenda:cuenta", paciente_pk=paciente.pk)
        return self._render(request, paciente, form)


class CobroBorrarView(PsicologoActivoRequiredMixin, View):
    def post(self, request, pk):
        cobro = get_object_or_404(Cobro.objects.select_related("turno", "participacion"), pk=pk, turno__psicologo=self.get_psicologo())
        try:
            cobranza.borrar_cobro(cobro)
            messages.success(request, "Pago borrado.")
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        return redirect("agenda:cuenta", paciente_pk=cobro.paciente.pk)


class TurnoMontoView(_TurnoPsicologoAccionView):
    """Cambia el precio de un turno puntual."""

    VOLVER = {"agenda": "agenda:agenda", "historial": "agenda:historial"}

    def _volver(self, request, turno):
        destino = self.VOLVER.get(request.POST.get("volver") or request.GET.get("volver"))
        if destino:
            return reverse(destino)
        if turno.grupo_id:
            return reverse("agenda:grupo", args=[turno.grupo_id])
        return reverse("agenda:cuenta", args=[turno.paciente_id])

    def _render(self, request, turno, form):
        volver = request.POST.get("volver") or request.GET.get("volver") or ""
        return render(
            request, "agenda/turno_monto.html",
            {"turno": turno, "form": form, "volver": volver, "volver_url": self._volver(request, turno)},
        )

    def get(self, request, pk):
        turno = self.get_turno(pk)
        if turno.grupo_id:
            return self._render(request, turno, PartesForm(partes=turno.partes))
        monto = turno.monto_sesion
        inicial = None if monto is None else f"{monto:.2f}".removesuffix(".00")
        return self._render(request, turno, MontoTurnoForm(initial={"monto": inicial}))

    def post(self, request, pk):
        turno = self.get_turno(pk)
        form = PartesForm(request.POST, partes=turno.partes) if turno.grupo_id else MontoTurnoForm(request.POST)
        if form.is_valid():
            try:
                if turno.grupo_id:
                    precios.cambiar_partes(turno, form.montos)
                else:
                    precios.cambiar_monto(turno, form.cleaned_data["monto"])
            except ValidationError as exc:
                form.add_error(None if turno.grupo_id else "monto", exc)
            else:
                messages.success(request, "Precio del turno actualizado.")
                return redirect(self._volver(request, turno))
        return self._render(request, turno, form)


class TurnoDevueltoView(_CuentaPsicologoView):
    def post(self, request, pk):
        try:
            cobranza.marcar_devuelto(self.get_cuenta(pk))
            messages.success(request, "Listo: ese pago ya no cuenta como cobrado.")
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        return redirect("agenda:agenda")
