from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import CharField, Prefetch, Q
from django.db.models.functions import Cast, Coalesce
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.encoding import force_str
from django.utils import timezone
from django.urls import reverse, reverse_lazy
from django.views import View
from django.views.generic import CreateView, DeleteView, DetailView, ListView, TemplateView, UpdateView
from apps.parametro.models import Estado, ObraSocial, Provincia, Rama
from apps.avisos.services import avisar_admins, avisar_persona
from apps.core.notifications import (
    send_patient_request_email,
    send_profile_approved_email,
    send_profile_rejected_email,
    send_profile_submission_email,
)
from apps.core.views import TableListSupportMixin, get_estado_activo, get_estado_inactivo
from apps.datos_personales.forms import DatosPersonalesForm
from apps.datos_personales.models import DatosPersonales
from principal.auth_utils import get_panel_role_for_user
from .notification_utils import (
    get_patient_answer_notifications_queryset,
    get_patient_notification_session_key,
    get_seen_patient_notification_ids,
)

from .forms import (
    DatosPersonalesSolicitudForm,
    ObservacionRechazoForm,
    PacienteContactoForm,
    PacienteForm,
    PacientePendienteForm,
    PsicologoAtencionForm,
    PacienteSobreMiForm,
    PsicologoForm,
    PsicologoIdiomaForm,
    PsicologoOficinaForm,
    PsicologoPacientePendienteForm,
    PsicologoPendienteForm,
    PsicologoRamaForm,
    PsicologoSobreMiForm,
)

from .models import (
    InvitacionPaciente,
    Paciente,
    PacientePendiente,
    Psicologo,
    PsicologoIdioma,
    PsicologoOficina,
    PsicologoPaciente,
    PsicologoPacientePendiente,
    PsicologoPendiente,
    PsicologoPendienteRama,
    PsicologoRama,
    sync_psicologo_paciente_activo,
)


def get_psicologo_ramas_prefetch():
    return Prefetch(
        "ramas",
        queryset=PsicologoRama.objects.select_related("id_rama", "id_estado").filter(
            id_estado__dsc_estado__iexact="ACTIVO",
            id_estado__flg_activo=True,
        ).order_by("id_psico_rama"),
        to_attr="ramas_activas",
    )


def get_psicologo_pendiente_ramas_prefetch():
    return Prefetch(
        "ramas_pendientes",
        queryset=PsicologoPendienteRama.objects.select_related("id_rama").order_by(
            "id_psico_pend_rama"
        ),
        to_attr="ramas_pendientes_prefetch",
    )


def get_logged_paciente_for_user(user):
    if not user or not user.is_authenticated:
        return None

    if not str(user.username).isdigit():
        return None

    return Paciente.objects.filter(dni=int(user.username)).first()


def get_psicologo_paciente_actual_prefetch(paciente):
    if paciente is None:
        return None

    return Prefetch(
        "psicologo_paciente_pendientes",
        queryset=PsicologoPacientePendiente.objects.select_related("id_estado")
        .filter(id_paciente=paciente)
        .order_by(
            "-fecha_hora",
            "-id_psicologo_paciente_pendiente",
        ),
        to_attr="solicitudes_paciente_actual",
    )


def get_psicologo_paciente_activo_prefetch(paciente):
    if paciente is None:
        return None

    return Prefetch(
        "psicologo_pacientes",
        queryset=PsicologoPaciente.objects.select_related("id_estado")
        .filter(
            id_paciente=paciente,
            id_estado__dsc_estado__iexact="ACTIVO",
            id_estado__flg_activo=True,
        )
        .order_by("-fecha_inicio", "-id_psicologo_paciente"),
        to_attr="relaciones_activas_paciente_actual",
    )


def resolve_psicologo_paciente_estado(relacion_activa=None, solicitud=None):
    if relacion_activa is not None:
        return PsicologoPacientePendiente.ESTADO_APROBADO

    if solicitud is None:
        return None

    if solicitud.estado == PsicologoPacientePendiente.ESTADO_PENDIENTE:
        return solicitud.estado

    return None


class PsicologoMiPerfilView(LoginRequiredMixin, View):
    def get(self, request, *args, **kwargs):
        username = str(request.user.username)
        psicologo = (
            Psicologo.objects.filter(dni=int(username)).first()
            if username.isdigit()
            else None
        )

        if psicologo is None:
            messages.error(
                request,
                "No se encontro un perfil de psicologo asociado a este usuario."
            )
            return redirect("panel_psicologo")

        return redirect(
            "usuario:psicologo_detail",
            pk=psicologo.pk
        )


class PacienteMiPerfilView(LoginRequiredMixin, View):
    def get(self, request, *args, **kwargs):
        username = str(request.user.username)
        paciente = (
            Paciente.objects.filter(dni=int(username)).first()
            if username.isdigit()
            else None
        )

        if paciente is None:
            messages.error(
                request,
                "No se encontro un perfil de paciente asociado a este usuario."
            )
            return redirect("panel_paciente")

        return redirect(
            "usuario:paciente_detail",
            pk=paciente.pk
        )


class PacienteRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    def test_func(self):
        return get_panel_role_for_user(self.request.user) == "paciente"

    def get_logged_paciente(self):
        return get_logged_paciente_for_user(self.request.user)


class PacienteNotificationsReadView(PacienteRequiredMixin, View):
    def post(self, request, *args, **kwargs):
        paciente = self.get_logged_paciente()
        if paciente is None:
            return JsonResponse({"ok": False}, status=400)

        notification_ids = list(
            get_patient_answer_notifications_queryset(paciente=paciente).values_list(
                "id_psicologo_paciente_pendiente",
                flat=True,
            )
        )
        seen_ids = get_seen_patient_notification_ids(request.session, paciente)
        seen_ids.update(notification_ids)
        request.session[get_patient_notification_session_key(paciente)] = sorted(seen_ids)
        request.session.modified = True

        return JsonResponse({"ok": True, "unread_count": 0})


class StaffRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    def test_func(self):
        user = self.request.user
        return user.is_staff or user.is_superuser


class PsicologoOwnerOrStaffMixin(LoginRequiredMixin, UserPassesTestMixin):
    psicologo_owner_field = "id_psicologo"

    def get_logged_psicologo(self):
        user = self.request.user

        if user.is_staff or user.is_superuser:
            return None

        if not str(user.username).isdigit():
            return None

        return Psicologo.objects.filter(
            dni=int(user.username)
        ).first()

    def user_is_staff(self):
        user = self.request.user
        return user.is_staff or user.is_superuser

    def test_func(self):
        if self.user_is_staff():
            return True
        psicologo = self.get_logged_psicologo()
        if psicologo is None:
            return False
        obj = getattr(self, "object", None)
        if obj is None:
            return True
        return getattr(obj, self.psicologo_owner_field + "_id") == psicologo.pk

    def get_owner_filtered_queryset(self, queryset):
        if self.user_is_staff():
            return queryset
        psicologo = self.get_logged_psicologo()
        if psicologo is None:
            return queryset.none()
        return queryset.filter(**{self.psicologo_owner_field: psicologo})

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        kwargs["psicologo"] = self.get_logged_psicologo()
        return kwargs


def _vinculo_activo_queryset():
    return PsicologoPaciente.objects.filter(
        id_estado__dsc_estado__iexact="ACTIVO",
        id_estado__flg_activo=True,
    )


def _user_is_staff(user):
    return bool(user.is_staff or user.is_superuser)


class _PerfilAccessBase(LoginRequiredMixin, UserPassesTestMixin):
    """Base para vistas que operan sobre un perfil concreto (pk en la URL).

    Los permisos nunca se resuelven solo con "estar logueado": cada subclase
    define quien puede acceder al perfil pedido. Staff siempre puede.
    """

    perfil_model = None

    def get_perfil_pk(self):
        return self.kwargs.get("pk")

    def user_is_perfil_owner(self):
        user = self.request.user
        username = str(user.username)
        if not username.isdigit():
            return False
        return self.perfil_model.objects.filter(
            pk=self.get_perfil_pk(), dni=int(username)
        ).exists()

    def has_extra_access(self):
        return False

    def test_func(self):
        if _user_is_staff(self.request.user):
            return True
        if self.get_perfil_pk() is None:
            return False
        return self.user_is_perfil_owner() or self.has_extra_access()


class PsicologoPerfilOwnerOrStaffMixin(_PerfilAccessBase):
    """Edicion de un psicologo: solo el propio psicologo o staff."""

    perfil_model = Psicologo


class PacientePerfilOwnerOrStaffMixin(_PerfilAccessBase):
    """Edicion de un paciente: solo el propio paciente o staff."""

    perfil_model = Paciente


class PsicologoDetailAccessMixin(_PerfilAccessBase):
    """Ficha de psicologo: staff, el propio psicologo, o un paciente.

    Un paciente solo ve psicologos ACTIVOS (el buscador ya los filtra asi) o
    aquellos con los que tiene un vinculo.
    """

    perfil_model = Psicologo

    def has_extra_access(self):
        paciente = get_logged_paciente_for_user(self.request.user)
        if paciente is None:
            return False
        pk = self.get_perfil_pk()
        if Psicologo.objects.filter(
            pk=pk,
            verificado=True,
            id_estado__dsc_estado__iexact="ACTIVO",
            id_estado__flg_activo=True,
        ).exists():
            return True
        return _vinculo_activo_queryset().filter(
            id_psicologo_id=pk, id_paciente=paciente
        ).exists()


class PacienteDetailAccessMixin(_PerfilAccessBase):
    """Ficha de paciente: staff, el propio paciente o un psicologo vinculado."""

    perfil_model = Paciente

    def has_extra_access(self):
        user = self.request.user
        username = str(user.username)
        if not username.isdigit():
            return False
        psicologo = Psicologo.objects.filter(dni=int(username)).first()
        if psicologo is None:
            return False
        return _vinculo_activo_queryset().filter(
            id_psicologo=psicologo, id_paciente_id=self.get_perfil_pk()
        ).exists()


class DashboardView(StaffRequiredMixin, TemplateView):
    template_name = "usuario/dashboard.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["total_psicologos"] = Psicologo.objects.count()
        context["total_psicologos_pendientes"] = PsicologoPendiente.objects.filter(
            id_estado__dsc_estado__iexact=PsicologoPendiente.ESTADO_PENDIENTE,
            id_estado__flg_activo=True,
        ).count()
        con_cuenta = Paciente.objects.filter(dni__isnull=False)
        context["total_pacientes"] = con_cuenta.count()
        context["ultimos_psicologos"] = Psicologo.objects.select_related(
            "id_estado"
        ).prefetch_related(
            get_psicologo_ramas_prefetch()
        ).order_by("-fch_creacion")[:5]
        context["ultimos_pacientes"] = con_cuenta.select_related(
            "id_estado", "id_ocupacion", "id_ciclo_vida"
        ).order_by("-fch_creacion")[:5]
        return context


