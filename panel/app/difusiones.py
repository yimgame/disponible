"""Difusiones (2026-12-16): pedidos especiales que el analista publica para TODOS los transportes.

Ej. «Cargas de pallet zona norte», «2 refris para Mendoza el jueves». No es una carga del crono: es un mensaje masivo
(título + detalle) que cada transporte ve arriba de todo cuando abre su link del disponible.

Dos formas:
- SIN cantidad: el transporte responde «🙋 Tengo unidad» (patente opcional + comentario), una respuesta por transporte.
- CON cantidad de unidades (cupo): el transporte PONE la unidad (patente, semi y chofer opcionales), con el mismo control
  que el disponible (que sea suya y que no esté bloqueada). Puede poner varias. Los primeros que llenan el cupo quedan y la
  difusión se cierra sola («cupo completo»); si alguno saca su unidad, se reabre.
Las respuestas le llegan al analista que publicó (panel y mail). Un transporte nunca ve las respuestas de los otros (del
cupo solo ve cuántos lugares quedan).
"""
from contextlib import closing
from datetime import date, timedelta

from . import auth, db, logica, mail, registro

ESQUEMA = """
CREATE TABLE IF NOT EXISTS difusiones (
    id INTEGER PRIMARY KEY AUTOINCREMENT, creado TEXT NOT NULL, usuario TEXT NOT NULL, autor TEXT, titulo TEXT NOT NULL,
    detalle TEXT, base TEXT, vence TEXT NOT NULL, cerrada TEXT, cerrada_por TEXT, editada TEXT, cupo INTEGER);
CREATE TABLE IF NOT EXISTS difusion_vistas (
    difusion_id INTEGER NOT NULL, transporte_id INTEGER NOT NULL, primera TEXT NOT NULL, ultima TEXT NOT NULL,
    PRIMARY KEY (difusion_id, transporte_id));
"""
RESPUESTAS = """
CREATE TABLE IF NOT EXISTS difusion_respuestas (
    id INTEGER PRIMARY KEY AUTOINCREMENT, difusion_id INTEGER NOT NULL, transporte_id INTEGER NOT NULL, transporte TEXT,
    patente TEXT, patente2 TEXT, chofer_dni TEXT, chofer_nombre TEXT, texto TEXT, avisos TEXT,
    creado TEXT NOT NULL, actualizado TEXT, retirada TEXT);
CREATE INDEX IF NOT EXISTS difusion_respuestas_d ON difusion_respuestas(difusion_id, transporte_id);
"""
DIAS_DEFECTO = 2
POR_CUPO = "cupo"                                # cerrada_por cuando se llenó sola


class Error(ValueError):
    pass


def iniciar():
    with closing(db.con()) as c, c:
        c.executescript(ESQUEMA)
        if "cupo" not in {r["name"] for r in c.execute("PRAGMA table_info(difusiones)")}:
            c.execute("ALTER TABLE difusiones ADD COLUMN cupo INTEGER")
        cols = {r["name"] for r in c.execute("PRAGMA table_info(difusion_respuestas)")}
        if cols and "id" not in cols:            # 1ª versión: una respuesta por transporte (PK difusión+transporte) → por id
            c.execute("ALTER TABLE difusion_respuestas RENAME TO difusion_respuestas_v1")
            c.executescript(RESPUESTAS)
            c.execute("""INSERT INTO difusion_respuestas (difusion_id, transporte_id, transporte, patente, texto, creado, actualizado, retirada)
                         SELECT difusion_id, transporte_id, transporte, patente, texto, creado, actualizado, retirada FROM difusion_respuestas_v1""")
        else:
            c.executescript(RESPUESTAS)


def _vigente_sql(p=""):
    return f"{p}cerrada IS NULL AND {p}vence >= ?"


def obtener(did):
    with closing(db.con()) as c:
        r = c.execute("SELECT * FROM difusiones WHERE id=?", (did,)).fetchone()
    if not r:
        raise Error("La difusión no existe.")
    return dict(r)


