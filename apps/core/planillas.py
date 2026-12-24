"""Leer y escribir planillas (.xlsx y .csv) sin dependencias.

Un .xlsx es un zip con XML. Solo se usan valores: nada de formulas ni macros.
"""

import csv
import io
import re
import zipfile
from datetime import date, datetime
from decimal import Decimal
from xml.etree import ElementTree
from xml.sax.saxutils import escape

MAX_BYTES = 5 * 1024 * 1024
MAX_DESCOMPRIMIDO = 60 * 1024 * 1024
TIPO_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_NS_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


class PlanillaError(Exception):
    """El mensaje se le muestra a la persona."""


def leer(archivo):
    """Filas de la primera hoja, como listas de textos. `archivo` es un UploadedFile."""
    if archivo.size > MAX_BYTES:
        raise PlanillaError("El archivo es muy grande. El máximo es 5 MB.")
    datos = archivo.read()
    if datos.startswith(b"PK"):
        try:
            return _leer_xlsx(datos)
        except (zipfile.BadZipFile, ElementTree.ParseError, KeyError, ValueError, IndexError) as exc:
            raise PlanillaError("No pudimos leer la planilla. Abrila en Excel y volvé a guardarla.") from exc
    if datos.startswith(b"\xd0\xcf\x11\xe0"):
        raise PlanillaError("Es un Excel viejo (.xls) o con contraseña. Guardalo como .xlsx y volvé a subirlo.")
    return _leer_csv(datos)


def _leer_csv(datos):
    if b"\x00" in datos:
        raise PlanillaError("Ese archivo no es una planilla. Subí un Excel (.xlsx) o un .csv.")
    try:
        texto = datos.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto = datos.decode("cp1252", errors="replace")
    primera = texto.split("\n", 1)[0]
    separador = max(";,\t", key=primera.count)
    return [[celda.strip() for celda in fila] for fila in csv.reader(io.StringIO(texto), delimiter=separador)]


def _columna(referencia):
    numero = 0
    for letra in re.match(r"[A-Z]+", referencia).group():
        numero = numero * 26 + ord(letra) - 64
    return numero - 1


def _texto(nodo):
    return "".join(t.text or "" for t in nodo.iter(f"{_NS}t"))


def _numero(valor):
    """Excel guarda 3515551234 como 3.515551234E9."""
    numero = Decimal(valor)
    return str(int(numero)) if numero == numero.to_integral_value() else format(numero.normalize(), "f")


def _leer_xlsx(datos):
    with zipfile.ZipFile(io.BytesIO(datos)) as z:
        if sum(info.file_size for info in z.infolist()) > MAX_DESCOMPRIMIDO:
            raise PlanillaError("La planilla es muy grande.")
        nombres = set(z.namelist())
        compartidos = []
        if "xl/sharedStrings.xml" in nombres:
            compartidos = [_texto(si) for si in ElementTree.fromstring(z.read("xl/sharedStrings.xml")).iter(f"{_NS}si")]
        libro = ElementTree.fromstring(z.read("xl/workbook.xml"))
        relaciones = {
            r.get("Id"): r.get("Target") for r in ElementTree.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        }
        hojas = [h for h in libro.iter(f"{_NS}sheet") if h.get("state") in (None, "visible")]
        destino = relaciones[hojas[0].get(f"{_NS_REL}id")]
        ruta = destino.lstrip("/") if destino.startswith("/") else f"xl/{destino}"
        filas = []
        for fila in ElementTree.fromstring(z.read(ruta)).iter(f"{_NS}row"):
            celdas = []
            for celda in fila.iter(f"{_NS}c"):
                columna = _columna(celda.get("r")) if celda.get("r") else len(celdas)
                if columna > 200:
                    continue
                celdas.extend([""] * (columna + 1 - len(celdas)))
                tipo, valor = celda.get("t", "n"), celda.findtext(f"{_NS}v") or ""
                if tipo == "s":
                    valor = compartidos[int(valor)]
                elif tipo == "inlineStr":
                    valor = _texto(celda)
                elif tipo == "n" and valor:
                    valor = _numero(valor)
                elif tipo == "e":
                    valor = ""
                celdas[columna] = valor.strip()
            filas.append(celdas)
        return filas


