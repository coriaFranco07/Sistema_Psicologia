"""Texto del consentimiento informado. Si se cambia, subir VERSION: cada
aceptacion guarda una copia del texto que la persona leyo."""

VERSION = "2026-12"

TEXTO = """Quién te atiende
{profesional}. {matricula}

De qué se trata
El tratamiento psicológico consiste en entrevistas periódicas en las que se trabaja sobre el motivo de tu consulta. El profesional te va a explicar los objetivos, la modalidad de trabajo, la frecuencia y las alternativas posibles, y podés hacerle todas las preguntas que necesites, ahora o más adelante.

Beneficios y riesgos
Puede ayudarte a sentirte mejor y a manejar situaciones difíciles, pero no se puede garantizar un resultado. En algunos momentos hablar de ciertos temas puede generar malestar: es importante que se lo cuentes al profesional.

Confidencialidad
Lo que hables es secreto profesional. Solo puede dejar de serlo en los casos que prevé la ley, por ejemplo si hay un riesgo serio para tu vida o la de otra persona, o si lo ordena un juez.

Historia clínica
El profesional lleva una historia clínica digital, cifrada. Es tuya: podés pedir una copia cuando quieras y tiene que entregártela dentro de las 48 horas.

Sesiones virtuales
En la modalidad virtual es importante que estés en un lugar privado, con buena conexión, y que ninguna de las partes grabe la sesión sin acuerdo previo. Si se corta la comunicación, el profesional va a intentar retomar el contacto. La atención virtual no sirve para emergencias: ante un peligro inmediato llamá al 911 o al 107, o andá a la guardia más cercana.

Tu decisión
Este consentimiento es voluntario. Podés interrumpir el tratamiento o revocar este consentimiento en cualquier momento, sin dar explicaciones y sin perder tu derecho a ser atendido o atendida."""


VERSION_CONJUNTO = "conjunto-2026-12"

TEXTO_CONJUNTO = """Quién los atiende
{profesional}. {matricula}

De qué se trata
Vas a participar de sesiones junto con otras personas. El profesional trabaja con el vínculo entre ustedes y no toma partido por ninguna.

Lo que se habla en conjunto
Todos los que participan escuchan lo que se dice. Te pedimos no contarlo afuera ni grabarlo, pero el profesional no puede garantizar lo que hagan los demás.

Lo que contás a solas
Lo que hables en una sesión individual o por el chat queda en tu historia individual. El profesional no se lo cuenta a los demás sin tu permiso, salvo en los casos que prevé la ley. Puede proponerte hablarlo en conjunto si es importante para el tratamiento.

Historia clínica
Las sesiones conjuntas tienen una historia separada de la tuya. Para entregar una copia se pide autorización a todos los que participaron.

Pago
Acordaron esta forma de pago: {forma_pago}. No vas a ver los pagos ni las deudas de los otros.

Si se separan o alguien deja de venir
Cualquiera puede dejar las sesiones cuando quiera. La historia ya escrita se conserva y las reglas de confidencialidad siguen valiendo."""


def texto_para(psicologo, grupo=None):
    matricula = f"{psicologo.matricula_texto}." if psicologo.matricula_nro else "Matrícula: consultala con el profesional."
    if grupo is not None:
        return TEXTO_CONJUNTO.format(
            profesional=psicologo.nombres, matricula=matricula, forma_pago=grupo.get_forma_pago_display().lower()
        )
    return TEXTO.format(profesional=psicologo.nombres, matricula=matricula)
