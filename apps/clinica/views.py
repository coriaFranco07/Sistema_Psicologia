from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.db.models import Count, Max
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views import View

from apps.agenda.models import Turno
from apps.agenda.services import vinculo_activo
from apps.usuario.invitaciones import PsicologoActivoRequiredMixin
from apps.usuario.models import Paciente, Psicologo, PsicologoPaciente
from apps.usuario.views import PacienteRequiredMixin

from . import consentimiento, pdfs, services
from .crypto import TextoIlegible
from .forms import (
    ConsentimientoForm,
    EvaluacionForm,
    FichaClinicaForm,
    NotaCorreccionForm,
    NotaForm,
    PedirEvaluacionForm,
    ahora_local,
)
from .models import AccesoHistoria, Consentimiento, Evaluacion, HistoriaClinica, NotaSesion, SolicitudCopia


class ClinicaMixin:
    """Nada clinico queda en la cache del navegador y, si la clave de cifrado no
    es la correcta, se avisa en vez de mostrar una historia vacia."""

    def dispatch(self, request, *args, **kwargs):
        try:
            response = super().dispatch(request, *args, **kwargs)
        except TextoIlegible:
            return render(request, "clinica/ilegible.html", status=500)
        response.headers.setdefault("Cache-Control", "private, no-store")
        return response


# =========================================================================
# Psicologo
# =========================================================================

class PsicologoClinicaMixin(ClinicaMixin, PsicologoActivoRequiredMixin):
    def get_historia(self, paciente_pk):
        paciente = get_object_or_404(Paciente, pk=paciente_pk)
        historia = services.historia_para(self.get_psicologo(), paciente)
        if historia is None:
            raise Http404
        return historia


class InicioView(PsicologoClinicaMixin, View):
    def get(self, request):
        psicologo = self.get_psicologo()
        vinculados = {
            v.id_paciente_id: v.id_paciente
            for v in PsicologoPaciente.objects.select_related("id_paciente").filter(
                id_psicologo=psicologo, id_estado__dsc_estado__iexact="ACTIVO", id_estado__flg_activo=True
            )
        }
        # defer: para el listado no hace falta descifrar nada.
        historias = (
            HistoriaClinica.objects.defer(*HistoriaClinica.CAMPOS)
            .select_related("paciente")
            .filter(psicologo=psicologo)
            .annotate(total_notas=Count("notas"), ultima=Max("notas__fecha"))
        )
        filas = {
            h.paciente_id: {"paciente": h.paciente, "historia": h, "activo": h.paciente_id in vinculados}
            for h in historias
        }
        for pk, paciente in vinculados.items():
            filas.setdefault(pk, {"paciente": paciente, "historia": None, "activo": True})
        buscado = request.GET.get("q", "").strip()
        lista = sorted(filas.values(), key=lambda f: (not f["activo"], f["paciente"].nombres.lower()))
        if buscado:
            lista = [f for f in lista if buscado.lower() in f["paciente"].nombres.lower() or buscado in str(f["paciente"].dni_contacto or "")]
        contexto = {"filas": lista, "q": buscado, **services.pendientes_del_psicologo(psicologo)}
        return render(request, "clinica/inicio.html", contexto)


class HistoriaView(PsicologoClinicaMixin, View):
    def get(self, request, paciente_pk):
        historia = self.get_historia(paciente_pk)
        psicologo, paciente = historia.psicologo, historia.paciente
        services.registrar_acceso(historia, request.user, AccesoHistoria.VER)
        return render(
            request,
            "clinica/historia.html",
            {
                "historia": historia,
                "paciente": paciente,
                "vinculo": vinculo_activo(psicologo, paciente),
                "notas": historia.notas.prefetch_related("versiones"),
                "sin_nota": services.sesiones_sin_nota(psicologo, paciente),
                "consentimiento": Consentimiento.vigente(psicologo, paciente),
                "evaluaciones": Evaluacion.objects.filter(psicologo=psicologo, paciente=paciente),
                "evaluacion_form": PedirEvaluacionForm(),
                "copia_pendiente": historia.solicitudes_copia.filter(entregada_en__isnull=True).first(),
            },
        )