def _limpiar(titulo, detalle, vence, base, cupo):
    titulo = " ".join(str(titulo or "").split())[:120]
    detalle = str(detalle or "").strip()[:2000]
    if len(titulo) < 4:
        raise Error("Poné un título (ej. «Cargas de pallet zona norte»).")
    hoy = db.hoy()
    try:
        vence = date.fromisoformat(vence).isoformat() if vence else (date.fromisoformat(hoy) + timedelta(days=DIAS_DEFECTO)).isoformat()
    except ValueError:
        raise Error("La fecha «vigente hasta» no es válida.") from None
    if vence < hoy:
        raise Error("«Vigente hasta» no puede ser anterior a hoy.")
    base = str(base or "").strip()[:60] or None
    try:
        cupo = int(float(cupo)) if str(cupo or "").strip() else None
    except ValueError:
        raise Error("La cantidad de unidades tiene que ser un número.") from None
    if cupo is not None and not 1 <= cupo <= 200:
        raise Error("Cantidad de unidades entre 1 y 200 (o vacío si no hay un número fijo).")
    return titulo, detalle, vence, base, cupo


def _ocupadas(c, did):
    return c.execute("SELECT COUNT(*) FROM difusion_respuestas WHERE difusion_id=? AND retirada IS NULL", (did,)).fetchone()[0]


def _ajustar_cupo(c, did):
    """Cierra sola la difusión si se llenó el cupo, o la reabre si se había cerrado por cupo y quedó lugar.
    Devuelve "cerro", "reabrio" o None."""
    d = dict(c.execute("SELECT * FROM difusiones WHERE id=?", (did,)).fetchone())
    n = _ocupadas(c, did)
    if d["cupo"] and n >= d["cupo"] and not d["cerrada"]:
        c.execute("UPDATE difusiones SET cerrada=?, cerrada_por=? WHERE id=?", (db.ahora_iso(), POR_CUPO, did))
        return "cerro"
    if d["cerrada_por"] == POR_CUPO and (not d["cupo"] or n < d["cupo"]) and d["vence"] >= db.hoy():
        c.execute("UPDATE difusiones SET cerrada=NULL, cerrada_por=NULL WHERE id=?", (did,))
        return "reabrio"
    return None


def publicar(usuario, nombre, titulo, detalle, vence="", base="", cupo=None):
    titulo, detalle, vence, base, cupo = _limpiar(titulo, detalle, vence, base, cupo)
    with closing(db.con()) as c, c:
        did = c.execute("INSERT INTO difusiones (creado, usuario, autor, titulo, detalle, base, vence, cupo) VALUES (?,?,?,?,?,?,?,?)",
                        (db.ahora_iso(), usuario, nombre or usuario, titulo, detalle, base, vence, cupo)).lastrowid
    registro.anotar("publico_difusion", usuario, base=base, titulo=titulo, vence=vence, unidades=cupo)
    return did


def _puede_tocar(d, u):
    if d["usuario"] != u["usuario"] and u["rol"] not in ("admin", "jrt"):
        raise Error("Solo la puede cambiar quien la publicó (o un JRT / admin).")


def editar(did, u, titulo, detalle, vence="", base="", cupo=None):
    d = obtener(did)
    _puede_tocar(d, u)
    titulo, detalle, vence, base, cupo = _limpiar(titulo, detalle, vence, base, cupo)
    with closing(db.con()) as c, c:
        c.execute("UPDATE difusiones SET titulo=?, detalle=?, vence=?, base=?, cupo=?, editada=? WHERE id=?",
                  (titulo, detalle, vence, base, cupo, db.ahora_iso(), did))
        _ajustar_cupo(c, did)


def cerrar(did, u, reabrir=False):
    d = obtener(did)
    _puede_tocar(d, u)
    with closing(db.con()) as c, c:
        if reabrir:
            if d["cupo"] and _ocupadas(c, did) >= d["cupo"]:
                raise Error("El cupo está completo: para reabrirla subí la cantidad de unidades (✏ Editar).")
            vence = max(d["vence"], db.hoy())
            c.execute("UPDATE difusiones SET cerrada=NULL, cerrada_por=NULL, vence=? WHERE id=?", (vence, did))
        else:
            c.execute("UPDATE difusiones SET cerrada=?, cerrada_por=? WHERE id=?", (db.ahora_iso(), u["usuario"], did))
    registro.anotar("reabrio_difusion" if reabrir else "cerro_difusion", u["usuario"], u["rol"], base=d["base"], titulo=d["titulo"])


