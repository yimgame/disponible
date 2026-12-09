"""Liberaciones = solicitudes de desbloqueo (2026-12-07).

Cada vez que un transporte pone disponible una unidad con bloqueo (de la unidad o del chofer) queda una fila acá, con
la foto de ese momento: motivo del bloqueo y documentos de GCG (vencidos / por vencer / faltantes) de cada patente y
del chofer. Se le avisa por mail al JRT con el link a la lista.

Estados: pendiente (detectada) → solicitada (un analista pidió liberarla) → aprobada / rechazada (el JRT).
Si al volver a consultar GCG la unidad queda en orden, pasa a «sin_bloqueo» (se resolvió sola).
El analista solicita y comparte (mail / WhatsApp / copiar); solo el JRT (o admin) aprueba o rechaza.
Pendiente: mandar la aprobación a la app de bloqueos por API (token) para registrar la liberación y ejecutarla en JDE.
"""
import json
from contextlib import closing

from . import auth, db, logica, mail, registro

ESQUEMA = """
CREATE TABLE IF NOT EXISTS liberaciones (
    id INTEGER PRIMARY KEY AUTOINCREMENT, movimiento_id INTEGER UNIQUE, creado TEXT NOT NULL, fecha TEXT,
    transporte_id INTEGER, transporte TEXT, patentes TEXT, chofer_dni TEXT, chofer_nombre TEXT, motivo TEXT,
    gcg_detalle TEXT, estado TEXT NOT NULL DEFAULT 'pendiente', solicitada_por TEXT, solicitada_en TEXT,
    resuelta_por TEXT, resuelta_en TEXT, nota TEXT, mail TEXT);
CREATE INDEX IF NOT EXISTS liberaciones_estado ON liberaciones(estado);
"""
ESTADOS = {"pendiente": "Pendiente", "solicitada": "Solicitada", "aprobada": "Aprobada", "rechazada": "Rechazada",
           "sin_bloqueo": "Se resolvió sola (GCG en orden)"}


class Error(Exception):
    pass


def iniciar():
    with closing(db.con()) as c, c:
        c.executescript(ESQUEMA)
        # las que ya estaban cargadas con bloqueo antes de que existiera esta pantalla
        for m in c.execute("""SELECT * FROM movimientos m WHERE accion='agrega' AND bloqueado=1
                              AND NOT EXISTS (SELECT 1 FROM liberaciones l WHERE l.movimiento_id=m.id)""").fetchall():
            c.execute(*_insert(dict(m)))


def _insert(m):
    fila = {"movimiento_id": m["id"], "creado": m.get("creado") or db.ahora_iso(), "fecha": m.get("fecha"),
            "transporte_id": m.get("transporte_id"), "transporte": m.get("transporte"),
            "patentes": " + ".join(p for p in (m.get("patente"), m.get("patente2"), m.get("patente3")) if p),
            "chofer_dni": m.get("chofer_dni"), "chofer_nombre": m.get("chofer_nombre"), "motivo": m.get("bloqueo_motivo"),
            "gcg_detalle": m.get("gcg_detalle")}
    return (f"INSERT OR IGNORE INTO liberaciones ({', '.join(fila)}) VALUES ({', '.join('?' * len(fila))})", list(fila.values()))


def obtener(lid):
    with closing(db.con()) as c:
        r = c.execute("SELECT * FROM liberaciones WHERE id=?", (lid,)).fetchone()
    if not r:
        raise Error("No existe esa solicitud.")
    return _armar(dict(r))


def _armar(r):
    try:
        r["gcg"] = json.loads(r.get("gcg_detalle") or "null")
    except ValueError:
        r["gcg"] = None
    r.pop("gcg_detalle", None)
    r["estado_txt"] = ESTADOS.get(r["estado"], r["estado"])
    return r


def listar(estado="abiertas", desde=None, hasta=None, texto=""):
    q, a = "SELECT * FROM liberaciones WHERE 1=1", []
    if estado == "abiertas":
        q += " AND estado IN ('pendiente', 'solicitada')"
    elif estado:
        q += " AND estado=?"; a.append(estado)
    if desde:
        q += " AND fecha>=?"; a.append(desde)
    if hasta:
        q += " AND fecha<=?"; a.append(hasta)
    if texto:
        t = f"%{texto.strip().upper()}%"
        q += " AND (upper(patentes) LIKE ? OR upper(transporte) LIKE ? OR chofer_dni LIKE ? OR upper(chofer_nombre) LIKE ?)"
        a += [t] * 4
    with closing(db.con()) as c:
        filas = [_armar(dict(r)) for r in c.execute(q + " ORDER BY creado DESC LIMIT 1000", a)]
        cuenta = {r["estado"]: r["n"] for r in c.execute("SELECT estado, count(*) n FROM liberaciones GROUP BY estado")}
    return {"filas": filas, "cuenta": cuenta}


