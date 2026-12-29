"""Disponible de unidades: página del transporte (/cargar?t=<token>), panel (/panel/) y API para agentes (/api/v1/).

Todo vive en una base SQLite (/data/disponible.db) que se crea sola. Ver README.md.
"""
import base64
import csv
import io
import json
import os
import re
import secrets
import threading
import time
from contextlib import closing
from datetime import date, timedelta
from urllib.parse import quote, urlparse

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pathlib import Path

from . import auth, choferes, crono, custodias, db, difusiones, flota, seguridad, gcg_api, incidencias, mensajes, liberaciones, logica, mail, rechazos, registro, respaldo, secretos, webhooks

BASE = Path(__file__).resolve().parent
PREFIJO = "/panel"
COOKIE = "disp_sesion"
AGENTE_KEY = os.environ.get("AGENTE_API_KEY", "")

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.mount(PREFIJO + "/static", StaticFiles(directory=BASE / "static"), name="static")
plantillas = Jinja2Templates(directory=BASE / "templates")
plantillas.env.globals["P"] = PREFIJO


@app.on_event("startup")
def _inicio():
    auth.DB = db.DB
    db.iniciar()
    crono.iniciar()
    registro.iniciar()
    choferes.iniciar()
    liberaciones.iniciar()
    incidencias.iniciar()
    custodias.iniciar()
    difusiones.iniciar()
    mensajes.DB = os.environ.get("MENSAJES_DB") or os.path.join(os.path.dirname(db.DB) or ".", "mensajes.db")
    mensajes.iniciar()
    secretos.iniciar()
    auth.iniciar()
    seguridad.iniciar()
    respaldo.iniciar()


def _ip(req):
    return req.headers.get("cf-connecting-ip") or req.headers.get("x-real-ip") or req.client.host


def _https(req):
    return req.headers.get("x-forwarded-proto") == "https" or "https" in req.headers.get("cf-visitor", "")


def _usuario(req):
    return auth.perfil(auth.usuario_de(req.cookies.get(COOKIE)))


def _mismo_origen(req):
    origen = req.headers.get("origin") or req.headers.get("referer")
    if origen and urlparse(origen).netloc != req.headers.get("host"):
        raise HTTPException(403, "Origen no permitido")


COOKIE_2FA = "disp_2fa"


def _requiere(req, permiso=None):
    u = _usuario(req)
    if not u:
        raise HTTPException(303, headers={"Location": PREFIJO + "/login"})
    # 2FA obligatoria (la pone un admin): hasta que la configure, solo Mi cuenta
    if (not u.get("totp_activo") and seguridad.obligatoria()
            and not req.url.path.startswith((PREFIJO + "/cuenta", PREFIJO + "/salir", PREFIJO + "/static"))):
        raise HTTPException(303, headers={"Location": PREFIJO + "/cuenta?msg=" + quote("Para seguir, activá la verificación en dos pasos.") + "#dosfa"})
    if permiso and permiso not in u["puede"]:
        raise HTTPException(403, "Tu usuario no tiene permiso para esto")
    return u


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _fecha(s, defecto=None):
    try:
        return date.fromisoformat(s).isoformat() if s else defecto
    except ValueError:
        return defecto


def _err(e, codigo=400):
    return JSONResponse({"ok": False, "error": str(e)}, status_code=codigo)


@app.middleware("http")
async def _cabeceras(req, siguiente):
    r = await siguiente(req)
    r.headers.setdefault("X-Content-Type-Options", "nosniff")
    r.headers.setdefault("Referrer-Policy", "same-origin")
    r.headers.setdefault("Cache-Control", "no-store")
    if req.url.path.startswith(PREFIJO):
        r.headers.setdefault("X-Frame-Options", "DENY")
    return r


# ------------------------------------------------------------------ login / cuenta
def _con_sesion(req, token, destino="/"):
    r = RedirectResponse(PREFIJO + destino, 303)
    r.set_cookie(COOKIE, token, max_age=auth.SESION_HORAS * 3600, httponly=True, samesite="strict", secure=_https(req),
                 path=PREFIJO)
    r.delete_cookie(COOKIE_2FA, path=PREFIJO)
    return r


@app.get(PREFIJO + "/login", response_class=HTMLResponse)
def login_form(req: Request, msg: str = ""):
    return plantillas.TemplateResponse(req, "login.html", {"error": None, "msg": msg})


@app.post(PREFIJO + "/login")
def login(req: Request, usuario: str = Form(""), clave: str = Form("")):
    _mismo_origen(req)
    ip = _ip(req)
    if auth.bloqueado(ip):
        return plantillas.TemplateResponse(req, "login.html", {"error": "Demasiados intentos fallidos. Esperá 15 minutos."},
                                           status_code=429)
    u = auth.verificar_clave(usuario, clave, ip)
    if not u:
        return plantillas.TemplateResponse(req, "login.html", {"error": "Usuario o contraseña incorrectos."}, status_code=401)
    if seguridad.tiene_2fa(u):                    # paso 2: código de la app (la sesión recién se crea con el código)
        r = RedirectResponse(PREFIJO + "/login/2fa", 303)
        r.set_cookie(COOKIE_2FA, seguridad.crear_pre(u), max_age=seguridad.PRE_MIN * 60, httponly=True, samesite="strict",
                     secure=_https(req), path=PREFIJO)
        return r
    return _con_sesion(req, auth.crear_sesion(u, ip))


@app.get(PREFIJO + "/login/2fa", response_class=HTMLResponse)
def login_2fa_form(req: Request):
    if not seguridad.usuario_pre(req.cookies.get(COOKIE_2FA)):
        return RedirectResponse(PREFIJO + "/login?msg=" + quote("Se venció el paso 2. Ingresá de nuevo."), 303)
    return plantillas.TemplateResponse(req, "login_2fa.html", {"error": None})


@app.post(PREFIJO + "/login/2fa")
def login_2fa(req: Request, codigo: str = Form("")):
    _mismo_origen(req)
    ip = _ip(req)
    if auth.bloqueado(ip):
        return plantillas.TemplateResponse(req, "login_2fa.html", {"error": "Demasiados intentos fallidos. Esperá 15 minutos."}, status_code=429)
    pre = req.cookies.get(COOKIE_2FA)
    usuario = seguridad.usuario_pre(pre)
    token, tipo, error = seguridad.completar_pre(pre, codigo, ip)
    if error:
        if not seguridad.usuario_pre(pre):
            return RedirectResponse(PREFIJO + "/login?msg=" + quote(error), 303)
        return plantillas.TemplateResponse(req, "login_2fa.html", {"error": error}, status_code=401)
    if tipo == "emergencia":
        quedan = seguridad.codigos_restantes(usuario)
        return _con_sesion(req, token, "/cuenta?msg=" + quote(f"Entraste con un código de emergencia: te quedan {quedan}. "
                                                              "Si perdiste el celular, configurá la verificación de nuevo.") + "#dosfa")
    return _con_sesion(req, token)


# Recuperar la contraseña por mail (sin sesión)
@app.get(PREFIJO + "/recuperar", response_class=HTMLResponse)
def recuperar_form(req: Request):
    return plantillas.TemplateResponse(req, "recuperar.html", {"enviado": False})


@app.post(PREFIJO + "/recuperar", response_class=HTMLResponse)
def recuperar(req: Request, usuario: str = Form("")):
    _mismo_origen(req)
    seguridad.pedir_recupero(usuario, _ip(req))
    return plantillas.TemplateResponse(req, "recuperar.html", {"enviado": True})


@app.get(PREFIJO + "/recuperar/{token}", response_class=HTMLResponse)
def recuperar_link(req: Request, token: str):
    u = seguridad.usuario_de_recupero(token)
    return plantillas.TemplateResponse(req, "recuperar_nueva.html", {"valido": bool(u), "usuario_rec": u, "error": None},
                                       status_code=200 if u else 410)


@app.post(PREFIJO + "/recuperar/{token}", response_class=HTMLResponse)
def recuperar_guardar(req: Request, token: str, nueva: str = Form(""), repetir: str = Form("")):
    _mismo_origen(req)
    usuario, error = seguridad.usar_recupero(token, nueva, repetir, _ip(req))
    if error:
        return plantillas.TemplateResponse(req, "recuperar_nueva.html", {"valido": bool(seguridad.usuario_de_recupero(token)),
                                           "usuario_rec": seguridad.usuario_de_recupero(token), "error": error}, status_code=400)
    return RedirectResponse(PREFIJO + "/login?msg=" + quote("Listo: ya podés entrar con tu contraseña nueva."), 303)


@app.post(PREFIJO + "/salir")
def salir(req: Request):
    _mismo_origen(req)
    auth.salir(req.cookies.get(COOKIE))
    r = RedirectResponse(PREFIJO + "/login", 303)
    r.delete_cookie(COOKIE, path=PREFIJO)
    return r


def _cuenta(req, u, msg=None, error=None, status=200, extra=None):
    pend = None if u.get("totp_activo") else seguridad.pendiente(u["usuario"])
    return plantillas.TemplateResponse(req, "cuenta.html", {
        **(extra or {}), "dosfa": {"activo": bool(u.get("totp_activo")), "pendiente": pend, "obligatoria": seguridad.obligatoria(),
                                   "quedan": seguridad.codigos_restantes(u["usuario"]) if u.get("totp_activo") else 0},
        "u": u, "msg": msg, "error": error, "yo": auth.datos(u["usuario"]), "candidatos": auth.candidatos_suplente(u["usuario"]),
        "cubre_hoy": auth.suplente_activo(u["usuario"]), "hoy": db.hoy(),
        "cubro_a": [x for x in auth.listar() if x["suplente"] == u["usuario"] and x["activo"]]}, status_code=status)


@app.get(PREFIJO + "/cuenta", response_class=HTMLResponse)
def cuenta(req: Request, msg: str = ""):
    return _cuenta(req, _requiere(req), msg or None)


@app.post(PREFIJO + "/cuenta/2fa", response_class=HTMLResponse)
def cuenta_2fa(req: Request, accion: str = Form(""), codigo: str = Form(""), clave: str = Form("")):
    """Verificación en dos pasos del propio usuario: empezar (QR), confirmar (activa + códigos de emergencia), códigos nuevos, desactivar."""
    _mismo_origen(req)
    u = _requiere(req)
    extra = {}
    if accion == "empezar":
        seguridad.empezar_2fa(u["usuario"])
        return RedirectResponse(PREFIJO + "/cuenta#dosfa", 303)
    if accion == "confirmar":
        cods, error = seguridad.confirmar_2fa(u["usuario"], codigo)
        if error:
            return _cuenta(req, u, error=error, status=400)
        extra = {"codigos": cods, "msg2": "✔ Verificación en dos pasos activada."}
    elif accion == "codigos":
        cods, error = seguridad.regenerar_codigos(u["usuario"], codigo)
        if error:
            return _cuenta(req, u, error=error, status=400)
        extra = {"codigos": cods, "msg2": "✔ Códigos de emergencia nuevos (los anteriores ya no sirven)."}
    elif accion == "desactivar":
        error = seguridad.desactivar_2fa(u["usuario"], clave, codigo)
        if error:
            return _cuenta(req, u, error=error, status=400)
        return RedirectResponse(PREFIJO + "/cuenta?msg=" + quote("Verificación en dos pasos desactivada."), 303)
    else:
        raise HTTPException(400)
    return _cuenta(req, _requiere(req), extra=extra)


