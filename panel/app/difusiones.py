"""Difusiones (2026-12-16): pedidos especiales que el analista publica para TODOS los transportes.

Ej. «Necesito 2 refris para un viaje a Mendoza el jueves». No es una carga del crono ni se asigna disponible: es un
mensaje masivo (título + detalle) que cada transporte ve arriba de todo cuando abre su link del disponible, y le puede
responder «🙋 Tengo unidad» (patente opcional + comentario). La respuesta le llega al analista que publicó (panel y mail).
Un transporte nunca ve las respuestas de los otros.
"""
from contextlib import closing
from datetime import date, timedelta

from . import auth, db, logica, mail, registro

ESQUEMA = """
CREATE TABLE IF NOT EXISTS difusiones (
    id INTEGER PRIMARY KEY AUTOINCREMENT, creado TEXT NOT NULL, usuario TEXT NOT NULL, autor TEXT, titulo TEXT NOT NULL,
    detalle TEXT, base TEXT, vence TEXT NOT NULL, cerrada TEXT, cerrada_por TEXT, editada TEXT);
CREATE TABLE IF NOT EXISTS difusion_respuestas (
    difusion_id INTEGER NOT NULL, transporte_id INTEGER NOT NULL, transporte TEXT, patente TEXT, texto TEXT,
    creado TEXT NOT NULL, actualizado TEXT, retirada TEXT, PRIMARY KEY (difusion_id, transporte_id));
CREATE TABLE IF NOT EXISTS difusion_vistas (
    difusion_id INTEGER NOT NULL, transporte_id INTEGER NOT NULL, primera TEXT NOT NULL, ultima TEXT NOT NULL,
    PRIMARY KEY (difusion_id, transporte_id));
"""
DIAS_DEFECTO = 2


def iniciar():
    with closing(db.con()) as c, c:
        c.executescript(ESQUEMA)


def _vigente_sql():
    return "cerrada IS NULL AND vence >= ?"


def obtener(did):
    with closing(db.con()) as c:
        r = c.execute("SELECT * FROM difusiones WHERE id=?", (did,)).fetchone()
    if not r:
        raise ValueError("La difusión no existe.")
    return dict(r)


def _limpiar(titulo, detalle, vence, base):
    titulo = " ".join(str(titulo or "").split())[:120]
    detalle = str(detalle or "").strip()[:2000]
    if len(titulo) < 4:
        raise ValueError("Poné un título (ej. «2 refris a Mendoza el jueves»).")
    hoy = db.hoy()
    try:
        vence = date.fromisoformat(vence).isoformat() if vence else (date.fromisoformat(hoy) + timedelta(days=DIAS_DEFECTO)).isoformat()
    except ValueError:
        raise ValueError("La fecha «vigente hasta» no es válida.") from None
    if vence < hoy:
        raise ValueError("«Vigente hasta» no puede ser anterior a hoy.")
    base = str(base or "").strip()[:60] or None
    return titulo, detalle, vence, base


def publicar(usuario, nombre, titulo, detalle, vence="", base=""):
    titulo, detalle, vence, base = _limpiar(titulo, detalle, vence, base)
    with closing(db.con()) as c, c:
        did = c.execute("INSERT INTO difusiones (creado, usuario, autor, titulo, detalle, base, vence) VALUES (?,?,?,?,?,?,?)",
                        (db.ahora_iso(), usuario, nombre or usuario, titulo, detalle, base, vence)).lastrowid
    registro.anotar("publico_difusion", usuario, base=base, titulo=titulo, vence=vence)
    return did


def _puede_tocar(d, u):
    if d["usuario"] != u["usuario"] and u["rol"] not in ("admin", "jrt"):
        raise ValueError("Solo la puede cambiar quien la publicó (o un JRT / admin).")


def editar(did, u, titulo, detalle, vence="", base=""):
    d = obtener(did)
    _puede_tocar(d, u)
    titulo, detalle, vence, base = _limpiar(titulo, detalle, vence, base)
    with closing(db.con()) as c, c:
        c.execute("UPDATE difusiones SET titulo=?, detalle=?, vence=?, base=?, editada=? WHERE id=?",
                  (titulo, detalle, vence, base, db.ahora_iso(), did))


def cerrar(did, u, reabrir=False):
    d = obtener(did)
    _puede_tocar(d, u)
    with closing(db.con()) as c, c:
        if reabrir:
            vence = max(d["vence"], db.hoy())
            c.execute("UPDATE difusiones SET cerrada=NULL, cerrada_por=NULL, vence=? WHERE id=?", (vence, did))
        else:
            c.execute("UPDATE difusiones SET cerrada=?, cerrada_por=? WHERE id=?", (db.ahora_iso(), u["usuario"], did))
    registro.anotar("reabrio_difusion" if reabrir else "cerro_difusion", u["usuario"], u["rol"], base=d["base"], titulo=d["titulo"])