# ------------------------------------------------------------------ texto para mail / WhatsApp / copiar
def _docs(g):
    """[(quién, [líneas])] con lo que debe cada patente y el chofer en GCG en ese momento."""
    out = []
    if not g:
        return out
    est = {"vencido": "vencido", "falta": "falta cargar", "por vencer": "por vencer"}
    fmt = lambda p: f"{p['documento']} — {est.get(p['estado'], p['estado'])}" + (
        f" ({p['fecha'][8:10]}/{p['fecha'][5:7]}/{p['fecha'][:4]})" if p.get("fecha") else "") + (" · crítico" if p.get("critico") else "")
    for u in g.get("unidades") or []:
        out.append((f"{u.get('rol') or 'Unidad'} {u['patente']}: {u.get('texto') or ''}", [fmt(p) for p in u.get("pendientes") or []]))
    if g.get("chofer"):
        out.append((f"Chofer: {g['chofer'].get('texto') or ''}", [fmt(p) for p in g["chofer"].get("pendientes") or []]))
    return out


def texto(r):
    l = [f"Solicitud de desbloqueo #{r['id']} — {r['transporte']}",
         f"Puesta disponible: {r['creado'][8:10]}/{r['creado'][5:7]} {r['creado'][11:16]}",
         f"Equipo: {r['patentes']}"]
    if r.get("chofer_dni"):
        l.append(f"Chofer: {(r.get('chofer_nombre') or '').strip()} DNI {r['chofer_dni']}".replace("  ", " "))
    l.append(f"Motivo del bloqueo: {r.get('motivo') or '—'}")
    for quien, docs in _docs(r.get("gcg")):
        l.append(quien)
        l += [f"  - {d}" for d in docs]
    url = mail.enlace(f"/panel/liberaciones?id={r['id']}")
    if url:
        l.append(f"Ver / aprobar: {url}")
    return "\n".join(l)


def html_mail(r, intro, intro_html=None):
    e = mail.e
    docs = "".join(f"<p style='margin:8px 0 2px'><b>{e(q)}</b></p>" + ("<ul style='margin:0'>" + "".join(f"<li>{e(d)}</li>" for d in ds) + "</ul>" if ds else "")
                   for q, ds in _docs(r.get("gcg")))
    url = mail.enlace(f"/panel/liberaciones?id={r['id']}")
    return f"""<div style="font-family:Arial,sans-serif;font-size:14px">
{intro_html or f"<p>{e(intro)}</p>"}
<table style="border-collapse:collapse">
<tr><td style="padding:2px 10px 2px 0;color:#555">Transporte</td><td><b>{e(r['transporte'] or '')}</b></td></tr>
<tr><td style="padding:2px 10px 2px 0;color:#555">Puesta disponible</td><td>{e(r['creado'][:16].replace('T', ' '))}</td></tr>
<tr><td style="padding:2px 10px 2px 0;color:#555">Equipo</td><td><b>{e(r['patentes'] or '')}</b></td></tr>
<tr><td style="padding:2px 10px 2px 0;color:#555">Chofer</td><td>{e((r.get('chofer_nombre') or '') + (' · DNI ' + r['chofer_dni'] if r.get('chofer_dni') else ''))}</td></tr>
<tr><td style="padding:2px 10px 2px 0;color:#555">Motivo del bloqueo</td><td style="color:#b3261e"><b>{e(r.get('motivo') or '—')}</b></td></tr>
</table>
<h3 style="margin:14px 0 4px;font-size:15px">Documentos en GCG en ese momento</h3>{docs or '<p>(sin detalle de GCG)</p>'}
{f'<p style="margin-top:16px"><a href="{e(url)}" style="background:#1f6f4a;color:#fff;padding:8px 14px;border-radius:6px;text-decoration:none">Ver la lista de liberaciones</a></p>' if url else ''}
</div>"""


def destinos(usuario=None, transporte_id=None):
    """(para, cc) de los avisos. Con usuario (un analista que solicita): su JRT, con copia a los analistas de ese JRT
    (él incluido). Sin usuario (detección automática): todos los JRT, con copia a sus analistas. Siempre se suman los
    mails extra de ⚙ → ✉ Mail. Si alguno está de vacaciones (Mi cuenta → quién me cubre), le llega también al que lo cubre."""
    # A quién: el JRT del transporte según el maestro de proveedores (columna JRT) y el JRT del analista que la pide.
    # Si no se sabe ninguno (transporte sin JRT en el maestro y sin analista), a todos los JRT.
    yo = auth.datos(usuario) if usuario else None
    quienes = set()
    j_maestro = auth.jrt_por_nombre(logica.jrt_maestro(transporte_id)) if transporte_id else None
    if j_maestro:
        quienes.add(j_maestro["usuario"])
    if yo and yo.get("rol") == "analista" and yo.get("jrt"):
        quienes.add(yo["jrt"])
    jefes = [j for j in auth.jrts() if j["usuario"] in quienes] or auth.jrts()
    para = auth.mails_de(jefes) + mail.jrt()
    cc = auth.mails_de([a for j in jefes for a in auth.analistas_de(j["usuario"])])
    if yo:
        cc += auth.mails_de([yo])
    vistos = set()
    uniq = lambda xs: [x for x in xs if not (x.lower() in vistos or vistos.add(x.lower()))]
    para = uniq(para)
    return para, uniq([x for x in cc if x.lower() not in {p.lower() for p in para}])


