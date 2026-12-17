"""Incidencias de una carga del crono (2026-12-07): el analista o el JRT cuenta qué pasó (la unidad no se presentó,
rotura, demora, documentación…) y se manda por mail a los administradores con los datos de la carga, transporte, unidad
y chofer. Queda guardada y en el Registro.
"""
from contextlib import closing

import re

from . import auth, crono, db, logica, mail, registro

ESQUEMA = """
CREATE TABLE IF NOT EXISTS incidencias (
    id INTEGER PRIMARY KEY AUTOINCREMENT, creado TEXT NOT NULL, usuario TEXT, rol TEXT, crono_id INTEGER, carga TEXT,
    base TEXT, transporte TEXT, unidad TEXT, chofer TEXT, dni TEXT, tipo TEXT, detalle TEXT, mail TEXT);
"""
TIPOS = ["Unidad no se presentó", "Llegó tarde / demora", "Rotura de la unidad", "Problema con el chofer",
         "Documentación / bloqueo", "Temperatura / cámara", "Faltante o daño de mercadería", "Otro"]


def iniciar():
    with closing(db.con()) as c, c:
        c.executescript(ESQUEMA)
        if "bloqueo" not in {r["name"] for r in c.execute("PRAGMA table_info(incidencias)")}:
            c.execute("ALTER TABLE incidencias ADD COLUMN bloqueo TEXT")     # incidencia con bloqueo: qué se bloqueó


def crear(cid, tipo, detalle, usuario, rol, nombre="", bloquear=()):
    """bloquear: "unidad" (todas las patentes del equipo) y/o "chofer" → bloqueo manual con origen «incidencia»."""
    f = crono.obtener(cid)
    detalle = (detalle or "").strip()
    if len(detalle) < 5:
        raise ValueError("Contá qué pasó (el motivo / detalle).")
    tipo = tipo if tipo in TIPOS else "Otro"
    unidad = " + ".join(x for x in (f.get("tractor"), f.get("semi")) if x and x.strip() not in ("-", "--"))
    fila = {"creado": db.ahora_iso(), "usuario": usuario, "rol": rol, "crono_id": cid, "carga": f["carga"], "base": f["base"],
            "transporte": f.get("transporte") or "", "unidad": unidad, "chofer": f.get("chofer") or "", "dni": f.get("dni") or "",
            "tipo": tipo, "detalle": detalle[:2000]}
    # incidencia con bloqueo
    pats = [logica.norm_patente(p) for p in re.split(r"[+/,\s]+", unidad) if p.strip()]
    pats = [p for p in pats if logica.patente_valida(p)]
    bloqueados = []
    if "unidad" in (bloquear or ()):
        if not pats:
            raise ValueError("La carga no tiene unidad asignada para bloquear.")
        bloqueados += [("unidad", p) for p in pats]
    if "chofer" in (bloquear or ()):
        if not logica.norm_dni(fila["dni"]):
            raise ValueError("La carga no tiene chofer (DNI) para bloquear.")
        bloqueados.append(("chofer", logica.norm_dni(fila["dni"])))
    motivo_bloq = f"Incidencia carga {f['carga']} ({tipo}): {detalle}"[:300]
    for t, k in bloqueados:
        logica.agregar_bloqueo(t, k, motivo_bloq, usuario, origen="incidencia")
    fila["bloqueo"] = ", ".join(k if t == "unidad" else f"chofer DNI {k}" for t, k in bloqueados) or None
    iniciar()
    with closing(db.con()) as c, c:
        fila["id"] = c.execute(f"INSERT INTO incidencias ({', '.join(fila)}) VALUES ({', '.join('?' * len(fila))})",
                               list(fila.values())).lastrowid
    e = mail.e
    filas = [("Carga", f["carga"]), ("Base", f["base"]), ("Presentación", f"{f.get('fecha_p') or ''} {f.get('hora_p') or ''}"),
             ("Cliente / entregas", f.get("cliente")), ("Pallets / temp.", f"{f.get('pl') or ''} pl · {f.get('temp') or ''}"),
             ("Transporte", fila["transporte"]), ("Unidad", unidad), ("Chofer", " · DNI ".join(x for x in (fila["chofer"], fila["dni"]) if x))]
    tabla = "".join(f'<tr><td style="padding:3px 12px 3px 0;color:#555;vertical-align:top">{e(k)}</td><td><b>{e(str(v or "—"))}</b></td></tr>' for k, v in filas)
    cuerpo = f"""<div style="font-family:Arial,sans-serif;font-size:14px">
<p><b>{e(nombre or usuario)}</b> informó una incidencia{' <b style="color:#b3261e">CON BLOQUEO</b>' if fila['bloqueo'] else ''}: <b style="color:#b3261e">{e(tipo)}</b></p>
{f'<p style="color:#b3261e"><b>⛔ Se bloqueó: {e(fila["bloqueo"])}</b></p>' if fila['bloqueo'] else ''}
<table style="border-collapse:collapse">{tabla}</table>
<h3 style="margin:14px 0 4px;font-size:15px">Detalle</h3><p style="white-space:pre-wrap;margin:0">{e(fila['detalle'])}</p></div>"""
    texto = (f"Incidencia{' CON BLOQUEO' if fila['bloqueo'] else ''}: {tipo}\n" + (f"Se bloqueó: {fila['bloqueo']}\n" if fila["bloqueo"] else "")
             + "\n".join(f"{k}: {v or '—'}" for k, v in filas) + f"\n\nDetalle:\n{fila['detalle']}\n\nInformó: {nombre or usuario}")
    para = mail.admins()
    j = logica.jrt_de_base(f.get("base"))                # el JRT de la base (o quien lo cubra) en copia
    cc = auth.mails_de([x for x in auth.jrts() if x["usuario"] == j]) if j else []
    err = mail.enviar(para, f"Incidencia{' con bloqueo' if fila['bloqueo'] else ''} carga {f['carga']} ({f['base']}): {tipo}", cuerpo, texto, cc=cc) if para else \
        "No hay administradores con mail (⚙ → Usuarios)."
    estado_mail = err or f"enviado a {', '.join(para)}"
    with closing(db.con()) as c, c:
        c.execute("UPDATE incidencias SET mail=? WHERE id=?", (estado_mail[:300], fila["id"]))
    registro.anotar("incidencia", usuario, rol, (f.get("transporte_id"), f.get("transporte")), patente=unidad or None,
                    carga=f["carga"], base=f["base"], tipo=tipo, motivo=fila["detalle"][:300], bloqueo=fila["bloqueo"], mail=estado_mail[:200])
    return {**fila, "mail": estado_mail, "mail_ok": not err}