@app.post(PREFIJO + "/cuenta/vista", response_class=HTMLResponse)
def cuenta_vista(req: Request, cliente: str = Form("completo")):
    """Preferencias de vista del usuario: la columna Cliente completa (varias líneas) o en una línea (completa al pasar el mouse)."""
    _mismo_origen(req)
    u = _requiere(req)
    auth.guardar_cliente_corto(u["usuario"], cliente == "corto")
    return RedirectResponse(f"{PREFIJO}/cuenta?msg={quote('Preferencia de vista guardada.')}", 303)


@app.post(PREFIJO + "/cuenta/suplente", response_class=HTMLResponse)
def cuenta_suplente(req: Request, suplente: str = Form(""), desde: str = Form(""), hasta: str = Form(""), quitar: str = Form("")):
    _mismo_origen(req)
    u = _requiere(req)
    try:
        auth.guardar_suplente(u["usuario"], "" if quitar else suplente, desde, hasta)
    except ValueError as e:
        return _cuenta(req, u, error=str(e), status=400)
    registro.anotar("cambio_suplente", u["usuario"], u["rol"], None, suplente=None if quitar else (suplente or None),
                    desde=desde or None, hasta=hasta or None)
    return RedirectResponse(f"{PREFIJO}/cuenta?msg={quote('Listo: ' + ('ya no te cubre nadie.' if quitar or not suplente else 'quedó cargado quién te cubre.'))}", 303)


@app.post(PREFIJO + "/cuenta", response_class=HTMLResponse)
def cuenta_post(req: Request, actual: str = Form(""), nueva: str = Form(""), repetir: str = Form("")):
    _mismo_origen(req)
    u = _requiere(req)
    error = "Las contraseñas nuevas no coinciden." if nueva != repetir else auth.cambiar_clave(u["usuario"], actual, nueva)
    if error:
        return _cuenta(req, u, error=error, status=400)
    return RedirectResponse(PREFIJO + "/", 303)


def _usuarios_pagina(req, u, nuevo=None, error=None):
    return plantillas.TemplateResponse(req, "usuarios.html", {"u": u, "usuarios": auth.listar(), "nuevo": nuevo,
                                                              "error": error, "roles": auth.ROLES, "jrts": auth.jrts(),
                                                              "dosfa_obligatoria": seguridad.obligatoria()},
                                       status_code=400 if error else 200)


@app.get(PREFIJO + "/usuarios", response_class=HTMLResponse)
def usuarios(req: Request):
    return _usuarios_pagina(req, _requiere(req, "usuarios"))


@app.post(PREFIJO + "/usuarios", response_class=HTMLResponse)
def usuarios_post(req: Request, accion: str = Form(...), usuario: str = Form(""), nombre: str = Form(""),
                  rol: str = Form("analista"), mail: str = Form(""), jrt: str = Form(""), usuario_nuevo: str = Form("")):
    _mismo_origen(req)
    u = _requiere(req, "usuarios")
    nuevo, error = None, None
    try:
        if accion in ("2fa_obligatoria", "2fa_opcional"):
            if not u.get("totp_activo") and accion == "2fa_obligatoria":
                raise ValueError("Antes de hacerla obligatoria, activá la verificación en dos pasos en tu usuario (Mi cuenta).")
            seguridad.poner_obligatoria(accion == "2fa_obligatoria", u["usuario"])
        elif accion == "crear":
            nuevo = (usuario.strip().lower(), auth.crear(usuario, nombre, rol))
            auth.guardar_datos(nuevo[0], mail, jrt)
        elif accion == "datos":                       # mail (también el propio) y, para analistas, rol y JRT
            antes = (auth.datos(usuario) or {}).get("nombre")
            nuevo_u = auth.renombrar(usuario, usuario_nuevo if usuario != u["usuario"] else None, nombre)   # primero: si falla, no cambia nada
            if usuario != u["usuario"] and rol and rol != (auth.datos(nuevo_u) or {}).get("rol"):
                auth.cambiar_rol(nuevo_u, rol)
            auth.guardar_datos(nuevo_u, mail, jrt)
            if nuevo_u != usuario or (nombre or "").strip() != (antes or ""):
                registro.anotar("edito_usuario", u["usuario"], u["rol"], None, usuario=usuario,
                                usuario_nuevo=nuevo_u if nuevo_u != usuario else None, nombre=nombre.strip() or None)
        elif usuario == u["usuario"]:
            error = "No podés modificar tu propio usuario desde acá (usá Mi cuenta)."
        elif accion == "rol":
            auth.cambiar_rol(usuario, rol)
        elif accion == "blanquear":
            nuevo = (usuario, auth.blanquear(usuario))
        elif accion == "quitar_2fa":                  # perdió el celular: vuelve a entrar solo con contraseña y lo configura de nuevo
            seguridad.quitar_por_admin(usuario, u["usuario"])
        elif accion in ("activar", "desactivar"):
            auth.activar(usuario, accion == "activar")
        elif accion == "borrar":
            auth.borrar(usuario)
            registro.anotar("borro_usuario", u["usuario"], u["rol"], None, usuario=usuario)
    except ValueError as e:
        error = str(e)
    return _usuarios_pagina(req, u, nuevo, error)


@app.get(PREFIJO, include_in_schema=False)
def _sin_barra():
    return RedirectResponse(PREFIJO + "/", 307)


# ------------------------------------------------------------------ panel: el disponible del día
@app.get(PREFIJO + "/", response_class=HTMLResponse)
def hoy(req: Request):
    u = _requiere(req)
    if u["cambiar_clave"]:
        return RedirectResponse(PREFIJO + "/cuenta", 303)
    return plantillas.TemplateResponse(req, "hoy.html", {"u": u, "hoy": db.hoy(), "maestro": logica.transportistas_del_maestro(),
                                                         "bases": [b["nombre"] for b in logica.bases(solo_activas=True)]})


@app.post(PREFIJO + "/api/preferencias")
async def api_preferencias(req: Request):
    """Preferencias del usuario (por ahora la vista del panel: una página o solapas)."""
    _mismo_origen(req)
    u = _requiere(req)
    b = await req.json()
    try:
        auth.guardar_vista(u["usuario"], b.get("vista"))
    except ValueError as e:
        return _err(e)
    return {"ok": True, "vista": b.get("vista")}


@app.get(PREFIJO + "/api/preferencias/anchos")
def api_anchos(req: Request):
    """Anchos de columnas que guardó el usuario (todas las tablas del panel)."""
    u = _requiere(req)
    return {"ok": True, "anchos": auth.anchos(u["usuario"])}


@app.post(PREFIJO + "/api/preferencias/anchos")
async def api_anchos_guardar(req: Request):
    _mismo_origen(req)
    u = _requiere(req)
    b = await req.json()
    try:
        auth.guardar_anchos(u["usuario"], b.get("tabla"), b.get("anchos"))
    except ValueError as e:
        return _err(e)
    return {"ok": True}


@app.get(PREFIJO + "/api/estado")
def api_estado(req: Request, fecha: str = "", transporte: str = ""):
    _requiere(req)
    return logica.estado_dia(_fecha(fecha, db.hoy()), _int(transporte))


@app.get(PREFIJO + "/api/flota")
def api_flota(req: Request):
    """Unidades del maestro (ABM de OTM) de cada transporte: chicas / semis / bitrenes, refri y seco."""
    _requiere(req)
    return flota.resumen()


@app.get(PREFIJO + "/api/rango")
def api_rango(req: Request, desde: str = "", hasta: str = ""):
    _requiere(req)
    d, h = _rango(desde, hasta)
    try:
        return logica.rango(d, h)
    except logica.Error as e:
        return _err(e)


@app.post(PREFIJO + "/api/transporte")
async def api_transporte(req: Request):
    """Alta o cambio desde el panel (como antes: mismo nombre = mismo link)."""
    _mismo_origen(req)
    _requiere(req, "gestion")
    b = await req.json()
    t = next((x for x in logica.transportes() if x["nombre"].lower() == str(b.get("nombre") or "").strip().lower()), None)
    try:
        nuevos = {k: v for k, v in b.items() if v not in (None, "")}
        if t:
            nuevos["nombre"] = t["nombre"]           # mismo transporte: se conserva el nombre como estaba
        t = logica.guardar_transporte({**(t or {}), **nuevos}, t["id"] if t else None)
    except (logica.Error, ValueError) as e:
        return _err(e)
    return {"ok": True, "transporte": t}


@app.get(PREFIJO + "/api/alertas/{patente}")
def api_alertas(req: Request, patente: str, dni: str = ""):
    _requiere(req)
    return {"alertas": logica.alertas(patente, dni), **logica.info_unidad(patente)}


@app.post(PREFIJO + "/api/usar")
async def api_usar(req: Request):
    _mismo_origen(req)
    u = _requiere(req, "gestion")
    b = await req.json()
    try:
        return {"ok": True, "uso": logica.usar(b.get("patente"), b, u["usuario"], _fecha(b.get("fecha"), db.hoy()))}
    except logica.Error as e:
        return _err(e)


@app.post(PREFIJO + "/api/movimientos/{mid}/gcg")
def api_reconsultar_gcg(req: Request, mid: int):
    """El analista vuelve a consultar GCG para una unidad cargada (después de que el proveedor actualizó documentos)."""
    _mismo_origen(req)
    u = _requiere(req, "gestion")
    try:
        return {"ok": True, **logica.reconsultar_gcg(mid, por=u["usuario"])}
    except logica.Error as e:
        return _err(e)


@app.get(PREFIJO + "/api/movimientos/{mid}/gcg-historial")
def api_historial_gcg(req: Request, mid: int):
    """Cómo estaban los documentos en cada consulta de esa carga (carga y reconsultas)."""
    _requiere(req)
    return {"historial": logica.historial_gcg(mid)}


@app.post(PREFIJO + "/api/usos/{uid}/anular")
def api_anular(req: Request, uid: int):
    _mismo_origen(req)
    u = _requiere(req, "gestion")
    try:
        logica.anular_uso(uid, u["usuario"])
    except logica.Error as e:
        return _err(e)
    return {"ok": True}


# ------------------------------------------------------------------ historial (usos y movimientos) + Excel
def _rango(desde, hasta):
    h = _fecha(hasta, db.hoy())
    return _fecha(desde, h), h


@app.get(PREFIJO + "/api/historial/{tabla}")
def api_historial(req: Request, tabla: str, desde: str = "", hasta: str = "", transporte: str = ""):
    _requiere(req)
    if tabla not in ("usos", "movimientos"):
        raise HTTPException(404)
    d, h = _rango(desde, hasta)
    return {"desde": d, "hasta": h, "filas": logica.listar(tabla, d, h, _int(transporte))}


COLS_CSV = {
    "usos": [("fecha", "Fecha"), ("creado", "Registrado"), ("transporte", "Transporte"), ("patente", "Patente"),
             ("tipo", "Tipo"), ("pallets", "Pallets"), ("destino", "Destino"), ("viaje", "Viaje / orden"),
             ("planta", "Planta"), ("detalle", "Detalle"), ("usuario", "Usuario"), ("anulado", "Anulado")],
    "movimientos": [("fecha", "Fecha"), ("hora", "Hora"), ("transporte", "Transporte"), ("patente", "Patente"),
                    ("accion", "Acción"), ("tipo", "Tipo"), ("pallets", "Pallets"), ("eta", "ETA"),
                    ("chofer_dni", "DNI chofer"), ("chofer_nombre", "Chofer"), ("bloqueado", "Bloqueado"),
                    ("bloqueo_motivo", "Motivo bloqueo"), ("comentario", "Comentario"), ("informante", "Informó")],
}


