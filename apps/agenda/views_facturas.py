"""Pantallas de facturacion del psicologo (ver facturas.py)."""

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views import View

from apps.usuario.invitaciones import PsicologoActivoRequiredMixin

from . import arca, facturas, pdfs
from .forms import DatosFacturacionForm, FacturaForm
from .models import Factura
from .views import _CuentaPsicologoView


class FacturasView(PsicologoActivoRequiredMixin, View):
    def get(self, request):
        psicologo = self.get_psicologo()
        lista = facturas.del_ambiente().filter(psicologo=psicologo).select_related("turno__paciente").prefetch_related("notas")
        return render(
            request,
            "agenda/facturas.html",
            {
                "datos": facturas.datos_de(psicologo),
                "configurado": arca.esta_configurado(),
                "prueba": not settings.ARCA_PRODUCCION,
                "facturas": Paginator(lista, 20).get_page(request.GET.get("pagina")),
            },
        )


class DatosFacturacionView(PsicologoActivoRequiredMixin, View):
    """Los datos fiscales y la autorizacion en ARCA. Al guardar se prueba la conexion."""

    def _render(self, request, form, datos):
        return render(
            request,
            "agenda/facturacion_datos.html",
            {
                "form": form,
                "datos": datos,
                "configurado": arca.esta_configurado(),
                "cuit_menteclara": settings.ARCA_CUIT,
                "prueba": not settings.ARCA_PRODUCCION,
            },
        )

    def get(self, request):
        psicologo = self.get_psicologo()
        datos = facturas.datos_de(psicologo)
        inicial = {"razon_social": psicologo.nombres, "cuit": psicologo.cuil}
        return self._render(request, DatosFacturacionForm(instance=datos, initial=None if datos else inicial), datos)

    def post(self, request):
        psicologo = self.get_psicologo()
        form = DatosFacturacionForm(request.POST, instance=facturas.datos_de(psicologo))
        if not form.is_valid():
            return self._render(request, form, facturas.datos_de(psicologo))
        datos = form.save(commit=False)
        datos.psicologo, datos.verificado_en = psicologo, None
        datos.save()
        if not arca.esta_configurado():
            messages.success(request, "Datos guardados. Te avisamos cuando se pueda facturar.")
            return redirect("agenda:facturas")
        try:
            facturas.probar_conexion(datos)
        except arca.ArcaError as exc:
            form.add_error(None, f"Guardamos tus datos, pero falta un paso: {exc}")
            return self._render(request, form, datos)
        messages.success(request, "Listo: ARCA confirmó la autorización. Ya podés facturar tus sesiones.")
        return redirect("agenda:facturas")


class FacturarView(_CuentaPsicologoView):
    def _render(self, request, turno, form):
        return render(
            request, "agenda/facturar.html", {"turno": turno, "form": form, "prueba": not settings.ARCA_PRODUCCION}
        )

    def _revisar(self, request, turno):
        if not facturas.puede_facturar(turno.psicologo):
            messages.info(request, "Para facturar, primero completá tus datos y autorizá a MenteClara en ARCA.")
            return redirect("agenda:facturacion_datos")
        if turno.facturado or not facturas.se_puede_facturar(turno):
            messages.error(request, "Esta sesión ya tiene factura, o todavía no se puede facturar.")
            return redirect("agenda:cuenta", paciente_pk=turno.paciente_id)
        return None

    def get(self, request, pk):
        turno = self.get_cuenta(pk)
        inicial = {"nombre": turno.paciente.nombres, "documento": turno.paciente.dni_contacto}
        return self._revisar(request, turno) or self._render(request, turno, FacturaForm(initial=inicial))

    def post(self, request, pk):
        turno = self.get_cuenta(pk)
        freno = self._revisar(request, turno)
        if freno:
            return freno
        form = FacturaForm(request.POST)
        if form.is_valid():
            try:
                factura = facturas.emitir(
                    turno,
                    nombre=form.cleaned_data["nombre"],
                    doc_nro=form.cleaned_data["documento"],
                    condicion_iva=form.cleaned_data["condicion_iva"],
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, f"Factura C {factura.numero_completo} aprobada por ARCA.")
                return redirect("agenda:facturas")
        return self._render(request, turno, form)


class _FacturaAccionView(PsicologoActivoRequiredMixin, View):
    def post(self, request, pk):
        factura = get_object_or_404(facturas.del_ambiente(), pk=pk, psicologo=self.get_psicologo())
        try:
            messages.success(request, self.hacer(factura))
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        return redirect("agenda:facturas")


class FacturaAnularView(_FacturaAccionView):
    def hacer(self, factura):
        nota = facturas.anular(factura)
        return f"Factura anulada con la nota de crédito C {nota.numero_completo}."


class FacturaReintentarView(_FacturaAccionView):
    def hacer(self, factura):
        factura = facturas.reintentar(factura)
        return f"{factura} aprobada por ARCA."


class FacturaPdfView(LoginRequiredMixin, View):
    """La bajan el psicologo que la hizo y el paciente de la sesion."""

    def get(self, request, pk):
        factura = get_object_or_404(
            Factura.objects.select_related("psicologo", "turno__paciente", "participacion__paciente", "asociada"), pk=pk, estado=Factura.APROBADA
        )
        username = str(request.user.username)
        if not username.isdigit() or int(username) not in (factura.psicologo.dni, factura.cuenta.paciente.dni):
            raise Http404
        return pdfs.factura_pdf(factura).respuesta(f"{factura.get_tipo_display()}-{factura.numero_completo}")
