"""Envío de mails (2026-12-07): aviso al JRT de unidades puestas disponibles con bloqueo, y el crono a cada transporte.

La configuración SMTP se carga en el panel (⚙ → ✉ Mail) y se guarda en la base; la contraseña, cifrada (secretos.py).
Sin configurar, no se manda nada (la app sigue igual y la pantalla avisa). Los envíos van en un hilo aparte para no
frenar al que está cargando.
"""
import html
import smtplib
import ssl
import threading
from email.message import EmailMessage
from email.utils import formataddr, getaddresses

from . import secretos

CAMPOS = ("mail_host", "mail_puerto", "mail_seguridad", "mail_usuario", "mail_de", "mail_de_nombre", "mail_jrt", "url_publica")


def config():
    c = {k: secretos.get(k, "") or "" for k in CAMPOS}
    c["mail_puerto"] = c["mail_puerto"] or "587"
    c["mail_seguridad"] = c["mail_seguridad"] or "starttls"
    c["clave_cargada"] = bool(secretos.get_secreto("mail_clave"))
    c["activo"] = bool(c["mail_host"] and c["mail_de"])
    return c


def guardar(datos, por):
    for k in CAMPOS:
        if k in datos:
            secretos.poner(k, str(datos[k] or "").strip()[:500], por)
    if datos.get("mail_clave"):
        secretos.set_secreto("mail_clave", datos["mail_clave"], por)
    if datos.get("borrar_clave"):
        secretos.set_secreto("mail_clave", "", por)


def destinatarios(texto):
    """'a@x.com; b@y.com' o 'Nombre <a@x.com>' → lista de direcciones válidas."""
    return [a for _, a in getaddresses([str(texto or "").replace(";", ",")]) if "@" in a and "." in a.split("@")[-1]]


def admins():
    """Mails de los usuarios Administrador activos: van en copia de todos los mails (pedido del usuario 2026-12-07)."""
    from . import auth
    try:
        with auth.con() as c:
            return [r["mail"] for r in c.execute("SELECT mail FROM usuarios WHERE rol='admin' AND activo=1 AND mail IS NOT NULL AND mail<>''")]
    except Exception:                            # noqa: BLE001 — base vieja sin la columna mail
        return []


def jrt():
    return destinatarios(config()["mail_jrt"])


def enlace(ruta):
    base = (config()["url_publica"] or "").rstrip("/")
    return base + ruta if base else ""


def enviar(para, asunto, cuerpo_html, cuerpo_texto=None, cc=None, adjuntos=None):
    """adjuntos = [(nombre, bytes, "tipo/subtipo")]."""
    """Manda el mail en el momento. Devuelve None si salió, o el texto del error."""
    c = config()
    para = destinatarios(para) if isinstance(para, str) else [x for x in (para or []) if x]
    if not c["activo"]:
        return "El mail no está configurado (⚙ → ✉ Mail)."
    if not para:
        return "No hay destinatario."
    m = EmailMessage()
    m["Subject"] = asunto
    m["From"] = formataddr((c["mail_de_nombre"] or "Disponible de unidades", c["mail_de"]))
    m["To"] = ", ".join(para)
    cc = (destinatarios(cc) if isinstance(cc, str) else list(cc or [])) + admins()   # el admin va en copia en todo
    vistos = {x.lower() for x in para}
    cc = [x for x in cc if x and not (x.lower() in vistos or vistos.add(x.lower()))]
    if cc:
        m["Cc"] = ", ".join(cc)
    m.set_content(cuerpo_texto or "Este mensaje se ve mejor en un lector de correo con HTML.")
    m.add_alternative(cuerpo_html, subtype="html")
    for nombre, datos, mime in adjuntos or []:
        principal, _, sub = (mime or "application/octet-stream").partition("/")
        m.add_attachment(datos, maintype=principal, subtype=sub or "octet-stream", filename=nombre)
    try:
        puerto = int(c["mail_puerto"] or 587)
        ctx = ssl.create_default_context()
        if c["mail_seguridad"] == "ssl":
            s = smtplib.SMTP_SSL(c["mail_host"], puerto, timeout=25, context=ctx)
        else:
            s = smtplib.SMTP(c["mail_host"], puerto, timeout=25)
            if c["mail_seguridad"] == "starttls":
                s.starttls(context=ctx)
        with s:
            clave = secretos.get_secreto("mail_clave")
            if c["mail_usuario"] and clave:
                s.login(c["mail_usuario"], clave)
            s.send_message(m)
        return None
    except Exception as e:                       # noqa: BLE001 — se informa, nunca rompe la operación
        return f"No se pudo mandar el mail ({type(e).__name__}: {str(e)[:160]})"


def enviar_luego(para, asunto, cuerpo_html, cuerpo_texto=None, al_terminar=None, cc=None):
    """Igual que enviar, en un hilo aparte (para avisos automáticos). al_terminar(error_o_None)."""
    def correr():
        err = enviar(para, asunto, cuerpo_html, cuerpo_texto, cc=cc)
        if err:
            print(f"[mail] {asunto}: {err}", flush=True)
        if al_terminar:
            try:
                al_terminar(err)
            except Exception as e:               # noqa: BLE001
                print(f"[mail] al_terminar: {e}", flush=True)
    threading.Thread(target=correr, daemon=True).start()


e = html.escape


def tabla_html(columnas, filas):
    """columnas = [(campo, título)], filas = [dict] → tabla HTML con estilos en línea (los lectores de mail ignoran <style>)."""
    th = "".join(f'<th style="background:#1f6f4a;color:#fff;padding:4px 6px;border:1px solid #ccc;font-size:12px;text-align:left">{e(t)}</th>'
                 for _, t in columnas)
    trs = "".join("<tr>" + "".join(f'<td style="padding:4px 6px;border:1px solid #ccc;font-size:12px;vertical-align:top">{e(str(f.get(c) or ""))}</td>'
                                    for c, _ in columnas) + "</tr>" for f in filas)
    return f'<table style="border-collapse:collapse;font-family:Arial,sans-serif">{th and "<tr>" + th + "</tr>"}{trs}</table>'