def listar(estado="vigentes", texto=""):
    """Para el panel: cada difusión con sus respuestas / unidades y cuántos transportes la vieron."""
    hoy = db.hoy()
    where, args = [], []
    if estado == "vigentes":                     # las cerradas por cupo completo siguen a la vista mientras estén en fecha
        where.append(f"(({_vigente_sql()}) OR (cerrada_por='{POR_CUPO}' AND vence >= ?))"); args += [hoy, hoy]
    elif estado == "cerradas":
        where.append(f"NOT ({_vigente_sql()})"); args.append(hoy)
    if texto:
        where.append("(titulo LIKE ? OR detalle LIKE ? OR autor LIKE ? OR base LIKE ?)"); args += [f"%{texto}%"] * 4
    with closing(db.con()) as c:
        filas = [dict(r) for r in c.execute("SELECT * FROM difusiones" + (" WHERE " + " AND ".join(where) if where else "")
                                            + " ORDER BY id DESC LIMIT 300", args)]
        ids = [f["id"] for f in filas] or [0]
        q = ",".join("?" * len(ids))
        resp = {}
        for r in c.execute(f"SELECT * FROM difusion_respuestas WHERE difusion_id IN ({q}) ORDER BY id", ids):
            resp.setdefault(r["difusion_id"], []).append(dict(r))
        vistas = dict(c.execute(f"SELECT difusion_id, COUNT(*) FROM difusion_vistas WHERE difusion_id IN ({q}) GROUP BY difusion_id", ids).fetchall())
        total = c.execute("SELECT COUNT(*) FROM transportes WHERE activo=1 AND COALESCE(tipo,'transporte')<>'custodia'").fetchone()[0]
    for f in filas:
        f["vigente"] = not f["cerrada"] and f["vence"] >= hoy
        f["completa"] = f["cerrada_por"] == POR_CUPO
        f["respuestas"] = resp.get(f["id"], [])
        f["n_respuestas"] = sum(1 for r in f["respuestas"] if not r["retirada"])
        f["vistas"] = vistas.get(f["id"], 0)
        f["transportes"] = total
    return filas


def contar_nuevas(desde):
    """Respuestas (no retiradas) posteriores a «desde» en difusiones en fecha: para el globito del menú."""
    with closing(db.con()) as c:
        return c.execute("""SELECT COUNT(*) FROM difusion_respuestas r JOIN difusiones d ON d.id=r.difusion_id
                            WHERE r.retirada IS NULL AND COALESCE(r.actualizado, r.creado) > ? AND d.vence >= ?
                              AND (d.cerrada IS NULL OR d.cerrada_por=?)""",
                         (desde or "", db.hoy(), POR_CUPO)).fetchone()[0]


# ------------------------------------------------------------------ lado del transporte (link público)
def para_transporte(t):
    """Difusiones vigentes (y las de cupo completo donde quedó con alguna unidad) con lo de ESE transporte. Anota que las vio."""
    hoy, ahora = db.hoy(), db.ahora_iso()
    with closing(db.con()) as c, c:
        filas = [dict(r) for r in c.execute(f"""SELECT d.id, d.creado, d.autor, d.titulo, d.detalle, d.base, d.vence, d.cupo, d.cerrada_por
            FROM difusiones d WHERE ({_vigente_sql('d.')})
               OR (d.cerrada_por=? AND d.vence >= ? AND EXISTS (SELECT 1 FROM difusion_respuestas r
                     WHERE r.difusion_id=d.id AND r.transporte_id=? AND r.retirada IS NULL))
            ORDER BY d.id DESC""", (hoy, POR_CUPO, hoy, t["id"]))]
        for f in filas:
            mias = [dict(r) for r in c.execute("""SELECT id, patente, patente2, chofer_dni, chofer_nombre, texto, creado, actualizado
                                                  FROM difusion_respuestas WHERE difusion_id=? AND transporte_id=? AND retirada IS NULL
                                                  ORDER BY id""", (f["id"], t["id"]))]
            f["mias"] = mias
            f["mia"] = mias[0] if mias and not f["cupo"] else None
            f["completa"] = f.pop("cerrada_por") == POR_CUPO
            if f["cupo"]:
                f["ocupadas"] = _ocupadas(c, f["id"])
            c.execute("""INSERT INTO difusion_vistas (difusion_id, transporte_id, primera, ultima) VALUES (?,?,?,?)
                         ON CONFLICT (difusion_id, transporte_id) DO UPDATE SET ultima=excluded.ultima""", (f["id"], t["id"], ahora, ahora))
    return filas


