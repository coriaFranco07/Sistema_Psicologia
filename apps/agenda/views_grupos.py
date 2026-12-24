"""Pantallas de parejas y familias (ver grupos.py)."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views import View

from apps.clinica.models import Consentimiento
from apps.usuario.invitaciones import PsicologoActivoRequiredMixin
from apps.usuario.models import Grupo

from . import ausencias, cobranza, grupos
from .forms import GrupoForm
from .models import ConfiguracionAgenda, Turno


def _futuros(psicologo):
    return Turno.objects.filter(
        psicologo=psicologo, grupo__isnull=False, estado__in=Turno.ESTADOS_ACTIVOS, inicio__gt=timezone.now()
    ).order_by("inicio")


class GruposView(PsicologoActivoRequiredMixin, View):
    def get(self, request):
        psicologo = self.get_psicologo()
        proximos, deudas = {}, {}
        for turno in _futuros(psicologo):
            proximos.setdefault(turno.grupo_id, turno.inicio)
        for cuenta in cobranza.cuentas_con_deuda(psicologo):
            if cuenta.es_parte:
                grupo = cuenta.turno.grupo_id
                deudas[grupo] = deudas.get(grupo, 0) + cuenta.total - cuenta.cobrado
        lista = list(grupos.de(psicologo))
        for grupo in lista:
            grupo.proxima, grupo.deuda = proximos.get(grupo.pk), deudas.get(grupo.pk)
        return render(
            request, "agenda/grupos.html",
            {"activos": [g for g in lista if g.activo], "cerrados": [g for g in lista if not g.activo]},
        )


class _GrupoView(PsicologoActivoRequiredMixin, View):
    def get_grupo(self, pk):
        return get_object_or_404(grupos.de(self.get_psicologo()).select_related("psicologo", "pagador"), pk=pk)


class GrupoView(_GrupoView):
    def get(self, request, pk):
        grupo = self.get_grupo(pk)
        config = ConfiguracionAgenda.para(grupo.psicologo)
        deudas = cobranza.deudas_del_grupo(grupo)
        personas = [
            {
                "paciente": paciente,
                "deuda": deudas.get(paciente.pk),
                "consentimiento": Consentimiento.vigente(grupo.psicologo, paciente, grupo),
                "aceptacion": ausencias.aceptacion(grupo.psicologo, paciente, config),
            }
            for paciente in grupo.personas
        ]
        actuales = {p.pk for p in grupo.personas}
        anteriores = {m.paciente_id: m.paciente for m in grupo.miembros.all() if m.paciente_id not in actuales}
        return render(
            request,
            "agenda/grupo.html",
            {
                "grupo": grupo,
                "personas": personas,
                "anteriores": [{"paciente": p, "deuda": deudas.get(p.pk)} for p in anteriores.values()],
                "tiene_historia": hasattr(grupo, "historia"),
                "cobra_ausencias": bool(config.ausencia_porcentaje),
                "proximos": _futuros(grupo.psicologo).filter(grupo=grupo)[:10],
            },
        )


class _GrupoFormView(_GrupoView):
    def _render(self, request, form):
        return render(request, "agenda/grupo_form.html", {"form": form, "grupo": form.instance})


class GrupoNuevoView(_GrupoFormView):
    def _form(self, datos=None):
        return GrupoForm(datos, instance=Grupo(psicologo=self.get_psicologo()))

    def get(self, request):
        return self._render(request, self._form())

    def post(self, request):
        form = self._form(request.POST)
        if form.is_valid():
            try:
                grupo = grupos.crear(form.save(commit=False), form.cleaned_data["integrantes"])
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, "Listo. Ya podés agendarles una sesión juntos.")
                return redirect("agenda:grupo", pk=grupo.pk)
        return self._render(request, form)


class GrupoEditarView(_GrupoFormView):
    def get(self, request, pk):
        return self._render(request, GrupoForm(instance=self.get_grupo(pk)))

    def post(self, request, pk):
        form = GrupoForm(request.POST, instance=self.get_grupo(pk))
        if form.is_valid():
            try:
                cambiados = grupos.guardar(form.save(commit=False))
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                aviso = f" Lo pasamos a {cambiados} turnos agendados." if cambiados else ""
                messages.success(request, f"Cambios guardados.{aviso}")
                return redirect("agenda:grupo", pk=pk)
        return self._render(request, form)


class _GrupoSalidaView(_GrupoView):
    def post(self, request, pk, **kwargs):
        grupo = self.get_grupo(pk)
        try:
            cancelados, pagados = self.hacer(grupo, **kwargs)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect("agenda:grupo", pk=pk)
        messages.success(request, "Listo. No se borró nada: la historia y los pagos quedan guardados.")
        if cancelados:
            messages.info(request, f"Turnos futuros cancelados: {cancelados}. Avisamos por mail.")
        if pagados:
            messages.warning(request, f"Turnos que ya estaban pagados: {pagados}. Acordate de devolver ese dinero.")
        return redirect("agenda:grupo", pk=pk)


class GrupoSacarView(_GrupoSalidaView):
    def hacer(self, grupo, paciente_pk):
        miembro = get_object_or_404(grupo.miembros.select_related("paciente"), paciente=paciente_pk, hasta__isnull=True)
        return grupos.sacar(grupo, miembro.paciente)


class GrupoCerrarView(_GrupoSalidaView):
    def hacer(self, grupo):
        if not grupo.activo:
            raise ValidationError("Ya no se atienden juntos.")
        return grupos.cerrar(grupo)