class PsicologoPendienteListView(TableListSupportMixin, StaffRequiredMixin, ListView):
    model = PsicologoPendiente
    template_name = "psicologo/psicologo_pendiente.html"
    context_object_name = "solicitudes"
    paginate_by = 10
    export_filename = "solicitudes_psicologos"
    export_title = "Solicitudes de psicologos"

    def get_queryset(self):
        queryset = (
            PsicologoPendiente.objects.select_related(
                "id_estado",
                "id_sexo",
                "id_std_civil",
                "id_pais",
                "id_provincia",
                "id_localidad",
                "id_zona",
                "psicologo",
            )
            .prefetch_related(get_psicologo_pendiente_ramas_prefetch())
            .order_by("-fch_creacion")
        )

        estado = self.request.GET.get("estado", "").strip().upper()
        if estado in dict(PsicologoPendiente.ESTADOS):
            queryset = queryset.filter(
                id_estado__dsc_estado__iexact=estado,
                id_estado__flg_activo=True,
            )

        query = self.request.GET.get("q", "").strip()
        if not query:
            return queryset

        return queryset.annotate(
            dni_text=Cast("dni", output_field=CharField()),
            cuil_text=Cast("cuil", output_field=CharField()),
        ).filter(
            Q(nombres__icontains=query)
            | Q(email__icontains=query)
            | Q(dni_text__icontains=query)
            | Q(cuil_text__icontains=query)
            | Q(ramas_pendientes__id_rama__dsc_rama__icontains=query)
            | Q(id_estado__dsc_estado__icontains=query)
        ).distinct()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["query"] = self.request.GET.get("q", "").strip()
        context["estado"] = self.request.GET.get("estado", "").strip().upper()
        context["estados"] = PsicologoPendiente.ESTADOS
        context["total_resultados"] = self.object_list.count()
        return context

    def get_export_columns(self):
        return [
            ("Solicitante", lambda solicitud: solicitud.nombres),
            ("Email", lambda solicitud: solicitud.email),
            ("DNI", lambda solicitud: solicitud.dni),
            ("Ramas", lambda solicitud: solicitud.ramas_descripcion),
            ("Estado", lambda solicitud: solicitud.get_estado_display()),
            ("Fecha", lambda solicitud: timezone.localtime(solicitud.fch_creacion).strftime("%d/%m/%Y %H:%M")),
        ]


class PsicologoPendienteDetailView(StaffRequiredMixin, DetailView):
    model = PsicologoPendiente
    template_name = "psicologo/psicologo_pendiente_detail.html"
    context_object_name = "solicitud"

    def get_queryset(self):
        return PsicologoPendiente.objects.select_related(
            "id_estado",
            "id_sexo",
            "id_std_civil",
            "id_pais",
            "id_provincia",
            "id_localidad",
            "id_zona",
            "psicologo",
        ).prefetch_related(get_psicologo_pendiente_ramas_prefetch())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["mostrar_boton_observacion"] = bool(self.object.observacion_rechazo)
        context["fotos_identidad"] = [
            (self.object.dni_frente, "DNI, frente"),
            (self.object.dni_dorso, "DNI, dorso"),
            (self.object.foto_identidad, "Foto de identidad"),
        ]
        return context


class PsicologoListView(TableListSupportMixin, StaffRequiredMixin, ListView):
    model = Psicologo
    template_name = "psicologo/psicologo_list.html"
    context_object_name = "psicologos"
    paginate_by = 10
    export_filename = "psicologos"
    export_title = "Listado de psicologos"

    def get_queryset(self):
        queryset = (
            Psicologo.objects.select_related(
                "id_estado",
                "datos_personales",
                "datos_personales__id_sexo",
                "datos_personales__id_std_civil",
                "datos_personales__id_pais",
                "datos_personales__id_provincia",
                "datos_personales__id_localidad",
                "datos_personales__id_zona",
            ).prefetch_related(
                get_psicologo_ramas_prefetch()
            )
            .annotate(
                dni_text=Cast("dni", output_field=CharField()),
                cuil_text=Cast("cuil", output_field=CharField()),
            )
            .order_by("nombres", "dni")
        )

        query = self.request.GET.get("q", "").strip()
        if not query:
            return queryset

        filtros = (
            Q(nombres__icontains=query)
            | Q(email__icontains=query)
            | Q(dni_text__icontains=query)
            | Q(cuil_text__icontains=query)
            | Q(datos_personales__telefono__icontains=query)
            | Q(datos_personales__domicilio__icontains=query)
            | Q(id_estado__dsc_estado__icontains=query)
            | Q(ramas__id_rama__dsc_rama__icontains=query)
            | Q(datos_personales__id_sexo__dsc_tipo__icontains=query)
            | Q(datos_personales__id_std_civil__dsc_std_civil__icontains=query)
            | Q(datos_personales__id_pais__dsc_pais__icontains=query)
            | Q(datos_personales__id_provincia__dsc_provincia__icontains=query)
            | Q(datos_personales__id_localidad__dsc_localidad__icontains=query)
            | Q(datos_personales__id_zona__dsc_zona__icontains=query)
        )
        return queryset.filter(filtros).distinct()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["query"] = self.request.GET.get("q", "").strip()
        context["total_resultados"] = self.object_list.count()
        return context

    def get_export_columns(self):
        return [
            ("Perfil", lambda psicologo: psicologo.nombres),
            ("DNI", lambda psicologo: psicologo.dni),
            ("CUIL", lambda psicologo: psicologo.cuil or ""),
            ("Email", lambda psicologo: psicologo.email),
            (
                "Telefono",
                lambda psicologo: getattr(psicologo.datos_personales_rel, "telefono", ""),
            ),
            (
                "Fecha nacimiento",
                lambda psicologo: psicologo.fch_nacimiento.strftime("%d/%m/%Y") if psicologo.fch_nacimiento else "",
            ),
            (
                "Ubicacion",
                lambda psicologo: " - ".join(
                    filter(
                        None,
                        [
                            force_str(getattr(psicologo.datos_personales_rel, "id_pais", "")),
                            force_str(getattr(psicologo.datos_personales_rel, "id_provincia", "")),
                        ],
                    )
                ),
            ),
            ("Estado", lambda psicologo: psicologo.id_estado),
            ("Fecha alta", lambda psicologo: timezone.localtime(psicologo.fch_creacion).strftime("%d/%m/%Y %H:%M")),
        ]