def de_carga(cid):
    iniciar()
    with closing(db.con()) as c:
        return [dict(r) for r in c.execute("SELECT * FROM incidencias WHERE crono_id=? ORDER BY creado DESC", (cid,))]


def analisis(desde, hasta, transporte_id=None, base=None):
    """Análisis de las incidencias del período (fecha en que se informaron): por tipo, transporte, base, día y quién informó."""
    iniciar()
    where, args = ["substr(creado, 1, 10) BETWEEN ? AND ?"], [desde, hasta]
    with closing(db.con()) as c:
        if transporte_id:
            t = c.execute("SELECT nombre FROM transportes WHERE id=?", (transporte_id,)).fetchone()
            where.append("transporte = ? COLLATE NOCASE"); args.append(t["nombre"] if t else "-")
        if base:
            where.append("base = ?"); args.append(base)
        filas = [dict(r) for r in c.execute(f"SELECT * FROM incidencias WHERE {' AND '.join(where)} ORDER BY creado DESC", args)]

    def contar(clave, extra=None):
        out = {}
        for f in filas:
            k = (f.get(clave) or "").strip() or ("(sin transporte)" if clave == "transporte" else "(sin dato)")
            x = out.setdefault(k, {"nombre": k, "n": 0, "bloqueo": 0, "tipos": {}})
            x["n"] += 1
            x["bloqueo"] += 1 if f.get("bloqueo") else 0
            x["tipos"][f["tipo"]] = x["tipos"].get(f["tipo"], 0) + 1
        lista = sorted(out.values(), key=lambda x: (-x["n"], x["nombre"]))
        for x in lista:
            x["principal"] = max(x["tipos"].items(), key=lambda kv: kv[1])[0] if x["tipos"] else ""
        return lista

    dias = {}
    for f in filas:
        dias[f["creado"][:10]] = dias.get(f["creado"][:10], 0) + 1
    total = len(filas)
    return {"ok": True, "desde": desde, "hasta": hasta, "tipos_posibles": TIPOS,
            "kpis": {"total": total, "con_bloqueo": sum(1 for f in filas if f.get("bloqueo")),
                     "cargas": len({(f["base"], f["carga"]) for f in filas}),
                     "transportes": len({f["transporte"] for f in filas if f.get("transporte")}),
                     "mail_fallo": sum(1 for f in filas if f.get("mail") and not str(f["mail"]).startswith("enviado")),
                     "por_dia": round(total / max(1, len(dias)), 1) if dias else 0},
            "por_tipo": contar("tipo"), "por_transporte": contar("transporte"), "por_base": contar("base"), "por_usuario": contar("usuario"),
            "por_dia": [{"fecha": k, "n": v} for k, v in sorted(dias.items())],
            "lista": [{k: f.get(k) for k in ("id", "creado", "usuario", "rol", "crono_id", "carga", "base", "transporte", "unidad", "chofer", "dni",
                                              "tipo", "detalle", "bloqueo", "mail")} for f in filas[:1000]]}