class FichaView(PsicologoClinicaMixin, View):
    def _render(self, request, historia, form):
        return render(
            request,
            "clinica/ficha_form.html",
            {
                "historia": historia,
                "paciente": historia.paciente,
                "form": form,
                "versiones": services.con_autor(historia, historia.versiones.select_related("autor")),
            },
        )

    def get(self, request, paciente_pk):
        historia = self.get_historia(paciente_pk)
        services.registrar_acceso(historia, request.user, AccesoHistoria.VER)
        return self._render(request, historia, FichaClinicaForm(instance=historia))

    def post(self, request, paciente_pk):
        historia = self.get_historia(paciente_pk)
        form = FichaClinicaForm(request.POST, instance=historia)
        if not form.is_valid():
            return self._render(request, historia, form)
        if services.guardar_ficha(historia, form.cleaned_data, request.user):
            messages.success(request, "Ficha clínica guardada.")
        else:
            messages.info(request, "No había cambios para guardar.")
        return redirect("clinica:historia", paciente_pk=paciente_pk)


class NotaNuevaView(PsicologoClinicaMixin, View):
    def _turno(self, request, historia):
        """Turno elegido (?turno=) si es de este paciente y todavia no tiene nota."""
        pk = request.GET.get("turno", "")
        if not pk.isdigit():
            return None
        return Turno.objects.filter(
            pk=int(pk), psicologo=historia.psicologo, paciente=historia.paciente, nota_clinica__isnull=True
        ).exclude(estado=Turno.ESTADO_CANCELADO).first()

    def _form(self, turno, data=None):
        if not turno:
            return NotaForm(data, initial={"fecha": ahora_local()})
        form = NotaForm(data, initial={"fecha": timezone.localtime(turno.inicio), "modalidad": turno.modalidad})
        # La fecha y la modalidad son las del turno: no se cambian desde la nota.
        form.fields["fecha"].disabled = form.fields["modalidad"].disabled = True
        return form

    def _render(self, request, historia, form, turno):
        return render(
            request,
            "clinica/nota_form.html",
            {"historia": historia, "paciente": historia.paciente, "form": form, "turno": turno},
        )

    def get(self, request, paciente_pk):
        historia = self.get_historia(paciente_pk)
        turno = self._turno(request, historia)
        return self._render(request, historia, self._form(turno), turno)

    def post(self, request, paciente_pk):
        historia = self.get_historia(paciente_pk)
        turno = self._turno(request, historia)
        form = self._form(turno, request.POST)
        if form.is_valid():
            try:
                services.crear_nota(historia, usuario=request.user, turno=turno, **form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, "Nota guardada.")
                if request.GET.get("volver") in ("agenda", "historial"):
                    return redirect(f'agenda:{request.GET["volver"]}')
                return redirect("clinica:historia", paciente_pk=paciente_pk)
        return self._render(request, historia, form, turno)


class NotaCorregirView(PsicologoClinicaMixin, View):
    def _nota(self, pk):
        return get_object_or_404(
            NotaSesion.objects.select_related("historia__paciente"), pk=pk, historia__psicologo=self.get_psicologo()
        )

    def _render(self, request, nota, form):
        return render(
            request,
            "clinica/nota_corregir.html",
            {
                "nota": nota,
                "paciente": nota.historia.paciente,
                "form": form,
                "versiones": services.con_autor(nota.historia, nota.versiones.select_related("autor")),
            },
        )

    def get(self, request, pk):
        nota = self._nota(pk)
        services.registrar_acceso(nota.historia, request.user, AccesoHistoria.VER)
        return self._render(request, nota, NotaCorreccionForm(initial={"texto": nota.actual.texto}))

    def post(self, request, pk):
        nota = self._nota(pk)
        form = NotaCorreccionForm(request.POST)
        if form.is_valid():
            try:
                services.corregir_nota(nota, usuario=request.user, **form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, "Nota corregida. La versión anterior quedó guardada.")
                return redirect("clinica:historia", paciente_pk=nota.historia.paciente_id)
        return self._render(request, nota, form)


