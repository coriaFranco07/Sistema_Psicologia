"""Importar pacientes desde un Excel o un .csv.

Primero se muestra lo que se va a cargar y recien despues se confirma. Cada fila crea un
paciente sin cuenta (ver fichas.py); los repetidos y las filas con errores se saltean.
"""

import json
import re
import unicodedata
from decimal import Decimal, InvalidOperation

from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.views import View

from apps.core import planillas

from .fichas import FichaPacienteForm, crear_ficha, solo_numeros
from .invitaciones import PsicologoActivoRequiredMixin

MAX_FILAS = 500
# En orden: la primera columna que coincide se queda con el dato.
COLUMNAS = (
    ("nombre", ("nombre",)),
    ("apellido", ("apellido",)),
    ("telefono", ("celular", "whatsapp", "telefono", "tel", "movil")),
    ("email", ("email", "mail", "correo")),
    ("dni", ("dni", "documento")),
    ("precio", ("precio", "honorario", "valor", "arancel", "importe")),
    ("nombre", ("paciente",)),
)
PLANTILLA = [
    ["Nombre", "Apellido", "Teléfono", "Email", "DNI", "Precio"],
    ["Ana", "Ejemplo", "351 555 1234", "ana@ejemplo.com", 30111222, 30000],
]


class ImportadoForm(FichaPacienteForm):
    """Como el alta a mano, pero el telefono puede faltar y puede venir el precio."""

    precio = forms.DecimalField(required=False, min_value=0, max_digits=10, decimal_places=2)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["contacto_telefono"].required = False

    def clean_contacto_telefono(self):
        return super().clean_contacto_telefono() if self.cleaned_data["contacto_telefono"].strip() else ""


def _normalizar(texto):
    texto = unicodedata.normalize("NFD", texto.lower())
    return re.sub(r"[^a-z ]", "", "".join(c for c in texto if not unicodedata.combining(c))).strip()


def _encabezado(fila):
    """{dato: columna} o {} si esa fila no son titulos."""
    columnas = {}
    for indice, celda in enumerate(fila):
        palabras = re.sub(r"[^a-z]", " ", _normalizar(celda)).split()
        if len(palabras) > 4:
            continue
        for dato, claves in COLUMNAS:
            if dato not in columnas and any(p.startswith(clave) for p in palabras for clave in claves):
                columnas[dato] = indice
                break
    return columnas if ("nombre" in columnas or "apellido" in columnas) and len(columnas) > 1 else {}


def _precio(texto):
    texto = re.sub(r"[^\d.,]", "", texto)
    if "," in texto:
        texto = texto.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", texto):
        texto = texto.replace(".", "")
    try:
        return str(Decimal(texto).quantize(Decimal("0.01"))) if texto else ""
    except InvalidOperation:
        return ""


def interpretar(filas):
    """Filas de la planilla -> datos para ImportadoForm. Lanza PlanillaError."""
    filas = [f for f in filas if any(f)]
    inicio, columnas = next(((i, c) for i, f in enumerate(filas[:15]) if (c := _encabezado(f))), (0, {}))
    if not columnas:
        raise planillas.PlanillaError(
            "No encontramos los títulos de las columnas. La planilla tiene que tener al menos Nombre y Teléfono, Email o DNI."
        )
    datos = []
    for fila in filas[inicio + 1:]:
        def valor(dato):
            indice = columnas.get(dato)
            return fila[indice] if indice is not None and indice < len(fila) else ""  # noqa: B023

        nombre = f"{valor('nombre')} {valor('apellido')}"
        if "apellido" not in columnas and valor("nombre").count(",") == 1:
            nombre = " ".join(reversed(valor("nombre").split(",")))  # "Perez, Ana"
        nombre = " ".join(nombre.split())
        if not nombre:
            continue
        datos.append(
            {
                "nombres": nombre,
                "contacto_telefono": valor("telefono"),
                "contacto_email": valor("email").lower(),
                "contacto_dni": solo_numeros(valor("dni")),
                "precio": _precio(valor("precio")),
            }
        )
    if not datos:
        raise planillas.PlanillaError("La planilla no tiene pacientes debajo de los títulos.")
    if len(datos) > MAX_FILAS:
        raise planillas.PlanillaError(f"Podés importar hasta {MAX_FILAS} pacientes por vez. Dividí la planilla en partes.")
    return datos


def revisar(psicologo, datos):
    """[(datos, form, error)] en el orden de la planilla, con los repetidos marcados."""
    vistos, resultado = set(), []
    for fila in datos:
        form = ImportadoForm(fila, psicologo=psicologo)
        error = "" if form.is_valid() else " ".join(m for lista in form.errors.values() for m in lista)
        if not error:
            claves = {(fila["nombres"].lower(), solo_numeros(fila["contacto_telefono"]))}
            if fila["contacto_dni"]:
                claves.add(fila["contacto_dni"])
            error = "Está repetido en la planilla." if claves & vistos else ""
            vistos |= claves
        resultado.append((fila, form, error))
    return resultado


@transaction.atomic
def importar(psicologo, revisados):
    creados = 0
    for _, form, error in revisados:
        if error:
            continue
        vinculo = crear_ficha(psicologo, form.save(commit=False))
        if form.cleaned_data["precio"] is not None:
            vinculo.precio_sesion = form.cleaned_data["precio"]
            vinculo.save(update_fields=["precio_sesion"])
        creados += 1
    return creados


class ImportarPacientesView(PsicologoActivoRequiredMixin, View):
    template_name = "paciente/importar.html"

    def get(self, request):
        if "plantilla" in request.GET:
            response = HttpResponse(planillas.escribir({"Pacientes": PLANTILLA}), content_type=planillas.TIPO_XLSX)
            response["Content-Disposition"] = 'attachment; filename="pacientes-menteclara.xlsx"'
            return response
        return render(request, self.template_name)

    def post(self, request):
        psicologo = self.get_psicologo()
        try:
            if "confirmar" in request.POST:
                return self._confirmar(request, psicologo)
            archivo = request.FILES.get("archivo")
            if archivo is None:
                raise planillas.PlanillaError("Elegí la planilla.")
            datos = interpretar(planillas.leer(archivo))
        except planillas.PlanillaError as exc:
            return render(request, self.template_name, {"error": str(exc)})
        revisados = revisar(psicologo, datos)
        listos = [fila for fila, _, error in revisados if not error]
        return render(
            request,
            self.template_name,
            {"revisados": revisados, "listos": len(listos), "salteados": len(revisados) - len(listos),
             "datos": json.dumps(listos)},
        )

    def _confirmar(self, request, psicologo):
        # Los datos vuelven del navegador: se validan de nuevo, como si fueran cargados a mano.
        try:
            datos = json.loads(request.POST["confirmar"])
            datos = [{campo: str(fila[campo]) for campo in (*FichaPacienteForm.Meta.fields, "precio")} for fila in datos]
        except (ValueError, KeyError, TypeError) as exc:
            raise planillas.PlanillaError("No pudimos leer los datos. Subí la planilla de nuevo.") from exc
        try:
            creados = importar(psicologo, revisar(psicologo, datos[:MAX_FILAS]))
        except ValidationError as exc:
            raise planillas.PlanillaError(" ".join(exc.messages)) from exc
        if creados:
            messages.success(request, f"Importamos {creados} paciente{'s' if creados > 1 else ''}. No les mandamos ningún aviso.")
        else:
            messages.info(request, "No había pacientes nuevos para importar.")
        return redirect("usuario:psicologo_paciente_list")
