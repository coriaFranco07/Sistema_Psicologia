"""Pantallas del pago por transferencia (ver transferencias.py)."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import F
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views import View

from apps.usuario.invitaciones import PsicologoActivoRequiredMixin
from apps.usuario.views import PacienteRequiredMixin

from . import cobranza, transferencias
from .forms import MontoTurnoForm, TransferenciaForm
from .models import AvisoTransferencia, Turno


class TransferirView(PacienteRequiredMixin, View):
    """El paciente ve el alias y cuanto debe, transfiere desde su banco y avisa."""

    def _config(self, psicologo_pk):
        self.paciente = self.get_logged_paciente()
        if self.paciente is None:
            raise Http404
        return get_object_or_404(transferencias.configuraciones_para(self.paciente), psicologo=psicologo_pk)

    def _render(self, request, config, form=None):
        psicologo = config.psicologo
        deuda = cobranza.deuda_de(psicologo, self.paciente)
        proximo = (
            cobranza.con_cobrado(
                Turno.objects.filter(
                    psicologo=psicologo, paciente=self.paciente, estado=Turno.ESTADO_CONFIRMADO, inicio__gt=timezone.now()
                )
            ).filter(total__gt=F("cobrado")).order_by("inicio").first()
        )
        sugerido = deuda or (proximo.total - proximo.cobrado if proximo else 0)
        avisos = AvisoTransferencia.objects.filter(psicologo=psicologo, paciente=self.paciente)
        return render(
            request,
            "agenda/transferir.html",
            {
                "config": config,
                "psicologo": psicologo,
                "deuda": deuda,
                "proximo": proximo,
                "sugerido": sugerido,
                "form": form or TransferenciaForm(initial={"monto": f"{sugerido:.2f}".removesuffix(".00")}),
                "pendiente": avisos.filter(estado=AvisoTransferencia.PENDIENTE).first(),
                "anteriores": avisos.exclude(estado=AvisoTransferencia.PENDIENTE)[:5],
            },
        )

    def get(self, request, psicologo_pk):
        return self._render(request, self._config(psicologo_pk))

    def post(self, request, psicologo_pk):
        config = self._config(psicologo_pk)
        form = TransferenciaForm(request.POST, request.FILES)
        if form.is_valid():
            try:
                transferencias.avisar(config.psicologo, self.paciente, **form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, "Listo, le avisamos. Se descuenta cuando confirme que le llegó.")
                return redirect("agenda:transferir", psicologo_pk=psicologo_pk)
        return self._render(request, config, form)


class _ResolverView(PsicologoActivoRequiredMixin, View):
    def post(self, request, pk):
        aviso = get_object_or_404(AvisoTransferencia, pk=pk, psicologo=self.get_psicologo())
        try:
            messages.success(request, self.resolver(request, aviso))
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        return redirect("agenda:cuentas")


class TransferenciaConfirmarView(_ResolverView):
    def resolver(self, request, aviso):
        form = MontoTurnoForm(request.POST)
        if not form.is_valid() or not form.cleaned_data["monto"]:
            raise ValidationError("Revisá el monto que te llegó.")
        aviso = transferencias.confirmar(aviso, form.cleaned_data["monto"])
        return f"Registramos {cobranza.pesos(aviso.monto)} de {aviso.paciente.nombres}."


class TransferenciaDescartarView(_ResolverView):
    def resolver(self, request, aviso):
        transferencias.descartar(aviso)
        return "Aviso descartado. No se registró ningún pago."
