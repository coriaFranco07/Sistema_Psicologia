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
from apps.usuario.models import Grupo, Paciente, Psicologo, PsicologoPaciente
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
from .models import (
    AccesoHistoria,
    AutorizacionCopia,
    Consentimiento,
    Evaluacion,
    HistoriaClinica,
    NotaSesion,
    SolicitudCopia,
)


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
    def get_historia(self, paciente_pk=None, grupo_pk=None):
        """La de un paciente o, en las rutas "conjunta/", la de una pareja o familia."""
        psicologo = self.get_psicologo()
        if grupo_pk is not None:
            de_quien = {"grupo": get_object_or_404(Grupo, pk=grupo_pk, psicologo=psicologo)}
        else:
            de_quien = {"paciente": get_object_or_404(Paciente, pk=paciente_pk)}
        historia = services.historia_para(psicologo, **de_quien)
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
            .select_related("paciente", "grupo")
            .filter(psicologo=psicologo)
            .annotate(total_notas=Count("notas"), ultima=Max("notas__fecha"))
        )
        filas = {
            h.paciente_id: {"paciente": h.paciente, "historia": h, "activo": h.paciente_id in vinculados}
            for h in historias
            if h.paciente_id
        }
        conjuntas = {h.grupo_id: h for h in historias if h.grupo_id}
        for pk, paciente in vinculados.items():
            filas.setdefault(pk, {"paciente": paciente, "historia": None, "activo": True})
        buscado = request.GET.get("q", "").strip()
        lista = sorted(filas.values(), key=lambda f: (not f["activo"], f["paciente"].nombres.lower()))
        if buscado:
            lista = [f for f in lista if buscado.lower() in f["paciente"].nombres.lower() or buscado in str(f["paciente"].dni_contacto or "")]
        juntos = [
            {"grupo": grupo, "historia": conjuntas.get(grupo.pk)}
            for grupo in Grupo.objects.filter(psicologo=psicologo).prefetch_related("miembros__paciente")
            if (grupo.activo or grupo.pk in conjuntas)
            and buscado.lower() in f"{grupo.nombre} {grupo.quienes}".lower()
        ]
        contexto = {"filas": lista, "juntos": juntos, "q": buscado, **services.pendientes_del_psicologo(psicologo)}
        return render(request, "clinica/inicio.html", contexto)


class HistoriaView(PsicologoClinicaMixin, View):
    def get(self, request, **de_quien):
        historia = self.get_historia(**de_quien)
        psicologo, paciente, grupo = historia.psicologo, historia.paciente, historia.grupo
        services.registrar_acceso(historia, request.user, AccesoHistoria.VER)
        comunes = {
            "historia": historia,
            "notas": historia.notas.prefetch_related("versiones"),
            "sin_nota": services.sesiones_sin_nota(psicologo, historia),
        }
        if grupo is not None:
            actuales = grupo.personas
            return render(
                request,
                "clinica/historia_conjunta.html",
                {
                    **comunes,
                    "grupo": grupo,
                    "personas": [
                        {
                            "paciente": p,
                            "consentimiento": Consentimiento.vigente(psicologo, p, grupo),
                            "participa": grupo.activo and p in actuales,
                        }
                        for p in historia.personas
                    ],
                    "copias": historia.solicitudes_copia.filter(entregada_en__isnull=True).select_related("pedida_por"),
                },
            )
        return render(
            request,
            "clinica/historia.html",
            {
                **comunes,
                "paciente": paciente,
                "vinculo": vinculo_activo(psicologo, paciente),
                "grupos": Grupo.objects.filter(
                    pk__in=paciente.grupos.filter(grupo__psicologo=psicologo).values("grupo")
                ).prefetch_related("miembros__paciente"),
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
                "form": form,
                "versiones": services.con_autor(historia, historia.versiones.select_related("autor")),
            },
        )

    def get(self, request, **de_quien):
        historia = self.get_historia(**de_quien)
        services.registrar_acceso(historia, request.user, AccesoHistoria.VER)
        return self._render(request, historia, FichaClinicaForm(instance=historia))

    def post(self, request, **de_quien):
        historia = self.get_historia(**de_quien)
        form = FichaClinicaForm(request.POST, instance=historia)
        if not form.is_valid():
            return self._render(request, historia, form)
        if services.guardar_ficha(historia, form.cleaned_data, request.user):
            messages.success(request, "Ficha clínica guardada.")
        else:
            messages.info(request, "No había cambios para guardar.")
        return redirect(historia.url())