@app.get(PREFIJO + "/historial/{tabla}.csv")
def historial_csv(req: Request, tabla: str, desde: str = "", hasta: str = "", transporte: str = ""):
    _requiere(req)
    if tabla not in COLS_CSV:
        raise HTTPException(404)
    d, h = _rango(desde, hasta)
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow([t for _, t in COLS_CSV[tabla]])
    for f in logica.listar(tabla, d, h, _int(transporte)):
        w.writerow(["" if f.get(k) is None else f.get(k) for k, _ in COLS_CSV[tabla]])
    return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{tabla}-{d}-a-{h}.csv"'})


# ------------------------------------------------------------------ transportes
@app.get(PREFIJO + "/transportes", response_class=HTMLResponse)
def transportes_pagina(req: Request, msg: str = "", error: str = ""):
    u = _requiere(req)
    return plantillas.TemplateResponse(req, "transportes.html", {
        "u": u, "transportes": logica.transportes(), "maestro": logica.transportistas_del_maestro(),
        "bases": logica.bases(), "jrts": auth.jrts(), "jrt_maestro": logica.jrts_maestro(), "desvios": logica.desvios_cuit(),
        "msg": msg, "error": error})


@app.post(PREFIJO + "/cuit-desvio")
async def cuit_desvio_post(req: Request):
    """Marcar alineado un desvío de CUIT (sale de la lista; si vuelve a pasar, reaparece)."""
    _mismo_origen(req)
    u = _requiere(req, "gestion")
    f = {k: str(v) for k, v in (await req.form()).items()}
    logica.resolver_desvio_cuit(_int(f.get("transporte_id")), f.get("tipo"), f.get("clave"), f.get("cuit_gcg"), u["usuario"])
    return RedirectResponse(f"{PREFIJO}/transportes?msg={quote('Desvío marcado como alineado.')}#cuits", 303)


@app.post(PREFIJO + "/transportes")
async def transportes_post(req: Request):
    _mismo_origen(req)
    _requiere(req, "gestion")
    f = {k: str(v) for k, v in (await req.form()).items()}
    try:
        if f.get("accion") == "token":
            logica.nuevo_token(_int(f.get("id")))
            msg = "Link nuevo generado: el anterior ya no funciona."
        else:
            t = logica.guardar_transporte(f, _int(f.get("id")))
            msg = f"Transporte «{t['nombre']}» guardado."
            if f.get("alias") and not _int(f.get("id")):       # alta desde el Crono: queda vinculado con el nombre de la planilla
                r = crono.guardar_alias(f["alias"], t["id"])
                aviso = "Alta de {}: «{}» vinculado ({} cargas)".format(t["nombre"], f["alias"], r["filas"])
                return RedirectResponse(f"{PREFIJO}/crono?msg={quote(aviso)}", 303)
    except (logica.Error, ValueError) as e:
        if f.get("alias"):
            return RedirectResponse(f"{PREFIJO}/transportes?alta={quote(f['alias'])}&error={quote(str(e))}#alta", 303)
        return RedirectResponse(f"{PREFIJO}/transportes?error={quote(str(e))}", 303)
    return RedirectResponse(f"{PREFIJO}/transportes?msg={quote(msg)}", 303)


@app.post(PREFIJO + "/transportes/generar")
async def transportes_generar(req: Request):
    _mismo_origen(req)
    _requiere(req, "gestion")
    b = await req.json()
    return {"ok": True, **logica.generar_transportes_maestro(max(1, _int(b.get("min_unidades")) or 1),
                                                           b.get("simular", True) is not False)}


@app.post(PREFIJO + "/bases")
async def bases_post(req: Request):
    _mismo_origen(req)
    _requiere(req, "gestion")
    f = {k: str(v) for k, v in (await req.form()).items()}
    try:
        if f.get("jrt") and f["jrt"] not in {j["usuario"] for j in auth.jrts()}:
            raise logica.Error("Ese JRT no existe.")
        logica.guardar_base(f.get("nombre"), f.get("tipo"), f.get("activo", "1") == "1", _int(f.get("id")), jrt=f.get("jrt") if "jrt" in f else None,
                            objetivo=f.get("objetivo") if "objetivo" in f else None)
        msg = "Base guardada."
    except logica.Error as e:
        return RedirectResponse(f"{PREFIJO}/transportes?error={quote(str(e))}#bases", 303)
    return RedirectResponse(f"{PREFIJO}/transportes?msg={quote(msg)}#bases", 303)


# ------------------------------------------------------------------ análisis de rendimiento (gráficos + Ishikawa)
@app.get(PREFIJO + "/analisis", response_class=HTMLResponse)
def analisis_pagina(req: Request):
    u = _requiere(req)
    return plantillas.TemplateResponse(req, "analisis.html", {"u": u, "hoy": db.hoy(),
                                                               "transportes": logica.transportes(tipo="transporte"),
                                                               "bases": [b["nombre"] for b in logica.bases()]})


@app.get(PREFIJO + "/api/analisis/facturacion")
def api_analisis_facturacion(req: Request, desde: str = "", hasta: str = "", base: str = ""):
    """Facturación en bultos por día (rango) y por mes (12 meses), contra el objetivo de las bases."""
    _requiere(req)
    d, h = _rango(desde, hasta)
    return {"ok": True, **crono.facturacion(d, h, base or None)}


@app.get(PREFIJO + "/api/analisis/incidencias")
def api_analisis_incidencias(req: Request, desde: str = "", hasta: str = "", transporte: str = "", base: str = ""):
    _requiere(req)
    d, h = _rango(desde, hasta)
    return incidencias.analisis(d, h, _int(transporte), base or None)


@app.get(PREFIJO + "/api/analisis")
def api_analisis(req: Request, desde: str = "", hasta: str = "", transporte: str = ""):
    _requiere(req)
    d, h = _rango(desde, hasta)
    try:
        return logica.analisis(d, h, _int(transporte))
    except logica.Error as e:
        return _err(e)


@app.get(PREFIJO + "/analisis.csv")
def analisis_csv(req: Request, desde: str = "", hasta: str = "", transporte: str = ""):
    """Reporte de rendimiento: resumen, ranking de transportes, causas (Ishikawa) y su detalle."""
    _requiere(req)
    d, h = _rango(desde, hasta)
    a = logica.analisis(d, h, _int(transporte))
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    k = a["kpis"]
    w.writerow(["Reporte de rendimiento del disponible", f"{d} a {h}", f"{a['dias']} días con movimientos"])
    w.writerow([])
    w.writerow(["Cargadas", "Asignadas", "Meta (cuota x días)", "Cumplimiento %", "Uso %", "Bloqueadas", "Bloqueadas %",
                "Anticipación ETA mediana (h)", "Con chofer %"])
    w.writerow([k["cargadas"], k["asignadas"], k["meta"], k["cumplimiento"], k["uso"], k["bloqueadas"], k["pct_bloq"],
                k["anticipacion_mediana"], k["pct_chofer"]])
    w.writerow([])
    w.writerow(["Transporte", "Cuota/día", "Meta", "Cargadas", "Cumplimiento %", "Asignadas", "Uso %", "Sin asignar",
                "Bloqueadas", "Bloqueadas %", "Con ETA %", "Con chofer %", "Sacadas"])
    for x in a["ranking"]:
        w.writerow([x["transporte"], x["cuota"], x["meta"], x["cargadas"], x["cumplimiento"], x["asignadas"], x["uso"],
                    x["ociosas"], x["bloqueadas"], x["pct_bloq"], x["pct_eta"], x["pct_chofer"], x["sacadas"]])
    w.writerow([])
    w.writerow(["Ishikawa — efecto:", a["efecto"]])
    w.writerow(["Categoría", "Causa", "Casos"])
    for cat in a["ishikawa"]:
        for c in cat["causas"]:
            w.writerow([cat["categoria"], c["texto"], c["cantidad"]])
    w.writerow([])
    w.writerow(["Detalle de causas"])
    w.writerow(["Categoría", "Causa", "Fecha", "Transporte", "Patente", "Detalle"])
    for cat in a["ishikawa"]:
        for c in cat["causas"]:
            for x in a["casos"][c["clave"]]:
                w.writerow([cat["categoria"], c["texto"], x["fecha"], x["transporte"], x["patente"], x["detalle"]])
    w.writerow([])
    w.writerow(["Base / destino", "Asignadas", "Refri", "Seco", "Pallets"])
    for b in a["bases"]:
        w.writerow([b["base"], b["asignadas"], b["refri"], b["seco"], b["pallets"]])
    return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="rendimiento-{d}-a-{h}.csv"'})


# ------------------------------------------------------------------ consulta (unidad / chofer) y bloqueos
# ------------------------------------------------------------------ cronograma de carga
@app.get(PREFIJO + "/crono", response_class=HTMLResponse)
def crono_pagina(req: Request):
    u = _requiere(req)
    return plantillas.TemplateResponse(req, "crono.html", {
        "u": u, "gestion": "gestion" in u["puede"], "bases": [b for b in logica.bases(solo_activas=True)],
        "transportes": logica.transportes(solo_activos=True, tipo="transporte"), "custodias": logica.transportes(True, "custodia"),
        "hoy": db.hoy(),
        "columnas": [{"campo": c, "titulo": t} for c, t, _ in crono.VISIBLES],
        "editables": [{"campo": c, "titulo": t} for c, t, _ in crono.EDITABLES]})


@app.get(PREFIJO + "/api/crono")
def api_crono(req: Request, base: str = "", desde: str = "", hasta: str = "", estado: str = "", texto: str = "",
              transporte_id: str = ""):
    _requiere(req)
    try:
        d = crono.listar(base or None, _fecha(desde) if desde else None, _fecha(hasta) if hasta else None,
                         _int(transporte_id) or None, estado, texto)
    except (logica.Error, ValueError) as e:
        return _err(e)
    if base:                                   # objetivo diario de bultos de la base (sin los filtros de estado / transporte)
        d["bultos"] = crono.bultos_por_dia(base, d["desde"], d["hasta"])
    cu = custodias.por_crono([f["id"] for f in d["filas"]])   # custodia: rojo sin informar, amarillo informada, verde móvil confirmado
    for f in d["filas"]:
        if f["id"] in cu:
            f["cust"] = cu[f["id"]]
    m = liberaciones.marcas()                  # unidad / chofer con liberación: rojo pendiente, verde aprobada
    for f in d["filas"]:
        lib = {k: m["pat"].get(logica.norm_patente(f.get(k))) for k in ("tractor", "semi") if f.get(k)}
        if f.get("dni"):
            lib["dni"] = lib["chofer"] = m["dni"].get(logica.norm_dni(f["dni"]))
        f["lib"] = {k: v for k, v in lib.items() if v}
    return d


@app.post(PREFIJO + "/api/crono/objetivo")
async def api_crono_objetivo(req: Request):
    """Objetivo de bultos del día (estimación de facturación) de una base. Vacío = lo borra."""
    _mismo_origen(req)
    u = _requiere(req, "gestion")
    b = await req.json()
    try:
        n = crono.guardar_objetivo(b.get("base"), b.get("fecha"), b.get("bultos"), u["usuario"])
    except ValueError as e:
        return _err(e)
    registro.anotar("objetivo_bultos", u["usuario"], u["rol"], None, base=b.get("base"), fecha=b.get("fecha"), bultos=n)
    return {"ok": True, "bultos": n}


