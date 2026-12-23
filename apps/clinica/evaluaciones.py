"""Cuestionarios de libre uso: PHQ-9 y GAD-7 (Spitzer, Williams, Kroenke y col.).

Son una ayuda para el seguimiento: no reemplazan el diagnostico del profesional.
"""

from dataclasses import dataclass

OPCIONES = ((0, "Ningún día"), (1, "Varios días"), (2, "Más de la mitad de los días"), (3, "Casi todos los días"))


@dataclass(frozen=True)
class Cuestionario:
    codigo: str
    nombre: str
    tema: str
    consigna: str
    preguntas: tuple
    rangos: tuple  # (puntaje maximo del rango, texto)
    nota: str
    pregunta_riesgo: int | None = None

    @property
    def maximo(self):
        return len(self.preguntas) * 3

    def interpretar(self, puntaje):
        return next(texto for tope, texto in self.rangos if puntaje <= tope)


PHQ9 = Cuestionario(
    codigo="PHQ9",
    nombre="PHQ-9",
    tema="Estado de ánimo",
    consigna="Durante las últimas 2 semanas, ¿con qué frecuencia le han molestado los siguientes problemas?",
    preguntas=(
        "Poco interés o placer en hacer las cosas",
        "Se ha sentido decaído/a, deprimido/a o sin esperanzas",
        "Dificultad para dormirse o para mantener el sueño, o ha dormido demasiado",
        "Se ha sentido cansado/a o con poca energía",
        "Con poco apetito o ha comido en exceso",
        "Se ha sentido mal con usted mismo/a, o siente que es un fracaso o que se ha fallado a sí mismo/a o a su familia",
        "Dificultad para concentrarse en cosas como leer o mirar televisión",
        "Se ha movido o hablado tan lento que otras personas lo pudieron notar. O lo contrario: ha estado tan inquieto/a que se movía mucho más de lo habitual",
        "Ha pensado que estaría mejor muerto/a o en lastimarse de alguna manera",
    ),
    rangos=((4, "Mínimo"), (9, "Leve"), (14, "Moderado"), (19, "Moderadamente severo"), (27, "Severo")),
    nota="Rangos originales del instrumento. En la validación argentina (Urtasun y col., 2019) el punto de corte sugerido para detectar un episodio depresivo mayor es de 8 puntos o más.",
    pregunta_riesgo=8,
)

GAD7 = Cuestionario(
    codigo="GAD7",
    nombre="GAD-7",
    tema="Ansiedad",
    consigna="Durante las últimas 2 semanas, ¿con qué frecuencia le han molestado los siguientes problemas?",
    preguntas=(
        "Sentirse nervioso/a, ansioso/a o muy alterado/a",
        "No poder dejar de preocuparse o no poder controlar la preocupación",
        "Preocuparse demasiado por diferentes cosas",
        "Dificultad para relajarse",
        "Estar tan intranquilo/a que le cuesta quedarse quieto/a",
        "Molestarse o irritarse con facilidad",
        "Sentir miedo, como si algo terrible pudiera pasar",
    ),
    rangos=((4, "Mínimo"), (9, "Leve"), (14, "Moderado"), (21, "Severo")),
    nota="Un puntaje de 10 o más es el punto de corte habitual para profundizar la evaluación de ansiedad.",
)

CUESTIONARIOS = {c.codigo: c for c in (PHQ9, GAD7)}
CHOICES = [(c.codigo, f"{c.nombre} ({c.tema.lower()})") for c in CUESTIONARIOS.values()]