class NotaNuevaView(PsicologoClinicaMixin, View):
    def _turno(self, request, historia):
        """Turno elegido (?turno=) si es de esta historia y todavia no tiene nota."""
        pk = request.GET.get("turno", "")
        if not pk.isdigit():
            return None
        return Turno.objects.filter(
            pk=int(pk), psicologo=historia.psicologo, paciente=historia.paciente, grupo=historia.grupo,
            nota_clinica__isnull=True,
        ).exclude(estado=Turno.ESTADO_CANCELADO).first()

    def _conjunta(self, request, historia):
        """?conjunta=: la sesion de pareja o familia sobre la que se anota algo privado de uno."""
        pk = request.GET.get("conjunta", "")
        if not pk.isdigit() or historia.grupo_id:
            return None
        return Turno.objects.filter(
            pk=int(pk), psicologo=historia.psicologo, participantes__paciente=historia.paciente
        ).first()

    def _form(self, turno, data=None, conjunta=None):
        if not turno:
            inicial = {"fecha": ahora_local()}
            if conjunta:
                inicial = {"fecha": timezone.localtime(conjunta.inicio), "modalidad": conjunta.modalidad}
            return NotaForm(data, initial=inicial)
        form = NotaForm(data, initial={"fecha": timezone.localtime(turno.inicio), "modalidad": turno.modalidad})
        # La fecha y la modalidad son las del turno: no se cambian desde la nota.
        form.fields["fecha"].disabled = form.fields["modalidad"].disabled = True
        return form

    def _render(self, request, historia, form, turno):
        return render(
            request,
            "clinica/nota_form.html",
            {
                "historia": historia,
                "form": form,
                "turno": turno,
                "volver": request.GET.get("volver", ""),
                "comparte": bool(historia.paciente_id)
                and historia.paciente.grupos.filter(grupo__psicologo=historia.psicologo).exists(),
            },
        )

    def get(self, request, **de_quien):
        historia = self.get_historia(**de_quien)
        turno = self._turno(request, historia)
        form = self._form(turno, conjunta=self._conjunta(request, historia))
        return self._render(request, historia, form, turno)

    def post(self, request, **de_quien):
        historia = self.get_historia(**de_quien)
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
                return redirect(historia.url())
        return self._render(request, historia, form, turno)