class AltaView(PsicologoClinicaMixin, View):
    def post(self, request, paciente_pk):
        historia = self.get_historia(paciente_pk)
        historia.alta_en = None if historia.alta_en else timezone.now()
        historia.save(update_fields=["alta_en"])
        services.registrar_acceso(historia, request.user, AccesoHistoria.EDITAR)
        messages.success(request, "Alta registrada." if historia.alta_en else "El tratamiento quedó abierto de nuevo.")
        if historia.alta_en:
            pendientes = Turno.objects.filter(
                psicologo=historia.psicologo, paciente=historia.paciente,
                estado__in=Turno.ESTADOS_ACTIVOS, inicio__gt=timezone.now(),
            ).count()
            if pendientes:
                messages.warning(request, f"Todavía tiene turnos agendados: {pendientes}. Cancelalos desde la agenda si no van.")
        return redirect("clinica:historia", paciente_pk=paciente_pk)


class AccesosView(PsicologoClinicaMixin, View):
    def get(self, request, paciente_pk):
        historia = self.get_historia(paciente_pk)
        return render(
            request,
            "clinica/accesos.html",
            {
                "historia": historia,
                "paciente": historia.paciente,
                "accesos": services.con_autor(historia, historia.accesos.select_related("autor")[:200]),
            },
        )


def _pdf_de_historia(historia):
    return pdfs.historia_pdf(
        HistoriaClinica.objects.select_related("psicologo__matricula_provincia", "paciente")
        .prefetch_related("notas__versiones")
        .get(pk=historia.pk),
        consentimiento=Consentimiento.vigente(historia.psicologo, historia.paciente),
        evaluaciones=Evaluacion.objects.filter(psicologo=historia.psicologo, paciente=historia.paciente),
    ).respuesta(f"historia-clinica-{historia.paciente.nombres}")


class HistoriaPdfView(PsicologoClinicaMixin, View):
    def get(self, request, paciente_pk):
        historia = self.get_historia(paciente_pk)
        services.registrar_acceso(historia, request.user, AccesoHistoria.DESCARGAR)
        return _pdf_de_historia(historia)


class CopiaEntregarView(PsicologoClinicaMixin, View):
    def post(self, request, pk):
        solicitud = get_object_or_404(
            SolicitudCopia.objects.select_related("historia__paciente", "historia__psicologo"),
            pk=pk,
            historia__psicologo=self.get_psicologo(),
        )
        services.entregar_copia(solicitud, request.user)
        messages.success(request, "Copia entregada. El paciente ya la puede descargar.")
        return redirect("clinica:historia", paciente_pk=solicitud.historia.paciente_id)


class EvaluacionPedirView(PsicologoClinicaMixin, View):
    def post(self, request, paciente_pk):
        historia = self.get_historia(paciente_pk)
        form = PedirEvaluacionForm(request.POST)
        try:
            if not form.is_valid():
                raise ValidationError("Elegí un cuestionario.")
            services.pedir_evaluacion(historia.psicologo, historia.paciente, form.cleaned_data["tipo"])
            messages.success(request, "Cuestionario enviado. Te avisamos cuando lo responda.")
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        return redirect("clinica:historia", paciente_pk=paciente_pk)


class _EvaluacionPsicologoView(PsicologoClinicaMixin, View):
    def get_evaluacion(self, pk):
        return get_object_or_404(
            Evaluacion.objects.select_related("paciente", "psicologo"),
            pk=pk,
            psicologo=self.get_psicologo(),
            completada_en__isnull=False,
        )


