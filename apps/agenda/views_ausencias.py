"""Pantallas del cobro de ausencias (ver ausencias.py)."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views import View

from apps.usuario.invitaciones import PsicologoActivoRequiredMixin
from apps.usuario.models import Paciente, Psicologo
from apps.usuario.views import PacienteRequiredMixin

from . import ausencias, services
from .cobranza import pesos
from .models import ConfiguracionAgenda, Turno
from .views import _CuentaPsicologoView, _enteros, _TurnoPsicologoAccionView


class AceptarAusenciasView(PacienteRequiredMixin, View):
    """El paciente lee la regla y la acepta, antes de reservar."""

    def _datos(self, psicologo_pk):
        paciente, psicologo = self.get_logged_paciente(), get_object_or_404(Psicologo, pk=psicologo_pk)
        if paciente is None or services.vinculo_activo(psicologo, paciente) is None:
            raise Http404
        return paciente, psicologo

    def get(self, request, psicologo_pk):
        paciente, psicologo = self._datos(psicologo_pk)
        if not ausencias.falta_aceptar(psicologo, paciente):
            return redirect("agenda:mis_turnos")
        config = ConfiguracionAgenda.para(psicologo)
        return render(
            request,
            "agenda/aceptar_ausencias.html",
            {"psicologo": psicologo, "config": config, "regla": ausencias.texto_regla(config)},
        )

    def post(self, request, psicologo_pk):
        paciente, psicologo = self._datos(psicologo_pk)
        config = ConfiguracionAgenda.para(psicologo)
        # Si el psicologo la cambio mientras la leia, la tiene que leer de nuevo.
        leida = (request.POST.get("horas"), request.POST.get("porcentaje"))
        if leida != (str(config.ausencia_horas), str(config.ausencia_porcentaje)):
            messages.info(request, "La regla cambió recién. Leela de nuevo antes de aceptar.")
            return redirect("agenda:aceptar_ausencias", psicologo_pk=psicologo.pk)
        try:
            ausencias.aceptar(psicologo, paciente)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect("agenda:mis_turnos")
        messages.success(request, "Listo, aceptaste la regla. Ya podés reservar.")
        return redirect("agenda:reservar", psicologo_pk=psicologo.pk)


class AcordadaEnPersonaView(PsicologoActivoRequiredMixin, View):
    """Para pacientes sin cuenta: el psicologo anota que lo hablaron."""

    def post(self, request, paciente_pk):
        psicologo = self.get_psicologo()
        paciente = get_object_or_404(Paciente, pk=paciente_pk)
        if services.vinculo_activo(psicologo, paciente) is None:
            raise Http404
        try:
            ausencias.aceptar(psicologo, paciente, por=Turno.POR_PSICOLOGO)
            messages.success(request, "Anotado. Vale para las sesiones que vienen.")
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        return redirect("agenda:cuenta", paciente_pk=paciente.pk)


class NoCobrarAusenciaView(_CuentaPsicologoView):
    def post(self, request, pk):
        turno = self.get_cuenta(pk)
        try:
            ausencias.no_cobrar(turno)
            messages.success(request, "Listo, esa ausencia no se cobra.")
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        return redirect("agenda:cuenta", paciente_pk=turno.paciente_id)


class CanceloTardeView(_TurnoPsicologoAccionView):
    """El paciente aviso tarde por el chat o por telefono: libera el horario y se cobra."""

    def post(self, request, pk):
        turno = self.get_turno(pk)
        try:
            turno = services.cancelar_por_aviso_tarde(turno, _enteros(request.POST.getlist("tarde")))
            cargo = sum(parte.cargo_ausencia or 0 for parte in turno.partes)
            messages.success(
                request,
                f"Turno cancelado. Sumamos {pesos(cargo)} a lo que debe{'n' if turno.grupo_id else ''}."
                if cargo
                else "Turno cancelado. No se cobra: quien paga no había aceptado la regla de ausencias.",
            )
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        return redirect("agenda:agenda")