class NotaCorregirView(PsicologoClinicaMixin, View):
    def _nota(self, pk):
        return get_object_or_404(
            NotaSesion.objects.select_related("historia__paciente", "historia__grupo"), pk=pk, historia__psicologo=self.get_psicologo()
        )

    def _render(self, request, nota, form):
        return render(
            request,
            "clinica/nota_corregir.html",
            {
                "nota": nota,
                "historia": nota.historia,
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
                return redirect(nota.historia.url())
        return self._render(request, nota, form)


class AltaView(PsicologoClinicaMixin, View):
    def post(self, request, **de_quien):
        historia = self.get_historia(**de_quien)
        historia.alta_en = None if historia.alta_en else timezone.now()
        historia.save(update_fields=["alta_en"])
        services.registrar_acceso(historia, request.user, AccesoHistoria.EDITAR)
        messages.success(request, "Alta registrada." if historia.alta_en else "El tratamiento quedó abierto de nuevo.")
        if historia.alta_en:
            pendientes = Turno.objects.filter(
                psicologo=historia.psicologo, paciente=historia.paciente, grupo=historia.grupo,
                estado__in=Turno.ESTADOS_ACTIVOS, inicio__gt=timezone.now(),
            ).count()
            if pendientes:
                messages.warning(request, f"Todavía hay turnos agendados: {pendientes}. Cancelalos desde la agenda si no van.")
        return redirect(historia.url())


class AccesosView(PsicologoClinicaMixin, View):
    def get(self, request, **de_quien):
        historia = self.get_historia(**de_quien)
        return render(
            request,
            "clinica/accesos.html",
            {
                "historia": historia,
                "accesos": services.con_autor(historia, historia.accesos.select_related("autor")[:200]),
            },
        )


def _pdf_de_historia(historia):
    historia = (
        HistoriaClinica.objects.select_related("psicologo__matricula_provincia", "paciente", "grupo")
        .prefetch_related("notas__versiones")
        .get(pk=historia.pk)
    )
    if historia.grupo_id:
        return pdfs.historia_conjunta_pdf(historia).respuesta("historia-clinica-conjunta")
    return pdfs.historia_pdf(
        historia,
        consentimiento=Consentimiento.vigente(historia.psicologo, historia.paciente),
        evaluaciones=Evaluacion.objects.filter(psicologo=historia.psicologo, paciente=historia.paciente),
    ).respuesta(f"historia-clinica-{historia.paciente.nombres}")


class HistoriaPdfView(PsicologoClinicaMixin, View):
    def get(self, request, **de_quien):
        historia = self.get_historia(**de_quien)
        services.registrar_acceso(historia, request.user, AccesoHistoria.DESCARGAR)
        return _pdf_de_historia(historia)


class _CopiaPsicologoView(PsicologoClinicaMixin, View):
    def post(self, request, pk, **kwargs):
        solicitud = get_object_or_404(
            SolicitudCopia.objects.select_related("historia__paciente", "historia__grupo", "historia__psicologo", "pedida_por"),
            pk=pk,
            historia__psicologo=self.get_psicologo(),
        )
        try:
            messages.success(request, self.hacer(solicitud, **kwargs))
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        return redirect(solicitud.historia.url())


class CopiaEntregarView(_CopiaPsicologoView):
    def hacer(self, solicitud):
        services.entregar_copia(solicitud, self.request.user)
        return "Copia entregada. El paciente ya la puede descargar."


class CopiaAutorizadaPorEscritoView(_CopiaPsicologoView):
    """Para quien no tiene cuenta: el psicologo anota que lo autorizo por escrito."""

    def hacer(self, solicitud, paciente_pk):
        paciente = get_object_or_404(Paciente, pk=paciente_pk)
        if not paciente.sin_cuenta:
            raise ValidationError("Lo tiene que autorizar desde su cuenta, en Mi salud.")
        services.autorizar_copia(solicitud, paciente, por=AutorizacionCopia.PSICOLOGO)
        return "Autorización anotada."


class ConsentimientoPapelView(PsicologoClinicaMixin, View):
    """El consentimiento conjunto sin firmar, para quien no tiene cuenta."""

    def get(self, request, grupo_pk, paciente_pk):
        grupo = get_object_or_404(Grupo, pk=grupo_pk, psicologo=self.get_psicologo())
        paciente = get_object_or_404(Paciente, pk=paciente_pk, grupos__grupo=grupo, grupos__hasta__isnull=True)
        texto = consentimiento.texto_para(grupo.psicologo, grupo)
        return pdfs.consentimiento_papel_pdf(texto, paciente).respuesta(f"consentimiento-{paciente.nombres}")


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
    def _conjuntas(self, paciente):
        """Las parejas y familias en las que participa o participo, con lo suyo y nada mas."""
        lista = []
        propias = paciente.grupos.values("grupo")
        for grupo in Grupo.objects.select_related("psicologo").prefetch_related("miembros__paciente").filter(pk__in=propias):
            historia = HistoriaClinica.objects.defer(*HistoriaClinica.CAMPOS).filter(grupo=grupo).first()
            copias = historia.solicitudes_copia.select_related("pedida_por") if historia else SolicitudCopia.objects.none()
            lista.append(
                {
                    "grupo": grupo,
                    "activo": any(m.paciente_id == paciente.pk and m.hasta is None for m in grupo.miembros.all()),
                    "consentimiento": Consentimiento.vigente(grupo.psicologo, paciente, grupo),
                    "historia": historia,
                    "copia": copias.filter(pedida_por=paciente).first(),
                    "por_autorizar": [
                        c for c in copias.filter(entregada_en__isnull=True) if paciente in c.faltan_autorizar
                    ],
                }
            )
        return lista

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
                "conjuntas": self._conjuntas(paciente),
                "por_responder": evaluaciones.filter(completada_en__isnull=True),
                "respondidas": evaluaciones.filter(completada_en__isnull=False)[:10],
            },
        )