@app.post(PREFIJO + "/api/crono/importar")
async def api_crono_importar(req: Request):
    _mismo_origen(req)
    u = _requiere(req, "gestion")
    b = await req.json()
    filas = b.get("filas")
    if isinstance(b.get("texto"), str):           # lo pegado tal cual: filas por renglón, columnas por tab
        filas = [l.split("\t") for l in b["texto"].replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    try:
        return {"ok": True, **crono.importar(b.get("base"), filas or [], u["usuario"], b.get("simular", True) is not False,
                                             fecha_carga=db.hoy() if b.get("factura_hoy") else None)}
    except logica.Error as e:
        return _err(e)


@app.post(PREFIJO + "/api/crono/custodias")
async def api_crono_custodias(req: Request):
    """Custodias del Excel de JD (A = Nº carga, D = Referencia): el navegador lee el archivo y manda solo los pares con dato."""
    _mismo_origen(req)
    u = _requiere(req, "gestion")
    b = await req.json()
    return {"ok": True, **crono.importar_custodias(b.get("pares") or [], u["usuario"], b.get("simular", True) is not False)}


@app.get(PREFIJO + "/api/crono/para-unidad")
def api_crono_para_unidad(req: Request, patente: str, base: str = "", fecha: str = ""):
    """«Asignar» de una unidad: al elegir la base, las cargas de esa base pendientes de unidad (con sus avisos)."""
    _requiere(req, "gestion")
    try:
        return {"ok": True, **crono.cargas_para_unidad(patente, base or None, None, _fecha(fecha) if fecha else None)}
    except logica.Error as e:
        return _err(e)


@app.get(PREFIJO + "/registro", response_class=HTMLResponse)  # (incluye la foto de la carga del crono)
def registro_pagina(req: Request):
    u = _requiere(req)
    return plantillas.TemplateResponse(req, "registro.html", {"u": u, "hoy": db.hoy(), "acciones": registro.ACCIONES,
                                                              "transportes": logica.transportes(),
                                                              "columnas": [{"campo": c, "titulo": t} for c, t, _ in crono.COLUMNAS]})


@app.get(PREFIJO + "/api/registro")
def api_registro(req: Request, desde: str = "", hasta: str = "", transporte_id: str = "", accion: str = "", texto: str = ""):
    _requiere(req)
    return registro.listar(_fecha(desde) if desde else None, _fecha(hasta) if hasta else None, _int(transporte_id) or None,
                           accion, texto)


@app.get(PREFIJO + "/api/analisis/rechazos")
def api_analisis_rechazos(req: Request, desde: str = "", hasta: str = "", transporte: str = "", base: str = ""):
    _requiere(req)
    d, h = _rango(desde, hasta)
    return rechazos.analisis(d, h, _int(transporte), base or None)


@app.get(PREFIJO + "/api/crono/{cid}/incidencias")
def api_crono_incidencias(req: Request, cid: int):
    _requiere(req, "gestion")
    return {"ok": True, "incidencias": incidencias.de_carga(cid), "tipos": incidencias.TIPOS}


@app.get(PREFIJO + "/api/crono/{cid}/candidatas")
def api_crono_candidatas(req: Request, cid: int):
    _requiere(req, "gestion")
    try:
        return {"ok": True, **crono.candidatas(cid)}
    except logica.Error as e:
        return _err(e)


@app.post(PREFIJO + "/api/crono/{cid}/{accion}")
async def api_crono_accion(req: Request, cid: int, accion: str):
    _mismo_origen(req)
    u = _requiere(req, "gestion")
    b = await req.json() if (await req.body()) else {}
    try:
        if accion == "asignar":
            return {"ok": True, "fila": crono.asignar(cid, b.get("patente"), u["usuario"])}
        if accion == "quitar":
            return {"ok": True, "fila": crono.quitar(cid, u["usuario"])}
        if accion == "editar":
            return {"ok": True, "fila": crono.editar(cid, b.get("campos") or {}, u["usuario"])}
        if accion == "incidencia":                 # analista / JRT: incidencia de la carga → mail a los admin
            try:
                return {"ok": True, "incidencia": incidencias.crear(cid, b.get("tipo"), b.get("detalle"), u["usuario"], u["rol"], u.get("nombre") or "",
                                                                     [x for x in (b.get("bloquear") or []) if x in ("unidad", "chofer")])}
            except ValueError as e:
                return _err(e)
        if accion == "transporte":                 # el analista le da la carga a un transporte (o se la saca)
            return {"ok": True, "fila": crono.asignar_transporte(cid, _int(b.get("transporte_id")) or None, u["usuario"])}
    except logica.Error as e:
        return _err(e)
    raise HTTPException(404)


@app.post(PREFIJO + "/api/crono-lote/{accion}")
async def api_crono_lote(req: Request, accion: str):
    _mismo_origen(req)
    u = _requiere(req, "gestion")
    b = await req.json()
    try:
        if accion in ("facturada", "no_facturada"):
            return {"ok": True, "n": crono.marcar(b.get("ids") or [], accion == "facturada", u["usuario"])}
        if accion == "reprogramar":                 # «🗓 Reprogramar»: turno de entrega y programación / preparación
            return {"ok": True, "n": crono.reprogramar(b.get("ids") or [], b, u["usuario"])}
        if accion == "hoy":                         # «📅 Factura hoy»: fecha de carga = hoy
            return {"ok": True, "n": crono.mover_fecha(b.get("ids") or [], db.hoy(), u["usuario"])}
        if accion in ("planta", "no_planta"):       # unidad en planta (manual)
            return {"ok": True, "n": crono.en_planta(b.get("ids") or [], accion == "planta", u["usuario"])}
        if accion == "borrar":
            return {"ok": True, "n": crono.borrar(b.get("ids") or [], u["usuario"])}
        if accion == "alias":
            return {"ok": True, **crono.guardar_alias(b.get("texto"), _int(b.get("transporte_id")))}
        if accion == "transporte":                 # «🚚 A un transporte»: el camioncito de la fila, para todas las marcadas
            if "transporte_id" not in b:
                return _err(logica.Error("Elegí el transporte."))
            return {"ok": True, **crono.asignar_transporte_lote(b.get("ids") or [], _int(b.get("transporte_id")) or None, u["usuario"])}
        if accion == "historico":                  # las despachadas pasan al Histórico (salen del crono)
            return {"ok": True, "n": crono.enviar_historico(b.get("ids") or [], u["usuario"])}
        if accion == "custodia":                   # empresa de custodia para las cargas seleccionadas
            n = custodias.asignar(b.get("ids") or [], b.get("empresa_id"), b.get("motivo"), u["usuario"], u["rol"],
                                  b.get("fecha"), b.get("hora"), b.get("horarios"))
            return {"ok": True, "n": n, "mail": _mail_custodia_auto([int(x) for x in b.get("ids") or []], u)}
    except (logica.Error, ValueError) as e:
        return _err(e)
    raise HTTPException(404)


@app.get(PREFIJO + "/consulta", response_class=HTMLResponse)
def consulta(req: Request, q: str = "", msg: str = ""):
    u = _requiere(req)
    res = None
    if q.strip():
        dni = logica.norm_dni(q)
        pat = logica.norm_patente(q)
        # Documentos: SIEMPRE en vivo contra GCG, sin caché (el exporte de GCG ya no se usa).
        if dni and len(dni) >= 6 and not any(ch.isalpha() for ch in q):
            res = {"tipo": "chofer", **logica.info_chofer(dni)}
            tipo, clave = "chofer", dni
        else:
            res = {"tipo": "unidad", **logica.info_unidad(pat)}
            tipo, clave = "unidad", pat
        vivo = gcg_api.consultar(tipo, clave, usar_cache=False) if gcg_api.activo() else {"ok": False, "error": "No hay API key de GCG cargada."}
        res["alertas"] = logica.alertas(clave if tipo == "unidad" else None, clave if tipo == "chofer" else None, forzar_vivo=True)
        if vivo.get("ok"):
            res["vivo"] = vivo
            res["semaforo"] = {**vivo["semaforo"], "criticos": vivo["criticos"]}
        else:
            res["vivo_error"] = vivo.get("error") or "GCG no contestó"
        # Proveedor y su JRT (maestro de proveedores): la unidad por su nº de proveedor; si no, por el CUIT del contratista en GCG
        prov = res.get("proveedor") or logica.proveedor_por_cuit(((res.get("vivo") or {}).get("contratista") or {}).get("cuit"))
        if prov:
            res["proveedor"] = prov
            jrt = (prov.get("jrt") or "").strip()
            if jrt:
                uj = auth.jrt_por_nombre(jrt) or {}
                res["jrt"] = {"nombre": jrt, "usuario": uj.get("usuario"), "usuario_nombre": uj.get("nombre"), "mail": uj.get("mail")}
    return plantillas.TemplateResponse(req, "consulta.html", {"u": u, "q": q, "res": res, "msg": msg, "hoy": db.hoy(),
                                                              "bloqueos": logica.bloqueos(), "gcg_vivo": gcg_api.activo()})


@app.get(PREFIJO + "/api/gcg/{tipo}/{clave}")
def api_gcg_vivo(req: Request, tipo: str, clave: str, fresco: str = ""):
    """Consulta en vivo a la API de GCG: tipo = chofer (DNI) o unidad (dominio). fresco=1 saltea el caché."""
    _requiere(req)
    if tipo not in ("chofer", "unidad"):
        raise HTTPException(404)
    return gcg_api.consultar(tipo, clave, usar_cache=fresco != "1")


# ------------------------------------------------------------------ GCG: API key, opciones y documentos críticos
@app.get(PREFIJO + "/gcg", response_class=HTMLResponse)
def gcg_pagina(req: Request, msg: str = "", error: str = ""):
    u = _requiere(req, "gestion")
    k = gcg_api.api_key()
    inf = secretos.info("gcg_api_key") or {}
    return plantillas.TemplateResponse(req, "gcg.html", {
        "u": u, "msg": msg, "error": error, "criticos": logica.criticos(solo_activos=False), "catalogo": gcg_api.CATALOGO,
        "clave": {"cargada": bool(k), "final": k[-4:] if k else "", "desde_env": bool(k) and not secretos.get_secreto("gcg_api_key"),
                  "actualizado": inf.get("actualizado"), "por": inf.get("por")},
        "cache_horas": gcg_api.cache_horas()})


@app.post(PREFIJO + "/gcg")
async def gcg_post(req: Request):
    _mismo_origen(req)
    u = _requiere(req, "gestion")
    f = {k: str(v) for k, v in (await req.form()).items()}
    accion = f.get("accion")
    if accion in ("clave", "borrar_clave") and "usuarios" not in u["puede"]:
        raise HTTPException(403, "Solo un administrador puede cargar la API key")
    if accion == "clave":
        k = f.get("api_key", "").strip()
        if len(k) < 8:
            return RedirectResponse(f"{PREFIJO}/gcg?error={quote('Pegá la API key completa.')}", 303)
        secretos.set_secreto("gcg_api_key", k, u["usuario"])
        with closing(db.con()) as c, c:
            c.execute("DELETE FROM gcg_vivo")       # otra key: no reusar respuestas viejas
        msg = "API key guardada (cifrada). Probala abajo con un DNI o una patente."
    elif accion == "borrar_clave":
        secretos.set_secreto("gcg_api_key", "", u["usuario"])
        msg = "API key borrada."
    elif accion == "opciones":
        try:
            secretos.poner("gcg_cache_horas", str(max(0.0, min(72.0, float(f.get("cache_horas") or 6)))), u["usuario"])
        except ValueError:
            pass
        msg = "Opciones guardadas."
    else:
        raise HTTPException(400)
    return RedirectResponse(f"{PREFIJO}/gcg?msg={quote(msg)}", 303)


@app.post(PREFIJO + "/criticos")
async def criticos_post(req: Request):
    _mismo_origen(req)
    _requiere(req, "gestion")
    f = {k: str(v) for k, v in (await req.form()).items()}
    try:
        logica.guardar_critico(f, _int(f.get("id")))
        msg = "Documento crítico guardado."
    except logica.Error as e:
        return RedirectResponse(f"{PREFIJO}/gcg?error={quote(str(e))}#criticos", 303)
    return RedirectResponse(f"{PREFIJO}/gcg?msg={quote(msg)}#criticos", 303)


@app.post(PREFIJO + "/consulta/bloqueo")
async def consulta_bloqueo(req: Request):
    _mismo_origen(req)
    u = _requiere(req, "gestion")
    f = {k: str(v) for k, v in (await req.form()).items()}
    try:
        if f.get("accion") == "quitar":
            logica.quitar_bloqueo(_int(f.get("id")), u["usuario"])
            msg = "Bloqueo quitado."
        else:
            logica.agregar_bloqueo(f.get("tipo"), f.get("clave"), f.get("motivo"), u["usuario"])
            msg = "Bloqueo agregado."
    except logica.Error as e:
        msg = str(e)
    return RedirectResponse(f"{PREFIJO}/consulta?q={quote(f.get('q', ''))}&msg={quote(msg)}", 303)


# ------------------------------------------------------------------ importar (maestro de unidades, GCG, bloqueados)
@app.get(PREFIJO + "/importar", response_class=HTMLResponse)
def importar_pagina(req: Request, msg: str = "", error: str = ""):
    return plantillas.TemplateResponse(req, "importar.html", {"u": _requiere(req, "gestion"), "msg": msg, "error": error,
                                                              "criticos": logica.criticos(solo_activos=False)})


@app.post(PREFIJO + "/api/importar/{tipo}")
async def importar(req: Request, tipo: str):
    _mismo_origen(req)
    u = _requiere(req, "gestion")
    b = await req.json()
    simular = b.get("simular", True) is not False
    filas = b.get("filas") or []
    # en otro hilo: mientras se importa, el panel le sigue contestando a los demás
    hacer = {"unidades": lambda: logica.importar_unidades(filas, simular), "gcg": lambda: logica.importar_gcg(filas, simular),
             "bloqueados": lambda: logica.importar_bloqueados(filas, u["usuario"], simular, b.get("reemplazar", True) is not False),
             "proveedores": lambda: logica.importar_proveedores(filas, simular)}.get(tipo)
    if not hacer:
        raise HTTPException(404)
    try:
        r = await run_in_threadpool(hacer)
    except logica.Error as e:
        return _err(e)
    return {"ok": True, "simulado": simular, **r}


# ------------------------------------------------------------------ integraciones (n8n / agentes) y ayuda
@app.get(PREFIJO + "/integraciones", response_class=HTMLResponse)
def integraciones(req: Request):
    u = _requiere(req, "usuarios")
    return plantillas.TemplateResponse(req, "integraciones.html", {
        "u": u, "webhook": webhooks.activo(), "urls": [x.split("?")[0] for x in webhooks.URLS],
        "firma": bool(webhooks.SECRETO), "eventos": sorted(webhooks.EVENTOS), "ultimos": webhooks.ultimos(),
        "api": bool(AGENTE_KEY), "base": f"{'https' if _https(req) else 'http'}://{req.headers.get('host')}"})


@app.post(PREFIJO + "/integraciones/prueba")
def integraciones_prueba(req: Request):
    _mismo_origen(req)
    u = _requiere(req, "usuarios")
    webhooks.enviar("prueba", {"mensaje": "Prueba desde el panel del disponible", "usuario": u["usuario"]})
    time.sleep(1.5)
    return RedirectResponse(PREFIJO + "/integraciones", 303)


@app.get(PREFIJO + "/ayuda", response_class=HTMLResponse)
def ayuda(req: Request):
    return plantillas.TemplateResponse(req, "ayuda.html", {"u": _requiere(req)})


@app.get(PREFIJO + "/salud")
def salud():
    return {"ok": True}


# ------------------------------------------------------------------ Histórico y Custodias (2026-12-08)
def _cols_crono():
    return [{"campo": c, "titulo": t} for c, t, _ in crono.VISIBLES]


@app.get(PREFIJO + "/historico", response_class=HTMLResponse)
def historico_pagina(req: Request):
    u = _requiere(req)
    return plantillas.TemplateResponse(req, "historico.html", {
        "u": u, "hoy": db.hoy(), "bases": logica.bases(), "transportes": logica.transportes(tipo="transporte"), "columnas": _cols_crono()})


@app.get(PREFIJO + "/api/historico")
def api_historico(req: Request, desde: str = "", hasta: str = "", base: str = "", transporte_id: str = "", texto: str = ""):
    _requiere(req)
    return {"ok": True, "filas": crono.historico(_fecha(desde, None), _fecha(hasta, None), base, _int(transporte_id), texto)}


@app.post(PREFIJO + "/api/historico/volver")
async def api_historico_volver(req: Request):
    _mismo_origen(req)
    u = _requiere(req, "gestion")
    b = await req.json()
    return {"ok": True, **crono.volver_del_historico(b.get("ids") or [], u["usuario"])}


@app.get(PREFIJO + "/custodias", response_class=HTMLResponse)
def custodias_pagina(req: Request):
    u = _requiere(req)
    return plantillas.TemplateResponse(req, "custodias.html", {
        "u": u, "hoy": db.hoy(), "bases": logica.bases(), "empresas": logica.transportes(tipo="custodia"),
        "columnas": _cols_crono(), "mail_activo": mail.config()["activo"]})


@app.get(PREFIJO + "/api/custodias")
def api_custodias(req: Request, desde: str = "", hasta: str = "", empresa_id: str = "", base: str = "", texto: str = ""):
    _requiere(req)
    return {"ok": True, "filas": custodias.listar(_fecha(desde, None), _fecha(hasta, None), empresa_id or None, base, texto)}


@app.get(PREFIJO + "/api/custodias/planillas.pdf")
def api_custodias_planillas(req: Request, ids: str = ""):
    """Las planillas de custodia (una página por carga) de las seleccionadas, para ver / imprimir."""
    _requiere(req)
    filas = custodias.por_ids([x for x in re.split(r"[,\s]+", ids) if x.isdigit()])
    if not filas:
        raise HTTPException(404, "Elegí cargas con custodia")
    nombre = f"planilla-custodia-{filas[0]['carga']}.pdf" if len(filas) == 1 else f"planillas-custodia-{db.hoy()}.pdf"
    return Response(custodias.pdf(filas), media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{nombre}"'})


def _custodia_token(token):
    t = _transporte_token(token)
    if (t.get("tipo") or "transporte") != "custodia":
        raise HTTPException(404, "Este link no es de una empresa de custodia")
    return t


@app.get(PREFIJO + "/publico/ct/{token}", response_class=HTMLResponse)
def publico_custodia_app(req: Request, token: str):
    """App de la empresa de custodia: sus cargas y el formulario del móvil (patente, chofer y acompañante)."""
    t = _custodia_token(token)
    return plantillas.TemplateResponse(req, "custodia_app.html", {"t": t, "token": token, "P": PREFIJO})


@app.get(PREFIJO + "/publico/ct/{token}/cargas")
def publico_custodia_cargas(token: str):
    t = _custodia_token(token)
    filas = custodias.de_empresa(t["id"])
    for f in filas:
        f["planilla"] = f"{PREFIJO}/publico/custodia/{custodias.token(f['id'])}.pdf"
    return {"ok": True, "empresa": t["nombre"], "hoy": db.hoy(), "filas": filas}


@app.post(PREFIJO + "/publico/ct/{token}/{cid}/rechazar")
async def publico_custodia_rechazar(token: str, cid: int, req: Request):
    t = _custodia_token(token)
    try:
        return {"ok": True, "fila": custodias.rechazar(t, cid, (await req.json()).get("motivo"))}
    except logica.Error as e:
        return _err(e)


@app.post(PREFIJO + "/publico/ct/{token}/{cid}")
async def publico_custodia_movil(token: str, cid: int, req: Request):
    t = _custodia_token(token)
    try:
        return {"ok": True, "fila": custodias.confirmar_movil(t, cid, await req.json())}
    except logica.Error as e:
        return _err(e)


@app.get(PREFIJO + "/publico/custodia/{token}")
def publico_custodia(token: str):
    """Link de la planilla de UNA carga para la empresa de custodia (va en el mail). Solo el PDF."""
    x = custodias.por_token(token.removesuffix(".pdf"))
    if not x:
        raise HTTPException(404, "Link inválido")
    return Response(custodias.pdf([x]), media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="planilla-custodia-{x["carga"]}.pdf"'})


def _mail_custodia(filas, e, para, u, xlsx=None):
    """Mail a la empresa de custodia: link a su app (confirma el móvil), planilla PDF de cada carga (adjunta + link), tabla y Excel.
    Devuelve el error o None; si sale, las marca enviadas (amarillo)."""
    filas = [custodias.tope_km(f) for f in filas]                    # distancias > 150 km → «150 KM»
    adjuntos = [(f"custodias-{re.sub(r'[^A-Za-z0-9_-]+', '_', e['nombre'])}-{db.hoy()}.xlsx", xlsx,
                 "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")] if xlsx else []
    links = []
    for f in filas:
        adjuntos.append((f"planilla-custodia-{f['carga']}.pdf", custodias.pdf([f]), "application/pdf"))
        links.append((f["carga"], mail.enlace(f"{PREFIJO}/publico/custodia/{custodias.token(f['id'])}.pdf")))
    app_link = mail.enlace(f"/cargar?t={e['token']}") if e.get("token") else ""
    cols = [("base", "BASE")] + [(c, t) for c, t, _ in crono.VISIBLES]
    asunto, intro, intro_txt = mail.plantilla("custodia", empresa=e["nombre"], cantidad=len(filas), fecha=db.hoy(),
                                              cargas=", ".join(dict.fromkeys(f["carga"] for f in filas)),
                                              base=", ".join(sorted({f["base"] for f in filas if f.get("base")})),
                                              usuario=u.get("nombre") or u["usuario"])
    boton = (f'<p style="margin:14px 0"><a href="{mail.e(app_link)}" style="background:#1f6f4a;color:#fff;padding:9px 16px;border-radius:6px;'
             f'text-decoration:none;font-weight:bold">🛡 Confirmar el móvil de cada carga</a></p>'
             f'<p style="font-size:12px;color:#666">En ese link ven sus cargas y cargan el móvil asignado: patente, DNI del chofer y del acompañante.</p>') if app_link else ""
    lista_links = ("<p><b>📄 Planilla de solicitud y control de cada carga</b> (también van adjuntas en PDF):</p><ul>"
                   + "".join(f'<li><a href="{mail.e(l)}">Carga {mail.e(c)}</a></li>' if l else f"<li>Carga {mail.e(c)} (adjunta)</li>" for c, l in links)
                   + "</ul>")
    cuerpo = (f'<div style="font-family:Arial,sans-serif;font-size:14px">{intro}{boton}{lista_links}{mail.tabla_html(cols, filas)}'
              f'<p style="color:#666;font-size:12px">Enviado desde el Disponible de unidades.</p></div>')
    txt = (intro_txt + (f"\n\nConfirmen el móvil en: {app_link}" if app_link else "") + "\n\nPlanillas:\n"
           + "\n".join(f"Carga {c}: {l or '(adjunta)'}" for c, l in links) + "\n\n" + "\t".join(t for _, t in cols))
    err = mail.enviar(para, asunto, cuerpo, txt, adjuntos=adjuntos)
    if not err:
        custodias.marcar_enviado([f["id"] for f in filas], u["usuario"], ", ".join(para))
        registro.anotar("mando_mail_custodia", u["usuario"], u["rol"], e, cargas=len(filas), para=", ".join(para),
                        carga=", ".join(f["carga"] for f in filas)[:300])
    return err


def _mail_custodia_auto(crono_ids, u):
    """Al asignar la custodia, el mail sale solo a la empresa (si hay mail configurado y la empresa tiene mail)."""
    if not mail.config()["activo"]:
        return "mail no configurado: quedan en rojo hasta que se informe"
    with closing(db.con()) as c:
        ids = [r["id"] for r in c.execute(f"SELECT id FROM custodias WHERE crono_id IN ({','.join('?' * len(crono_ids))}) AND empresa_id > 0",
                                          crono_ids)] if crono_ids else []
    filas = custodias.por_ids(ids)
    if not filas:
        return None
    e = logica.transporte(filas[0]["empresa_id"])
    para = mail.destinatarios(e.get("mail") or "")
    if not para:
        return f"{e['nombre']} no tiene mail: quedan en rojo (cargalo en Transportes)"

    def correr():
        err = _mail_custodia(filas, e, para, u)
        if err:
            print(f"[custodia] mail automático a {para}: {err}", flush=True)
    threading.Thread(target=correr, daemon=True).start()
    return f"mail automático a {', '.join(para)}"


@app.post(PREFIJO + "/api/custodias/mail")
async def api_custodias_mail(req: Request):
    """Le manda a la empresa de custodia sus cargas seleccionadas: tabla en el mail + el Excel (armado en el navegador)."""
    _mismo_origen(req)
    u = _requiere(req, "gestion")
    b = await req.json()
    ids = [int(x) for x in (b.get("ids") or [])][:2000]
    filas = [custodias.tope_km(f) for f in custodias.listar() if f["id"] in set(ids)]   # distancias > 150 km → «150 KM»
    empresas = {f["empresa_id"] for f in filas}
    if not filas:
        return _err("Seleccioná cargas.")
    if len(empresas) != 1:
        return _err("Seleccioná cargas de una sola empresa de custodia (filtrá por empresa).")
    if 0 in empresas or -1 in empresas:
        return _err("Las de monitoreo satelital o «cross: pide otra base» no van a ninguna empresa desde acá.")
    e = logica.transporte(empresas.pop())
    para = mail.destinatarios(b.get("para") or "") or mail.destinatarios(e.get("mail") or "")
    if not para:
        return _err(f"{e['nombre']} no tiene mail: cargalo en Transportes.")
    datos = None
    if b.get("xlsx"):
        try:
            datos = base64.b64decode(b["xlsx"], validate=True)
            if len(datos) > 3_000_000:
                raise ValueError
        except (ValueError, TypeError):
            return _err("El Excel adjunto no es válido.")
    err = _mail_custodia([f for f in custodias.por_ids(ids)], e, para, u, datos)
    if err:
        return _err(err)
    return {"ok": True, "mensaje": f"Mail enviado a {', '.join(para)} con {len(filas)} carga(s), sus planillas en PDF, el link para confirmar el móvil" + (" y el Excel." if datos else ".")}


# ------------------------------------------------------------------ Liberaciones (solicitudes de desbloqueo)
@app.get(PREFIJO + "/liberaciones", response_class=HTMLResponse)
def liberaciones_pagina(req: Request):
    u = _requiere(req, "gestion")
    c = mail.config()
    return plantillas.TemplateResponse(req, "liberaciones.html", {
        "u": u, "puede_aprobar": "aprobar" in u["puede"], "hoy": db.hoy(), "estados": liberaciones.ESTADOS,
        "jrt": liberaciones.destinos(u["usuario"])[0], "cc": liberaciones.destinos(u["usuario"])[1], "mail_activo": c["activo"],
        "bases": [b["nombre"] for b in logica.bases(solo_activas=True)], "jrts": auth.jrts()})


@app.get(PREFIJO + "/api/liberaciones")
def api_liberaciones(req: Request, estado: str = "abiertas", desde: str = "", hasta: str = "", texto: str = "", id: str = "", para_mi: str = ""):
    _requiere(req, "gestion")
    if _int(id):
        try:
            filas, cuenta = [liberaciones.obtener(_int(id))], {}
        except liberaciones.Error as e:
            return _err(e, 404)
    else:
        r = liberaciones.listar(estado, _fecha(desde, None) if desde else None, _fecha(hasta, None) if hasta else None, texto)
        filas, cuenta = r["filas"], r["cuenta"]
    yo = _requiere(req, "gestion")["usuario"]
    salida = []
    for x in filas:
        x["texto"] = liberaciones.texto(x)
        x["jrt_maestro"] = logica.jrt_maestro(x.get("transporte_id"))
        x["base_carga"] = liberaciones.base_de(x)
        x["responsable"] = liberaciones.responsable(x)
        x["para"], x["cc"] = liberaciones.destinos(None, r=x)
        resp = (x["responsable"] or {}).get("usuario")
        x["para_mi"] = resp is None or resp == yo or ((auth.suplente_activo(resp) or {}).get("usuario") == yo)
        if para_mi != "1" or x["para_mi"]:
            salida.append(x)
    return {"ok": True, "filas": salida, "cuenta": cuenta}


@app.post(PREFIJO + "/api/liberaciones/{lid}/{accion}")
async def api_liberacion_accion(req: Request, lid: int, accion: str):
    _mismo_origen(req)
    u = _requiere(req, "gestion")
    b = await req.json() if (await req.body()) else {}
    try:
        if accion == "solicitar":
            r = liberaciones.solicitar(lid, u["usuario"], b.get("nota", ""), rol=u["rol"], base=b.get("base"))
        elif accion == "reasignar":
            if "aprobar" not in u["puede"]:
                raise HTTPException(403, "Solo un JRT o un administrador pasa la liberación a otro JRT")
            r = liberaciones.reasignar(lid, b.get("jrt"), u["usuario"], u["rol"], b.get("nota", ""))
        elif accion in ("aprobar", "rechazar"):
            if "aprobar" not in u["puede"]:
                raise HTTPException(403, "Solo el JRT aprueba o rechaza desbloqueos")
            r = liberaciones.resolver(lid, u["usuario"], accion == "aprobar", b.get("nota", ""), rol=u["rol"])
        else:
            raise HTTPException(404)
    except liberaciones.Error as e:
        return _err(e)
    r["texto"] = liberaciones.texto(r)
    return {"ok": True, "fila": r}


# ------------------------------------------------------------------ Difusiones: pedidos especiales a TODOS los transportes
@app.get(PREFIJO + "/difusiones", response_class=HTMLResponse)
def difusiones_pagina(req: Request):
    u = _requiere(req, "gestion")
    return plantillas.TemplateResponse(req, "difusiones.html", {
        "u": u, "hoy": db.hoy(), "vence": (date.fromisoformat(db.hoy()) + timedelta(days=difusiones.DIAS_DEFECTO)).isoformat(),
        "bases": [b["nombre"] for b in logica.bases(solo_activas=True)], "mail_activo": mail.config()["activo"]})


@app.get(PREFIJO + "/api/difusiones")
def api_difusiones(req: Request, estado: str = "vigentes", texto: str = ""):
    u = _requiere(req, "gestion")
    return {"ok": True, "filas": difusiones.listar(estado, texto.strip()), "yo": u["usuario"], "puede_todo": u["rol"] in ("admin", "jrt")}


@app.get(PREFIJO + "/api/difusiones/nuevas")
def api_difusiones_nuevas(req: Request, desde: str = ""):
    _requiere(req, "gestion")
    return {"ok": True, "n": difusiones.contar_nuevas(desde), "ahora": db.ahora_iso()}


@app.post(PREFIJO + "/api/difusiones")
async def api_difusion_publicar(req: Request):
    _mismo_origen(req)
    u = _requiere(req, "gestion")
    b = await req.json()
    try:
        did = difusiones.publicar(u["usuario"], u.get("nombre"), b.get("titulo"), b.get("detalle"), b.get("vence", ""), b.get("base", ""),
                                  b.get("cupo"))
    except ValueError as e:
        return _err(e)
    return {"ok": True, "id": did}


@app.post(PREFIJO + "/api/difusiones/{did}/{accion}")
async def api_difusion_accion(req: Request, did: int, accion: str):
    _mismo_origen(req)
    u = _requiere(req, "gestion")
    b = await req.json() if (await req.body()) else {}
    try:
        if accion == "editar":
            difusiones.editar(did, u, b.get("titulo"), b.get("detalle"), b.get("vence", ""), b.get("base", ""), b.get("cupo"))
        elif accion in ("cerrar", "reabrir"):
            difusiones.cerrar(did, u, reabrir=accion == "reabrir")
        else:
            raise HTTPException(404)
    except ValueError as e:
        return _err(e)
    return {"ok": True}


# ------------------------------------------------------------------ Mensajes (chat panel ↔ transportes; base aparte)
def _lector(u):
    return f"u:{u['usuario']}"


@app.get(PREFIJO + "/api/mensajes/no-leidos")
def api_msj_no_leidos(req: Request):
    u = _requiere(req, "gestion")
    nl = mensajes.no_leidos(_lector(u))
    return {"ok": True, "n": sum(nl.values()), "hilos": nl}


@app.get(PREFIJO + "/api/mensajes/hilos")
def api_msj_hilos(req: Request):
    u = _requiere(req, "gestion")
    with closing(db.con()) as c:
        ttes = [{"hilo": f"tte-{r['id']}", "titulo": "🚚 " + r["nombre"]} for r in
                c.execute("SELECT id, nombre FROM transportes WHERE activo=1 ORDER BY nombre COLLATE NOCASE")]
    return {"ok": True, "hilos": mensajes.lista(_lector(u)), "destinos": [{"hilo": "equipo", "titulo": "👥 Equipo (interno del panel)"}] + ttes}


@app.get(PREFIJO + "/api/mensajes/archivo")
def api_msj_archivo(req: Request, q: str = ""):
    """Chats archivados (cargas que pasaron al histórico), con buscador en todo el texto."""
    _requiere(req, "gestion")
    mensajes.sincronizar_archivo()
    return {"ok": True, "hilos": mensajes.buscar_archivo(q)}


@app.get(PREFIJO + "/api/mensajes/buscar")
def api_msj_buscar(req: Request, q: str = ""):
    """Buscador en TODOS los chats (bandeja y archivados)."""
    _requiere(req, "gestion")
    return {"ok": True, "hilos": mensajes.buscar(q)}


@app.get(PREFIJO + "/api/mensajes/por-carga")
def api_msj_por_carga(req: Request):
    u = _requiere(req, "gestion")
    return {"ok": True, "cargas": mensajes.por_carga(_lector(u))}


@app.get(PREFIJO + "/api/mensajes/hilo/{hilo}")
def api_msj_leer(req: Request, hilo: str, desde: int = 0):
    u = _requiere(req, "gestion")
    try:
        return {"ok": True, **mensajes.leer(hilo, _lector(u), desde)}
    except mensajes.Error as e:
        return _err(e)


@app.post(PREFIJO + "/api/mensajes/hilo/{hilo}")
async def api_msj_escribir(req: Request, hilo: str):
    _mismo_origen(req)
    u = _requiere(req, "gestion")
    b = await req.json()
    try:
        mid = mensajes.escribir(hilo, _lector(u), f"{u.get('nombre') or u['usuario']} ({u['rol_nombre']})", "panel", b.get("texto"))
    except mensajes.Error as e:
        return _err(e)
    return {"ok": True, "id": mid}


# ------------------------------------------------------------------ Mail (SMTP) y envío del crono a los transportes
@app.get(PREFIJO + "/mail", response_class=HTMLResponse)
def mail_pagina(req: Request, msg: str = "", error: str = ""):
    u = _requiere(req, "gestion")
    inf = secretos.info("mail_clave") or {}
    return plantillas.TemplateResponse(req, "mail.html", {"u": u, "c": mail.config(), "msg": msg, "error": error,
                                                          "admin": "usuarios" in u["puede"], "clave_info": inf,
                                                          "plantillas": mail.plantillas_actuales()})


@app.post(PREFIJO + "/mail")
async def mail_post(req: Request):
    _mismo_origen(req)
    f = {k: str(v) for k, v in (await req.form()).items()}
    if f.get("accion") == "plantilla":               # los textos de los mails los puede ajustar cualquier analista
        u = _requiere(req, "gestion")
        try:
            mail.guardar_plantilla(f.get("tipo"), f.get("asunto"), f.get("cuerpo"), u["usuario"], f.get("restaurar") == "1")
        except ValueError as e:
            return RedirectResponse(f"{PREFIJO}/mail?error={quote(str(e))}#plantillas", 303)
        return RedirectResponse(f"{PREFIJO}/mail?msg={quote('Plantilla guardada: se usa en el próximo mail.')}#plantillas", 303)
    u = _requiere(req, "usuarios")
    if f.get("accion") == "probar":
        err = mail.enviar(f.get("para") or mail.config()["mail_de"], "Prueba de mail · Disponible de unidades",
                          "<p>Si te llegó este mail, el envío desde el Disponible funciona. ✔</p>", "Si te llegó este mail, el envío funciona.")
        dest = f"{PREFIJO}/mail?" + (f"error={quote(err)}" if err else f"msg={quote('Mail de prueba enviado a ' + (f.get('para') or mail.config()['mail_de']))}")
        return RedirectResponse(dest, 303)
    if f.get("mail_seguridad") not in ("starttls", "ssl", "ninguna"):
        f["mail_seguridad"] = "starttls"
    if f.get("mail_puerto") and not f["mail_puerto"].isdigit():
        return RedirectResponse(f"{PREFIJO}/mail?error={quote('El puerto es un número (587, 465 o 25).')}", 303)
    mail.guardar({**{k: f.get(k, "") for k in mail.CAMPOS}, "mail_clave": f.get("mail_clave", ""),
                  "borrar_clave": f.get("borrar_clave") == "1"}, u["usuario"])
    return RedirectResponse(f"{PREFIJO}/mail?msg={quote('Configuración guardada. Probala con «Mandar mail de prueba».')}", 303)


def _mail_transporte(t):
    p = logica.proveedor(t.get("nro_proveedor")) or {}
    return mail.destinatarios(p.get("mail") or "")


@app.get(PREFIJO + "/api/crono/mail-transporte")
def api_crono_mail_destino(req: Request, transporte_id: str = ""):
    _requiere(req, "gestion")
    t = logica.transporte(_int(transporte_id)) if _int(transporte_id) else None
    if not t:
        return _err("Elegí un transporte en el filtro.")
    return {"ok": True, "transporte": t["nombre"], "para": _mail_transporte(t), "mail_activo": mail.config()["activo"]}


@app.post(PREFIJO + "/api/crono/mail-transporte")
async def api_crono_mail(req: Request):
    """Manda por mail al transporte TODAS sus cargas del rango (mismas columnas que el crono). Manual, desde el crono."""
    _mismo_origen(req)
    u = _requiere(req, "gestion")
    b = await req.json()
    t = logica.transporte(_int(b.get("transporte_id"))) if _int(b.get("transporte_id")) else None
    if not t:
        return _err("Elegí un transporte en el filtro.")
    para = mail.destinatarios(b.get("para") or "") or _mail_transporte(t)
    if not para:
        return _err(f"{t['nombre']} no tiene mail en el maestro de proveedores.")
    filas = crono.listar(b.get("base") or None, _fecha(b.get("desde") or "", None), _fecha(b.get("hasta") or "", None),
                         transporte_id=t["id"], sin_fecha=False)["filas"]
    if not filas:
        return _err("No hay cargas de ese transporte en el rango.")
    cols = [(c, tt) for c, tt, _ in crono.VISIBLES]
    d0, d1 = b.get("desde") or "", b.get("hasta") or ""
    rango = f"del {d0[8:10]}/{d0[5:7]} al {d1[8:10]}/{d1[5:7]}" if d0 and d1 else ""
    asunto, intro, intro_txt = mail.plantilla("transporte", empresa=t["nombre"], cantidad=len(filas), rango=rango, fecha=db.hoy(),
                                              cargas=", ".join(dict.fromkeys(f["carga"] for f in filas)),
                                              base=", ".join(sorted({f["base"] for f in filas if f.get("base")})) or (b.get("base") or ""),
                                              usuario=u.get("nombre") or u["usuario"])
    link = mail.enlace(f"/cargar?t={t['token']}") if t.get("token") else ""
    boton = (f'<p style="margin:14px 0"><a href="{link}" style="background:#1f6f4a;color:#fff;padding:9px 16px;border-radius:6px;'
             f'text-decoration:none;font-weight:bold">Ver y cargar en el Disponible</a></p>'
             f'<p style="font-size:12px;color:#666">Tu link: <a href="{link}">{link}</a> — ahí ves estas cargas (pestaña Crono), '
             f'cargás tus unidades disponibles y le mandás a cada chofer su carga.</p>') if link else ""
    cuerpo = (f'<div style="font-family:Arial,sans-serif;font-size:14px">{intro}{boton}{mail.tabla_html([("base", "BASE")] + cols, filas)}'
              f'<p style="color:#666;font-size:12px">Enviado desde el Disponible de unidades.</p></div>')
    txt = intro_txt + (f"\n\nTu link del Disponible: {link}" if link else "") + "\n\n" + "\t".join(["BASE"] + [tt for _, tt in cols]) + "\n" + "\n".join("\t".join(str(f.get(c) or "") for c in ["base"] + [c for c, _ in cols]) for f in filas)
    adjuntos = []
    if b.get("xlsx"):
        try:
            datos = base64.b64decode(b["xlsx"], validate=True)
            if len(datos) > 3_000_000:
                raise ValueError
            adjuntos.append((f"crono-{re.sub(r'[^A-Za-z0-9_-]+', '_', t['nombre'])}-{db.hoy()}.xlsx", datos,
                             "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"))
        except (ValueError, TypeError):
            return _err("El Excel adjunto no es válido.")
    err = mail.enviar(para, asunto, cuerpo, txt, adjuntos=adjuntos)
    if err:
        return _err(err)
    registro.anotar("mando_mail_transporte", u["usuario"], u["rol"], t, base=b.get("base") or None, cargas=len(filas),
                    para=", ".join(para), rango=rango or None)
    return {"ok": True, "mensaje": f"Mail enviado a {', '.join(para)} con {len(filas)} carga(s)."}


# ------------------------------------------------------------------ público: el transporte con su link
def _transporte_token(token):
    t = logica.transporte(token=token)
    if not t:
        raise HTTPException(404, "Link inválido o dado de baja")
    return t


def _mio(t):
    e = logica.estado_dia(db.hoy(), t["id"])
    with closing(db.con()) as c:
        unis = [dict(r) for r in c.execute("""SELECT patente, tipo, tipo_equipo, pallets, bloqueado FROM unidades
                                              WHERE nro_proveedor=? ORDER BY patente""", (t["nro_proveedor"] or "-",))]
    return {"ok": True, "transporte": t["nombre"], "tipo": t.get("tipo") or "transporte", "fecha": e["fecha"], "cuota": t["cuota_dia"],
            "estado": e["transportes"][0] if e["transportes"] else None, "filas": e["filas"], "unidades": unis,
            "extra_difusiones": difusiones.extra_de(t["id"]),
            **(rec := logica.recientes(t["id"])), "choferes": choferes.para_elegir(t["id"], rec["choferes"])}


@app.get(PREFIJO + "/publico/t/{token}")
def publico_mio(token: str):
    return _mio(_transporte_token(token))


@app.get(PREFIJO + "/publico/t/{token}/mensajes/no-leidos")
def publico_msj_no_leidos(token: str):
    t = _transporte_token(token)
    nl = mensajes.no_leidos(f"t:{t['id']}", mensajes.hilos_transporte(t))
    return {"ok": True, "n": sum(nl.values()), "hilos": nl}


@app.get(PREFIJO + "/publico/t/{token}/mensajes/hilos")
def publico_msj_hilos(token: str):
    t = _transporte_token(token)
    hs = mensajes.lista(f"t:{t['id']}", mensajes.hilos_transporte(t))
    gral = f"tte-{t['id']}"
    destinos = [{"hilo": gral, "titulo": "💬 General con tus analistas"}]
    for h in hs:
        if h["id"] == gral:
            h["titulo"] = "💬 General con tus analistas"
    return {"ok": True, "hilos": hs, "destinos": destinos}


def _hilo_tte(t, hilo):
    if not mensajes.puede_transporte(t, hilo):
        raise HTTPException(404, "Esa conversación no es de tu transporte")


@app.get(PREFIJO + "/publico/t/{token}/mensajes/buscar")
def publico_msj_buscar(token: str, q: str = ""):
    """El transporte busca en SUS chats (los de sus cargas, solo lo de cuando la carga era suya, y el general)."""
    t = _transporte_token(token)
    return {"ok": True, "hilos": mensajes.buscar(q, hilos=mensajes.hilos_transporte(t), lector=f"t:{t['id']}")}


@app.get(PREFIJO + "/publico/t/{token}/mensajes/hilo/{hilo}")
def publico_msj_leer(token: str, hilo: str, desde: int = 0):
    t = _transporte_token(token)
    _hilo_tte(t, hilo)
    try:
        r = mensajes.leer(hilo, f"t:{t['id']}", desde)
    except mensajes.Error as e:
        return _err(e)
    if r["tipo"] == "tte":
        r["titulo"] = "💬 General con tus analistas"
    return {"ok": True, **r}


@app.post(PREFIJO + "/publico/t/{token}/mensajes/hilo/{hilo}")
async def publico_msj_escribir(token: str, hilo: str, req: Request):
    t = _transporte_token(token)
    _hilo_tte(t, hilo)
    b = await req.json()
    firma = " ".join(str(b.get("firma") or "").split())[:40]
    try:
        mid = mensajes.escribir(hilo, f"t:{t['id']}", t["nombre"] + (f" ({firma})" if firma else ""), "transporte", b.get("texto"))
    except mensajes.Error as e:
        return _err(e)
    return {"ok": True, "id": mid}


@app.get(PREFIJO + "/publico/t/{token}/difusiones")
def publico_difusiones(token: str):
    t = _transporte_token(token)
    return {"ok": True, "filas": difusiones.para_transporte(t)}


@app.post(PREFIJO + "/publico/t/{token}/difusiones/{did}")
async def publico_difusion_responder(token: str, did: int, req: Request):
    t = _transporte_token(token)
    b = await req.json() if (await req.body()) else {}
    try:
        r = difusiones.responder(did, t, b.get("patente", ""), b.get("texto", ""), b.get("patente2", ""), b.get("dni", ""),
                                 retirar=bool(b.get("retirar")), rid=_int(b.get("rid")))
    except ValueError as e:
        return _err(e)
    return {"ok": True, **(r or {})}


@app.get(PREFIJO + "/publico/t/{token}/alertas")
def publico_alertas(token: str, patente: str = "", patente2: str = "", patente3: str = "", dni: str = "", config: str = ""):
    t = _transporte_token(token)
    pats = [logica.norm_patente(x) for x in (patente, patente2, patente3) if logica.patente_valida(logica.norm_patente(x))]
    # Cada transporte ve SOLO lo suyo: de una unidad o un chofer que no es suyo se dice eso y nada más (ni bloqueos,
    # ni documentos, ni semáforo, ni tipo/pallets del maestro).
    duenos, ajenas = [], set()
    for p in pats:
        d = logica.dueno_unidad(p, t)
        if d:
            duenos.append(d)
            if d.get("dueno"):
                ajenas.add(p)
    dch = logica.dueno_chofer(dni, t) if dni else None
    chofer_ajeno = bool(dch and dch.get("dueno"))
    propias = [p for p in pats if p not in ajenas]
    dni_ok = logica.norm_dni(dni) if dni and not chofer_ajeno else None
    al = duenos + ([dch] if dch else [])
    if propias or dni_ok:
        al += [a for a in logica.alertas(propias, dni_ok, transporte=t) if not a.get("dueno")]
    u = logica.info_unidad(pats[-1])["unidad"] if pats and pats[-1] not in ajenas else None
    roles = (logica.CONFIGURACIONES.get(config) or (None, []))[1]
    equipo = [(p, roles[i] if i < len(roles) else f"Unidad {i + 1}") for i, p in enumerate(pats) if p not in ajenas]
    gcg = logica.detalle_gcg(equipo, dni_ok) if (equipo or dni_ok) else None
    return {"alertas": al, "gcg": gcg,
            "unidad": {k: u[k] for k in ("tipo", "pallets", "tipo_equipo")} if u else None,
            "clases": {p: logica.clase_equipo(p) for p in propias}}


def _crono_tte(t):
    """Las cargas del transporte con el celular del chofer (de su lista de choferes) para mandarle la carga por WhatsApp."""
    cel, nom = choferes.celulares(t["id"]), choferes.nombres(t["id"])
    return [{**{k: v for k, v in f.items() if k != "rechazos"}, "celular": cel.get(f.get("dni") or "", ""), "chofer": f.get("chofer") or nom.get(f.get("dni") or "", ""),
             "link_chofer": f"{PREFIJO}/publico/carga/{f.get('token_chofer') or crono.token_chofer(f['id'])}"}
            for f in crono.del_transporte(t["id"])]


# Link único de UNA carga para el chofer (el transporte se lo manda por WhatsApp). Solo lectura, sin nada más.
@app.get(PREFIJO + "/publico/carga/{token}", response_class=HTMLResponse)
def publico_carga(req: Request, token: str):
    f = crono.por_token_chofer(token)
    if not f:
        return HTMLResponse("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
                            "<body style='font-family:sans-serif;padding:2rem'><h2>Link inválido</h2><p>Pedile el link nuevo a tu transporte.</p>", 404)
    return plantillas.TemplateResponse(req, "carga_chofer.html", {"f": f, "refri": crono.es_refri(f)})


@app.get(PREFIJO + "/publico/t/{token}/crono")
def publico_crono(token: str):
    """Pestaña «Crono» del transporte: solo sus cargas (unos días atrás y los próximos)."""
    t = _transporte_token(token)
    return {"ok": True, "transporte": t["nombre"], "filas": _crono_tte(t),
            "columnas": [{"campo": c, "titulo": tt} for c, tt, _ in crono.VISIBLES], "motivos_rechazo": crono.MOTIVOS_RECHAZO, "motivo_frio": crono.MOTIVO_FRIO}


# Pestaña «Choferes»: los que fue informando en el disponible, con GCG (qué debe, bloqueado) y el celular.
@app.get(PREFIJO + "/publico/t/{token}/choferes")
def publico_choferes(token: str):
    t = _transporte_token(token)
    return {"ok": True, "choferes": choferes.listar(t)}


@app.post(PREFIJO + "/publico/t/{token}/choferes-lista")
async def publico_choferes_lista(token: str, req: Request):
    """Pega su lista (DNI, nombre, celular) para poder buscarlos por nombre; o saca uno que nunca usó."""
    t = _transporte_token(token)
    try:
        b = await req.json()
        r = {} if b.get("sacar") else choferes.agregar(t, b.get("texto"))
        if b.get("sacar"):
            choferes.sacar(t, b["sacar"])
    except logica.Error as e:
        return _err(e)
    return {"ok": True, **r, "choferes": choferes.listar(t)}


@app.post(PREFIJO + "/publico/t/{token}/choferes/{dni}")
async def publico_chofer_guardar(token: str, dni: str, req: Request):
    t = _transporte_token(token)
    try:
        b = await req.json()
        choferes.guardar(t, dni, b.get("celular"), b.get("nombre"))
    except logica.Error as e:
        return _err(e)
    return {"ok": True, "choferes": choferes.listar(t)}


# El coordinador del transporte elige qué unidad suya va a cada carga que el analista le asignó.
@app.get(PREFIJO + "/publico/t/{token}/crono/{cid}/unidades")
def publico_crono_unidades(token: str, cid: int):
    t = _transporte_token(token)
    try:
        f = crono.obtener(cid)
        if f["transporte_id"] != t["id"]:
            raise logica.Error("Esa carga no está asignada a tu transporte.")
        return {"ok": True, **crono.candidatas(cid, transporte_id=t["id"])}
    except logica.Error as e:
        return _err(e)


@app.get(PREFIJO + "/publico/t/{token}/cargas-para")
def publico_cargas_para(token: str, patente: str, base: str = ""):
    t = _transporte_token(token)
    try:
        return {"ok": True, **crono.cargas_para_unidad(patente, base or None, t["id"])}
    except logica.Error as e:
        return _err(e)


@app.post(PREFIJO + "/publico/t/{token}/crono/{cid}/{accion}")
async def publico_crono_accion(token: str, cid: int, accion: str, req: Request):
    t = _transporte_token(token)
    quien = f"Coordinador {t['nombre']}"
    try:
        b = await req.json() if (await req.body()) else {}
        motivo = str(b.get("motivo") or "").strip()[:200] or None
        if accion == "asignar":
            crono.asignar(cid, b.get("patente"), quien, rol="transporte", transporte_id=t["id"], motivo=motivo)
        elif accion == "rechazar":                      # no la puede tomar: vuelve al analista, con el motivo
            f = crono.obtener(cid)
            crono.rechazar(cid, t["id"], t["nombre"], motivo, quien)
            try:                                        # y le suena como mensaje de la carga
                mensajes.escribir(f"carga-{f['carga']}", f"t:{t['id']}", t["nombre"], "transporte", f"✖ Rechazamos la carga: {motivo}")
            except mensajes.Error:
                pass
        elif accion in ("quitar", "liberar"):          # la unidad vuelve al disponible: sirve para otra carga
            crono.quitar(cid, quien, rol="transporte", transporte_id=t["id"], motivo=motivo)
        elif accion == "reasignar":                     # otra unidad para esta carga; la anterior vuelve al disponible
            crono.reasignar(cid, b.get("patente"), quien, rol="transporte", transporte_id=t["id"], motivo=motivo)
        elif accion == "sacar":                         # sale de la carga Y del disponible (como «Sacar» de la lista)
            f = crono.obtener(cid)
            if f["transporte_id"] != t["id"]:
                raise logica.Error("Esa carga no está asignada a tu transporte.")
            pat = logica.norm_patente(f["tractor"] or "")
            if not f["uso_id"] or not pat:
                raise logica.Error("Esa carga no tiene unidad asignada.")
            crono.quitar(cid, quien, rol="transporte", transporte_id=t["id"], motivo=motivo)
            hoy = next((x for x in logica.estado_dia(None, t["id"])["filas"] if x["patente"] == pat), None)
            if hoy and hoy["estado"] == "disponible":
                logica.registrar_movimiento(t, {"accion": "quita", "patente": pat, "comentario": motivo or "sacada desde la carga"}, "link")
        else:
            raise HTTPException(404)
    except logica.Error as e:
        return _err(e)
    return {**_mio(t), "crono": _crono_tte(t)}


@app.post(PREFIJO + "/publico/t/{token}/gcg/{mid}")
def publico_reconsultar(token: str, mid: int):
    """El proveedor avisa que ya actualizó los documentos: se vuelve a consultar GCG para esa unidad."""
    t = _transporte_token(token)
    try:
        r = logica.reconsultar_gcg(mid, transporte_id=t["id"], por="transporte")
    except logica.Error as e:
        return _err(e)
    return {**_mio(t), "reconsulta": r}


@app.post(PREFIJO + "/publico/t/{token}/movimiento")
async def publico_movimiento(token: str, req: Request):
    t = _transporte_token(token)
    try:
        b = await req.json()
        fila, al = logica.registrar_movimiento(t, b, "link")
    except logica.Error as e:
        return _err(e)
    return {**_mio(t), "registrado": fila, "alertas": al}


# ------------------------------------------------------------------ API para agentes (n8n): Authorization: Bearer <AGENTE_API_KEY>
def _agente(req):
    k = req.headers.get("authorization", "").removeprefix("Bearer ").strip() or req.headers.get("x-api-key", "")
    if not AGENTE_KEY or not secrets.compare_digest(k, AGENTE_KEY):
        raise HTTPException(401, "Falta o no es válida la llave de la API (Authorization: Bearer ...)")


@app.get("/api/v1/estado")
def ag_estado(req: Request, fecha: str = "", transporte_id: str = ""):
    _agente(req)
    return logica.estado_dia(_fecha(fecha, db.hoy()), _int(transporte_id))


@app.get("/api/v1/transportes")
def ag_transportes(req: Request):
    _agente(req)
    return [{k: t[k] for k in ("id", "nombre", "nro_proveedor", "cuota_dia", "telefono", "activo")} for t in logica.transportes()]


@app.get("/api/v1/unidad/{patente}")
def ag_unidad(req: Request, patente: str):
    _agente(req)
    return {**logica.info_unidad(patente), "alertas": logica.alertas([patente])}


@app.get("/api/v1/chofer/{dni}")
def ag_chofer(req: Request, dni: str):
    _agente(req)
    return {**logica.info_chofer(dni), "alertas": logica.alertas(None, dni)}


@app.post("/api/v1/movimientos")
async def ag_movimiento(req: Request):
    _agente(req)
    b = await req.json()
    t = logica.transporte(tid=_int(b.get("transporte_id"))) if b.get("transporte_id") else logica.transporte(token=b.get("token"))
    if not t:
        return _err("Transporte inválido (mandá transporte_id o token).", 404)
    try:
        fila, al = logica.registrar_movimiento(t, b, "agente")
    except logica.Error as e:
        return _err(e)
    return {"ok": True, "movimiento": fila, "alertas": al}


@app.post("/api/v1/movimientos/{mid}/gcg")
def ag_reconsultar(req: Request, mid: int):
    _agente(req)
    try:
        return {"ok": True, **logica.reconsultar_gcg(mid, por="agente")}
    except logica.Error as e:
        return _err(e)


@app.post("/api/v1/usos")
async def ag_uso(req: Request):
    _agente(req)
    b = await req.json()
    try:
        return {"ok": True, "uso": logica.usar(b.get("patente"), b, "agente", _fecha(b.get("fecha"), db.hoy()))}
    except logica.Error as e:
        return _err(e)


@app.get("/api/v1/usos")
def ag_usos(req: Request, desde: str = "", hasta: str = "", transporte_id: str = ""):
    _agente(req)
    d, h = _rango(desde, hasta)
    return logica.listar("usos", d, h, _int(transporte_id))