def extra_de(transporte_id):
    """Unidades que el transporte tiene puestas en difusiones con cupo que siguen en fecha: EXTRA, no cuentan para su cuota."""
    with closing(db.con()) as c:
        return c.execute("""SELECT COUNT(*) FROM difusion_respuestas r JOIN difusiones d ON d.id=r.difusion_id
                            WHERE r.transporte_id=? AND r.retirada IS NULL AND d.cupo IS NOT NULL AND d.vence >= ?""",
                         (transporte_id, db.hoy())).fetchone()[0]


def _patentes(*valores):
    pats = []
    for v in valores:
        for x in str(v or "").replace("+", " ").replace(",", " ").split():
            p = logica.norm_patente(x)
            if p:
                if not logica.patente_valida(p):
                    raise Error(f"La patente {p} no es válida.")
                pats.append(p)
    if len(set(pats)) < len(pats):
        raise Error("Hay patentes repetidas.")
    return pats[:3]


def responder(did, t, patente="", texto="", patente2="", dni="", retirar=False, rid=None):
    d = obtener(did)
    hoy, ahora = db.hoy(), db.ahora_iso()
    if retirar:
        return _retirar(d, t, rid)
    if d["cerrada"] or d["vence"] < hoy:
        raise Error("Se completó el cupo: ya no quedan lugares." if d["cerrada_por"] == POR_CUPO else "Este pedido ya se cerró.")
    texto = str(texto or "").strip()[:500]
    if d["cupo"]:
        return _poner_unidad(d, t, patente, patente2, dni, texto)
    pats = _patentes(patente, patente2)
    patente = " + ".join(pats)
    if not patente and len(texto) < 3:
        raise Error("Poné la patente o contá qué unidad tenés.")
    with closing(db.con()) as c, c:
        antes = c.execute("SELECT id FROM difusion_respuestas WHERE difusion_id=? AND transporte_id=? AND retirada IS NULL ORDER BY id LIMIT 1",
                          (did, t["id"])).fetchone()
        if antes:
            c.execute("UPDATE difusion_respuestas SET patente=?, texto=?, transporte=?, actualizado=? WHERE id=?",
                      (patente or None, texto or None, t["nombre"], ahora, antes["id"]))
        else:
            c.execute("INSERT INTO difusion_respuestas (difusion_id, transporte_id, transporte, patente, texto, creado) VALUES (?,?,?,?,?,?)",
                      (did, t["id"], t["nombre"], patente or None, texto or None, ahora))
    registro.anotar("respondio_difusion", t["nombre"], "transporte", t, patente=patente or None, base=d["base"],
                    titulo=d["titulo"], texto=texto or None)
    _avisar_autor(d, t, {"patente": patente, "texto": texto}, "cambió su respuesta" if antes else "respondió")
    return {}