def _avisar_jrt(r, intro, asunto, usuario=None):
    para, cc = destinos(usuario, r.get("transporte_id"))
    if not para or not mail.config()["activo"]:
        return "sin mail configurado" if not mail.config()["activo"] else "sin mail del JRT"

    def anotar(err):
        with closing(db.con()) as c, c:
            c.execute("UPDATE liberaciones SET mail=? WHERE id=?",
                      ((err or f"enviado a {', '.join(para)}" + (f" (cc {', '.join(cc)})" if cc else ""))[:300], r["id"]))
    asunto_p, intro_html, intro_txt = mail.plantilla(
        "desbloqueo", aviso=intro, aviso_corto=asunto.split(":")[0], transporte=r.get("transporte") or "", patentes=r.get("patentes") or "",
        chofer=" ".join(x for x in ((r.get("chofer_nombre") or "").strip(), f"DNI {r['chofer_dni']}" if r.get("chofer_dni") else "") if x),
        motivo=r.get("motivo") or "", fecha=db.hoy(), usuario=usuario or "Disponible de unidades")
    mail.enviar_luego(para, asunto_p, html_mail(r, intro, intro_html), intro_txt + "\n\n" + texto(r), al_terminar=anotar, cc=cc)
    return "enviando"


# ------------------------------------------------------------------ flujo
def detectar(mov):
    """La llama logica.registrar_movimiento cuando una unidad se pone disponible con bloqueo."""
    try:
        with closing(db.con()) as c, c:
            c.executescript(ESQUEMA)
            c.execute(*_insert(mov))
            lid = c.execute("SELECT id FROM liberaciones WHERE movimiento_id=?", (mov["id"],)).fetchone()["id"]
        r = obtener(lid)
        _avisar_jrt(r, "Se puso disponible una unidad con bloqueo. Si corresponde, se puede pedir la liberación.",
                    f"Disponible con bloqueo: {r['patentes']} ({r['transporte']})")
    except Exception as e:                       # noqa: BLE001 — nunca frena la carga del disponible
        print(f"[liberaciones] no se pudo anotar el movimiento {mov.get('id')}: {e}", flush=True)


def solicitar(lid, usuario, nota="", rol="analista"):
    r = obtener(lid)
    if r["estado"] not in ("pendiente", "solicitada"):
        raise Error(f"Esa solicitud ya está {r['estado_txt'].lower()}.")
    with closing(db.con()) as c, c:
        c.execute("UPDATE liberaciones SET estado='solicitada', solicitada_por=?, solicitada_en=?, nota=COALESCE(NULLIF(?, ''), nota) WHERE id=?",
                  (usuario, db.ahora_iso(), (nota or "").strip()[:300], lid))
    r = obtener(lid)
    registro.anotar("solicito_desbloqueo", usuario, rol, (r["transporte_id"], r["transporte"]), patente=r["patentes"],
                    motivo=r["motivo"], nota=r.get("nota") or None, chofer_dni=r.get("chofer_dni"))
    r["aviso_mail"] = _avisar_jrt(r, f"{usuario} solicita la liberación de esta unidad." + (f" Nota: {r['nota']}" if r.get("nota") else ""),
                                  f"Solicitud de desbloqueo: {r['patentes']} ({r['transporte']})", usuario)
    return r


def resolver(lid, usuario, aprobar, nota="", rol="jrt"):
    r = obtener(lid)
    if r["estado"] not in ("pendiente", "solicitada"):
        raise Error(f"Esa solicitud ya está {r['estado_txt'].lower()}.")
    estado = "aprobada" if aprobar else "rechazada"
    with closing(db.con()) as c, c:
        c.execute("UPDATE liberaciones SET estado=?, resuelta_por=?, resuelta_en=?, nota=COALESCE(NULLIF(?, ''), nota) WHERE id=?",
                  (estado, usuario, db.ahora_iso(), (nota or "").strip()[:300], lid))
    r = obtener(lid)
    registro.anotar("aprobo_desbloqueo" if aprobar else "rechazo_desbloqueo", usuario, rol, (r["transporte_id"], r["transporte"]),
                    patente=r["patentes"], motivo=r["motivo"], nota=(nota or "").strip() or None, chofer_dni=r.get("chofer_dni"))
    return r


def al_reconsultar(mov_id, sigue_bloqueado):
    """Si GCG ya da la unidad en orden, la solicitud abierta se cierra sola."""
    if sigue_bloqueado:
        return
    try:
        with closing(db.con()) as c, c:
            c.execute("""UPDATE liberaciones SET estado='sin_bloqueo', resuelta_por='GCG', resuelta_en=?
                         WHERE movimiento_id=? AND estado IN ('pendiente', 'solicitada')""", (db.ahora_iso(), mov_id))
    except Exception as e:                       # noqa: BLE001
        print(f"[liberaciones] reconsulta {mov_id}: {e}", flush=True)