class ConsentimientoView(PacienteClinicaMixin, View):
    """El individual o, en la ruta "consentimiento/conjunto/", el de una pareja o familia."""

    def _datos(self, psicologo_pk=None, grupo_pk=None):
        paciente = self.get_paciente()
        self.grupo = None
        if grupo_pk is not None:
            self.grupo = get_object_or_404(
                Grupo.objects.select_related("psicologo"), pk=grupo_pk, cerrado_en__isnull=True,
                pk__in=paciente.grupos.filter(hasta__isnull=True).values("grupo"),
            )
            return paciente, self.grupo.psicologo
        psicologo = get_object_or_404(Psicologo, pk=psicologo_pk)
        if vinculo_activo(psicologo, paciente) is None:
            raise Http404
        return paciente, psicologo

    def _render(self, request, psicologo, form):
        bloques = [b.partition("\n")[::2] for b in consentimiento.texto_para(psicologo, self.grupo).split("\n\n")]
        return render(
            request,
            "clinica/consentimiento.html",
            {"psicologo": psicologo, "paciente": form.paciente, "bloques": bloques, "form": form, "grupo": self.grupo},
        )

    def get(self, request, **de_quien):
        paciente, psicologo = self._datos(**de_quien)
        if Consentimiento.vigente(psicologo, paciente, self.grupo):
            return redirect("clinica:mi_salud")
        return self._render(request, psicologo, ConsentimientoForm(paciente=paciente))

    def post(self, request, **de_quien):
        paciente, psicologo = self._datos(**de_quien)
        form = ConsentimientoForm(request.POST, paciente=paciente)
        if form.is_valid():
            try:
                services.aceptar_consentimiento(
                    psicologo,
                    paciente,
                    nombre=form.cleaned_data["firmante_nombre"],
                    dni=form.cleaned_data["firmante_dni"],
                    relacion=form.cleaned_data["responsable_relacion"],
                    grupo=self.grupo,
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
    def post(self, request, psicologo_pk=None, grupo_pk=None):
        paciente = self.get_paciente()
        if grupo_pk is not None:  # tambien si ya no participa
            historia = get_object_or_404(HistoriaClinica, grupo=grupo_pk, grupo__in=paciente.grupos.values("grupo"))
            aviso = "Pedido enviado. Te la entregan cuando autoricen todos los que participaron."
        else:
            historia = get_object_or_404(HistoriaClinica, psicologo_id=psicologo_pk, paciente=paciente)
            aviso = "Pedido enviado. Tu psicólogo tiene 48 horas para entregarte la copia."
        try:
            services.pedir_copia(historia, paciente)
            messages.success(request, aviso)
        except ValidationError as exc:
            messages.info(request, " ".join(exc.messages))
        return redirect("clinica:mi_salud")


class CopiaAutorizarView(PacienteClinicaMixin, View):
    def post(self, request, pk):
        paciente = self.get_paciente()
        solicitud = get_object_or_404(SolicitudCopia, pk=pk, historia__grupo__in=paciente.grupos.values("grupo"))
        try:
            services.autorizar_copia(solicitud, paciente)
            messages.success(request, "Autorizaste la entrega de la copia.")
        except ValidationError as exc:
            messages.info(request, " ".join(exc.messages))
        return redirect("clinica:mi_salud")


class CopiaPdfView(PacienteClinicaMixin, View):
    """Solo quien la pidio y despues de que se la entregaron."""

    def get(self, request, pk):
        solicitud = get_object_or_404(
            SolicitudCopia, pk=pk, pedida_por=self.get_paciente(), entregada_en__isnull=False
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