def listar(estado="vigentes", texto=""):
    """Para el panel: cada difusión con sus respuestas y cuántos transportes la vieron."""
    hoy = db.hoy()
    where, args = [], []
    if estado == "vigentes":
        where.append(_vigente_sql()); args.append(hoy)
    elif estado == "cerradas":
        where.append("NOT (" + _vigente_sql() + ")"); args.append(hoy)
    if texto:
        where.append("(titulo LIKE ? OR detalle LIKE ? OR autor LIKE ? OR base LIKE ?)"); args += [f"%{texto}%"] * 4
    with closing(db.con()) as c:
        filas = [dict(r) for r in c.execute("SELECT * FROM difusiones" + (" WHERE " + " AND ".join(where) if where else "")
                                            + " ORDER BY id DESC LIMIT 300", args)]
        ids = [f["id"] for f in filas] or [0]
        q = ",".join("?" * len(ids))
        resp = {}
        for r in c.execute(f"""SELECT * FROM difusion_respuestas WHERE difusion_id IN ({q}) ORDER BY creado""", ids):
            resp.setdefault(r["difusion_id"], []).append(dict(r))
        vistas = dict(c.execute(f"SELECT difusion_id, COUNT(*) FROM difusion_vistas WHERE difusion_id IN ({q}) GROUP BY difusion_id", ids).fetchall())
        total = c.execute("SELECT COUNT(*) FROM transportes WHERE activo=1 AND COALESCE(tipo,'transporte')<>'custodia'").fetchone()[0]
    for f in filas:
        f["vigente"] = not f["cerrada"] and f["vence"] >= hoy
        f["respuestas"] = resp.get(f["id"], [])
        f["n_respuestas"] = sum(1 for r in f["respuestas"] if not r["retirada"])
        f["vistas"] = vistas.get(f["id"], 0)
        f["transportes"] = total
    return filas


def contar_nuevas(desde):
    """Respuestas (no retiradas) posteriores a «desde» en difusiones vigentes: para el globito del menú."""
    with closing(db.con()) as c:
        return c.execute("""SELECT COUNT(*) FROM difusion_respuestas r JOIN difusiones d ON d.id=r.difusion_id
                            WHERE r.retirada IS NULL AND COALESCE(r.actualizado, r.creado) > ? AND d.cerrada IS NULL AND d.vence >= ?""",
                         (desde or "", db.hoy())).fetchone()[0]


# ------------------------------------------------------------------ lado del transporte (link público)
def para_transporte(t):
    """Difusiones vigentes con la respuesta de ESE transporte (nunca las de otros). Anota que las vio."""
    hoy, ahora = db.hoy(), db.ahora_iso()
    with closing(db.con()) as c, c:
        filas = [dict(r) for r in c.execute(f"""SELECT id, creado, autor, titulo, detalle, base, vence FROM difusiones
                                                WHERE {_vigente_sql()} ORDER BY id DESC""", (hoy,))]
        for f in filas:
            r = c.execute("SELECT patente, texto, creado, actualizado, retirada FROM difusion_respuestas WHERE difusion_id=? AND transporte_id=?",
                          (f["id"], t["id"])).fetchone()
            f["mia"] = dict(r) if r and not r["retirada"] else None
            c.execute("""INSERT INTO difusion_vistas (difusion_id, transporte_id, primera, ultima) VALUES (?,?,?,?)
                         ON CONFLICT (difusion_id, transporte_id) DO UPDATE SET ultima=excluded.ultima""", (f["id"], t["id"], ahora, ahora))
    return filas


def responder(did, t, patente="", texto="", retirar=False):
    d = obtener(did)
    if d["cerrada"] or d["vence"] < db.hoy():
        raise ValueError("Este pedido ya se cerró.")
    ahora = db.ahora_iso()
    if retirar:
        with closing(db.con()) as c, c:
            c.execute("UPDATE difusion_respuestas SET retirada=? WHERE difusion_id=? AND transporte_id=?", (ahora, did, t["id"]))
        registro.anotar("retiro_respuesta_difusion", t["nombre"], "transporte", t, titulo=d["titulo"])
        return
    texto = str(texto or "").strip()[:500]
    pats = [logica.norm_patente(x) for x in str(patente or "").replace("+", " ").replace(",", " ").split()]
    pats = [p for p in pats if p][:3]
    for p in pats:
        if not logica.patente_valida(p):
            raise ValueError(f"La patente {p} no es válida.")
    patente = " + ".join(pats)
    if not patente and len(texto) < 3:
        raise ValueError("Poné la patente o contá qué unidad tenés.")
    with closing(db.con()) as c, c:
        antes = c.execute("SELECT 1 FROM difusion_respuestas WHERE difusion_id=? AND transporte_id=? AND retirada IS NULL",
                          (did, t["id"])).fetchone()
        c.execute("""INSERT INTO difusion_respuestas (difusion_id, transporte_id, transporte, patente, texto, creado)
                     VALUES (?,?,?,?,?,?)
                     ON CONFLICT (difusion_id, transporte_id) DO UPDATE SET patente=excluded.patente, texto=excluded.texto,
                       transporte=excluded.transporte, actualizado=?, retirada=NULL""",
                  (did, t["id"], t["nombre"], patente or None, texto or None, ahora, ahora))
    registro.anotar("respondio_difusion", t["nombre"], "transporte", t, patente=patente or None, base=d["base"],
                    titulo=d["titulo"], texto=texto or None)
    _avisar_autor(d, t, patente, texto, cambio=bool(antes))


def _avisar_autor(d, t, patente, texto, cambio=False):
    autor = auth.datos(d["usuario"])
    para = auth.mails_de([autor]) if autor else []
    if not para or not mail.config()["activo"]:
        return
    e = mail.e
    link = mail.enlace(f"/panel/difusiones#d{d['id']}")
    asunto = f"🙋 {t['nombre']} {'cambió su respuesta' if cambio else 'respondió'}: {d['titulo']}"
    html = (f"<p><b>{e(t['nombre'])}</b> {'cambió su respuesta a' if cambio else 'respondió'} tu difusión <b>{e(d['titulo'])}</b>.</p>"
            + mail.tabla_html([("unidad", "Unidad"), ("comentario", "Comentario")], [{"unidad": patente or "—", "comentario": texto or "—"}])
            + (f'<p><a href="{e(link)}">Ver todas las respuestas en el panel</a></p>' if link else ""))
    mail.enviar_luego(para, asunto, html, f"{t['nombre']} respondió «{d['titulo']}»: {patente or '-'} {texto or ''}")
