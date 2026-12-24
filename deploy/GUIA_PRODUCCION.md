# Guía para poner MenteClara en producción

Esta guía es para un servidor Linux propio (VPS con Ubuntu 22.04 o 24.04). Un VPS de 2 GB de RAM alcanza para empezar; en Argentina, por ejemplo, DigitalOcean, Hetzner o Contabo cuestan entre 5 y 12 USD por mes.

## 0. Antes de empezar

- **Dominio** (ej. `menteclara.com.ar` en NIC Argentina), apuntando al IP del servidor (registro A).
- **Correo para mandar mails**: una cuenta de Gmail con "contraseña de aplicación" sirve para probar. Para producción conviene un servicio transaccional (Brevo, Amazon SES, Mailgun), porque Gmail limita los envíos y los manda a spam.
- **Aplicación de Mercado Pago** (solo si se van a cobrar señas): se crea en el panel de developers, tipo "Pagos online / Checkout Pro".
  - Habilitar OAuth.
  - Redirect URL: `https://TU-DOMINIO/agenda/mercadopago/callback/`.
  - De ahí salen `MP_CLIENT_ID`, `MP_CLIENT_SECRET` y la clave secreta de Webhooks.
- **Textos legales**: términos y condiciones y política de privacidad. El sistema guarda datos de salud, que son sensibles según la Ley 25.326, y la base tiene que inscribirse en la AAIP. Esto lo tiene que revisar un abogado; el sistema todavía no trae esas páginas.

## 1. Preparar el servidor

```bash
sudo apt update && sudo apt install -y python3.11 python3.11-venv postgresql nginx certbot python3-certbot-nginx git
sudo adduser --system --group --home /srv/menteclara menteclara
sudo mkdir -p /srv/menteclara/{media,logs,backups}
sudo chown -R menteclara:www-data /srv/menteclara
```

## 2. Base de datos (PostgreSQL)

```bash
sudo -u postgres createuser menteclara
sudo -u postgres createdb -O menteclara menteclara
sudo -u postgres psql -c "ALTER USER menteclara WITH PASSWORD 'UNA-CLAVE-LARGA';"
```

## 3. Código y dependencias

```bash
sudo -u menteclara git clone https://github.com/coriaFranco07/Sistema_Psicologia.git /srv/menteclara/app
sudo -u menteclara python3.11 -m venv /srv/menteclara/venv
sudo -u menteclara /srv/menteclara/venv/bin/pip install -r /srv/menteclara/app/requirements.txt
```

## 4. Configuración (`.env`)

```bash
sudo -u menteclara cp /srv/menteclara/app/.env.example /srv/menteclara/app/.env
sudo -u menteclara nano /srv/menteclara/app/.env
sudo chmod 600 /srv/menteclara/app/.env
```

Valores mínimos:

| Variable | Valor |
|---|---|
| `DJANGO_SECRET_KEY` | generarla con el comando que figura en el archivo |
| `DJANGO_DEBUG` | `false` |
| `DJANGO_ALLOWED_HOSTS` | `menteclara.com.ar` |
| `DJANGO_CSRF_TRUSTED_ORIGINS` / `WEBSOCKET_ALLOWED_ORIGINS` / `SITE_URL` | `https://menteclara.com.ar` |
| `DJANGO_BEHIND_PROXY` | `true` |
| `DATABASE_URL` | `postgres://menteclara:UNA-CLAVE-LARGA@localhost:5432/menteclara` |
| `DJANGO_MEDIA_ROOT` | `/srv/menteclara/media` |
| `MEDIA_X_ACCEL_PREFIX` | `/protected-media/` |
| `CORREO_OFICIAL` / `PASSWORD_CORREO` | la cuenta de envío |
| `AGENDA_ENCRYPTION_KEY` | generarla una vez y **no cambiarla nunca** (si cambia, los psicólogos tienen que volver a conectar Mercado Pago) |
| `CLINICA_ENCRYPTION_KEY` | cifra las historias clínicas y es **obligatoria**. Generarla una vez y guardar una copia fuera del servidor: si se pierde, las historias no se pueden recuperar |
| `MP_CLIENT_ID` / `MP_CLIENT_SECRET` / `MP_WEBHOOK_SECRET` | los de la aplicación de Mercado Pago |

## 5. Preparar la aplicación

```bash
cd /srv/menteclara/app
sudo -u menteclara /srv/menteclara/venv/bin/python manage.py migrate
sudo -u menteclara /srv/menteclara/venv/bin/python manage.py seed_estados
sudo -u menteclara /srv/menteclara/venv/bin/python manage.py collectstatic --noinput
sudo -u menteclara /srv/menteclara/venv/bin/python manage.py createsuperuser
sudo -u menteclara /srv/menteclara/venv/bin/python manage.py check --deploy
```

Para pasar los datos actuales (SQLite) a PostgreSQL: en la PC, `python manage.py dumpdata --natural-foreign --exclude contenttypes --exclude auth.permission > datos.json`. En el servidor, después de `migrate`, correr `python manage.py loaddata datos.json`. Copiar también la carpeta `media/` a `/srv/menteclara/media/`.

## 6. Servicio, nginx y HTTPS

```bash
sudo cp deploy/menteclara.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now menteclara
sudo cp deploy/nginx.conf /etc/nginx/sites-available/menteclara   # editar el dominio
sudo ln -s /etc/nginx/sites-available/menteclara /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d menteclara.com.ar
```

## 7. Tareas programadas