class EvaluacionDetalleView(_EvaluacionPsicologoView):
    def get(self, request, pk):
        evaluacion = self.get_evaluacion(pk)
        if evaluacion.vista_en is None:
            evaluacion.vista_en = timezone.now()
            evaluacion.save(update_fields=["vista_en"])
        anteriores = Evaluacion.objects.filter(
            psicologo=evaluacion.psicologo,
            paciente=evaluacion.paciente,
            tipo=evaluacion.tipo,
            completada_en__lt=evaluacion.completada_en,
        ).order_by("-completada_en")[:6]
        return render(request, "clinica/evaluacion_detalle.html", {"evaluacion": evaluacion, "anteriores": anteriores})


class EvaluacionPdfView(_EvaluacionPsicologoView):
    def get(self, request, pk):
        evaluacion = self.get_evaluacion(pk)
        return pdfs.evaluacion_pdf(evaluacion).respuesta(
            f"{evaluacion.cuestionario.nombre}-{evaluacion.paciente.nombres}"
        )


# =========================================================================
# Paciente
# =========================================================================

class PacienteClinicaMixin(ClinicaMixin, PacienteRequiredMixin):
    def get_paciente(self):
        paciente = self.get_logged_paciente()
        if paciente is None:
            raise Http404
        return paciente


class MiSaludView(PacienteClinicaMixin, View):
    def get(self, request):
        paciente = self.get_paciente()
        vinculos = list(
            PsicologoPaciente.objects.select_related("id_psicologo").filter(
                id_paciente=paciente, id_estado__dsc_estado__iexact="ACTIVO", id_estado__flg_activo=True
            )
        )
        psicologos = {v.id_psicologo_id: v.id_psicologo for v in vinculos}
        historias = {
            h.psicologo_id: h
            for h in HistoriaClinica.objects.defer(*HistoriaClinica.CAMPOS)
            .select_related("psicologo")
            .filter(paciente=paciente)
        }
        psicologos.update({pk: h.psicologo for pk, h in historias.items()})
        activos = {v.id_psicologo_id for v in vinculos}
        profesionales = []
        for pk, psicologo in psicologos.items():
            historia = historias.get(pk)
            solicitudes = list(historia.solicitudes_copia.all()[:1]) if historia else []
            profesionales.append(
                {
                    "psicologo": psicologo,
                    "activo": pk in activos,
                    "consentimiento": Consentimiento.vigente(psicologo, paciente),
                    "historia": historia,
                    "copia": solicitudes[0] if solicitudes else None,
                }
            )
        evaluaciones = Evaluacion.objects.select_related("psicologo").filter(paciente=paciente)
        return render(
            request,
            "clinica/mi_salud.html",
            {
                "paciente": paciente,
                "profesionales": profesionales,
                "por_responder": evaluaciones.filter(completada_en__isnull=True),
                "respondidas": evaluaciones.filter(completada_en__isnull=False)[:10],
            },
        )


class ConsentimientoView(PacienteClinicaMixin, View):
    def _datos(self, psicologo_pk):
        paciente = self.get_paciente()
        psicologo = get_object_or_404(Psicologo, pk=psicologo_pk)
        if vinculo_activo(psicologo, paciente) is None:
            raise Http404
        return paciente, psicologo

    def _render(self, request, psicologo, form):
        bloques = [b.partition("\n")[::2] for b in consentimiento.texto_para(psicologo).split("\n\n")]
        return render(
            request,
            "clinica/consentimiento.html",
            {"psicologo": psicologo, "paciente": form.paciente, "bloques": bloques, "form": form},
        )

    def get(self, request, psicologo_pk):
        paciente, psicologo = self._datos(psicologo_pk)
        if Consentimiento.vigente(psicologo, paciente):
            return redirect("clinica:mi_salud")
        return self._render(request, psicologo, ConsentimientoForm(paciente=paciente))

    def post(self, request, psicologo_pk):
        paciente, psicologo = self._datos(psicologo_pk)
        form = ConsentimientoForm(request.POST, paciente=paciente)
        if form.is_valid():
            try:
                services.aceptar_consentimiento(
                    psicologo,
                    paciente,
                    nombre=form.cleaned_data["firmante_nombre"],
                    dni=form.cleaned_data["firmante_dni"],
                    relacion=form.cleaned_data["responsable_relacion"],
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, "Consentimiento aceptado. Podés descargarlo cuando quieras.")
                return redirect("clinica:mi_salud")
        return self._render(request, psicologo, form)