# --- Escritura --------------------------------------------------------------

def _letra(columna):
    letras = ""
    columna += 1
    while columna:
        columna, resto = divmod(columna - 1, 26)
        letras = chr(65 + resto) + letras
    return letras


def _celda(referencia, valor, estilo):
    if valor is None or valor == "":
        return ""
    if isinstance(valor, bool):
        valor = "Sí" if valor else "No"
    if isinstance(valor, (int, float, Decimal)):
        return f'<c r="{referencia}"{estilo}><v>{valor}</v></c>'
    if isinstance(valor, datetime):
        valor = f"{valor:%d/%m/%Y %H:%M}"
    elif isinstance(valor, date):
        valor = f"{valor:%d/%m/%Y}"
    texto = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "", str(valor))[:32767]
    return f'<c r="{referencia}" t="inlineStr"{estilo}><is><t xml:space="preserve">{escape(texto)}</t></is></c>'


def _hoja(filas):
    anchos = {}
    cuerpo = []
    for n, fila in enumerate(filas, 1):
        celdas = []
        for c, valor in enumerate(fila):
            anchos[c] = min(max(anchos.get(c, 10), len(str(valor if valor is not None else "")) + 2), 60)
            celdas.append(_celda(f"{_letra(c)}{n}", valor, ' s="1"' if n == 1 else ""))
        cuerpo.append(f'<row r="{n}">{"".join(celdas)}</row>')
    columnas = "".join(f'<col min="{c + 1}" max="{c + 1}" width="{a}" customWidth="1"/>' for c, a in anchos.items())
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<worksheet xmlns="{_NS[1:-1]}">'
        '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
        f'{f"<cols>{columnas}</cols>" if columnas else ""}<sheetData>{"".join(cuerpo)}</sheetData></worksheet>'
    )


def escribir(hojas):
    """{nombre de hoja: filas} -> bytes de un .xlsx. La primera fila va en negrita."""
    tipos, lista, relaciones = [], [], []
    base = "http://schemas.openxmlformats.org"
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as z:
        for n, (nombre, filas) in enumerate(hojas.items(), 1):
            nombre = escape(re.sub(r"[\[\]:*?/\\]", " ", nombre)[:31], {'"': "&quot;"})
            tipos.append(f'<Override PartName="/xl/worksheets/sheet{n}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>')
            lista.append(f'<sheet name="{nombre}" sheetId="{n}" r:id="rId{n}"/>')
            relaciones.append(f'<Relationship Id="rId{n}" Type="{base}/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{n}.xml"/>')
            z.writestr(f"xl/worksheets/sheet{n}.xml", _hoja(filas))
        z.writestr("[Content_Types].xml", f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="{base}/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>{"".join(tipos)}</Types>')
        z.writestr("_rels/.rels", f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="{base}/package/2006/relationships"><Relationship Id="rId1" Type="{base}/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr("xl/workbook.xml", f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="{_NS[1:-1]}" xmlns:r="{_NS_REL[1:-1]}"><sheets>{"".join(lista)}</sheets></workbook>')
        relaciones.append(f'<Relationship Id="rIdE" Type="{base}/officeDocument/2006/relationships/styles" Target="styles.xml"/>')
        z.writestr("xl/_rels/workbook.xml.rels", f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="{base}/package/2006/relationships">{"".join(relaciones)}</Relationships>')
        z.writestr("xl/styles.xml", f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><styleSheet xmlns="{_NS[1:-1]}"><fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts><fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills><borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders><cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/><xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/></cellXfs></styleSheet>')
    return salida.getvalue()