def _poner_unidad(d, t, patente, patente2, dni, texto):
    """Cupo: la unidad entra con el control del disponible (que sea del transporte y que no esté bloqueada).
    Cuenta para el transporte como EXTRA: no entra en el disponible del día ni en su cuota."""
    pats = _patentes(patente, patente2)
    if not pats:
        raise Error("Poné la patente de la unidad.")
    dni_n = logica.norm_dni(dni) if str(dni or "").strip() else None
    if str(dni or "").strip() and not dni_n:
        raise Error("Revisá el DNI del chofer.")
    al = logica.alertas(pats, dni_n, transporte=t)
    duenos = [a["texto"] for a in al if a.get("dueno")]
    if duenos:
        registro.anotar("rechazo_no_corresponde", t["nombre"], "transporte", t, patente=" + ".join(pats), motivo=" · ".join(duenos),
                        chofer_dni=dni_n, difusion=d["titulo"])
        raise Error(duenos[0])
    bloq = [a["texto"] for a in al if a["nivel"] == "bloqueo"]
    if bloq:
        raise Error("No se puede poner: " + " · ".join(bloq) + ". Resolvelo o poné otra unidad.")
    avisos = " · ".join(a["texto"] for a in al)[:800] or None
    nombre = ((logica.info_chofer(dni_n) or {}).get("gcg") or {}).get("nombre") if dni_n else None
    with closing(db.con()) as c, c:
        c.execute("BEGIN IMMEDIATE")             # que dos transportes no ocupen el último lugar a la vez
        x = dict(c.execute("SELECT cupo, cerrada FROM difusiones WHERE id=?", (d["id"],)).fetchone())
        n = _ocupadas(c, d["id"])
        if x["cerrada"] or n >= (x["cupo"] or 0):
            raise Error("Se completó el cupo: ya no quedan lugares.")
        usadas = {p for r in c.execute("SELECT patente, patente2 FROM difusion_respuestas WHERE difusion_id=? AND retirada IS NULL", (d["id"],))
                  for p in (r["patente"], r["patente2"]) if p}
        if usadas & set(pats):
            raise Error(f"La unidad {', '.join(sorted(usadas & set(pats)))} ya está puesta en este pedido.")
        c.execute("""INSERT INTO difusion_respuestas (difusion_id, transporte_id, transporte, patente, patente2, chofer_dni, chofer_nombre,
                                                      texto, avisos, creado) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                  (d["id"], t["id"], t["nombre"], pats[0], " + ".join(pats[1:]) or None, dni_n, nombre, texto or None, avisos, db.ahora_iso()))
        n += 1
        cambio = _ajustar_cupo(c, d["id"])
    registro.anotar("puso_unidad_difusion", t["nombre"], "transporte", t, patente=" + ".join(pats), base=d["base"], titulo=d["titulo"],
                    chofer_dni=dni_n, lugar=f"{n}/{x['cupo']}")
    fila = {"patente": " + ".join(pats), "texto": texto, "chofer": nombre or dni_n or "", "avisos": avisos or ""}
    _avisar_autor(d, t, fila, f"puso una unidad ({n} de {x['cupo']})", completo=cambio == "cerro")
    return {"ocupadas": n, "cupo": x["cupo"], "completo": cambio == "cerro"}


def _retirar(d, t, rid=None):
    ahora = db.ahora_iso()
    with closing(db.con()) as c, c:
        if rid:
            r = c.execute("SELECT * FROM difusion_respuestas WHERE id=? AND difusion_id=? AND transporte_id=? AND retirada IS NULL",
                          (rid, d["id"], t["id"])).fetchone()
            if not r:
                raise Error("Esa unidad ya no está en el pedido.")
            c.execute("UPDATE difusion_respuestas SET retirada=? WHERE id=?", (ahora, rid))
            pat = " + ".join(x for x in (r["patente"], r["patente2"]) if x)
        else:
            c.execute("UPDATE difusion_respuestas SET retirada=? WHERE difusion_id=? AND transporte_id=? AND retirada IS NULL",
                      (ahora, d["id"], t["id"]))
            pat = None
        cambio = _ajustar_cupo(c, d["id"])
    registro.anotar("retiro_respuesta_difusion", t["nombre"], "transporte", t, patente=pat, titulo=d["titulo"],
                    reabrio="sí" if cambio == "reabrio" else None)
    if d["cupo"]:
        _avisar_autor(d, t, {"patente": pat or "", "texto": ""}, "sacó su unidad" + (" — se liberó un lugar y la difusión se reabrió" if cambio == "reabrio" else ""))
    return {}


def _avisar_autor(d, t, fila, que, completo=False):
    autor = auth.datos(d["usuario"])
    para = auth.mails_de([autor]) if autor else []
    if not para or not mail.config()["activo"]:
        return
    e = mail.e
    link = mail.enlace(f"/panel/difusiones#d{d['id']}")
    asunto = (f"✅ Cupo completo: {d['titulo']}" if completo else f"🙋 {t['nombre']} {que}: {d['titulo']}")
    cols = [("patente", "Unidad"), ("chofer", "Chofer"), ("texto", "Comentario"), ("avisos", "Avisos")]
    html = (f"<p><b>{e(t['nombre'])}</b> {e(que)} en tu difusión <b>{e(d['titulo'])}</b>.</p>"
            + (f"<p><b>✅ Se completaron las {d['cupo']} unidades: la difusión se cerró sola.</b></p>" if completo else "")
            + mail.tabla_html([x for x in cols if fila.get(x[0])] or cols[:1], [fila])
            + (f'<p><a href="{e(link)}">Ver todas las respuestas en el panel</a></p>' if link else ""))
    mail.enviar_luego(para, asunto, html, f"{t['nombre']} {que} «{d['titulo']}»: {fila.get('patente') or '-'} {fila.get('texto') or ''}")