class ConsentimientoRevocarView(PacienteClinicaMixin, View):
    def post(self, request, pk):
        registro = get_object_or_404(
            Consentimiento.objects.select_related("psicologo"),
            pk=pk,
            paciente=self.get_paciente(),
            revocado_en__isnull=True,
        )
        services.revocar_consentimiento(registro)
        messages.success(request, "Revocaste el consentimiento. Le avisamos a tu psicólogo.")
        return redirect("clinica:mi_salud")


class ConsentimientoPdfView(ClinicaMixin, LoginRequiredMixin, View):
    """Lo descargan el paciente y el psicologo de ese consentimiento."""

    def get(self, request, pk):
        username = str(request.user.username)
        registro = get_object_or_404(
            Consentimiento.objects.select_related("psicologo", "paciente"), pk=pk
        )
        if not username.isdigit() or int(username) not in (registro.psicologo.dni, registro.paciente.dni):
            raise Http404
        return pdfs.consentimiento_pdf(registro).respuesta(f"consentimiento-{registro.paciente.nombres}")


class CopiaPedirView(PacienteClinicaMixin, View):
    def post(self, request, psicologo_pk):
        historia = get_object_or_404(HistoriaClinica, psicologo_id=psicologo_pk, paciente=self.get_paciente())
        try:
            services.pedir_copia(historia, historia.paciente)
            messages.success(request, "Pedido enviado. Tu psicólogo tiene 48 horas para entregarte la copia.")
        except ValidationError as exc:
            messages.info(request, " ".join(exc.messages))
        return redirect("clinica:mi_salud")


class CopiaPdfView(PacienteClinicaMixin, View):
    def get(self, request, pk):
        solicitud = get_object_or_404(
            SolicitudCopia, pk=pk, historia__paciente=self.get_paciente(), entregada_en__isnull=False
        )
        services.registrar_acceso(solicitud.historia, request.user, AccesoHistoria.DESCARGAR)
        return _pdf_de_historia(solicitud.historia)


class EvaluacionResponderView(PacienteClinicaMixin, View):
    def _evaluacion(self, pk):
        return get_object_or_404(
            Evaluacion.objects.select_related("psicologo"), pk=pk, paciente=self.get_paciente()
        )

    def _render(self, request, evaluacion, form):
        return render(request, "clinica/evaluacion_responder.html", {"evaluacion": evaluacion, "form": form})

    def get(self, request, pk):
        evaluacion = self._evaluacion(pk)
        if evaluacion.completada_en:
            return redirect("clinica:mi_salud")
        return self._render(request, evaluacion, EvaluacionForm(cuestionario=evaluacion.cuestionario))

    def post(self, request, pk):
        evaluacion = self._evaluacion(pk)
        form = EvaluacionForm(request.POST, cuestionario=evaluacion.cuestionario)
        if not form.is_valid():
            return self._render(request, evaluacion, form)
        try:
            evaluacion = services.responder_evaluacion(evaluacion, form.respuestas)
        except ValidationError as exc:
            messages.info(request, " ".join(exc.messages))
            return redirect("clinica:mi_salud")
        if evaluacion.alerta:
            return render(request, "clinica/evaluacion_apoyo.html", {"evaluacion": evaluacion})
        messages.success(request, "¡Gracias! Tu psicólogo ya puede ver tus respuestas.")
        return redirect("clinica:mi_salud")