`sudo -u menteclara crontab -e` y pegar el contenido de `deploy/crontab.txt`. Eso deja programado:

- cada 10 minutos: liberar las reservas que no se pagaron y mandar los recordatorios de turnos;
- todos los días: backup de la base;
- todas las semanas: backup de las fotos y los títulos.

Conviene copiar `/srv/menteclara/backups` a otro lado (por ejemplo con `rclone` a Google Drive).

## 8. Mercado Pago: última configuración

En el panel de la aplicación, en **Webhooks**, no hace falta poner una URL fija: cada pago manda su propia `notification_url`. Sí hay que copiar la **clave secreta** a `MP_WEBHOOK_SECRET`.

Para probar antes de cobrar de verdad, usar las credenciales y los usuarios de prueba del panel.

## 9. Recordatorio automático por WhatsApp (opcional)

Sin estos datos no se manda nada y la pantalla de Reglas avisa que no está habilitado.

1. Crear una cuenta en [business.facebook.com](https://business.facebook.com) y verificar el negocio.
2. En [developers.facebook.com](https://developers.facebook.com), crear una aplicación de tipo empresa y agregarle **WhatsApp**.
3. Registrar un número de teléfono que no esté usando WhatsApp y cargar una tarjeta: Meta cobra cada mensaje entregado.
4. En **Plantillas de mensajes**, crear esta y esperar la aprobación:
   - Nombre `recordatorio_turno`, categoría **Utilidad**, idioma **Español (Argentina)**, variables **con nombre**.
   - Cuerpo: `Hola {{paciente}}, te recordamos tu turno con {{profesional}} el {{dia}} a las {{hora}} h. Si no podés ir, avisale cuanto antes.`
   - Pie: `Mensaje automático. Para no recibir más, respondé BAJA.`
5. En **Configuración del negocio > Usuarios del sistema**, crear un token permanente con el permiso `whatsapp_business_messaging`.
6. Completar en `.env`: `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_ID` (identificador del número, no el teléfono), `WHATSAPP_APP_SECRET` (clave secreta de la aplicación) y `WHATSAPP_VERIFY_TOKEN` (una palabra larga inventada).
7. En **WhatsApp > Configuración > Webhook**, poner `https://TU-DOMINIO/agenda/whatsapp/webhook/`, la misma palabra de `WHATSAPP_VERIFY_TOKEN` y suscribirse a `messages`.
8. Cada psicólogo lo activa en Agenda > Reglas de la agenda. El límite por mes es `WHATSAPP_CUPO_MENSUAL` (100).

## 10. Factura electrónica de ARCA (opcional)

Sin certificado, los psicólogos ven que la facturación no está habilitada. Hay un solo certificado, el de MenteClara: cada psicólogo autoriza a ese CUIT y no nos da su clave.

1. Generar la clave y el pedido de certificado en el servidor. La clave no sale de ahí ni se sube al repositorio:

   ```bash
   sudo mkdir -p /srv/menteclara/arca && cd /srv/menteclara/arca
   sudo openssl genrsa -out clave.pem 2048
   sudo openssl req -new -key clave.pem -subj "/C=AR/O=MenteClara/CN=menteclara/serialNumber=CUIT 20XXXXXXXXX" -out pedido.csr
   ```

2. **Para probar:** entrar con clave fiscal a **WSASS**, crear un certificado con `pedido.csr` y autorizarlo al servicio `wsfe`.
   **Para facturar de verdad:** en **Administración de Certificados Digitales**, crear un alias con `pedido.csr` y bajar el certificado. Después, en **Administrador de Relaciones**, asociar ese alias al servicio **Facturación Electrónica**.
3. Guardar el certificado como `/srv/menteclara/arca/certificado.pem` y dejar los dos archivos legibles solo para el usuario `menteclara` (`chmod 600`).
4. Completar en `.env`: `ARCA_CUIT`, `ARCA_CERT`, `ARCA_KEY` y `ARCA_PRODUCCION` (`false` para probar, `true` para facturar de verdad).
5. Cada psicólogo entra a **Quién me debe > Facturas > Mis datos de facturación**, donde están los pasos para autorizar a MenteClara y crear su punto de venta.

Antes de pasar a producción, probar una factura y su anulación en el ambiente de pruebas. El certificado vence: anotar la fecha para renovarlo.

## 11. Actualizar a una versión nueva

```bash
cd /srv/menteclara/app && sudo -u menteclara git pull
sudo -u menteclara /srv/menteclara/venv/bin/pip install -r requirements.txt
sudo -u menteclara /srv/menteclara/venv/bin/python manage.py migrate
sudo -u menteclara /srv/menteclara/venv/bin/python manage.py collectstatic --noinput
sudo systemctl restart menteclara
```

## 12. Si algo falla

- Logs de la aplicación: `journalctl -u menteclara -f`
- Logs de nginx: `/var/log/nginx/error.log`
- Recordatorios: `/srv/menteclara/logs/agenda.log`
- Con `DJANGO_ADMINS` configurado, cada error 500 llega por mail.

## Límites actuales a tener en cuenta

- **Un solo proceso**: el chat en tiempo real funciona en memoria. Para escalar a más procesos hay que agregar Redis (`channels-redis`).
- **Recordatorios solo por email**: los avisos por WhatsApp no están implementados (requieren la API de WhatsApp Business, que es paga).
- **Sin facturación electrónica**: cada psicólogo factura con su propio sistema (ARCA).
