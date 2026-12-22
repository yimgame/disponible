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


def enviar(para, asunto, cuerpo_html, cuerpo_texto=None, cc=None, adjuntos=None, copia_admin=True):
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
    cc = (destinatarios(cc) if isinstance(cc, str) else list(cc or [])) + (admins() if copia_admin else [])   # el admin va en copia (salvo recuperar contraseña)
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


# ------------------------------------------------------------------ plantillas de los mails (2026-12-08)
# Asunto y texto de cada mail, editables en ⚙ → ✉ Mail. El detalle (tabla del crono / datos de la unidad y documentos)
# se agrega solo debajo del texto. Variables: {base} {empresa} {cantidad} {rango} {fecha} {usuario} y, en desbloqueo,
# {transporte} {patentes} {chofer} {motivo} {aviso}.
PLANTILLAS = {
    "transporte": {
        "titulo": "Crono al transporte", "vars": "{base} {empresa} {cantidad} {cargas} {rango} {fecha} {usuario}",
        "asunto": "Cronograma de cargas {base} {rango} · {empresa}",
        "cuerpo": "Estimados,\n\nLes enviamos el cronograma de cargas asignadas en {base} {rango} ({cantidad} cargas). El detalle está a continuación.\n\n"
                  "Ante cualquier consulta quedamos a disposición.\n\nSaludos cordiales,\n{usuario}"},
    "custodia": {
        "titulo": "Cargas a la empresa de custodia", "vars": "{base} {empresa} {cantidad} {cargas} {fecha} {usuario}",
        "asunto": "Cargas con custodia {base} · {empresa} · {fecha} · {cargas}",
        "cuerpo": "Estimados,\n\nLes enviamos las cargas que requieren custodia en {base} ({cantidad}). El detalle está a continuación y en el Excel adjunto.\n\n"
                  "Los servicios de custodia son siempre hasta 150 km. Los servicios de más km requieren autorización del JRT.\n\n"
                  "Ante cualquier consulta quedamos a disposición.\n\nSaludos cordiales,\n{usuario}"},
    "desbloqueo": {
        "titulo": "Desbloqueo (aviso al JRT)", "vars": "{aviso} {aviso_corto} {transporte} {patentes} {chofer} {motivo} {fecha} {usuario}",
        "asunto": "{aviso_corto}: {patentes} ({transporte})",
        "cuerpo": "Estimados,\n\n{aviso}\n\nA continuación el detalle de la unidad y los documentos en GCG.\n\nSaludos cordiales,\n{usuario}"},
}


MESES = ("Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre")


def fecha_larga(iso):
    """2026-12-08 → «8 de Diciembre 2026» (si no es una fecha ISO, la deja como está)."""
    s = str(iso or "")
    if len(s) >= 10 and s[4] == "-" and s[7] == "-" and s[:4].isdigit():
        return f"{int(s[8:10])} de {MESES[int(s[5:7]) - 1]} {s[:4]}"
    return s


def plantilla(tipo, **valores):
    """(asunto, html del texto, texto plano) con las variables reemplazadas (las desconocidas quedan como están).
    {fecha} sale larga («8 de Diciembre 2026»)."""
    p = PLANTILLAS[tipo]
    if "fecha" in valores:
        valores["fecha"] = fecha_larga(valores["fecha"])
    asunto = secretos.get(f"plantilla_{tipo}_asunto") or p["asunto"]
    cuerpo = secretos.get(f"plantilla_{tipo}_cuerpo") or p["cuerpo"]
    def poner(t):
        for k, v in valores.items():
            t = t.replace("{" + k + "}", str(v if v is not None else ""))
        return t
    asunto, cuerpo = poner(asunto).replace("\n", " ").strip(), poner(cuerpo).strip()
    if len(asunto) > 250:
        asunto = asunto[:240].rsplit(",", 1)[0] + " y otras"
    parrafos = "".join(f"<p style=\"margin:0 0 10px\">{e(x).replace(chr(10), '<br>')}</p>" for x in cuerpo.split("\n\n") if x.strip())
    return asunto, parrafos, cuerpo


def plantillas_actuales():
    return {t: {**p, "asunto_actual": secretos.get(f"plantilla_{t}_asunto") or p["asunto"],
                "cuerpo_actual": secretos.get(f"plantilla_{t}_cuerpo") or p["cuerpo"],
                "propia": bool(secretos.get(f"plantilla_{t}_asunto") or secretos.get(f"plantilla_{t}_cuerpo"))}
            for t, p in PLANTILLAS.items()}


def guardar_plantilla(tipo, asunto, cuerpo, por, restaurar=False):
    if tipo not in PLANTILLAS:
        raise ValueError("plantilla desconocida")
    if restaurar:
        secretos.poner(f"plantilla_{tipo}_asunto", None, por)
        secretos.poner(f"plantilla_{tipo}_cuerpo", None, por)
        return
    asunto, cuerpo = str(asunto or "").strip()[:250], str(cuerpo or "").replace("\r\n", "\n").strip()[:4000]
    if not asunto or not cuerpo:
        raise ValueError("El asunto y el texto no pueden quedar vacíos (o usá «Restaurar»).")
    secretos.poner(f"plantilla_{tipo}_asunto", asunto, por)
    secretos.poner(f"plantilla_{tipo}_cuerpo", cuerpo, por)


def tabla_html(columnas, filas):
    """columnas = [(campo, título)], filas = [dict] → tabla HTML con estilos en línea (los lectores de mail ignoran <style>)."""
    th = "".join(f'<th style="background:#1f6f4a;color:#fff;padding:4px 6px;border:1px solid #ccc;font-size:12px;text-align:left">{e(t)}</th>'
                 for _, t in columnas)
    trs = "".join("<tr>" + "".join(f'<td style="padding:4px 6px;border:1px solid #ccc;font-size:12px;vertical-align:top">{e(str(f.get(c) or ""))}</td>'
                                    for c, _ in columnas) + "</tr>" for f in filas)
    return f'<table style="border-collapse:collapse;font-family:Arial,sans-serif">{th and "<tr>" + th + "</tr>"}{trs}</table>'