class PsicologoDetailView(PsicologoDetailAccessMixin, DetailView):
    model = Psicologo
    template_name = "psicologo/psicologo_detail.html"
    context_object_name = "psicologo"

    def get_template_names(self):
        if get_panel_role_for_user(self.request.user) == "paciente":
            return ["psicologo/psicologo_detail.html"]

        return ["psicologo/psicologo_detail_admin.html"]

    def get_queryset(self):
        return Psicologo.objects.select_related(
            "id_estado",
            "datos_personales",
            "datos_personales__id_sexo",
            "datos_personales__id_std_civil",
            "datos_personales__id_pais",
            "datos_personales__id_provincia",
            "datos_personales__id_localidad",
            "datos_personales__id_zona",
        ).prefetch_related(
            get_psicologo_ramas_prefetch(),
            Prefetch(
                "oficinas",
                queryset=PsicologoOficina.objects.select_related(
                    "id_estado",
                    "id_provincia",
                    "id_localidad",
                ).filter(
                    id_estado__dsc_estado__iexact="ACTIVO",
                    id_estado__flg_activo=True,
                ),
                to_attr="oficinas_activas",
            ),
            Prefetch(
                "idiomas",
                queryset=PsicologoIdioma.objects.select_related("id_idioma", "id_estado").filter(
                    id_estado__dsc_estado__iexact="ACTIVO",
                    id_estado__flg_activo=True,
                ),
                to_attr="idiomas_activos",
            ),
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        ramas_activas = self.object.get_ramas_activas()
        oficinas_activas = getattr(self.object, "oficinas_activas", [])
        idiomas_activos = getattr(self.object, "idiomas_activos", [])
        context["ramas_activas"] = ramas_activas
        context["ramas_activas_texto"] = ", ".join(
            rama.id_rama.dsc_rama for rama in ramas_activas
        ) or "Sin ramas asignadas"
        context["idiomas_activos_texto"] = ", ".join(
            idioma.id_idioma.dsc_idioma for idioma in idiomas_activos
        ) or "No especificados"
        context["ubicaciones_presenciales"] = [
            f"{oficina.id_provincia}, {oficina.id_localidad}"
            for oficina in oficinas_activas
            if oficina.id_provincia and oficina.id_localidad
        ]
        context["datos_personales"] = self.object.datos_personales_rel
        context["solicitud_actual"] = None
        context["relacion_actual_activa"] = None
        context["estado_relacion_actual"] = None

        if get_panel_role_for_user(self.request.user) == "paciente":
            paciente = get_logged_paciente_for_user(self.request.user)
            if paciente is not None:
                context["relacion_actual_activa"] = (
                    PsicologoPaciente.objects.select_related("id_estado")
                    .filter(
                        id_psicologo=self.object,
                        id_paciente=paciente,
                        id_estado__dsc_estado__iexact="ACTIVO",
                        id_estado__flg_activo=True,
                    )
                    .order_by("-fecha_inicio", "-id_psicologo_paciente")
                    .first()
                )
                context["solicitud_actual"] = (
                    PsicologoPacientePendiente.objects.select_related("id_estado").filter(
                        id_psicologo=self.object,
                        id_paciente=paciente,
                    )
                    .order_by("-fecha_hora", "-id_psicologo_paciente_pendiente")
                    .first()
                )
                context["estado_relacion_actual"] = resolve_psicologo_paciente_estado(
                    relacion_activa=context["relacion_actual_activa"],
                    solicitud=context["solicitud_actual"],
                )

        return context


class PacienteListView(TableListSupportMixin, StaffRequiredMixin, ListView):
    model = Paciente
    template_name = "paciente/paciente_list.html"
    context_object_name = "pacientes"
    paginate_by = 10
    export_filename = "pacientes"
    export_title = "Listado de pacientes"

    def get_queryset(self):
        # Las fichas sin cuenta son de cada psicologo: no van al listado del administrador.
        queryset = (
            Paciente.objects.filter(dni__isnull=False)
            .select_related(
                "id_estado",
                "datos_personales",
                "id_ocupacion",
                "id_ciclo_vida",
                "id_grado_estudio",
            )
            .annotate(
                dni_text=Cast("dni", output_field=CharField()),
                cuil_text=Cast("cuil", output_field=CharField()),
            )
            .order_by("nombres", "dni")
        )

        query = self.request.GET.get("q", "").strip()
        if not query:
            return queryset

        filtros = (
            Q(nombres__icontains=query)
            | Q(email__icontains=query)
            | Q(dni_text__icontains=query)
            | Q(cuil_text__icontains=query)
            | Q(id_estado__dsc_estado__icontains=query)
            | Q(id_ocupacion__dsc_ocupacion__icontains=query)
            | Q(id_ciclo_vida__dsc_ciclo_vida__icontains=query)
        )
        return queryset.filter(filtros)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["query"] = self.request.GET.get("q", "").strip()
        context["total_resultados"] = self.object_list.count()
        return context

    def get_export_columns(self):
        return [
            ("Nombre", lambda paciente: paciente.nombres),
            ("CUIL", lambda paciente: paciente.cuil or ""),
            ("DNI", lambda paciente: paciente.dni),
            ("Email", lambda paciente: paciente.email),
            ("Estado", lambda paciente: paciente.id_estado),
        ]


class PacienteDetailView(PacienteDetailAccessMixin, DetailView):
    model = Paciente
    template_name = "paciente/paciente_detail.html"
    context_object_name = "paciente"

    def get_queryset(self):
        return Paciente.objects.select_related(
            "id_estado",
            "id_ocupacion",
            "id_ciclo_vida",
            "id_grado_estudio",
            "datos_personales",
            "datos_personales__id_sexo",
            "datos_personales__id_std_civil",
            "datos_personales__id_pais",
            "datos_personales__id_provincia",
            "datos_personales__id_localidad",
            "datos_personales__id_zona",
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["datos_personales"] = self.object.datos_personales_rel
        context["mostrar_acciones_edicion"] = not self.object.sin_cuenta and (
            self.request.user.is_staff
            or self.request.user.is_superuser
            or str(self.request.user.username) == str(self.object.dni)
        )
        context["es_mi_psicologo"] = get_panel_role_for_user(self.request.user) == "psicologo"
        return context


class PacienteMisPsicologosView(PacienteRequiredMixin, TemplateView):
    template_name = "paciente/mis_psicologos.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        paciente = self.get_logged_paciente()
        relaciones = []

        if paciente is not None:
            relaciones = list(
                PsicologoPaciente.objects.select_related("id_psicologo", "id_estado")
                .filter(
                    id_paciente=paciente,
                    id_estado__dsc_estado__iexact="ACTIVO",
                    id_estado__flg_activo=True,
                )
                .order_by("-fecha_inicio", "id_psicologo__nombres")
            )
            for relacion in relaciones:
                relacion.id_psicologo.ramas_activas = relacion.id_psicologo.get_ramas_activas()

        context["relaciones_activas"] = relaciones
        context["solicitudes_pendientes"] = (
            PsicologoPacientePendiente.objects.select_related("id_psicologo")
            .filter(
                id_paciente=paciente,
                id_estado__dsc_estado__iexact=PsicologoPacientePendiente.ESTADO_PENDIENTE,
                id_estado__flg_activo=True,
            )
            .order_by("-fecha_hora")
            if paciente is not None
            else []
        )
        return context


class PacienteEncontrarPsicologoListView(PacienteRequiredMixin, ListView):
    model = Psicologo
    template_name = "paciente/encontrar_psicologo.html"
    context_object_name = "psicologos"
    paginate_by = 10

    def get_queryset(self):
        paciente_actual = self.get_logged_paciente()
        self.paciente_actual = paciente_actual
        relacion_activa_prefetch = get_psicologo_paciente_activo_prefetch(paciente_actual)
        solicitud_prefetch = get_psicologo_paciente_actual_prefetch(paciente_actual)

        prefetches = [
            get_psicologo_ramas_prefetch(),
            Prefetch(
                "oficinas",
                queryset=PsicologoOficina.objects.select_related("id_estado").filter(
                    id_estado__dsc_estado__iexact="ACTIVO",
                    id_estado__flg_activo=True,
                ),
                to_attr="oficinas_activas",
            ),
            Prefetch(
                "idiomas",
                queryset=PsicologoIdioma.objects.select_related("id_idioma", "id_estado").filter(
                    id_estado__dsc_estado__iexact="ACTIVO",
                    id_estado__flg_activo=True,
                ),
                to_attr="idiomas_activos",
            ),
        ]
        if relacion_activa_prefetch is not None:
            prefetches.append(relacion_activa_prefetch)
        if solicitud_prefetch is not None:
            prefetches.append(solicitud_prefetch)

        queryset = (
            Psicologo.objects.select_related(
                "id_estado",
                "datos_personales",
                "datos_personales__id_provincia",
                "datos_personales__id_localidad",
                "datos_personales__id_zona",
            )
            .prefetch_related(*prefetches, "obras_sociales")
            .filter(
                verificado=True,
                id_estado__dsc_estado__iexact="ACTIVO",
                id_estado__flg_activo=True,
            )
            .order_by("nombres", "dni")
        )

        query = self.request.GET.get("q", "").strip()

        rama = self.request.GET.get("rama", "").strip()
        modalidad = self.request.GET.get("modalidad", "").strip()
        provincia = self.request.GET.get("provincia", "").strip()
        cobertura = self.request.GET.get("cobertura", "").strip()

        if cobertura.isdigit():
            queryset = queryset.filter(obras_sociales__id_obra_social=int(cobertura))
        elif cobertura == "reintegro":
            queryset = queryset.filter(acepta_reintegro=True)
        elif cobertura == "particular":
            queryset = queryset.filter(atiende_particular=True)

        para = self.request.GET.get("para", "").strip()
        if para == "pareja":
            queryset = queryset.filter(atiende_parejas=True)
        elif para == "familia":
            queryset = queryset.filter(atiende_familias=True)

        if rama.isdigit():
            queryset = queryset.filter(
                ramas__id_rama_id=int(rama),
                ramas__id_estado__dsc_estado__iexact="ACTIVO",
                ramas__id_estado__flg_activo=True,
            )

        if modalidad == "presencial":
            queryset = queryset.filter(
                oficinas__id_estado__dsc_estado__iexact="ACTIVO",
                oficinas__id_estado__flg_activo=True,
            )

        if provincia.isdigit():
            provincia_id = int(provincia)
            queryset = queryset.filter(
                Q(datos_personales__id_provincia_id=provincia_id)
                | Q(
                    oficinas__id_provincia_id=provincia_id,
                    oficinas__id_estado__dsc_estado__iexact="ACTIVO",
                    oficinas__id_estado__flg_activo=True,
                )
            )

        if not query:
            return queryset.distinct()

        return queryset.filter(
            Q(nombres__icontains=query)
            | Q(ramas__id_rama__dsc_rama__icontains=query)
            | Q(datos_personales__id_localidad__dsc_localidad__icontains=query)
            | Q(datos_personales__id_provincia__dsc_provincia__icontains=query)
            | Q(datos_personales__id_zona__dsc_zona__icontains=query)
            | Q(oficinas__id_localidad__dsc_localidad__icontains=query)
            | Q(oficinas__id_provincia__dsc_provincia__icontains=query)
        ).distinct()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        for psicologo in context["psicologos"]:
            relaciones_activas = getattr(psicologo, "relaciones_activas_paciente_actual", [])
            psicologo.relacion_actual_activa = relaciones_activas[0] if relaciones_activas else None
            solicitudes = getattr(psicologo, "solicitudes_paciente_actual", [])
            psicologo.solicitud_actual = solicitudes[0] if solicitudes else None
            psicologo.estado_relacion_actual = resolve_psicologo_paciente_estado(
                relacion_activa=psicologo.relacion_actual_activa,
                solicitud=psicologo.solicitud_actual,
            )

        context["query"] = self.request.GET.get("q", "").strip()
        context["rama_seleccionada"] = self.request.GET.get("rama", "").strip()
        context["modalidad_seleccionada"] = self.request.GET.get("modalidad", "").strip()
        context["provincia_seleccionada"] = self.request.GET.get("provincia", "").strip()
        context["cobertura_seleccionada"] = self.request.GET.get("cobertura", "").strip()
        context["para_seleccionado"] = self.request.GET.get("para", "").strip()
        context["obras_sociales"] = ObraSocial.objects.filter(flg_activo=True).order_by("dsc_obra_social")
        context["ramas"] = Rama.objects.filter(flg_activo=True).order_by("dsc_rama")
        context["provincias"] = Provincia.objects.filter(flg_activo=True).order_by("dsc_provincia")
        context["total_resultados"] = self.object_list.count()
        return context


class PacienteSolicitarPsicologoView(PacienteRequiredMixin, View):
    default_redirect_url = reverse_lazy("usuario:paciente_encontrar_psicologo")

    def post(self, request, psicologo_id, *args, **kwargs):
        paciente = self.get_logged_paciente()
        redirect_url = request.POST.get("next", "").strip() or self.default_redirect_url

        if paciente is None:
            messages.error(
                request,
                "No se encontro un perfil de paciente asociado a este usuario.",
            )
            return redirect(redirect_url)

        psicologo = get_object_or_404(
            Psicologo.objects.filter(
                verificado=True,
                id_estado__dsc_estado__iexact="ACTIVO",
                id_estado__flg_activo=True,
            ),
            pk=psicologo_id,
        )

        relacion_activa = (
            PsicologoPaciente.objects.select_related("id_estado")
            .filter(
                id_psicologo=psicologo,
                id_paciente=paciente,
                id_estado__dsc_estado__iexact="ACTIVO",
                id_estado__flg_activo=True,
            )
            .order_by("-fecha_inicio", "-id_psicologo_paciente")
            .first()
        )
        if relacion_activa is not None:
            messages.success(request, "Este profesional ya es tu psicologo.")
            return redirect(redirect_url)

        relacion = (
            PsicologoPacientePendiente.get_bloqueantes_queryset(
                psicologo=psicologo,
                paciente=paciente,
            )
            .order_by("-fecha_hora", "-id_psicologo_paciente_pendiente")
            .first()
        )

        if relacion and relacion.estado == PsicologoPacientePendiente.ESTADO_PENDIENTE:
            messages.success(request, "La solicitud ya fue enviada.")
            return redirect(redirect_url)

        try:
            estado_pendiente = PsicologoPacientePendiente.require_estado_catalogo(
                PsicologoPacientePendiente.ESTADO_PENDIENTE
            )
        except ValidationError as exc:
            messages.error(request, force_str(exc))
            return redirect(redirect_url)

        relacion = PsicologoPacientePendiente.objects.create(
            id_psicologo=psicologo,
            id_paciente=paciente,
            fecha_hora=timezone.now(),
            id_estado=estado_pendiente,
        )

        send_patient_request_email(
            to_email=psicologo.email,
            psychologist_name=psicologo.nombres,
            patient_name=paciente.nombres,
            review_url=request.build_absolute_uri(
                reverse_lazy("usuario:psicologo_paciente_pendiente_list")
            ),
        )
        messages.success(request, "Solicitud enviada.")
        return redirect(redirect_url)


class PsicologoFormView(View):
    template_name = "psicologo/psicologo_form.html"
    success_url = reverse_lazy("usuario:psicologo_list")
    success_action = "guardado"

    def get_psicologo_queryset(self):
        return Psicologo.objects.select_related("id_estado").prefetch_related(
            get_psicologo_ramas_prefetch()
        )

    def get_psicologo(self):
        pk = self.kwargs.get("pk")
        if pk is None:
            return None
        return get_object_or_404(self.get_psicologo_queryset(), pk=pk)

    def get_datos_instance(self, psicologo):
        if not psicologo:
            return None
        return getattr(psicologo, "datos_personales_rel", None)

    def assign_datos_relation(self, datos_personales, psicologo):
        datos_personales.psicologo = psicologo
        datos_personales.paciente = None

    def get_context(self, form, datos_form, psicologo):
        return {
            "form": form,
            "datos_form": datos_form,
            "psicologo": psicologo,
            "modo_edicion": psicologo is not None,
            "cancel_url": self.success_url,
            "form_steps": self.build_form_steps(form, datos_form),
        }

    def build_form_steps(self, form, datos_form):
        if "ramas" in form.fields:
            perfil_description = "Selecciona una o mas ramas profesionales y adjunta tu titulo para enviar la solicitud."
            perfil_fields = [
                form["ramas"],
                *([form["titulo"]] if "titulo" in form.fields else []),
                form["foto"],
                form["sobre_mi"],
            ]
        else:
            perfil_description = "Completa tu informacion profesional y agrega una foto si deseas."
            perfil_fields = [
                form["titulo"],
                form["foto"],
                form["sobre_mi"],
            ]
        perfil_fields = [form["matricula_nro"], form["matricula_provincia"], *perfil_fields]
        if "acepta_terminos" in form.fields:
            perfil_fields.append(form["acepta_terminos"])

        steps = [
            {
                "slug": "datos-basicos",
                "title": "Datos basicos",
                "description": "Completa tus datos personales y crea tu acceso a la plataforma de manera simple y segura.",
                "fields": [
                    form["nombres"],
                    form["email"],
                    form["dni"],
                    form["cuil"],
                    form["password1"],
                    form["password2"],
                ],
            },
            {
                "slug": "contacto",
                "title": "Contacto",
                "description": "Carga fecha de nacimiento y datos personales de contacto.",
                "fields": [
                    form["fch_nacimiento"],
                    datos_form["telefono"],
                    datos_form["domicilio"],
                    datos_form["id_sexo"],
                    datos_form["id_std_civil"],
                ],
            },
            {
                "slug": "ubicacion",
                "title": "Ubicacion",
                "description": "Indica el lugar de residencia para completar el perfil profesional.",
                "fields": [
                    datos_form["id_pais"],
                    datos_form["id_provincia"],
                    datos_form["id_localidad"],
                    datos_form["id_zona"],
                ],
            },
            {
                "slug": "perfil",
                "title": "Perfil profesional",
                "description": perfil_description,
                "fields": perfil_fields,
            },
        ]

        if "dni_frente" in form.fields:
            steps.insert(
                -1,
                {
                    "slug": "identidad",
                    "title": "Verificacion de identidad",
                    "description": "Fotos para comprobar que sos vos. No se muestran en tu perfil.",
                    "fields": [form["dni_frente"], form["dni_dorso"], form["foto_identidad"]],
                },
            )

        for index, step in enumerate(steps, start=1):
            step["index"] = index
            step["has_errors"] = any(bound_field.errors for bound_field in step["fields"])

        return steps

    def get(self, request, *args, **kwargs):
        psicologo = self.get_psicologo()
        form = PsicologoForm(instance=psicologo)
        datos_form = DatosPersonalesForm(instance=self.get_datos_instance(psicologo))
        return render(request, self.template_name, self.get_context(form, datos_form, psicologo))

    def post(self, request, *args, **kwargs):
        psicologo = self.get_psicologo()
        form = PsicologoForm(request.POST, request.FILES, instance=psicologo)
        datos_form = DatosPersonalesForm(
            request.POST,
            instance=self.get_datos_instance(psicologo),
        )

        form_is_valid = form.is_valid()
        if form_is_valid:
            self.assign_datos_relation(datos_form.instance, form.save(commit=False))

        if not (form_is_valid and datos_form.is_valid()):
            return render(request, self.template_name, self.get_context(form, datos_form, psicologo))

        with transaction.atomic():
            psicologo = form.save()
            form.save_auth_user(psicologo)
            datos_personales = datos_form.save(commit=False)
            self.assign_datos_relation(datos_personales, psicologo)
            datos_personales.save()

        messages.success(request, f"Psicologo {self.success_action} correctamente.")
        return redirect(self.success_url)


class PsicologoCreateView(PsicologoFormView):
    template_name = "psicologo/psicologo_form.html"
    success_url = reverse_lazy("usuario:psicologo_solicitud_enviada")
    success_action = "creado"

    def dispatch(self, request, *args, **kwargs):
        # Este formulario largo es del administrador: el psicologo entra por el alta rapida.
        if not _user_is_staff(request.user):
            return redirect("usuario:psicologo_alta")
        return super().dispatch(request, *args, **kwargs)

    def get(self, request, *args, **kwargs):
        form = PsicologoPendienteForm()
        datos_form = DatosPersonalesSolicitudForm()
        return render(request, self.template_name, self.get_context(form, datos_form, None))

    def post(self, request, *args, **kwargs):
        form = PsicologoPendienteForm(request.POST, request.FILES)
        datos_form = DatosPersonalesSolicitudForm(request.POST)

        if not (form.is_valid() and datos_form.is_valid()):
            return render(request, self.template_name, self.get_context(form, datos_form, None))

        with transaction.atomic():
            solicitud = form.save(commit=False)
            for field_name, value in datos_form.cleaned_data.items():
                setattr(solicitud, field_name, value)
            solicitud.save()
        send_profile_submission_email(
            to_email=solicitud.email,
            full_name=solicitud.nombres,
            profile_type="psicólogo",
        )
        avisar_admins("Nueva solicitud de psicólogo", reverse("usuario:psicologo_pendiente_detail", args=[solicitud.pk]))

        request.session["psicologo_solicitud_email"] = solicitud.email
        return redirect(self.success_url)


class PsicologoSolicitudEnviadaView(TemplateView):
    template_name = "psicologo/psicologo_solicitud_enviada.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["email_solicitud"] = self.request.session.get("psicologo_solicitud_email", "")
        return context


class PsicologoUpdateView(PsicologoPerfilOwnerOrStaffMixin, PsicologoFormView):
    success_action = "actualizado"

    @property
    def success_url(self):
        # El listado es solo del staff: la persona vuelve a su propio perfil.
        if self.request.user.is_staff or self.request.user.is_superuser:
            return reverse("usuario:psicologo_list")
        return reverse("usuario:psicologo_detail", args=[self.kwargs["pk"]])


class PsicologoPendienteApproveView(StaffRequiredMixin, View):
    success_url = reverse_lazy("usuario:psicologo_pendiente_list")

    def post(self, request, pk, *args, **kwargs):
        solicitud = get_object_or_404(PsicologoPendiente, pk=pk)

        if solicitud.estado != PsicologoPendiente.ESTADO_PENDIENTE:
            messages.warning(request, "Esta solicitud ya fue revisada.")
            return redirect(self.success_url)

        estado_activo = PsicologoForm.get_default_estado()
        if estado_activo is None:
            messages.error(request, "No hay un estado ACTIVO configurado para aprobar psicologos.")
            return redirect(self.success_url)

        if solicitud.psicologo_id:
            from .altas import aprobar_verificacion, avisar_verificacion_aprobada

            avisar_verificacion_aprobada(request, aprobar_verificacion(solicitud))
            messages.success(request, "Solicitud aprobada. Ya aparece en el buscador.")
            return redirect(self.success_url)

        if self.has_approval_conflicts(solicitud):
            messages.error(
                request,
                "No se puede aprobar porque ya existe un psicologo o usuario con el mismo DNI, CUIL o email.",
            )
            return redirect(self.success_url)

        with transaction.atomic():
            psicologo = Psicologo.objects.create(
                nombres=solicitud.nombres,
                email=solicitud.email,
                dni=solicitud.dni,
                cuil=solicitud.cuil,
                fch_nacimiento=solicitud.fch_nacimiento,
                foto=solicitud.foto,
                id_estado=estado_activo,
                titulo=solicitud.titulo,
                sobre_mi=solicitud.sobre_mi,
                matricula_nro=solicitud.matricula_nro,
                matricula_provincia=solicitud.matricula_provincia,
                # Quien aprueba la solicitud revisa titulo y matricula.
                matricula_verificada_en=timezone.now() if solicitud.matricula_nro else None,
            )
            PsicologoRama.objects.bulk_create(
                [
                    PsicologoRama(
                        id_psicologo=psicologo,
                        id_rama=rama,
                        id_estado=estado_activo,
                    )
                    for rama in solicitud.get_ramas_pendientes()
                ]
            )
            DatosPersonales.objects.create(
                psicologo=psicologo,
                telefono=solicitud.telefono,
                domicilio=solicitud.domicilio,
                id_sexo=solicitud.id_sexo,
                id_std_civil=solicitud.id_std_civil,
                id_pais=solicitud.id_pais,
                id_provincia=solicitud.id_provincia,
                id_localidad=solicitud.id_localidad,
                id_zona=solicitud.id_zona,
            )
            self.create_auth_user(solicitud, psicologo)
            solicitud.id_estado = PsicologoPendiente.require_estado_catalogo(
                PsicologoPendiente.ESTADO_APROBADO
            )
            solicitud.psicologo = psicologo
            solicitud.fch_resolucion = timezone.now()
            solicitud.save(update_fields=["id_estado", "psicologo", "fch_resolucion", "fch_actualizacion"])
        send_profile_approved_email(
            to_email=psicologo.email,
            full_name=psicologo.nombres,
            profile_type="psicólogo",
            login_url=request.build_absolute_uri(reverse_lazy("login")),
        )

        messages.success(request, "Solicitud aprobada. El psicologo ya fue creado.")
        return redirect(self.success_url)

    @staticmethod
    def has_approval_conflicts(solicitud):
        psicologos = Psicologo.objects.filter(
            Q(dni=solicitud.dni) | Q(email__iexact=solicitud.email)
        )
        if solicitud.cuil:
            psicologos = psicologos | Psicologo.objects.filter(cuil=solicitud.cuil)

        username_exists = get_user_model().objects.filter(username=str(solicitud.dni)).exists()
        return psicologos.exists() or username_exists

    @staticmethod
    def create_auth_user(solicitud, psicologo):
        UserModel = get_user_model()
        user = UserModel(username=str(psicologo.dni), email=psicologo.email)
        if hasattr(user, "first_name"):
            user.first_name = psicologo.nombres[:150]
        user.password = solicitud.password_hash
        user.save()
        return user


class PsicologoVerificarMatriculaView(StaffRequiredMixin, View):
    """El administrador confirma (o quita) la matricula de un psicologo."""

    def post(self, request, pk, *args, **kwargs):
        psicologo = get_object_or_404(Psicologo, pk=pk)
        if not psicologo.matricula_nro:
            messages.error(request, "Este psicólogo todavía no cargó su matrícula.")
        elif psicologo.matricula_verificada_en:
            psicologo.matricula_verificada_en = None
            psicologo.save(update_fields=["matricula_verificada_en"])
            messages.success(request, "La matrícula quedó como no verificada.")
        else:
            psicologo.matricula_verificada_en = timezone.now()
            psicologo.save(update_fields=["matricula_verificada_en"])
            messages.success(request, "Matrícula verificada. Los pacientes ya ven la insignia.")
        return redirect("usuario:psicologo_detail", pk=pk)


class PacienteContactoUpdateView(LoginRequiredMixin, UserPassesTestMixin, UpdateView):
    """Lo editan el paciente y sus psicologos con vinculo activo."""

    model = Paciente
    form_class = PacienteContactoForm
    template_name = "paciente/contacto_form.html"
    context_object_name = "paciente"

    def test_func(self):
        user = self.request.user
        if not str(user.username).isdigit():
            return user.is_staff
        dni = int(user.username)
        pk = self.kwargs["pk"]
        return (
            user.is_staff
            or Paciente.objects.filter(pk=pk, dni=dni).exists()
            or _vinculo_activo_queryset().filter(id_paciente_id=pk, id_psicologo__dni=dni).exists()
        )

    def form_valid(self, form):
        messages.success(self.request, "Contactos guardados.")
        return super().form_valid(form)

    def get_success_url(self):
        return reverse("usuario:paciente_detail", args=[self.object.pk])


class PsicologoPendienteRejectView(StaffRequiredMixin, View):
    success_url = reverse_lazy("usuario:psicologo_pendiente_list")

    def get(self, request, pk, *args, **kwargs):
        solicitud = get_object_or_404(PsicologoPendiente, pk=pk)
        form = ObservacionRechazoForm(
            initial={"observacion_rechazo": solicitud.observacion_rechazo}
        )
        return render(
            request,
            "usuario/solicitud_reject_form.html",
            {
                "form": form,
                "solicitud": solicitud,
                "tipo_solicitud": "psicologo",
                "cancel_url": reverse_lazy("usuario:psicologo_pendiente_detail", kwargs={"pk": solicitud.pk}),
            },
        )

    def post(self, request, pk, *args, **kwargs):
        solicitud = get_object_or_404(PsicologoPendiente, pk=pk)
        form = ObservacionRechazoForm(request.POST)

        if solicitud.estado != PsicologoPendiente.ESTADO_PENDIENTE:
            messages.warning(request, "Esta solicitud ya fue revisada.")
            return redirect(self.success_url)

        if not form.is_valid():
            return render(
                request,
                "usuario/solicitud_reject_form.html",
                {
                    "form": form,
                    "solicitud": solicitud,
                    "tipo_solicitud": "psicologo",
                    "cancel_url": reverse_lazy("usuario:psicologo_pendiente_detail", kwargs={"pk": solicitud.pk}),
                },
            )

        solicitud.id_estado = PsicologoPendiente.require_estado_catalogo(
            PsicologoPendiente.ESTADO_RECHAZADO
        )
        solicitud.observacion_rechazo = form.cleaned_data["observacion_rechazo"]
        solicitud.fch_resolucion = timezone.now()
        solicitud.save(
            update_fields=[
                "id_estado",
                "observacion_rechazo",
                "fch_resolucion",
                "fch_actualizacion",
            ]
        )

        send_profile_rejected_email(
            to_email=solicitud.email,
            full_name=solicitud.nombres,
            profile_type="psicologo",
            motivo=solicitud.observacion_rechazo,
        )

        messages.success(request, "Solicitud rechazada correctamente.")
        return redirect(self.success_url)


class PacientePendienteListView(TableListSupportMixin, StaffRequiredMixin, ListView):
    model = PacientePendiente
    template_name = "paciente/paciente_pendiente.html"
    context_object_name = "solicitudes"
    paginate_by = 10
    export_filename = "solicitudes_pacientes"
    export_title = "Solicitudes de pacientes"

    def get_queryset(self):
        queryset = (
            PacientePendiente.objects.select_related(
                "paciente",
                "id_estado",
                "id_ocupacion",
                "id_ciclo_vida",
                "id_grado_estudio",
            )
            .annotate(
                dni_text=Cast("dni", output_field=CharField()),
                cuil_text=Cast("cuil", output_field=CharField()),
            )
            .order_by("-fch_creacion")
        )

        query = self.request.GET.get("q", "").strip()
        estado = self.request.GET.get("estado", "").strip().upper()

        if estado in dict(PacientePendiente.ESTADOS):
            queryset = queryset.filter(
                id_estado__dsc_estado__iexact=estado,
                id_estado__flg_activo=True,
            )

        if not query:
            return queryset

        filtros = (
            Q(nombres__icontains=query)
            | Q(email__icontains=query)
            | Q(dni_text__icontains=query)
            | Q(cuil_text__icontains=query)
            | Q(id_ocupacion__dsc_ocupacion__icontains=query)
            | Q(id_ciclo_vida__dsc_ciclo_vida__icontains=query)
            | Q(id_grado_estudio__dsc_grado_estudio__icontains=query)
            | Q(id_estado__dsc_estado__icontains=query)
        )
        return queryset.filter(filtros)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["query"] = self.request.GET.get("q", "").strip()
        context["estado_seleccionado"] = self.request.GET.get("estado", "").strip().upper()
        context["estados"] = PacientePendiente.ESTADOS
        context["total_resultados"] = self.object_list.count()
        return context

    def get_export_columns(self):
        return [
            ("Paciente", lambda solicitud: solicitud.nombres),
            ("Email", lambda solicitud: solicitud.email),
            ("DNI", lambda solicitud: solicitud.dni),
            ("Telefono", lambda solicitud: solicitud.telefono),
            (
                "Perfil",
                lambda solicitud: " - ".join(
                    filter(
                        None,
                        [
                            force_str(solicitud.id_ocupacion),
                            force_str(solicitud.id_ciclo_vida),
                            force_str(solicitud.id_grado_estudio),
                        ],
                    )
                ),
            ),
            ("Estado", lambda solicitud: solicitud.get_estado_display()),
        ]


class PacientePendienteDetailView(StaffRequiredMixin, DetailView):
    model = PacientePendiente
    template_name = "paciente/paciente_pendiente_detail.html"
    context_object_name = "solicitud"

    def get_queryset(self):
        return PacientePendiente.objects.select_related(
            "paciente",
            "id_estado",
            "id_ocupacion",
            "id_ciclo_vida",
            "id_grado_estudio",
            "id_sexo",
            "id_std_civil",
            "id_pais",
            "id_provincia",
            "id_localidad",
            "id_zona",
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["mostrar_boton_observacion"] = bool(self.object.observacion_rechazo)
        return context


def crear_paciente_desde_solicitud(solicitud, estado_activo=None, ficha=None):
    """Da de alta el Paciente, sus datos personales y su usuario a partir de una
    solicitud PENDIENTE y la marca APROBADA. Lo usan la aprobacion del admin y el
    registro por invitacion de un psicologo. Debe llamarse tras validar conflictos.

    Con `ficha` (un paciente sin cuenta) no crea otro paciente: completa esa ficha."""
    estado_activo = estado_activo or PacienteForm.get_default_estado()
    with transaction.atomic():
        paciente = ficha or Paciente()
        for campo in (
            "nombres", "email", "dni", "cuil", "fch_nacimiento", "foto", "sobre_mi",
            "id_ocupacion", "id_ciclo_vida", "id_grado_estudio",
        ):
            setattr(paciente, campo, getattr(solicitud, campo))
        paciente.id_estado = estado_activo
        paciente.save()
        DatosPersonales.objects.create(
            paciente=paciente,
            telefono=solicitud.telefono,
            domicilio=solicitud.domicilio,
            id_sexo=solicitud.id_sexo,
            id_std_civil=solicitud.id_std_civil,
            id_pais=solicitud.id_pais,
            id_provincia=solicitud.id_provincia,
            id_localidad=solicitud.id_localidad,
            id_zona=solicitud.id_zona,
        )
        PacientePendienteApproveView.create_auth_user(solicitud, paciente)
        solicitud.id_estado = PacientePendiente.require_estado_catalogo(
            PacientePendiente.ESTADO_APROBADO
        )
        solicitud.paciente = paciente
        solicitud.fch_resolucion = timezone.now()
        solicitud.save(update_fields=["id_estado", "paciente", "fch_resolucion", "fch_actualizacion"])
    return paciente


class PacientePendienteApproveView(StaffRequiredMixin, View):
    success_url = reverse_lazy("usuario:paciente_pendiente_list")

    def post(self, request, pk, *args, **kwargs):
        solicitud = get_object_or_404(PacientePendiente, pk=pk)

        if solicitud.estado != PacientePendiente.ESTADO_PENDIENTE:
            messages.warning(request, "Esta solicitud ya fue revisada.")
            return redirect(self.success_url)

        estado_activo = PacienteForm.get_default_estado()
        if estado_activo is None:
            messages.error(request, "No hay un estado ACTIVO configurado para aprobar pacientes.")
            return redirect(self.success_url)

        if self.has_approval_conflicts(solicitud):
            messages.error(
                request,
                "No se puede aprobar porque ya existe un paciente o usuario con el mismo DNI, CUIL o email.",
            )
            return redirect(self.success_url)

        try:
            paciente = crear_paciente_desde_solicitud(solicitud, estado_activo)
        except IntegrityError:
            messages.error(
                request,
                "No se puede aprobar porque ya existe un paciente o usuario con el mismo DNI, CUIL o email.",
            )
            return redirect(self.success_url)
        send_profile_approved_email(
            to_email=paciente.email,
            full_name=paciente.nombres,
            profile_type="paciente",
            login_url=request.build_absolute_uri(reverse_lazy("login")),
        )

        messages.success(request, "Solicitud aprobada. El paciente ya fue creado.")
        return redirect(self.success_url)

    @staticmethod
    def has_approval_conflicts(solicitud):
        pacientes = Paciente.objects.filter(
            Q(dni=solicitud.dni) | Q(email__iexact=solicitud.email)
        )
        if solicitud.cuil:
            pacientes = pacientes | Paciente.objects.filter(cuil=solicitud.cuil)

        username_exists = get_user_model().objects.filter(username=str(solicitud.dni)).exists()
        return pacientes.exists() or username_exists

    @staticmethod
    def create_auth_user(solicitud, paciente):
        UserModel = get_user_model()
        user = UserModel(username=str(paciente.dni), email=paciente.email)
        if hasattr(user, "first_name"):
            user.first_name = paciente.nombres[:150]
        user.password = solicitud.password_hash
        user.save()
        return user


class PacientePendienteRejectView(StaffRequiredMixin, View):
    success_url = reverse_lazy("usuario:paciente_pendiente_list")

    def get(self, request, pk, *args, **kwargs):
        solicitud = get_object_or_404(PacientePendiente, pk=pk)
        form = ObservacionRechazoForm(
            initial={"observacion_rechazo": solicitud.observacion_rechazo}
        )
        return render(
            request,
            "usuario/solicitud_reject_form.html",
            {
                "form": form,
                "solicitud": solicitud,
                "tipo_solicitud": "paciente",
                "cancel_url": reverse_lazy("usuario:paciente_pendiente_detail", kwargs={"pk": solicitud.pk}),
            },
        )

    def post(self, request, pk, *args, **kwargs):
        solicitud = get_object_or_404(PacientePendiente, pk=pk)
        form = ObservacionRechazoForm(request.POST)

        if solicitud.estado != PacientePendiente.ESTADO_PENDIENTE:
            messages.warning(request, "Esta solicitud ya fue revisada.")
            return redirect(self.success_url)

        if not form.is_valid():
            return render(
                request,
                "usuario/solicitud_reject_form.html",
                {
                    "form": form,
                    "solicitud": solicitud,
                    "tipo_solicitud": "paciente",
                    "cancel_url": reverse_lazy("usuario:paciente_pendiente_detail", kwargs={"pk": solicitud.pk}),
                },
            )

        solicitud.id_estado = PacientePendiente.require_estado_catalogo(
            PacientePendiente.ESTADO_RECHAZADO
        )
        solicitud.observacion_rechazo = form.cleaned_data["observacion_rechazo"]
        solicitud.fch_resolucion = timezone.now()
        solicitud.save(
            update_fields=[
                "id_estado",
                "observacion_rechazo",
                "fch_resolucion",
                "fch_actualizacion",
            ]
        )

        send_profile_rejected_email(
            to_email=solicitud.email,
            full_name=solicitud.nombres,
            profile_type="paciente",
            motivo=solicitud.observacion_rechazo,
        )

        messages.success(request, "Solicitud rechazada correctamente.")
        return redirect(self.success_url)


class PacienteFormView(View):
    template_name = "paciente/paciente_form.html"
    success_url = reverse_lazy("usuario:paciente_list")
    success_action = "guardado"

    def get_paciente_queryset(self):
        # Una ficha sin cuenta la edita su psicologo desde fichas.py.
        return Paciente.objects.filter(dni__isnull=False).select_related(
            "id_estado",
            "id_ocupacion",
            "id_ciclo_vida",
            "id_grado_estudio",
        )

    def get_paciente(self):
        pk = self.kwargs.get("pk")
        if pk is None:
            return None
        return get_object_or_404(self.get_paciente_queryset(), pk=pk)

    def get_datos_instance(self, paciente):
        if not paciente:
            return None
        return getattr(paciente, "datos_personales_rel", None)

    def assign_datos_relation(self, datos_personales, paciente):
        datos_personales.paciente = paciente
        datos_personales.psicologo = None

    def get_context(self, form, datos_form, paciente):
        return {
            "form": form,
            "datos_form": datos_form,
            "paciente": paciente,
            "modo_edicion": paciente is not None,
            "cancel_url": self.success_url,
            "form_steps": self.build_form_steps(form, datos_form),
        }

    def build_form_steps(self, form, datos_form):
        steps = [
            {
                "slug": "datos-basicos",
                "title": "Datos basicos",
                "description": "Completa tus datos personales y crea tu acceso a la plataforma de manera simple y segura.",
                "fields": [
                    form["nombres"],
                    form["email"],
                    form["dni"],
                    form["cuil"],
                    form["password1"],
                    form["password2"],
                ],
            },
            {
                "slug": "contacto",
                "title": "Contacto",
                "description": "Carga fecha de nacimiento y datos personales de contacto.",
                "fields": [
                    form["fch_nacimiento"],
                    datos_form["telefono"],
                    datos_form["domicilio"],
                    datos_form["id_sexo"],
                    datos_form["id_std_civil"],
                ],
            },
            {
                "slug": "ubicacion",
                "title": "Ubicacion",
                "description": "Indica el lugar de residencia para completar la ficha del paciente.",
                "fields": [
                    datos_form["id_pais"],
                    datos_form["id_provincia"],
                    datos_form["id_localidad"],
                    datos_form["id_zona"],
                ],
            },
            {
                "slug": "perfil",
                "title": "Ficha del paciente",
                "description": (
                    "Completa ocupacion, grado de estudio y una breve presentacion personal. "
                    "El ciclo de vida se calcula automaticamente segun la fecha de nacimiento."
                ),
                "fields": [
                    form["id_ocupacion"],
                    form["id_grado_estudio"],
                    form["sobre_mi"],
                    form["foto"],
                ]
                + ([form["acepta_terminos"]] if "acepta_terminos" in form.fields else []),
            },
        ]

        for index, step in enumerate(steps, start=1):
            step["index"] = index
            step["has_errors"] = any(bound_field.errors for bound_field in step["fields"])

        return steps

    def get(self, request, *args, **kwargs):
        paciente = self.get_paciente()
        form = PacienteForm(instance=paciente)
        datos_form = DatosPersonalesForm(instance=self.get_datos_instance(paciente))
        return render(request, self.template_name, self.get_context(form, datos_form, paciente))

    def post(self, request, *args, **kwargs):
        paciente = self.get_paciente()
        form = PacienteForm(request.POST, request.FILES, instance=paciente)
        datos_form = DatosPersonalesForm(
            request.POST,
            instance=self.get_datos_instance(paciente),
        )

        form_is_valid = form.is_valid()
        if form_is_valid:
            self.assign_datos_relation(datos_form.instance, form.save(commit=False))

        if not (form_is_valid and datos_form.is_valid()):
            return render(request, self.template_name, self.get_context(form, datos_form, paciente))

        with transaction.atomic():
            paciente = form.save()
            form.save_auth_user(paciente)
            datos_personales = datos_form.save(commit=False)
            self.assign_datos_relation(datos_personales, paciente)
            datos_personales.save()

        messages.success(request, f"Paciente {self.success_action} correctamente.")
        return redirect(self.success_url)


class PacienteCreateView(PacienteFormView):
    success_url = reverse_lazy("usuario:paciente_solicitud_enviada")
    success_action = "creado"

    def get_context(self, form, datos_form, paciente):
        context = super().get_context(form, datos_form, paciente)
        context["public_registration"] = True
        return context

    def get(self, request, *args, **kwargs):
        form = PacientePendienteForm()
        datos_form = DatosPersonalesSolicitudForm()
        return render(request, self.template_name, self.get_context(form, datos_form, None))

    def post(self, request, *args, **kwargs):
        form = PacientePendienteForm(request.POST, request.FILES)
        datos_form = DatosPersonalesSolicitudForm(request.POST)

        if not (form.is_valid() and datos_form.is_valid()):
            return render(request, self.template_name, self.get_context(form, datos_form, None))

        with transaction.atomic():
            solicitud = form.save(commit=False)
            for field_name, value in datos_form.cleaned_data.items():
                setattr(solicitud, field_name, value)
            solicitud.save()
        send_profile_submission_email(
            to_email=solicitud.email,
            full_name=solicitud.nombres,
            profile_type="paciente",
        )

        request.session["paciente_solicitud_email"] = solicitud.email
        return redirect(self.success_url)


class PacienteSolicitudEnviadaView(TemplateView):
    template_name = "paciente/paciente_solicitud_enviada.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["email_solicitud"] = self.request.session.get("paciente_solicitud_email", "")
        return context


class PacienteUpdateView(PacientePerfilOwnerOrStaffMixin, PacienteFormView):
    success_action = "actualizado"

    @property
    def success_url(self):
        # El listado es solo del staff: la persona vuelve a su propio perfil.
        if self.request.user.is_staff or self.request.user.is_superuser:
            return reverse("usuario:paciente_list")
        return reverse("usuario:paciente_detail", args=[self.kwargs["pk"]])


class PsicologoPacienteListView(TableListSupportMixin, PsicologoOwnerOrStaffMixin, ListView):
    model = PsicologoPaciente
    template_name = "psicologo/psicologo_paciente_list.html"
    context_object_name = "relaciones"
    paginate_by = 10
    export_filename = "psicologo_pacientes"
    export_title = "Listado de vinculos psicologo-paciente"
    estados_disponibles = (
        ("ACTIVO", "Activo"),
        ("INACTIVO", "Inactivo"),
    )

    def get_queryset(self):
        queryset = (
            PsicologoPaciente.objects.select_related(
                "id_psicologo",
                "id_paciente",
                "id_paciente__datos_personales",
                "id_paciente__datos_personales__id_pais",
                "id_paciente__datos_personales__id_provincia",
                "id_estado",
            )
            .annotate(
                psicologo_dni_text=Cast("id_psicologo__dni", output_field=CharField()),
                paciente_dni_text=Cast(
                    Coalesce("id_paciente__dni", "id_paciente__contacto_dni"), output_field=CharField()
                ),
            )
            .order_by("-fecha_inicio", "id_psicologo__nombres", "id_paciente__nombres")
        )
        queryset = self.get_owner_filtered_queryset(queryset)

        query = self.request.GET.get("q", "").strip()
        estado = self.request.GET.get("estado", "").strip().upper()
        if not estado:
            estado = "ACTIVO"

        if estado in dict(self.estados_disponibles):
            queryset = queryset.filter(
                id_estado__dsc_estado__iexact=estado,
                id_estado__flg_activo=True,
            )
            self.estado_filtrado = estado
        else:
            self.estado_filtrado = ""

        if query:
            queryset = queryset.filter(
                Q(id_psicologo__nombres__icontains=query)
                | Q(id_paciente__nombres__icontains=query)
                | Q(psicologo_dni_text__icontains=query)
                | Q(paciente_dni_text__icontains=query)
                | Q(id_paciente__contacto_telefono__icontains=query)
                | Q(id_estado__dsc_estado__icontains=query)
            )

        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["query"] = self.request.GET.get("q", "").strip()
        context["estado_seleccionado"] = getattr(self, "estado_filtrado", "ACTIVO")
        context["estados"] = self.estados_disponibles
        context["total_resultados"] = self.object_list.count()
        context["mostrar_columna_psicologo"] = self.user_is_staff()
        context["es_staff"] = self.user_is_staff()
        return context

    def get_export_columns(self):
        columns = []
        if self.user_is_staff():
            columns.append(("Psicologo", lambda relacion: relacion.id_psicologo.nombres))
        columns.extend(
            [
                ("Paciente", lambda relacion: relacion.id_paciente.nombres),
                (
                    "Fecha inicio",
                    lambda relacion: timezone.localtime(relacion.fecha_inicio).strftime(
                        "%d/%m/%Y %H:%M"
                    ),
                ),
                (
                    "Fecha fin",
                    lambda relacion: (
                        timezone.localtime(relacion.fecha_fin).strftime("%d/%m/%Y %H:%M")
                        if relacion.fecha_fin
                        else ""
                    ),
                ),
                ("Estado", lambda relacion: relacion.id_estado.dsc_estado),
            ]
        )
        return columns


class PsicologoPacienteDeactivateView(PsicologoOwnerOrStaffMixin, View):
    def post(self, request, pk):
        queryset = self.get_owner_filtered_queryset(
            PsicologoPaciente.objects.select_related("id_estado", "id_psicologo", "id_paciente"),
        )
        relacion = get_object_or_404(queryset, pk=pk)
        from apps.agenda.grupos import validar_fin_del_vinculo

        try:
            validar_fin_del_vinculo(relacion.id_psicologo, relacion.id_paciente)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect("usuario:psicologo_paciente_list")

        estado_inactivo = (
            Estado.objects.filter(dsc_estado__iexact="INACTIVO", flg_activo=True)
            .order_by("id_estado")
            .first()
        )
        if estado_inactivo is None:
            messages.error(request, "No hay un estado INACTIVO configurado.")
            return redirect("usuario:psicologo_paciente_list")

        relacion.id_estado = estado_inactivo
        if relacion.fecha_fin is None:
            relacion.fecha_fin = timezone.now()
            relacion.save(update_fields=["id_estado", "fecha_fin"])
        else:
            relacion.save(update_fields=["id_estado"])

        # El link que se le habia mandado ya no tiene que unir nada.
        InvitacionPaciente.objects.filter(
            id_psicologo=relacion.id_psicologo, ficha=relacion.id_paciente, fch_uso__isnull=True
        ).update(revocada=True)

        from apps.agenda.services import cancelar_turnos_del_vinculo

        cancelados, pagados = cancelar_turnos_del_vinculo(relacion.id_psicologo, relacion.id_paciente)
        messages.success(request, "Vinculo cancelado correctamente.")
        if cancelados:
            aviso = " Le avisamos al paciente por mail." if relacion.id_paciente.email_contacto else ""
            messages.info(request, f"Turnos futuros cancelados: {cancelados}.{aviso}")
        if pagados:
            messages.warning(request, f"Turnos que ya estaban pagados: {pagados}. Acordate de devolver ese dinero.")
        return redirect("usuario:psicologo_paciente_list")


class PsicologoPacientePendienteListView(
    TableListSupportMixin, PsicologoOwnerOrStaffMixin, ListView
):
    model = PsicologoPacientePendiente
    template_name = "psicologo/psicologo_paciente_pendiente_list.html"
    context_object_name = "relaciones"
    paginate_by = 10
    export_filename = "psicologo_paciente_pendientes"
    export_title = "Listado de solicitudes psicologo-paciente"

    def get_queryset(self):
        queryset = (
            PsicologoPacientePendiente.objects.select_related(
                "id_psicologo",
                "id_paciente",
                "id_estado",
                "id_paciente__datos_personales",
                "id_paciente__datos_personales__id_pais",
                "id_paciente__datos_personales__id_provincia",
            )
            .annotate(
                psicologo_dni_text=Cast("id_psicologo__dni", output_field=CharField()),
                paciente_dni_text=Cast("id_paciente__dni", output_field=CharField()),
            )
            .order_by("-fecha_hora", "id_psicologo__nombres", "id_paciente__nombres")
        )
        queryset = self.get_owner_filtered_queryset(queryset)

        query = self.request.GET.get("q", "").strip()
        estado = self.request.GET.get("estado", "").strip().upper()

        if estado in dict(PsicologoPacientePendiente.ESTADOS):
            queryset = queryset.filter(id_estado__dsc_estado__iexact=estado)
            self.estado_filtrado = estado
        else:
            self.estado_filtrado = ""

        if query:
            queryset = queryset.filter(
                Q(id_psicologo__nombres__icontains=query)
                | Q(id_paciente__nombres__icontains=query)
                | Q(psicologo_dni_text__icontains=query)
                | Q(paciente_dni_text__icontains=query)
                | Q(id_estado__dsc_estado__icontains=query)
            )
        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["query"] = self.request.GET.get("q", "").strip()
        context["estado_seleccionado"] = getattr(self, "estado_filtrado", "")
        context["estados"] = PsicologoPacientePendiente.ESTADOS
        context["total_resultados"] = self.object_list.count()
        context["mostrar_columna_psicologo"] = self.user_is_staff()
        context["es_staff"] = self.user_is_staff()
        return context

    def get_export_columns(self):
        columns = []
        if self.user_is_staff():
            columns.append(("Psicologo", lambda relacion: relacion.id_psicologo.nombres))
        columns.extend(
            [
                ("Paciente", lambda relacion: relacion.id_paciente.nombres),
                (
                    "Fecha y hora",
                    lambda relacion: timezone.localtime(relacion.fecha_hora).strftime(
                        "%d/%m/%Y %H:%M"
                    ),
                ),
                ("Estado", lambda relacion: relacion.get_estado_display()),
            ]
        )
        return columns


class PsicologoPacientePendienteCreateView(StaffRequiredMixin, PsicologoOwnerOrStaffMixin, CreateView):
    model = PsicologoPacientePendiente
    form_class = PsicologoPacientePendienteForm
    template_name = "psicologo/psicologo_paciente_pendiente_form.html"
    success_url = reverse_lazy("usuario:psicologo_paciente_pendiente_list")

    def form_valid(self, form):
        messages.success(self.request, "Solicitud creada correctamente.")
        return super().form_valid(form)


class PsicologoPacientePendienteUpdateView(StaffRequiredMixin, PsicologoOwnerOrStaffMixin, UpdateView):
    model = PsicologoPacientePendiente
    form_class = PsicologoPacientePendienteForm
    template_name = "psicologo/psicologo_paciente_pendiente_form.html"
    success_url = reverse_lazy("usuario:psicologo_paciente_pendiente_list")

    def get_queryset(self):
        queryset = PsicologoPacientePendiente.objects.select_related(
            "id_psicologo",
            "id_paciente",
            "id_estado",
        )
        return self.get_owner_filtered_queryset(queryset)

    def form_valid(self, form):
        messages.success(self.request, "Solicitud actualizada correctamente.")
        return super().form_valid(form)


class PsicologoPacientePendienteApproveView(PsicologoOwnerOrStaffMixin, View):
    success_url = reverse_lazy("usuario:psicologo_paciente_pendiente_list")

    def post(self, request, pk, *args, **kwargs):
        if get_estado_activo() is None:
            messages.error(
                request,
                "No existe un estado ACTIVO configurado para registrar el vinculo.",
            )
            return redirect(self.success_url)

        queryset = self.get_owner_filtered_queryset(
            PsicologoPacientePendiente.objects.select_related(
                "id_psicologo",
                "id_paciente",
                "id_estado",
            )
        )
        relacion = get_object_or_404(queryset, pk=pk)

        if relacion.estado != PsicologoPacientePendiente.ESTADO_PENDIENTE:
            messages.warning(request, "Esta solicitud ya fue revisada.")
            return redirect(self.success_url)

        fecha_aprobacion = timezone.now()
        try:
            with transaction.atomic():
                relacion.id_estado = PsicologoPacientePendiente.require_estado_catalogo(
                    PsicologoPacientePendiente.ESTADO_APROBADO
                )
                relacion.save(update_fields=["id_estado"])
                sync_psicologo_paciente_activo(
                    psicologo=relacion.id_psicologo,
                    paciente=relacion.id_paciente,
                    fecha_inicio=fecha_aprobacion,
                )
        except ValidationError as exc:
            messages.error(request, force_str(exc))
            return redirect(self.success_url)

        avisar_persona(
            relacion.id_paciente,
            f"{relacion.id_psicologo.nombres} aceptó tu solicitud",
            reverse("usuario:paciente_mis_psicologos"),
        )
        messages.success(request, "Solicitud aprobada correctamente.")
        return redirect(self.success_url)


class PsicologoPacientePendienteRejectView(PsicologoOwnerOrStaffMixin, View):
    success_url = reverse_lazy("usuario:psicologo_paciente_pendiente_list")

    def post(self, request, pk, *args, **kwargs):
        queryset = self.get_owner_filtered_queryset(
            PsicologoPacientePendiente.objects.select_related(
                "id_psicologo",
                "id_paciente",
                "id_estado",
            )
        )
        relacion = get_object_or_404(queryset, pk=pk)

        if relacion.estado != PsicologoPacientePendiente.ESTADO_PENDIENTE:
            messages.warning(request, "Esta solicitud ya fue revisada.")
            return redirect(self.success_url)

        try:
            relacion.id_estado = PsicologoPacientePendiente.require_estado_catalogo(
                PsicologoPacientePendiente.ESTADO_RECHAZADO
            )
        except ValidationError as exc:
            messages.error(request, force_str(exc))
            return redirect(self.success_url)

        relacion.save(update_fields=["id_estado"])

        avisar_persona(
            relacion.id_paciente,
            "Respondieron tu solicitud",
            reverse("usuario:paciente_mis_psicologos"),
        )
        messages.success(request, "Solicitud rechazada correctamente.")
        return redirect(self.success_url)


class PsicologoOficinaListView(TableListSupportMixin, PsicologoOwnerOrStaffMixin, ListView):
    model = PsicologoOficina
    template_name = "psicologo/oficina_list.html"
    context_object_name = "oficinas"
    paginate_by = 10
    export_filename = "oficinas"
    export_title = "Listado de oficinas"

    def get_queryset(self):
        queryset = PsicologoOficina.objects.select_related(
            "id_psicologo",
            "id_pais",
            "id_provincia",
            "id_localidad",
            "id_zona",
            "id_estado",
        ).order_by("id_psicologo__nombres", "domicilio")
        queryset = self.get_owner_filtered_queryset(queryset)
        query = self.request.GET.get("q", "").strip()
        if query:
            queryset = queryset.filter(
                Q(id_psicologo__nombres__icontains=query)
                | Q(domicilio__icontains=query)
                | Q(telefono__icontains=query)
                | Q(id_pais__dsc_pais__icontains=query)
                | Q(id_provincia__dsc_provincia__icontains=query)
                | Q(id_localidad__dsc_localidad__icontains=query)
                | Q(id_zona__dsc_zona__icontains=query)
                | Q(id_estado__dsc_estado__icontains=query)
            )
        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["query"] = self.request.GET.get("q", "").strip()
        context["total_resultados"] = self.object_list.count()
        context["mostrar_columna_psicologo"] = self.user_is_staff()
        return context

    def get_export_columns(self):
        columns = []
        if self.user_is_staff():
            columns.append(("Psicologo", lambda oficina: oficina.id_psicologo.nombres))
        columns.extend(
            [
                ("Oficina", lambda oficina: oficina.domicilio),
                ("Telefono", lambda oficina: oficina.telefono or ""),
                (
                    "Ubicacion",
                    lambda oficina: " - ".join(
                        filter(
                            None,
                            [
                                force_str(oficina.id_localidad),
                                force_str(oficina.id_provincia),
                                force_str(oficina.id_zona),
                            ],
                        )
                    ),
                ),
                ("Estado", lambda oficina: oficina.id_estado),
            ]
        )
        return columns


class PsicologoOficinaCreateView(PsicologoOwnerOrStaffMixin, CreateView):
    model = PsicologoOficina
    form_class = PsicologoOficinaForm
    template_name = "psicologo/oficina_form.html"
    success_url = reverse_lazy("usuario:psicologo_oficina_list")

    def form_valid(self, form):
        messages.success(self.request, "Oficina creada correctamente.")
        return super().form_valid(form)


class PsicologoOficinaUpdateView(PsicologoOwnerOrStaffMixin, UpdateView):
    model = PsicologoOficina
    form_class = PsicologoOficinaForm
    template_name = "psicologo/oficina_form.html"
    success_url = reverse_lazy("usuario:psicologo_oficina_list")

    def get_queryset(self):
        queryset = PsicologoOficina.objects.select_related("id_psicologo")
        return self.get_owner_filtered_queryset(queryset)

    def form_valid(self, form):
        messages.success(self.request, "Oficina actualizada correctamente.")
        return super().form_valid(form)


class EstadoToggleMixin:
    activate_success_message = ""
    deactivate_success_message = ""

    @staticmethod
    def estado_es_inactivo(estado):
        return bool(
            estado and (getattr(estado, "dsc_estado", "") or "").strip().upper() == "INACTIVO"
        )

    def object_is_inactive(self, obj=None):
        current_object = obj or getattr(self, "object", None) or self.get_object()
        return self.estado_es_inactivo(getattr(current_object, "id_estado", None))

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        current_object = getattr(self, "object", None) or self.get_object()
        context["is_inactive"] = self.object_is_inactive(current_object)
        return context

    def form_valid(self, form):
        self.object = self.get_object()

        if self.object_is_inactive(self.object):
            estado_destino = get_estado_activo()
            if estado_destino is None:
                messages.error(self.request, "No hay un estado ACTIVO configurado.")
                return redirect(self.success_url)
            success_message = self.activate_success_message
        else:
            estado_destino = get_estado_inactivo()
            if estado_destino is None:
                messages.error(self.request, "No hay un estado INACTIVO configurado.")
                return redirect(self.success_url)
            success_message = self.deactivate_success_message

        self.object.id_estado = estado_destino
        self.object.save(update_fields=["id_estado"])

        messages.success(self.request, success_message)
        return redirect(self.success_url)


class PsicologoPacientePendienteDeleteView(StaffRequiredMixin, PsicologoOwnerOrStaffMixin, DeleteView):
    model = PsicologoPacientePendiente
    template_name = "psicologo/psicologo_paciente_pendiente_confirm_delete.html"
    context_object_name = "relacion"
    success_url = reverse_lazy("usuario:psicologo_paciente_pendiente_list")

    def get_queryset(self):
        queryset = PsicologoPacientePendiente.objects.select_related(
            "id_psicologo",
            "id_paciente",
            "id_estado",
        )
        return self.get_owner_filtered_queryset(queryset)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.pop("user", None)
        kwargs.pop("psicologo", None)
        return kwargs

    def delete(self, request, *args, **kwargs):
        messages.success(request, "Solicitud eliminada correctamente.")
        return super().delete(request, *args, **kwargs)


class PsicologoOficinaDeleteView(EstadoToggleMixin, PsicologoOwnerOrStaffMixin, DeleteView):
    model = PsicologoOficina
    template_name = "psicologo/oficina_confirm_delete.html"
    context_object_name = "oficina"
    success_url = reverse_lazy("usuario:psicologo_oficina_list")
    activate_success_message = "Oficina activada correctamente."
    deactivate_success_message = "Oficina dada de baja correctamente."

    def get_queryset(self):
        queryset = PsicologoOficina.objects.select_related("id_psicologo")
        return self.get_owner_filtered_queryset(queryset)

    def get_context_data(self, **kwargs):
        from apps.agenda.models import Turno

        context = super().get_context_data(**kwargs)
        context["turnos_futuros"] = Turno.objects.filter(
            sede=self.object, estado__in=Turno.ESTADOS_ACTIVOS, inicio__gt=timezone.now()
        ).count()
        return context

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.pop("user", None)
        kwargs.pop("psicologo", None)
        return kwargs

class PsicologoRamaListView(TableListSupportMixin, PsicologoOwnerOrStaffMixin, ListView):
    model = PsicologoRama
    template_name = "psicologo/rama_list.html"
    context_object_name = "ramas"
    paginate_by = 10
    export_filename = "psicologo_ramas"
    export_title = "Listado de ramas profesionales"

    def get_queryset(self):
        queryset = PsicologoRama.objects.select_related(
            "id_psicologo",
            "id_rama",
            "id_estado",
        ).order_by("id_psicologo__nombres", "id_rama__dsc_rama")
        queryset = self.get_owner_filtered_queryset(queryset)
        query = self.request.GET.get("q", "").strip()
        if query:
            queryset = queryset.filter(
                Q(id_psicologo__nombres__icontains=query)
                | Q(id_rama__dsc_rama__icontains=query)
                | Q(id_estado__dsc_estado__icontains=query)
            )
        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["query"] = self.request.GET.get("q", "").strip()
        context["total_resultados"] = self.object_list.count()
        context["mostrar_columna_psicologo"] = self.user_is_staff()
        return context

    def get_export_columns(self):
        columns = []
        if self.user_is_staff():
            columns.append(("Psicologo", lambda rama: rama.id_psicologo.nombres))
        columns.extend(
            [
                ("Rama", lambda rama: rama.id_rama),
                ("Estado", lambda rama: rama.id_estado),
            ]
        )
        return columns


class PsicologoRamaCreateView(PsicologoOwnerOrStaffMixin, CreateView):
    model = PsicologoRama
    form_class = PsicologoRamaForm
    template_name = "psicologo/rama_form.html"
    success_url = reverse_lazy("usuario:psicologo_rama_list")

    def form_valid(self, form):
        messages.success(self.request, "Rama profesional creada correctamente.")
        return super().form_valid(form)


class PsicologoRamaUpdateView(PsicologoOwnerOrStaffMixin, UpdateView):
    model = PsicologoRama
    form_class = PsicologoRamaForm
    template_name = "psicologo/rama_form.html"
    success_url = reverse_lazy("usuario:psicologo_rama_list")

    def get_queryset(self):
        queryset = PsicologoRama.objects.select_related("id_psicologo")
        return self.get_owner_filtered_queryset(queryset)

    def form_valid(self, form):
        messages.success(self.request, "Rama profesional actualizada correctamente.")
        return super().form_valid(form)


class PsicologoRamaDeleteView(EstadoToggleMixin, PsicologoOwnerOrStaffMixin, DeleteView):
    model = PsicologoRama
    template_name = "psicologo/rama_confirm_delete.html"
    context_object_name = "psicologo_rama"
    success_url = reverse_lazy("usuario:psicologo_rama_list")
    activate_success_message = "Rama profesional activada correctamente."
    deactivate_success_message = "Rama profesional dada de baja correctamente."

    def get_queryset(self):
        queryset = PsicologoRama.objects.select_related("id_psicologo", "id_rama")
        return self.get_owner_filtered_queryset(queryset)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.pop("user", None)
        kwargs.pop("psicologo", None)
        return kwargs


class PsicologoDeleteView(EstadoToggleMixin, StaffRequiredMixin, DeleteView):
    model = Psicologo
    template_name = "psicologo/psicologo_confirm_delete.html"
    context_object_name = "psicologo"
    success_url = reverse_lazy("usuario:psicologo_list")
    activate_success_message = "Psicologo activado correctamente."
    deactivate_success_message = "Psicologo dado de baja correctamente."

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["cancel_url"] = self.success_url
        return context


class PacienteDeleteView(EstadoToggleMixin, StaffRequiredMixin, DeleteView):
    model = Paciente
    template_name = "paciente/paciente_confirm_delete.html"
    context_object_name = "paciente"
    success_url = reverse_lazy("usuario:paciente_list")
    activate_success_message = "Paciente activado correctamente."
    deactivate_success_message = "Paciente dado de baja correctamente."

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["cancel_url"] = self.success_url
        return context



class PsicologoIdiomaListView(TableListSupportMixin, PsicologoOwnerOrStaffMixin, ListView):
    model = PsicologoIdioma
    template_name = "psicologo/idioma_list.html"
    context_object_name = "idiomas"
    paginate_by = 10
    export_filename = "idiomas_psicologos"
    export_title = "Listado de idiomas"

    def get_queryset(self):
        queryset = PsicologoIdioma.objects.select_related(
            "id_psicologo",
            "id_idioma",
            "id_estado",
        ).order_by("id_psicologo__nombres", "id_idioma__dsc_idioma")

        queryset = self.get_owner_filtered_queryset(queryset)

        query = self.request.GET.get("q", "").strip()
        if query:
            queryset = queryset.filter(
                Q(id_psicologo__nombres__icontains=query)
                | Q(id_idioma__dsc_idioma__icontains=query)
                | Q(id_estado__dsc_estado__icontains=query)
            )

        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["query"] = self.request.GET.get("q", "").strip()
        context["total_resultados"] = self.object_list.count()
        context["mostrar_columna_psicologo"] = self.user_is_staff()
        return context

    def get_export_columns(self):
        columns = []
        if self.user_is_staff():
            columns.append(("Psicologo", lambda idioma: idioma.id_psicologo.nombres))
        columns.extend(
            [
                ("Idioma", lambda idioma: idioma.id_idioma),
                ("Estado", lambda idioma: idioma.id_estado),
            ]
        )
        return columns


class PsicologoIdiomaCreateView(PsicologoOwnerOrStaffMixin, CreateView):
    model = PsicologoIdioma
    form_class = PsicologoIdiomaForm
    template_name = "psicologo/idioma_form.html"
    success_url = reverse_lazy("usuario:psicologo_idioma_list")

    def form_valid(self, form):
        messages.success(self.request, "Idioma creado correctamente.")
        return super().form_valid(form)


class PsicologoIdiomaUpdateView(PsicologoOwnerOrStaffMixin, UpdateView):
    model = PsicologoIdioma
    form_class = PsicologoIdiomaForm
    template_name = "psicologo/idioma_form.html"
    success_url = reverse_lazy("usuario:psicologo_idioma_list")

    def get_queryset(self):
        queryset = PsicologoIdioma.objects.select_related("id_psicologo")
        return self.get_owner_filtered_queryset(queryset)

    def form_valid(self, form):
        messages.success(self.request, "Idioma actualizado correctamente.")
        return super().form_valid(form)


class PsicologoIdiomaDeleteView(EstadoToggleMixin, PsicologoOwnerOrStaffMixin, DeleteView):
    model = PsicologoIdioma
    template_name = "psicologo/idioma_confirm_delete.html"
    context_object_name = "idioma"
    success_url = reverse_lazy("usuario:psicologo_idioma_list")
    activate_success_message = "Idioma activado correctamente."
    deactivate_success_message = "Idioma dado de baja correctamente."

    def get_queryset(self):
        queryset = PsicologoIdioma.objects.select_related("id_psicologo")
        return self.get_owner_filtered_queryset(queryset)
    
    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.pop("user", None)
        kwargs.pop("psicologo", None)
        return kwargs
    

class PsicologoSobreMiUpdateView(PsicologoPerfilOwnerOrStaffMixin, UpdateView):
    model = Psicologo
    form_class = PsicologoSobreMiForm
    template_name = "psicologo/psicologo_sobre_mi_form.html"
    context_object_name = "psicologo"

    def get_success_url(self):
        return reverse_lazy("usuario:psicologo_detail", kwargs={"pk": self.object.pk})

    def form_valid(self, form):
        messages.success(self.request, "Tu presentación quedó guardada.")
        return super().form_valid(form)


class PsicologoAtencionUpdateView(PsicologoPerfilOwnerOrStaffMixin, UpdateView):
    """Precio base de la sesion. Lo usa el staff; el psicologo lo carga en Cobros."""

    model = Psicologo
    form_class = PsicologoAtencionForm
    template_name = "psicologo/psicologo_atencion_form.html"
    context_object_name = "psicologo"

    def get_success_url(self):
        es_staff = self.request.user.is_staff or self.request.user.is_superuser
        destino = "usuario:psicologo_detail" if es_staff else "usuario:psicologo_atencion_update"
        return reverse(destino, kwargs={"pk": self.object.pk})

    def form_valid(self, form):
        messages.success(self.request, "Valor de la sesión actualizado.")
        return super().form_valid(form)


class PacienteSobreMiUpdateView(PacientePerfilOwnerOrStaffMixin, UpdateView):
    model = Paciente
    form_class = PacienteSobreMiForm
    template_name = "paciente/paciente_sobre_mi_form.html"
    context_object_name = "paciente"

    def get_success_url(self):
        return reverse_lazy("usuario:paciente_detail", kwargs={"pk": self.object.pk})

    def form_valid(self, form):
        messages.success(self.request, "Sobre mí actualizado correctamente.")
        return super().form_valid(form)

