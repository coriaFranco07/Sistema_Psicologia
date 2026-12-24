"""PDF con la imagen de MenteClara: logo, tipografia y gama violeta.

Todos los documentos descargables salen de aca, para que se vean iguales:

    doc = Documento("Constancia de sesiones", subtitulo="Diciembre 2026")
    doc.datos([("Paciente", "Ana"), ("DNI", "30.000.000")])
    doc.seccion("Sesiones")
    doc.tabla(["Fecha", "Hora"], filas)
    return doc.respuesta("constancia")
"""

import io
from pathlib import Path
from xml.sax.saxutils import escape

from django.conf import settings
from django.http import HttpResponse
from django.utils import timezone
from django.utils.text import slugify
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib.colors import HexColor, white
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import (
    BaseDocTemplate,
    CondPageBreak,
    Frame,
    HRFlowable,
    KeepTogether,
    NextPageTemplate,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

MARCA = HexColor("#6d3df0")
MARCA_OSCURA = HexColor("#4f24c7")
MARCA_CLARA = HexColor("#b694ff")
TINTA = HexColor("#26184a")
TEXTO = HexColor("#3b3358")
GRIS = HexColor("#6c658a")
LILA = HexColor("#f4efff")
LILA_SUAVE = HexColor("#fbf9ff")
LINEA = HexColor("#ddd0ff")

LOGO = Path(settings.BASE_DIR) / "static" / "images" / "MenteClara_sinFondo.png"
FUENTES = Path(settings.BASE_DIR) / "static" / "fonts"

MARGEN = 18 * mm
ALTO_PORTADA = 40 * mm
ALTO_ENCABEZADO = 20 * mm


def _registrar_fuentes():
    if "MC" in pdfmetrics.getRegisteredFontNames():
        return
    for nombre, peso in (("MC", 400), ("MC-Medium", 500), ("MC-Bold", 700), ("MC-Extra", 800)):
        pdfmetrics.registerFont(TTFont(nombre, str(FUENTES / f"PlusJakartaSans-{peso}.ttf")))
    pdfmetrics.registerFontFamily("MC", normal="MC", bold="MC-Bold", italic="MC", boldItalic="MC-Bold")


def _texto(valor):
    return escape(str(valor if valor is not None else "")).replace("\r\n", "\n").replace("\n", "<br/>")


class _CanvasNumerado(Canvas):
    """Escribe "Pagina X de Y": guarda las paginas y las numera al final."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._paginas = []

    def showPage(self):
        self._paginas.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._paginas)
        for estado in self._paginas:
            self.__dict__.update(estado)
            self.setFont("MC-Medium", 7.5)
            self.setFillColor(GRIS)
            self.drawRightString(self._pagesize[0] - MARGEN, 9.5 * mm, f"Página {self._pageNumber} de {total}")
            super().showPage()
        super().save()


class Documento:
    def __init__(self, titulo, *, subtitulo="", etiqueta="", pie="", apaisado=False):
        _registrar_fuentes()
        self.titulo = titulo
        self.subtitulo = subtitulo
        self.etiqueta = etiqueta
        self.pie = pie or "Emitido desde MenteClara."
        self.pagina = landscape(A4) if apaisado else A4
        self.ancho = self.pagina[0] - 2 * MARGEN
        self.partes = [NextPageTemplate("siguiente")]
        base = ParagraphStyle("base", fontName="MC", fontSize=9.6, leading=14.6, textColor=TEXTO)
        self.estilos = {
            "base": base,
            "seccion": ParagraphStyle("seccion", base, fontName="MC-Extra", fontSize=12.5, leading=16, textColor=MARCA_OSCURA, spaceBefore=13, spaceAfter=6),
            "subtitulo": ParagraphStyle("subtitulo", base, fontName="MC-Bold", fontSize=9.8, leading=14, textColor=TINTA, spaceBefore=7, spaceAfter=2),
            "etiqueta": ParagraphStyle("etiqueta", base, fontName="MC-Medium", fontSize=7.6, leading=10, textColor=GRIS),
            "valor": ParagraphStyle("valor", base, fontName="MC-Bold", fontSize=9.6, leading=13, textColor=TINTA),
            "nota": ParagraphStyle("nota", base, fontSize=8, leading=11.6, textColor=GRIS),
            "celda": ParagraphStyle("celda", base, fontSize=8.6, leading=11.8),
            "cabecera": ParagraphStyle("cabecera", base, fontName="MC-Bold", fontSize=8.4, leading=11, textColor=white),
            "derecha": ParagraphStyle("derecha", base, fontName="MC-Medium", fontSize=8, leading=12, textColor=GRIS, alignment=TA_RIGHT),
            "firma": ParagraphStyle("firma", base, fontSize=8.6, leading=12, alignment=TA_CENTER, textColor=TINTA),
        }

    # --- Contenido -----------------------------------------------------------
    def seccion(self, texto):
        self.partes += [CondPageBreak(32 * mm), Paragraph(_texto(texto), self.estilos["seccion"])]
        return self

    def subtitulo_texto(self, titulo, texto):
        """Un titulo chico con su parrafo abajo (no imprime nada si no hay texto)."""
        if texto:
            self.partes += [CondPageBreak(18 * mm), Paragraph(_texto(titulo), self.estilos["subtitulo"])]
            self.parrafo(texto)
        return self

    def parrafo(self, texto, *, estilo="base", espacio=5):
        for bloque in str(texto or "").replace("\r\n", "\n").split("\n\n"):
            if bloque.strip():
                self.partes += [Paragraph(_texto(bloque.strip()), self.estilos[estilo]), Spacer(1, espacio)]
        return self

    def rico(self, marcado, *, espacio=6):
        """Parrafo con <b>...</b>. Quien llama tiene que escapar los datos."""
        self.partes += [Paragraph(marcado, self.estilos["base"]), Spacer(1, espacio)]
        return self

    def nota(self, texto):
        self.partes.append(Spacer(1, 4))
        return self.parrafo(texto, estilo="nota", espacio=3)

    def datos(self, pares, *, columnas=3):
        """Ficha de datos: etiqueta chica arriba y el valor abajo."""
        pares = [(e, v) for e, v in pares if v not in (None, "")]
        if not pares:
            return self
        celdas = [[Paragraph(_texto(e), self.estilos["etiqueta"]), Paragraph(_texto(v), self.estilos["valor"])] for e, v in pares]
        while len(celdas) % columnas:
            celdas.append("")
        filas = [celdas[i:i + columnas] for i in range(0, len(celdas), columnas)]
        tabla = Table(filas, colWidths=[self.ancho / columnas] * columnas)
        tabla.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), LILA_SUAVE),
                    ("BOX", (0, 0), (-1, -1), 0.8, LINEA),
                    ("ROUNDEDCORNERS", [8, 8, 8, 8]),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 11),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                    ("TOPPADDING", (0, 0), (-1, -1), 7),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                ]
            )
        )
        self.partes += [tabla, Spacer(1, 8)]
        return self

    def tabla(self, columnas, filas, *, anchos=None, vacio="Sin registros."):
        filas = [list(fila) for fila in filas]
        if not filas:
            return self.parrafo(vacio, estilo="nota")
        if anchos is None:
            anchos = self._anchos_por_contenido(columnas, filas)
        total = float(sum(anchos))
        datos = [[Paragraph(_texto(c), self.estilos["cabecera"]) for c in columnas]]
        datos += [[Paragraph(_texto(v), self.estilos["celda"]) for v in fila] for fila in filas]
        tabla = Table(datos, colWidths=[self.ancho * a / total for a in anchos], repeatRows=1)
        tabla.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), MARCA_OSCURA),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [white, LILA_SUAVE]),
                    ("LINEBELOW", (0, 1), (-1, -1), 0.5, LINEA),
                    ("BOX", (0, 0), (-1, -1), 0.6, LINEA),
                    ("ROUNDEDCORNERS", [7, 7, 7, 7]),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 8),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                    ("TOPPADDING", (0, 0), (-1, -1), 6),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ]
            )
        )
        self.partes += [tabla, Spacer(1, 8)]
        return self

    @staticmethod
    def _anchos_por_contenido(columnas, filas):
        anchos = []
        for i, columna in enumerate(columnas):
            largos = [len(str(fila[i] if fila[i] is not None else "")) for fila in filas[:200]]
            anchos.append(min(max(max(largos), len(str(columna)) + 2, 6), 34))
        return anchos

    def entrada(self, titulo, detalle, texto, *, nota=""):
        """Entrada de una linea de tiempo (una sesion): cabecera lila y texto que puede cortar de pagina."""
        cabecera = Table(
            [[Paragraph(_texto(titulo), self.estilos["valor"]), Paragraph(_texto(detalle), self.estilos["derecha"])]],
            colWidths=[self.ancho * 0.55, self.ancho * 0.45],
        )
        cabecera.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), LILA),
                    ("LINEBEFORE", (0, 0), (0, -1), 3, MARCA),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("LEFTPADDING", (0, 0), (0, -1), 10),
                    ("RIGHTPADDING", (-1, 0), (-1, -1), 10),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ]
            )
        )
        self.partes += [CondPageBreak(28 * mm), cabecera, Spacer(1, 5)]
        self.parrafo(texto)
        if nota:
            self.parrafo(nota, estilo="nota")
        self.partes.append(Spacer(1, 6))
        return self

    def aviso(self, texto):
        caja = Table([[Paragraph(_texto(texto), self.estilos["base"])]], colWidths=[self.ancho])
        caja.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), LILA),
                    ("ROUNDEDCORNERS", [8, 8, 8, 8]),
                    ("LEFTPADDING", (0, 0), (-1, -1), 12),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 12),
                    ("TOPPADDING", (0, 0), (-1, -1), 9),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
                ]
            )
        )
        self.partes += [Spacer(1, 4), caja, Spacer(1, 6)]
        return self

    def qr(self, contenido, *lineas):
        """Un codigo QR con texto al costado."""
        lado = 30 * mm
        codigo = QrCodeWidget(contenido, barLevel="M")
        x1, y1, x2, y2 = codigo.getBounds()
        dibujo = Drawing(lado, lado, transform=[lado / (x2 - x1), 0, 0, lado / (y2 - y1), 0, 0])
        dibujo.add(codigo)
        textos = [Paragraph(_texto(linea), self.estilos["valor"]) for linea in lineas]
        tabla = Table([[dibujo, textos]], colWidths=[lado + 6 * mm, self.ancho - lado - 6 * mm])
        tabla.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (0, 0), 0)]))
        self.partes += [Spacer(1, 6), KeepTogether([tabla])]
        return self

    def firma(self, *lineas):
        contenido = [
            Spacer(1, 26 * mm),
            Table(
                [["", [HRFlowable(width="100%", thickness=0.8, color=TINTA, spaceAfter=5)]
                  + [Paragraph(_texto(linea), self.estilos["firma"]) for linea in lineas if linea]]],
                colWidths=[self.ancho - 70 * mm, 70 * mm],
            ),
        ]
        self.partes.append(KeepTogether(contenido))
        return self

    # --- Marco de cada pagina --------------------------------------------------
    def _degrade(self, canvas, y, alto):
        ancho = self.pagina[0]
        canvas.saveState()
        recorte = canvas.beginPath()
        recorte.rect(0, y, ancho, alto)
        canvas.clipPath(recorte, stroke=0, fill=0)
        canvas.linearGradient(0, y, ancho, y, (MARCA_OSCURA, MARCA, MARCA_CLARA), (0, 0.55, 1), extend=False)
        canvas.restoreState()

    def _logo(self, canvas, x, y, alto):
        imagen = ImageReader(str(LOGO))
        ancho_px, alto_px = imagen.getSize()
        canvas.drawImage(imagen, x, y, width=alto * ancho_px / alto_px, height=alto, mask="auto")

    def _pie(self, canvas):
        canvas.setStrokeColor(LINEA)
        canvas.setLineWidth(0.7)
        canvas.line(MARGEN, 14.5 * mm, self.pagina[0] - MARGEN, 14.5 * mm)
        canvas.setFont("MC-Medium", 7.5)
        canvas.setFillColor(GRIS)
        emitido = timezone.localtime().strftime("%d/%m/%Y %H:%M")
        canvas.drawString(MARGEN, 9.5 * mm, f"{self.pie} {emitido} h")

    def _ajustar(self, texto, fuente, tamano, minimo, ancho):
        while tamano > minimo and pdfmetrics.stringWidth(texto, fuente, tamano) > ancho:
            tamano -= 0.5
        while len(texto) > 4 and pdfmetrics.stringWidth(texto, fuente, tamano) > ancho:
            texto = texto[:-2].rstrip("…") + "…"
        return texto, tamano

    def _portada(self, canvas, _doc):
        ancho, alto = self.pagina
        canvas.saveState()
        canvas.setFillColor(LILA)
        canvas.rect(0, alto - ALTO_PORTADA, ancho, ALTO_PORTADA, stroke=0, fill=1)
        canvas.setFillColor(HexColor("#e9deff"))
        recorte = canvas.beginPath()
        recorte.rect(0, alto - ALTO_PORTADA, ancho, ALTO_PORTADA)
        canvas.clipPath(recorte, stroke=0, fill=0)
        canvas.circle(ancho - 8 * mm, alto + 4 * mm, 34 * mm, stroke=0, fill=1)
        canvas.restoreState()
        canvas.saveState()
        self._degrade(canvas, alto - ALTO_PORTADA - 1.2 * mm, 1.2 * mm)
        self._logo(canvas, MARGEN - 8.5 * mm, alto - 32 * mm, 23 * mm)
        derecha, disponible = ancho - MARGEN, ancho - 2 * MARGEN - 56 * mm
        titulo, tamano = self._ajustar(self.titulo, "MC-Extra", 17, 11, disponible)
        canvas.setFillColor(TINTA)
        canvas.setFont("MC-Extra", tamano)
        canvas.drawRightString(derecha, alto - 19 * mm, titulo)
        if self.subtitulo:
            subtitulo, tamano = self._ajustar(self.subtitulo, "MC-Medium", 9.5, 7.5, disponible)
            canvas.setFont("MC-Medium", tamano)
            canvas.setFillColor(GRIS)
            canvas.drawRightString(derecha, alto - 25.5 * mm, subtitulo)
        if self.etiqueta:
            medida = pdfmetrics.stringWidth(self.etiqueta, "MC-Bold", 7.6) + 14
            canvas.setFillColor(MARCA)
            canvas.roundRect(derecha - medida, alto - 34.5 * mm, medida, 5.4 * mm, 2.7 * mm, stroke=0, fill=1)
            canvas.setFillColor(white)
            canvas.setFont("MC-Bold", 7.6)
            canvas.drawCentredString(derecha - medida / 2, alto - 32.7 * mm, self.etiqueta)
        self._pie(canvas)
        canvas.restoreState()

    def _siguiente(self, canvas, _doc):
        ancho, alto = self.pagina
        canvas.saveState()
        self._degrade(canvas, alto - 1.4 * mm, 1.4 * mm)
        self._logo(canvas, MARGEN - 4 * mm, alto - 15.5 * mm, 11.5 * mm)
        texto = f"{self.titulo}. {self.subtitulo}" if self.subtitulo else self.titulo
        texto, tamano = self._ajustar(texto, "MC-Medium", 8, 7, ancho - 2 * MARGEN - 36 * mm)
        canvas.setFont("MC-Medium", tamano)
        canvas.setFillColor(GRIS)
        canvas.drawRightString(ancho - MARGEN, alto - 11 * mm, texto)
        canvas.setStrokeColor(LINEA)
        canvas.line(MARGEN, alto - 17 * mm, ancho - MARGEN, alto - 17 * mm)
        self._pie(canvas)
        canvas.restoreState()

    # --- Salida -----------------------------------------------------------------
    def bytes(self):
        ancho, alto = self.pagina
        salida = io.BytesIO()
        plantilla = BaseDocTemplate(
            salida, pagesize=self.pagina, title=self.titulo, pdfVersion=(1, 4), author="MenteClara", creator="MenteClara", subject=self.subtitulo
        )

        def marco(nombre, reservado):
            return Frame(MARGEN, 19 * mm, self.ancho, alto - reservado - 19 * mm, id=nombre,
                         leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)

        plantilla.addPageTemplates(
            [
                PageTemplate("portada", [marco("portada", ALTO_PORTADA + 8 * mm)], onPage=self._portada),
                PageTemplate("siguiente", [marco("siguiente", ALTO_ENCABEZADO + 3 * mm)], onPage=self._siguiente),
            ]
        )
        plantilla.build(list(self.partes), canvasmaker=_CanvasNumerado)
        return salida.getvalue()

    def respuesta(self, nombre):
        response = HttpResponse(self.bytes(), content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{slugify(nombre) or "documento"}.pdf"'
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response
