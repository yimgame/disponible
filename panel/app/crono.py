"""Cronograma de carga (2026-12-06).

Cada base (Panamericana, Loginter…) tiene su crono: una fila por CARGA con las columnas de la planilla de Panamericana
(las de Loginter son casi las mismas y se unifican acá). Los analistas lo cargan pegando filas copiadas del Excel
(con o sin la fila de títulos) o subiendo el archivo, ven todo el crono de la base y ASIGNAN cada carga a una unidad
del disponible: eso descuenta la unidad (un «uso», como «Asignar» del panel) y completa TRANSPORTE, CHOFER, DNI,
TRACTOR, SEMI y PL de la fila. Cada transporte ve en su link solo las cargas que tiene asignadas.
Facturada = la fila «en azul» de la planilla.
"""
import json
import re
import unicodedata
from contextlib import closing
from datetime import date, datetime, timedelta

from . import db, logica, registro

# Columnas del crono (orden = el de la planilla de Panamericana unificada). (campo, título, alias de los títulos)
COLUMNAS = [
    ("carga", "CARGA", ["carga", "cargas", "nrocarga", "ncarga"]),
    ("zona", "ZONA", ["zona", "zo"]),
    ("cliente", "CLIENTE", ["cliente", "clientes"]),
    ("cl", "CL", ["cl", "cant clientes", "volu", "volumen", "c"]),
    ("pl", "PL", ["pl", "p", "pallets", "pal"]),
    ("bl", "BL", ["bl", "bultos", "bu"]),
    ("kg", "Kg", ["kg", "kgs", "kilos", "peso"]),
    ("m3", "M3", ["m3", "m", "mts3"]),
    ("temp", "TEMP", ["temp", "tem", "temperatura"]),
    ("fecha_t", "FECHAT", ["fechat", "fecha t", "fecha turno", "fecha entrega"]),
    ("hora_t", "HORAT", ["horat", "hora t", "hora turno", "horario"]),
    ("cod", "COD", ["cod", "codigo"]),
    ("observacion", "OBSERVACION", ["observacion", "observaciones", "obs", "bservacion", "bserva"]),
    ("fecha_p", "FECHAP", ["fechap", "fecha p", "fecha presentacion", "fecha carga"]),
    ("hora_p", "HORAP", ["horap", "hora p", "hora presentacion", "hora"]),
    ("pk", "PK", ["pk"]),
    ("custodia", "Custodia", ["custodia", "custodi"]),
    ("transporte", "TRANSPORTE", ["transporte", "transportista", "tte"]),
    ("chofer", "CHOFER", ["chofer", "conductor"]),
    ("dni", "DNI", ["dni", "documento"]),
    ("tractor", "TRACTOR", ["tractor", "tracto", "chasis"]),
    ("semi", "SEMI", ["semi", "acoplado"]),
    ("pl_unidad", "PL", ["pl"]),                 # la segunda columna «PL» (pallets de la unidad)
    ("custodia_nota", "Custodia", ["custodia"]),  # la segunda columna «Custodia» (nº / «Bajar JDE»…)
]
CAMPOS = [c for c, _, _ in COLUMNAS]
# Lo que se muestra (pantallas, Excel y mails): una sola PL (la de la carga; la capacidad de la unidad está en el maestro) y una sola
# Custodia, que junta la de la planilla con la nota. La planilla se sigue leyendo con todas sus columnas (COLUMNAS).
VISIBLES = [("custodia_txt", t, a) if c == "custodia" else (c, t, a) for c, t, a in COLUMNAS if c not in ("pl_unidad", "custodia_nota")]
EDITABLES = [x for x in COLUMNAS if x[0] != "pl_unidad"]


def custodia_txt(f):
    """«GSM» + «GSM 22/12/26 16:00 hs» → «GSM 22/12/26 16:00 hs»; «Bajar JDE» + «GSM …» → «Bajar JDE · GSM …»."""
    a, b = (" ".join(str(f.get(k) or "").split()) for k in ("custodia", "custodia_nota"))
    if not b or b in ("-", "--"):
        return a
    if a.upper() in ("", "-", "--", "0", "NO") or a.lower() in b.lower():
        return b
    return a if b.lower() in a.lower() else f"{a} · {b}"
ASIGNACION = ("transporte_id", "transporte", "chofer", "dni", "tractor", "semi", "pl_unidad")


def norm(t):
    t = unicodedata.normalize("NFD", str(t or "")).encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", t).split())


ESQUEMA = """
CREATE TABLE IF NOT EXISTS crono (
    id INTEGER PRIMARY KEY AUTOINCREMENT, base TEXT NOT NULL, carga TEXT NOT NULL,
    zona TEXT, cliente TEXT, cl TEXT, pl TEXT, bl TEXT, kg TEXT, m3 TEXT, temp TEXT, fecha_t TEXT, hora_t TEXT, cod TEXT,
    observacion TEXT, fecha_p TEXT, hora_p TEXT, pk TEXT, custodia TEXT, transporte_id INTEGER, transporte TEXT, chofer TEXT,
    dni TEXT, tractor TEXT, semi TEXT, pl_unidad TEXT, custodia_nota TEXT,
    fecha_p_iso TEXT, facturada INTEGER NOT NULL DEFAULT 0, uso_id INTEGER, asignado_por TEXT, asignado_en TEXT,
    creado TEXT, creado_por TEXT, actualizado TEXT, actualizado_por TEXT,
    UNIQUE (base, carga));
CREATE INDEX IF NOT EXISTS crono_fecha ON crono(base, fecha_p_iso);
CREATE INDEX IF NOT EXISTS crono_tte ON crono(transporte_id, fecha_p_iso);
-- Histórico (2026-12-08): las cargas ya despachadas se mandan acá desde el crono (mismas columnas + base).
CREATE TABLE IF NOT EXISTS crono_historico (
    id INTEGER PRIMARY KEY AUTOINCREMENT, orig_id INTEGER, base TEXT NOT NULL, carga TEXT NOT NULL,
    zona TEXT, cliente TEXT, cl TEXT, pl TEXT, bl TEXT, kg TEXT, m3 TEXT, temp TEXT, fecha_t TEXT, hora_t TEXT, cod TEXT,
    observacion TEXT, fecha_p TEXT, hora_p TEXT, pk TEXT, custodia TEXT, transporte_id INTEGER, transporte TEXT, chofer TEXT,
    dni TEXT, tractor TEXT, semi TEXT, pl_unidad TEXT, custodia_nota TEXT,
    fecha_p_iso TEXT, facturada INTEGER NOT NULL DEFAULT 0, uso_id INTEGER, asignado_por TEXT, asignado_en TEXT,
    creado TEXT, creado_por TEXT, actualizado TEXT, actualizado_por TEXT, enviado_en TEXT, enviado_por TEXT);
CREATE INDEX IF NOT EXISTS historico_fecha ON crono_historico(fecha_p_iso, base);
-- Cargas que un transporte no pudo tomar (2026-12-29): la carga vuelve a «sin transporte» y acá queda quién y por qué.
CREATE TABLE IF NOT EXISTS crono_rechazos (
    id INTEGER PRIMARY KEY AUTOINCREMENT, crono_id INTEGER NOT NULL, carga TEXT NOT NULL, base TEXT NOT NULL,
    transporte_id INTEGER NOT NULL, transporte TEXT, motivo TEXT NOT NULL, creado TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS crono_rechazos_c ON crono_rechazos(crono_id);
-- Cómo figura cada transporte en las planillas («ROCCA», «LOGITECK»…) → transporte del sistema.
CREATE TABLE IF NOT EXISTS transporte_alias (
    alias TEXT PRIMARY KEY, transporte_id INTEGER NOT NULL);
"""


def iniciar():
    with closing(db.con()) as c, c:
        c.executescript(ESQUEMA)
        for tabla in ("crono", "crono_historico"):     # link único de la carga para el chofer (2026-12-08)
            cols = {r["name"] for r in c.execute(f"PRAGMA table_info({tabla})")}
            if "token_chofer" not in cols:
                c.execute(f"ALTER TABLE {tabla} ADD COLUMN token_chofer TEXT")
            for col in ("en_planta", "en_planta_por"):     # unidad en planta (manual; más adelante, satelital) 2026-12-09
                if col not in cols:
                    c.execute(f"ALTER TABLE {tabla} ADD COLUMN {col} TEXT")
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS crono_token_chofer ON crono(token_chofer)")
        # objetivo diario de bultos (estimación de facturación) por base y día (2026-12-09)
        c.execute("""CREATE TABLE IF NOT EXISTS objetivos (base TEXT NOT NULL COLLATE NOCASE, fecha TEXT NOT NULL, bultos INTEGER NOT NULL,
                     por TEXT, actualizado TEXT, PRIMARY KEY (base, fecha))""")
        if "cliente" not in {r["name"] for r in c.execute("PRAGMA table_info(crono_rechazos)")}:      # para el análisis, aunque después borren la carga
            c.execute("ALTER TABLE crono_rechazos ADD COLUMN cliente TEXT")
            c.execute("UPDATE crono_rechazos SET cliente = (SELECT cliente FROM crono WHERE crono.id = crono_rechazos.crono_id)")


# ------------------------------------------------------------------ pegar / importar
def _fecha_iso(v):
    """«7/12/2026», «2026-12-07», «07/12/26», número de Excel → AAAA-MM-DD (o "" si no se entiende)."""
    s = str(v or "").strip()
    if not s:
        return ""
    if re.fullmatch(r"\d{5}(\.\d+)?", s):                       # serial de Excel
        return (date(1899, 12, 30) + timedelta(days=int(float(s)))).isoformat()
    m = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        return f"{m[1]}-{int(m[2]):02d}-{int(m[3]):02d}"
    m = re.match(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})", s)
    if m:
        a = int(m[3]) + (2000 if len(m[3]) == 2 else 0)
        try:
            return date(a, int(m[2]), int(m[1])).isoformat()
        except ValueError:
            return ""
    return ""


def _limpio(v):
    s = " ".join(str(v if v is not None else "").replace(" ", " ").split())
    if re.fullmatch(r"\d{4}-\d\d-\d\d 00:00:00", s):          # fecha que viene de Excel con hora 0
        s = s[:10]
    return s[:400]


def leer_tabla(filas):
    """filas: lista de listas (lo pegado, ya partido por tabs, o lo leído del Excel en el navegador).
    Si hay una fila de títulos (con «CARGA»), se mapea por título; si no, por posición (orden de COLUMNAS)."""
    filas = [[_limpio(x) for x in f] for f in filas if any(str(x or "").strip() for x in f)]
    if not filas:
        return [], "vacío"
    i_tit = next((i for i, f in enumerate(filas[:5]) if any(norm(x) in ("carga", "cargas") for x in f)), None)
    if i_tit is None:
        idx = {c: i for i, c in enumerate(CAMPOS)}
        datos, modo = filas, "por posición (sin fila de títulos)"
    else:
        tit = [norm(x) for x in filas[i_tit]]
        idx, usados = {}, set()
        for campo, _, alias in COLUMNAS:
            for i, t in enumerate(tit):
                if i in usados:
                    continue
                if t in alias or (alias and any(t.startswith(a) for a in alias if len(a) >= 4)):
                    idx[campo] = i
                    usados.add(i)
                    break
        # Títulos que Excel deja como «Columna1» (o vacíos): se toman por su posición si las columnas de al lado
        # están donde las pone la planilla de Panamericana (ej. la D = CL, cantidad de clientes).
        for i, t in enumerate(tit):
            if i in usados or i >= len(CAMPOS) or not (t == "" or re.fullmatch(r"columna ?\d+", t)):
                continue
            campo = CAMPOS[i]
            vecinos = (idx.get(CAMPOS[i - 1]) == i - 1 if i > 0 else False) or (i + 1 < len(CAMPOS) and idx.get(CAMPOS[i + 1]) == i + 1)
            if campo not in idx and vecinos:
                idx[campo] = i
                usados.add(i)
        datos, modo = filas[i_tit + 1:], "por títulos: " + ", ".join(f"{t} ← «{filas[i_tit][i]}»" for (c, t, _), i in
                                                                        ((x, idx[x[0]]) for x in COLUMNAS if x[0] in idx))
    salida = []
    for f in datos:
        fila = {c: (f[i] if i < len(f) else "") for c, i in idx.items()}
        carga = re.sub(r"\s+", "", fila.get("carga") or "")
        if not carga or norm(carga) in ("carga", "cargas") or not re.search(r"\d", carga):
            continue
        fila["carga"] = carga[:40]
        salida.append(fila)
    return salida, modo


def vincular_transporte(texto, c=None):
    """«ROCCA» → id del transporte (por alias guardado, nombre igual o que empiece igual)."""
    n = norm(texto)
    if not n or n in ("-", "--"):
        return None
    cerrar = c is None
    c = c or db.con()
    try:
        r = c.execute("SELECT transporte_id FROM transporte_alias WHERE alias=?", (n,)).fetchone()
        if r:
            return r[0]
        tts = [(t["id"], norm(t["nombre"])) for t in c.execute("SELECT id, nombre FROM transportes")]
        for tid, tn in tts:
            if tn == n:
                return tid
        cand = [tid for tid, tn in tts if tn.startswith(n + " ") or n.startswith(tn + " ") or tn.split(" ")[0] == n]
        return cand[0] if len(cand) == 1 else None
    finally:
        if cerrar:
            c.close()


def guardar_alias(texto, transporte_id):
    n = norm(texto)
    if not n:
        raise logica.Error("Falta el nombre como figura en la planilla.")
    with closing(db.con()) as c, c:
        c.execute("INSERT OR REPLACE INTO transporte_alias (alias, transporte_id) VALUES (?, ?)", (n, transporte_id))
        t = c.execute("SELECT nombre FROM transportes WHERE id=?", (transporte_id,)).fetchone()
        n_filas = c.execute("""UPDATE crono SET transporte_id=?, actualizado=? WHERE transporte_id IS NULL
                               AND lower(trim(transporte))=lower(trim(?))""", (transporte_id, db.ahora_iso(), texto)).rowcount
    return {"transporte": t["nombre"] if t else "", "filas": n_filas}


def importar(base, filas, usuario, simular=True, fecha_carga=None):
    """Alta/actualización por (base, CARGA). Lo que viene vacío no borra lo que ya había (así se puede pegar
    solo una parte de las columnas). Devuelve el resumen y una vista previa."""
    base = logica._txt(base, 80)
    if not base:
        raise logica.Error("Elegí la base.")
    datos, modo = leer_tabla(filas)
    if not datos:
        raise logica.Error("No encontré cargas en lo pegado (la columna CARGA tiene que tener el número).")
    r = {"leidas": len(datos), "nuevas": 0, "actualizadas": 0, "sin_cambios": 0, "sin_vincular": [], "modo": modo,
         "repetidas": 0}
    ahora = db.ahora_iso()
    vistos = set()
    with closing(db.con()) as c, c:
        if not simular:
            logica.guardar_base(base, solo_si_no_existe=True)
        for f in datos:
            if f["carga"] in vistos:
                r["repetidas"] += 1
                continue
            vistos.add(f["carga"])
            if f.get("transporte"):
                tid = vincular_transporte(f["transporte"], c)
                if tid:
                    f["transporte_id"] = tid
                elif f["transporte"] not in r["sin_vincular"] and norm(f["transporte"]) not in ("", "-"):
                    r["sin_vincular"].append(f["transporte"])
            if fecha_carga:                     # «lo que pego hoy factura hoy»: la FECHAP de la planilla no manda
                f["fecha_p"], f["fecha_p_iso"] = f"{fecha_carga[8:10]}/{fecha_carga[5:7]}/{fecha_carga[:4]}", fecha_carga
            elif f.get("fecha_p"):
                f["fecha_p_iso"] = _fecha_iso(f["fecha_p"]) or None
            ant = c.execute("SELECT * FROM crono WHERE base=? AND carga=?", (base, f["carga"])).fetchone()
            if ant:
                cambios = {k: v for k, v in f.items() if v not in ("", None) and str(ant[k] or "") != str(v)}
                u = None if ant["transporte_id"] or not f.get("transporte_id") else c.execute("SELECT transporte_id FROM crono_rechazos WHERE crono_id=? ORDER BY id DESC LIMIT 1", (ant["id"],)).fetchone()
                if u and u["transporte_id"] == f["transporte_id"]:      # la rechazó: la planilla vieja no se la vuelve a dar
                    cambios = {k: v for k, v in cambios.items() if k not in ASIGNACION}
                    r["rechazadas"] = r.get("rechazadas", 0) + 1
                if ant["uso_id"]:                       # asignada en el sistema: la asignación manda
                    cambios = {k: v for k, v in cambios.items() if k not in ASIGNACION}
                if not cambios:
                    r["sin_cambios"] += 1
                    continue
                r["actualizadas"] += 1
                if not simular:
                    cambios.update(actualizado=ahora, actualizado_por=usuario)
                    c.execute(f"UPDATE crono SET {', '.join(k + '=?' for k in cambios)} WHERE id=?", [*cambios.values(), ant["id"]])
            else:
                r["nuevas"] += 1
                if not simular:
                    fila = {k: v for k, v in f.items() if v not in ("", None)}
                    fila.update(base=base, creado=ahora, creado_por=usuario, actualizado=ahora, actualizado_por=usuario)
                    c.execute(f"INSERT INTO crono ({', '.join(fila)}) VALUES ({', '.join('?' * len(fila))})", list(fila.values()))
    if not simular and (r["nuevas"] or r["actualizadas"]):
        registro.anotar("importo_crono", usuario, "analista", None, base=base, nuevas=r["nuevas"], actualizadas=r["actualizadas"],
                        cargas=len(datos), fecha_carga=fecha_carga)
    r["vista"] = datos[:8]
    fechas = sorted(x for x in (f.get("fecha_p_iso") or _fecha_iso(f.get("fecha_p")) for f in datos) if x)
    r["fechas"] = [fechas[0], fechas[-1]] if fechas else None        # para mostrar justo lo que se cargó
    return r


# ------------------------------------------------------------------ consultas
def _rango(desde, hasta):
    hoy = db.hoy()
    d0 = desde or hoy
    d1 = hasta or (date.fromisoformat(d0) + timedelta(days=2)).isoformat()
    return (d0, d1) if d0 <= d1 else (d1, d0)


def _vacio(v):
    return (v or "").strip() in ("", "-", "--")


def listar(base=None, desde=None, hasta=None, transporte_id=None, estado="", texto="", sin_fecha=True):
    d0, d1 = _rango(desde, hasta)
    q, a = "SELECT * FROM crono WHERE 1=1", []
    if base:
        q += " AND base=? COLLATE NOCASE"; a.append(base)
    if transporte_id:
        q += " AND transporte_id=?"; a.append(transporte_id)
    q += " AND ((fecha_p_iso BETWEEN ? AND ?)" + (" OR fecha_p_iso IS NULL)" if sin_fecha else ")")
    a += [d0, d1]
    sin_tte = "(transporte IS NULL OR trim(transporte) IN ('','-','--'))"
    sin_uni = "(tractor IS NULL OR trim(tractor) IN ('','-','--'))"
    if estado == "sin_asignar":
        q += f" AND {sin_tte} AND facturada=0"
    elif estado == "rechazadas":
        q += f" AND {sin_tte} AND facturada=0 AND id IN (SELECT crono_id FROM crono_rechazos)"
    elif estado == "sin_unidad":
        q += f" AND NOT {sin_tte} AND {sin_uni} AND facturada=0"
    elif estado == "asignadas":
        q += f" AND NOT {sin_uni} AND facturada=0"
    elif estado == "facturadas":
        q += " AND facturada=1"
    q += " ORDER BY fecha_p_iso IS NULL, fecha_p_iso, hora_p, carga"
    with closing(db.con()) as c:
        filas = [dict(r) for r in c.execute(q, a)]
        fuera = None
        if base:                                 # cargas de la base fuera del rango que se está mirando (para avisar)
            x = c.execute("""SELECT COUNT(*), MIN(fecha_p_iso), MAX(fecha_p_iso) FROM crono WHERE base=? COLLATE NOCASE
                             AND fecha_p_iso IS NOT NULL AND fecha_p_iso NOT BETWEEN ? AND ?""", (base, d0, d1)).fetchone()
            fuera = {"cargas": x[0], "desde": x[1], "hasta": x[2]} if x[0] else None
    if texto:
        t = norm(texto)
        filas = [f for f in filas if t in norm(" ".join(str(f.get(k) or "") for k in CAMPOS))]
    marcar_cross(filas)
    for f in filas:
        f["custodia_txt"] = custodia_txt(f)
    marcar_rechazos(filas)
    return {"desde": d0, "hasta": d1, "filas": filas, "fuera": fuera,
            "resumen": {"cargas": len(filas), "facturadas": sum(f["facturada"] for f in filas),
                        "asignadas": sum(1 for f in filas if not f["facturada"] and not _vacio(f["tractor"])),
                        "sin_unidad": sum(1 for f in filas if not f["facturada"] and not _vacio(f["transporte"]) and _vacio(f["tractor"])),
                        "sin_asignar": sum(1 for f in filas if not f["facturada"] and _vacio(f["transporte"])),
                        "sin_vincular": sorted({f["transporte"] for f in filas if f["transporte"] and not f["transporte_id"]
                                                and f["transporte"].strip() not in ("-", "--")})}}


def del_transporte(transporte_id):
    """Lo que ve el transporte en su link: TODAS sus cargas del crono, facturadas o no, sin importar la fecha.
    Solo desaparecen cuando el analista las manda al Histórico (una facturada puede re-turnarse, o no haber cargado
    y salir de nuevo con el mismo transporte)."""
    return listar(None, "2000-01-01", "2100-12-31", transporte_id=transporte_id, sin_fecha=True)["filas"]


# ------------------------------------------------------------------ cross docking (2026-12-08)
# La misma carga (mismo nº) en el crono de dos o más bases = cross docking: carga primero en una (ej. Panamericana)
# y después en otra (Loginter). El transporte y la unidad son los mismos: lo que se asigna en una se copia a las
# demás (la unidad se descuenta del disponible una sola vez, en la fila donde se asignó).
def hermanas(f, c=None):
    """Las otras filas de la misma carga en otras bases (no facturadas primero), por orden de carga."""
    def q(con):
        return [dict(r) for r in con.execute(
            """SELECT * FROM crono WHERE carga=? AND id<>? ORDER BY fecha_p_iso IS NULL, fecha_p_iso, hora_p""", (f["carga"], f["id"]))]
    if c is not None:
        return q(c)
    with closing(db.con()) as con:
        return q(con)


def marcar_cross(filas):
    """Agrega a cada fila: cross = [{base, fecha_p, hora_p, id}] de toda la carga (en orden), cross_uso_id = la fila
    del grupo que tiene la unidad descontada del disponible (para editarla desde cualquiera de las dos)."""
    cargas = sorted({f["carga"] for f in filas})
    if not cargas:
        return filas
    grupos = {}
    with closing(db.con()) as c:
        for i in range(0, len(cargas), 500):
            lote = cargas[i:i + 500]
            for r in c.execute(f"""SELECT id, carga, base, fecha_p, hora_p, fecha_p_iso, uso_id, custodia_nota FROM crono
                                   WHERE carga IN ({','.join('?' * len(lote))})""", lote):
                grupos.setdefault(r["carga"], []).append(dict(r))
    for f in filas:
        g = grupos.get(f["carga"], [])
        if len(g) > 1:
            g = sorted(g, key=lambda x: (x["fecha_p_iso"] or "9999", x["hora_p"] or "", x["base"]))
            f["cross"] = [{"id": x["id"], "base": x["base"], "fecha_p": x["fecha_p"], "hora_p": x["hora_p"],
                           "custodia_nota": x["custodia_nota"] or ""} for x in g]
            f["cross_uso_id"] = next((x["id"] for x in g if x["uso_id"]), None)
        else:
            f["cross"], f["cross_uso_id"] = [], None
    return filas


def _copiar_a_hermanas(f, cambios, usuario, solo_si=None):
    """Copia los cambios (transporte / unidad) a las demás bases de la misma carga, salvo facturadas o con su propia unidad."""
    hechas = []
    with closing(db.con()) as c, c:
        for h in hermanas(f, c):
            if h["facturada"] or h["uso_id"] or (solo_si and not solo_si(h)):
                continue
            c.execute(f"UPDATE crono SET {', '.join(k + '=?' for k in cambios)}, actualizado=?, actualizado_por=? WHERE id=?",
                      [*cambios.values(), db.ahora_iso(), usuario, h["id"]])
            hechas.append(h["base"])
    return hechas


# ------------------------------------------------------------------ link único de la carga para el chofer
def token_chofer(cid):
    """Link de solo lectura de UNA carga (lo manda el transporte a su chofer por WhatsApp). Se crea la primera vez."""
    import secrets
    with closing(db.con()) as c, c:
        r = c.execute("SELECT token_chofer FROM crono WHERE id=?", (cid,)).fetchone()
        if not r:
            raise logica.Error("No existe esa carga.")
        if r["token_chofer"]:
            return r["token_chofer"]
        t = secrets.token_urlsafe(16)
        c.execute("UPDATE crono SET token_chofer=? WHERE id=?", (t, cid))
        return t


def por_token_chofer(token):
    """La carga del link del chofer (del crono o, si ya se despachó, del histórico) + su recorrido si es cross."""
    if not token or len(token) < 16:
        return None
    with closing(db.con()) as c:
        r = c.execute("SELECT * FROM crono WHERE token_chofer=?", (token,)).fetchone()
        if not r:
            r = c.execute("SELECT * FROM crono_historico WHERE token_chofer=? ORDER BY id DESC LIMIT 1", (token,)).fetchone()
    if not r:
        return None
    f = dict(r)
    f.setdefault("id", f.get("orig_id"))
    marcar_cross([f]) if "orig_id" not in f else f.update(cross=[], cross_uso_id=None)
    return f


def obtener(cid):
    with closing(db.con()) as c:
        r = c.execute("SELECT * FROM crono WHERE id=?", (cid,)).fetchone()
    if not r:
        raise logica.Error("No existe esa carga.")
    return dict(r)


# ------------------------------------------------------------------ asignar una unidad del disponible
def es_refri(fila):
    """Columna TEMP: refrigerada si dice CAMARA al menos una vez («CAMARA», «CAMARA,NOCAMA», «NOCAMA,CAMARA»);
    seca solo si dice NOCAMA / NOCAMARA y nada más. Se lee palabra por palabra («NO CAMARA» cuenta como NOCAMARA)."""
    t = re.sub(r"NO[\s._-]*CAMA", "NOCAMA", unicodedata.normalize("NFD", str(fila.get("temp") or "")).encode("ascii", "ignore").decode().upper())
    return any(p in ("CAMARA", "CAMA", "REFRI", "REFRIGERADO", "REFRIGERADA", "FRIO") for p in re.split(r"[^A-Z]+", t))


UNIDAD = ("chofer", "dni", "tractor", "semi", "pl_unidad")      # lo que completa la unidad asignada


def _pl(f):
    try:
        return int(float(str(f.get("pl") or "0").replace(",", ".")))
    except ValueError:
        return 0


def evaluar(f, u):
    """Qué tan bien va la unidad u (fila del disponible) para la carga f: (nivel, avisos, pallets que sobran).
    nivel «mal» = no sirve; «ineficiente» = sirve pero desperdicia; «ok» = eficiente."""
    refri, pl = es_refri(f), _pl(f)
    avisos = []
    if refri and u["tipo"] != "refri":
        avisos.append({"nivel": "mal", "texto": "la carga es en cámara (CAMARA) y la unidad es seca"})
    if not refri and u["tipo"] == "refri" and f.get("temp"):
        avisos.append({"nivel": "ineficiente", "texto": "ineficiente: unidad refrigerada para una carga seca (NOCAMARA)"})
    upl = u["pallets"] or 0
    sobran = upl - pl if pl and upl else 0
    if pl and upl and upl < pl:
        avisos.append({"nivel": "mal", "texto": f"no entra: la unidad lleva {upl} pallets y la carga tiene {pl}"})
    elif sobran > 0:
        avisos.append({"nivel": "ineficiente", "texto": f"ineficiente: sobran {sobran} pallets (unidad de {upl}, carga de {pl})"})
    if u.get("bloqueado"):
        m = (u.get("bloqueo_motivo") or "").strip()
        avisos.append({"nivel": "mal", "bloqueo": True,
                       "texto": m if re.match(r"(?i)(chofer|unidad)", m) else "unidad bloqueada" + (": " + m if m else "")})
    nivel = "mal" if any(a["nivel"] == "mal" for a in avisos) else "ineficiente" if avisos else "ok"
    return nivel, avisos, max(sobran, 0)


ORDEN = {"ok": 0, "ineficiente": 1, "mal": 2}


def bloqueos_de(u):
    """Separa el motivo de bloqueo de una fila del disponible: {"chofer": [motivos], "unidades": {patente: [motivos]}}.
    Los textos vienen de logica.alertas: «Chofer …» es del chofer; el resto es de la unidad que nombran entre paréntesis
    (o de la primera del equipo)."""
    pats = [p for p in (u.get("patente"), u.get("patente2"), u.get("patente3")) if p]
    out = {"chofer": [], "unidades": {}}
    if not u.get("bloqueado"):
        return out
    for t in [x.strip() for x in (u.get("bloqueo_motivo") or "").split(" · ") if x.strip()]:
        if t.lower().startswith("chofer") or t.lower().startswith("el chofer"):
            out["chofer"].append(t)
        else:
            p = next((p for p in pats if p in t), pats[0] if pats else "")
            out["unidades"].setdefault(p, []).append(re.sub(rf"\s*\({re.escape(p)}\)", "", t) if p else t)
    if not out["chofer"] and not out["unidades"] and pats:
        out["unidades"][pats[0]] = ["bloqueada"]
    return out


def candidatas(cid, fecha=None, transporte_id=None):
    """Unidades del disponible del día para esa carga (las del transporte de la carga primero), con sus avisos.
    transporte_id: el coordinador de un transporte solo ve sus unidades."""
    f = obtener(cid)
    salida = []
    for u in logica.estado_dia(fecha)["filas"]:
        if u["estado"] != "disponible" or (transporte_id and u["transporte_id"] != transporte_id):
            continue
        nivel, avisos, sobran = evaluar(f, u)
        salida.append({**{k: u[k] for k in ("patente", "patente2", "patente3", "transporte_id", "transporte", "tipo", "pallets",
                                            "eta", "chofer_dni", "chofer_nombre", "configuracion", "bloqueado")},
                       "avisos": [a for a in avisos if not a.get("bloqueo")], "bloqueos": bloqueos_de(u),
                       "nivel": nivel, "ok": nivel == "ok", "sobran": sobran,
                       "del_transporte": bool(f["transporte_id"]) and u["transporte_id"] == f["transporte_id"]})
    salida.sort(key=lambda u: (not u["del_transporte"], ORDEN[u["nivel"]], u["sobran"], u["eta"] or "9", u["transporte"] or ""))
    return {"carga": f, "refri": es_refri(f), "pl": _pl(f), "unidades": salida}


def cargas_para_unidad(patente, base=None, transporte_id=None, fecha=None):
    """Cargas pendientes de unidad (de hoy en adelante, o sin fecha) para asignarle esta unidad: las de la base elegida.
    transporte_id: el coordinador solo ve las cargas que el analista le asignó a su transporte."""
    p = logica.norm_patente(patente)
    u = next((x for x in logica.estado_dia(fecha)["filas"] if x["patente"] == p), None)
    if not u or u["estado"] != "disponible":
        raise logica.Error(f"{p} no está disponible hoy.")
    if transporte_id and u["transporte_id"] != transporte_id:
        raise logica.Error("Esa unidad no es de tu transporte.")
    desde = (date.fromisoformat(db.hoy()) - timedelta(days=1)).isoformat()
    q, a = """SELECT * FROM crono WHERE uso_id IS NULL AND facturada=0 AND (fecha_p_iso IS NULL OR fecha_p_iso >= ?)""", [desde]
    if base:
        q += " AND base=? COLLATE NOCASE"; a.append(base)
    if transporte_id:
        q += " AND transporte_id=?"; a.append(transporte_id)
    with closing(db.con()) as c:
        filas = [dict(r) for r in c.execute(q, a)]
    salida = []
    for f in filas:
        nivel, avisos, sobran = evaluar(f, u)
        otro = bool(f["transporte_id"]) and f["transporte_id"] != u["transporte_id"]
        salida.append({**f, "nivel": nivel, "avisos": avisos, "sobran": sobran, "de_otro_transporte": otro,
                       "del_transporte": f["transporte_id"] == u["transporte_id"]})
    salida.sort(key=lambda f: (not f["del_transporte"], f["de_otro_transporte"], ORDEN[f["nivel"]], f["fecha_p_iso"] or "9",
                               f["hora_p"] or "", f["carga"]))
    bases = sorted({f["base"] for f in filas}) if not base else None
    return {"unidad": u, "cargas": salida, "bases": bases}


def asignar(cid, patente, usuario, fecha=None, rol="analista", transporte_id=None, motivo=None):
    """Asigna una unidad del disponible a la carga (se descuenta y completa la fila). transporte_id = lo hace el
    coordinador: la carga tiene que estar asignada a su transporte y la unidad tiene que ser suya."""
    f = obtener(cid)
    if f["facturada"]:
        raise logica.Error("Esa carga ya está facturada.")
    if f["uso_id"]:
        raise logica.Error("Esa carga ya tiene una unidad asignada: quitala primero.")
    if transporte_id:
        if f["transporte_id"] != transporte_id:
            raise logica.Error("Esa carga no está asignada a tu transporte.")
        u0 = next((x for x in logica.estado_dia(fecha)["filas"] if x["patente"] == logica.norm_patente(patente)), None)
        if not u0 or u0["transporte_id"] != transporte_id:
            raise logica.Error("Esa unidad no es de tu transporte.")
    uso = logica.usar(patente, {"destino": f["base"], "viaje": f["carga"], "planta": f["base"],
                                "detalle": (f.get("cliente") or "")[:300], "_crono": True, "_rol": rol, "_motivo": motivo},
                       usuario, fecha)
    u = next((x for x in logica.estado_dia(uso["fecha"])["filas"] if x["patente"] == uso["patente"]), {})
    remolques = " / ".join(x for x in (u.get("patente2"), u.get("patente3")) if x)
    cambios = {"transporte_id": uso["transporte_id"], "transporte": uso["transporte"], "chofer": u.get("chofer_nombre") or "",
               "dni": u.get("chofer_dni") or "", "tractor": uso["patente"], "semi": remolques,
               "pl_unidad": str(uso["pallets"] or ""), "uso_id": uso["id"], "asignado_por": usuario,
               "asignado_en": db.ahora_iso(), "actualizado": db.ahora_iso(), "actualizado_por": usuario}
    with closing(db.con()) as c, c:
        c.execute(f"UPDATE crono SET {', '.join(k + '=?' for k in cambios)} WHERE id=?", [*cambios.values(), cid])
    # cross docking: la misma unidad va a las otras bases de la carga (sin descontar otra vez del disponible)
    _copiar_a_hermanas(f, {k: cambios[k] for k in ("transporte_id", "transporte", "chofer", "dni", "tractor", "semi", "pl_unidad",
                                                   "asignado_por", "asignado_en")}, usuario)
    return obtener(cid)


def quitar(cid, usuario, rol="analista", transporte_id=None, motivo=None):
    """Quita la UNIDAD (vuelve al disponible). La carga sigue asignada a su transporte."""
    f = obtener(cid)
    if f["facturada"]:
        raise logica.Error("Esa carga ya está facturada.")
    if transporte_id and f["transporte_id"] != transporte_id:
        raise logica.Error("Esa carga no está asignada a tu transporte.")
    if f["uso_id"]:
        try:
            logica.anular_uso(f["uso_id"], usuario, rol, motivo)   # la unidad vuelve al disponible (y se anota)
        except logica.Error:
            pass
    vacio = {k: None for k in UNIDAD} | {"uso_id": None, "asignado_por": None, "asignado_en": None,
                                          "actualizado": db.ahora_iso(), "actualizado_por": usuario}
    with closing(db.con()) as c, c:
        c.execute(f"UPDATE crono SET {', '.join(k + '=?' for k in vacio)} WHERE id=?", [*vacio.values(), cid])
    # cross docking: sale también de las otras bases (las que tenían esta misma unidad copiada)
    if f.get("tractor"):
        _copiar_a_hermanas(f, {k: None for k in UNIDAD} | {"asignado_por": None, "asignado_en": None}, usuario,
                           solo_si=lambda h: (h.get("tractor") or "") == f["tractor"])
    return obtener(cid)


def reasignar(cid, patente, usuario, rol="analista", transporte_id=None, motivo=None):
    """Cambia la unidad de la carga: libera la que tenía (vuelve al disponible) y asigna otra. Si la nueva no se puede
    asignar, intenta dejar la anterior como estaba."""
    f = obtener(cid)
    if not f["uso_id"]:
        raise logica.Error("Esa carga no tiene unidad asignada: usá «Asignar unidad».")
    nueva = logica.norm_patente(patente)
    if not nueva:
        raise logica.Error("Elegí la unidad nueva.")
    if nueva == logica.norm_patente(f["tractor"] or ""):
        raise logica.Error("Esa ya es la unidad de la carga.")
    anterior = f["tractor"]
    quitar(cid, usuario, rol, transporte_id, motivo)
    try:
        r = asignar(cid, nueva, usuario, rol=rol, transporte_id=transporte_id, motivo=motivo)
        registro.anotar("reasigno_unidad", usuario, rol, (r["transporte_id"], r["transporte"]), patente=nueva,
                        carga=f["carga"], base=f["base"], anterior=anterior, motivo=motivo)
        return r
    except logica.Error:
        try:
            asignar(cid, anterior, usuario, rol=rol, transporte_id=transporte_id, motivo="vuelve: no se pudo reasignar")
        except logica.Error:
            pass
        raise


def _num_carga(v):
    """Nº de carga como texto: Excel lo trae como número (2.2565842E7 → 22565842)."""
    s = str(v if v is not None else "").strip()
    try:
        f = float(s)
        if f.is_integer():
            s = str(int(f))
    except ValueError:
        pass
    return re.sub(r"\s+", "", s)


def importar_custodias(pares, usuario, simular=True):
    """Custodias del exporte de JD (A = Nº carga, D = Referencia = custodia). Solo pone la custodia donde la referencia
    trae dato; si viene vacía no borra la que ya tenía la carga. pares = [[carga, referencia], ...]."""
    nuevas = {}
    for p in pares or []:
        if not isinstance(p, (list, tuple)) or len(p) < 2:
            continue
        c, r = _num_carga(p[0]), str(p[1] if p[1] is not None else "").strip()[:120]
        if c and r and r not in ("-", "--"):
            nuevas[c] = r
    filas = []
    claves = list(nuevas)
    with closing(db.con()) as c:
        for i in range(0, len(claves), 500):
            lote = claves[i:i + 500]
            filas += [dict(r) for r in c.execute(
                f"SELECT id, carga, base, custodia FROM crono WHERE carga IN ({','.join('?' * len(lote))})", lote)]
    cambios = [f for f in filas if (f["custodia"] or "").strip() != nuevas[f["carga"]]]
    if not simular and cambios:
        ahora = db.ahora_iso()
        with closing(db.con()) as c, c:
            for f in cambios:
                c.execute("UPDATE crono SET custodia=?, actualizado=?, actualizado_por=? WHERE id=?",
                          (nuevas[f["carga"]], ahora, usuario, f["id"]))
        registro.anotar("importo_custodias", usuario, "analista", cargas=len(cambios), en_archivo=len(nuevas),
                        detalle_cargas=", ".join(f"{f['carga']} ({f['base']}): {nuevas[f['carga']]}" for f in cambios[:60])
                        + (" …" if len(cambios) > 60 else ""))
    encontradas = {f["carga"] for f in filas}
    return {"en_archivo": len(nuevas), "coinciden": len(encontradas), "cambian": len(cambios),
            "sin_crono": len(nuevas) - len(encontradas), "simulado": simular,
            "muestra": [{"carga": f["carga"], "base": f["base"], "antes": f["custodia"] or "", "ahora": nuevas[f["carga"]]}
                        for f in cambios[:40]]}


MOTIVO_FRIO = "Se rompió el equipo de frío"            # se ofrece solo si la carga va en cámara
MOTIVOS_RECHAZO = ["No llega al turno", "No tengo unidad disponible", "Unidad demorada en cliente", "Se rompió la unidad", MOTIVO_FRIO, "Sin chofer disponible",
                   "Documentación vencida o bloqueo", "No hago esa zona o destino", "Otro"]


def rechazar(cid, transporte_id, transporte, motivo, usuario):
    """El transporte avisa que no puede tomarla: vuelve a «sin transporte» en todas sus bases y el analista la ve en rojo con el motivo."""
    motivo = logica._txt(motivo, 200)
    if len(motivo) < 3:
        raise logica.Error("Contanos por qué no la podés tomar.")
    f = obtener(cid)
    if f["transporte_id"] != transporte_id:
        raise logica.Error("Esa carga ya no está asignada a tu transporte. Actualizá la página.")
    if f["facturada"]:
        raise logica.Error("Esa carga ya está facturada: hablá con tu analista.")
    with closing(db.con()) as c:
        juntas = [f] + [h for h in hermanas(f, c) if h["transporte_id"] == transporte_id and not h["facturada"]]
    if any(x["uso_id"] for x in juntas):
        raise logica.Error("La carga tiene una unidad tuya asignada: primero liberala con «Editar» y después rechazala.")
    asignar_transporte(cid, None, usuario, anotar=False)
    with closing(db.con()) as c, c:
        ahora = db.ahora_iso()
        c.executemany("INSERT INTO crono_rechazos (crono_id, carga, base, transporte_id, transporte, motivo, creado, cliente) VALUES (?,?,?,?,?,?,?,?)",
                      [(x["id"], x["carga"], x["base"], transporte_id, transporte, motivo, ahora, x["cliente"]) for x in juntas])
    registro.anotar("rechazo_carga_transporte", usuario, "transporte", (transporte_id, transporte), carga=f["carga"], base=f["base"], motivo=motivo,
                    cross=", ".join(x["base"] for x in juntas[1:]) or None)


def marcar_rechazos(filas):
    """f.rechazos = [{transporte_id, transporte, motivo, creado}], el último primero."""
    ids, por = [f["id"] for f in filas], {}
    with closing(db.con()) as c:
        for i in range(0, len(ids), 500):
            lote = ids[i:i + 500]
            for r in c.execute(f"SELECT * FROM crono_rechazos WHERE crono_id IN ({','.join('?' * len(lote))}) ORDER BY id DESC", lote):
                por.setdefault(r["crono_id"], []).append({k: r[k] for k in ("transporte_id", "transporte", "motivo", "creado")})
    for f in filas:
        f["rechazos"] = por.get(f["id"], [])


def asignar_transporte(cid, transporte_id, usuario, anotar=True):
    """El analista (dueño de la carga) se la da a un transporte; después el coordinador o el analista eligen la unidad.
    transporte_id vacío = sacarle la carga al transporte (si no tiene unidad asignada)."""
    f = obtener(cid)
    if f["facturada"]:
        raise logica.Error("Esa carga ya está facturada.")
    if f["uso_id"]:
        raise logica.Error("La carga ya tiene una unidad asignada: quitá la unidad primero.")
    t = logica.transporte(transporte_id) if transporte_id else None
    if transporte_id and not t:
        raise logica.Error("No existe ese transporte.")
    cambios = {"transporte_id": t["id"] if t else None, "transporte": t["nombre"] if t else None,
               "actualizado": db.ahora_iso(), "actualizado_por": usuario}
    # sin transporte, o con OTRO transporte: la unidad / chofer del anterior (ej. lo que vino en la planilla) no sirve más
    if not t:
        otro = True
    elif f.get("transporte_id"):
        otro = t["id"] != f["transporte_id"]
    else:                                        # venía sin vincular (texto de la planilla): mismo nombre = mismo transporte
        otro = bool(f.get("transporte")) and norm(f["transporte"]) != norm(t["nombre"]) and vincular_transporte(f["transporte"]) != t["id"]
    if otro:
        cambios.update({k: None for k in UNIDAD})
    with closing(db.con()) as c, c:
        c.execute(f"UPDATE crono SET {', '.join(k + '=?' for k in cambios)} WHERE id=?", [*cambios.values(), cid])
    # cross docking: la carga es del mismo transporte en todas sus bases
    cross = _copiar_a_hermanas(f, {k: v for k, v in cambios.items() if k not in ("actualizado", "actualizado_por")}, usuario,
                               solo_si=lambda h: not h.get("transporte_id") or h.get("transporte_id") == f.get("transporte_id"))
    if anotar:
        registro.anotar("asigno_carga_transporte" if t else "quito_carga_transporte", usuario, "analista",
                        t or (f["transporte_id"], f["transporte"]), carga=f["carga"], base=f["base"],
                        anterior=f["transporte"] if t and f["transporte"] and f["transporte_id"] != t["id"] else None,
                        unidad_anterior=" + ".join(x for x in (f.get("tractor"), f.get("semi")) if x and x.strip() not in ("-", "--")) if otro and f.get("tractor") else None,
                        chofer_anterior=f.get("chofer") if otro and f.get("chofer") else None,
                        cross=", ".join(cross) or None)
    return obtener(cid)


def asignar_transporte_lote(ids, transporte_id, usuario):
    """«🚚 A un transporte» sobre las marcadas: la misma asignación del camioncito, carga por carga. Las que no se pueden cambiar
    (facturadas, con unidad del disponible) se saltean y se informan; las demás se hacen igual. transporte_id vacío = sin transporte."""
    if transporte_id and not logica.transporte(transporte_id):
        raise logica.Error("No existe ese transporte.")
    n, ya, salteadas = 0, 0, []
    for i in dict.fromkeys(int(x) for x in ids[:500]):
        f = None
        try:
            f = obtener(i)
            if (f["transporte_id"] or None) == (transporte_id or None) and (transporte_id or not f["transporte"]):
                ya += 1                                     # ya era de ese transporte (o la cambió recién su hermana de cross docking)
                continue
            asignar_transporte(i, transporte_id, usuario)
            n += 1
        except logica.Error as e:
            salteadas.append({"id": i, "carga": f["carga"] if f else str(i), "motivo": str(e)})
    return {"n": n, "ya": ya, "salteadas": salteadas}


def desde_uso(uso):
    """«Asignar» del panel con la base y el nº de carga de una fila del crono → completa esa fila."""
    if not uso.get("viaje") or not uso.get("destino"):
        return
    with closing(db.con()) as c, c:
        f = c.execute("SELECT id, uso_id FROM crono WHERE base=? COLLATE NOCASE AND carga=?",
                      (uso["destino"], re.sub(r"\s+", "", uso["viaje"]))).fetchone()
    if not f or f["uso_id"]:
        return
    u = next((x for x in logica.estado_dia(uso["fecha"])["filas"] if x["patente"] == uso["patente"]), {})
    cambios = {"transporte_id": uso["transporte_id"], "transporte": uso["transporte"], "chofer": u.get("chofer_nombre") or "",
               "dni": u.get("chofer_dni") or "", "tractor": uso["patente"],
               "semi": " / ".join(x for x in (u.get("patente2"), u.get("patente3")) if x), "pl_unidad": str(uso["pallets"] or ""),
               "uso_id": uso["id"], "asignado_por": uso.get("usuario"), "asignado_en": db.ahora_iso(), "actualizado": db.ahora_iso()}
    with closing(db.con()) as c, c:
        c.execute(f"UPDATE crono SET {', '.join(k + '=?' for k in cambios)} WHERE id=?", [*cambios.values(), f["id"]])


def al_anular_uso(uso_id):
    """Si anulan el uso desde el panel, la fila del crono queda sin asignar."""
    vacio = {k: None for k in UNIDAD} | {"uso_id": None, "asignado_por": None, "asignado_en": None, "actualizado": db.ahora_iso()}
    with closing(db.con()) as c, c:
        c.execute(f"UPDATE crono SET {', '.join(k + '=?' for k in vacio)} WHERE uso_id=? AND facturada=0",
                  [*vacio.values(), uso_id])


def marcar(ids, facturada, usuario):
    ids = [int(i) for i in ids][:2000]
    with closing(db.con()) as c, c:
        filas = [dict(r) for r in c.execute(f"SELECT id, carga, base, transporte_id, transporte FROM crono WHERE id IN ({','.join('?' * len(ids))})", ids)] if ids else []
        n = c.executemany("UPDATE crono SET facturada=?, actualizado=?, actualizado_por=? WHERE id=?",
                          [(1 if facturada else 0, db.ahora_iso(), usuario, i) for i in ids]).rowcount
    for f in filas:
        registro.anotar("facturada" if facturada else "no_facturada", usuario, "analista", (f["transporte_id"], f["transporte"]),
                        carga=f["carga"], base=f["base"])
    return n


def editar(cid, datos, usuario):
    f = obtener(cid)
    cambios = {k: logica._txt(v, 400) for k, v in (datos or {}).items() if k in CAMPOS and k != "carga" and k not in ASIGNACION[2:]}
    if "transporte" in cambios and not f["uso_id"]:
        cambios["transporte_id"] = vincular_transporte(cambios["transporte"])
    elif "transporte" in cambios:
        cambios.pop("transporte")
    if "fecha_p" in cambios:
        cambios["fecha_p_iso"] = _fecha_iso(cambios["fecha_p"]) or None
    if not f["uso_id"]:                                    # sin asignación del sistema se pueden corregir a mano
        cambios.update({k: logica._txt(v, 120) for k, v in (datos or {}).items() if k in ("chofer", "dni", "tractor", "semi", "pl_unidad")})
    if not cambios:
        return f
    cambiados = {k: {"antes": f.get(k), "ahora": v} for k, v in cambios.items() if str(f.get(k) or "") != str(v or "") and k != "fecha_p_iso"}
    cambios.update(actualizado=db.ahora_iso(), actualizado_por=usuario)
    with closing(db.con()) as c, c:
        c.execute(f"UPDATE crono SET {', '.join(k + '=?' for k in cambios)} WHERE id=?", [*cambios.values(), cid])
    if cambiados:
        registro.anotar("edito_carga", usuario, "analista", (f["transporte_id"], f["transporte"]), carga=f["carga"], base=f["base"],
                        cambios=cambiados)
    return obtener(cid)


def borrar(ids, usuario):
    salida = 0
    for i in [int(x) for x in ids][:2000]:
        f = obtener(i)
        if f["uso_id"] and not f["facturada"]:
            try:
                logica.anular_uso(f["uso_id"], usuario)
            except logica.Error:
                pass
        with closing(db.con()) as c, c:
            salida += c.execute("DELETE FROM crono WHERE id=?", (i,)).rowcount
        registro.anotar("borro_carga", usuario, "analista", (f["transporte_id"], f["transporte"]), carga=f["carga"], base=f["base"],
                        cliente=(f.get("cliente") or "")[:120])
    return salida


CAMPOS_FILA = ("base", "carga", "zona", "cliente", "cl", "pl", "bl", "kg", "m3", "temp", "fecha_t", "hora_t", "cod",
               "observacion", "fecha_p", "hora_p", "pk", "custodia", "transporte_id", "transporte", "chofer", "dni", "tractor",
               "semi", "pl_unidad", "custodia_nota", "fecha_p_iso", "facturada", "uso_id", "asignado_por", "asignado_en",
               "creado", "creado_por", "actualizado", "actualizado_por", "token_chofer")


def enviar_historico(ids, usuario):
    """Pasa las cargas al histórico (se sacan del crono). Lo de todos los días con las que ya se despacharon."""
    filas = []
    with closing(db.con()) as c, c:
        c.executescript(ESQUEMA)
        for i in [int(x) for x in ids][:3000]:
            f = c.execute("SELECT * FROM crono WHERE id=?", (i,)).fetchone()
            if not f:
                continue
            f = dict(f)
            vals = [f.get(k) for k in CAMPOS_FILA]
            c.execute(f"INSERT INTO crono_historico (orig_id, {', '.join(CAMPOS_FILA)}, enviado_en, enviado_por) "
                      f"VALUES (?, {', '.join('?' * len(CAMPOS_FILA))}, ?, ?)", [f["id"], *vals, db.ahora_iso(), usuario])
            c.execute("DELETE FROM crono WHERE id=?", (i,))
            filas.append(f)
    if filas:
        registro.anotar("envio_historico", usuario, "analista", cargas=len(filas),
                        base=", ".join(sorted({f["base"] for f in filas})),
                        carga=", ".join(f["carga"] for f in filas)[:300],
                        sin_facturar=sum(1 for f in filas if not f["facturada"]) or None)
        _archivo_chats()
    return len(filas)


def _archivo_chats():
    """El chat de una carga se archiva al pasar al histórico (y se desarchiva si vuelve). Nunca traba lo del crono."""
    try:
        from . import mensajes
        mensajes.sincronizar_archivo()
    except Exception:
        pass


def historico(desde=None, hasta=None, base="", transporte_id=None, texto=""):
    with closing(db.con()) as c:
        c.executescript(ESQUEMA)
        q, a = "SELECT * FROM crono_historico WHERE 1=1", []
        if desde:
            q += " AND COALESCE(fecha_p_iso, substr(enviado_en, 1, 10)) >= ?"; a.append(desde)
        if hasta:
            q += " AND COALESCE(fecha_p_iso, substr(enviado_en, 1, 10)) <= ?"; a.append(hasta)
        if base:
            q += " AND base=? COLLATE NOCASE"; a.append(base)
        if transporte_id:
            q += " AND transporte_id=?"; a.append(transporte_id)
        if texto:
            t = f"%{texto.strip().upper()}%"
            q += " AND (upper(carga) LIKE ? OR upper(cliente) LIKE ? OR upper(transporte) LIKE ? OR upper(tractor) LIKE ? OR upper(chofer) LIKE ?)"
            a += [t] * 5
        filas = [dict(r) for r in c.execute(q + " ORDER BY fecha_p_iso DESC, base, hora_p, carga LIMIT 5000", a)]
    return [{**f, "custodia_txt": custodia_txt(f)} for f in filas]


def volver_del_historico(hids, usuario):
    """Por si se mandó una de más: vuelve al crono (si en esa base no hay otra carga con el mismo número)."""
    vueltas, ya = [], []
    with closing(db.con()) as c, c:
        for i in [int(x) for x in hids][:2000]:
            h = c.execute("SELECT * FROM crono_historico WHERE id=?", (i,)).fetchone()
            if not h:
                continue
            h = dict(h)
            if c.execute("SELECT 1 FROM crono WHERE base=? AND carga=?", (h["base"], h["carga"])).fetchone():
                ya.append(h["carga"])
                continue
            # vuelve con su mismo id (así la custodia y lo demás que la referencia la siguen encontrando)
            libre = h.get("orig_id") and not c.execute("SELECT 1 FROM crono WHERE id=?", (h["orig_id"],)).fetchone()
            campos = (("id",) if libre else ()) + CAMPOS_FILA
            c.execute(f"INSERT INTO crono ({', '.join(campos)}) VALUES ({', '.join('?' * len(campos))})",
                      ([h["orig_id"]] if libre else []) + [h.get(k) for k in CAMPOS_FILA])
            c.execute("DELETE FROM crono_historico WHERE id=?", (i,))
            vueltas.append(h)
    for h in vueltas:                     # fuera de la transacción (si no: database is locked)
        registro.anotar("volvio_del_historico", usuario, "analista", carga=h["carga"], base=h["base"])
    _archivo_chats()
    return {"vueltas": len(vueltas), "ya_estaban": ya}


def tsv(filas, columnas=None):
    """Para copiar y pegar en un mail o en el Excel (con títulos)."""
    cols = columnas or [(c, t) for c, t, _ in COLUMNAS]
    lineas = ["\t".join(t for _, t in cols)]
    for f in filas:
        lineas.append("\t".join(str(f.get(c) or "").replace("\t", " ") for c, _ in cols))
    return "\n".join(lineas)


# ------------------------------------------------------------------ objetivo diario de bultos (2026-12-09)
def _bultos(v):
    """«2931», «2.931», «2,931», «2931 BU» → 2931 (los bultos son enteros)."""
    d = re.sub(r"[^\d]", "", str(v or "").split()[0] if str(v or "").strip() else "")
    return int(d) if d else 0


def bultos_por_dia(base, desde, hasta):
    """{"defecto": estimación diaria de la base, "dias": {fecha: {"objetivo" (solo si ese día se cambió), "total", "facturado",
    "cargas"}}}. Cuenta las cargas del crono y las que ya se pasaron al Histórico (fecha de carga = FECHAP)."""
    out = {}
    with closing(db.con()) as c:
        for tabla in ("crono", "crono_historico"):
            for r in c.execute(f"SELECT fecha_p_iso, bl, facturada, en_planta FROM {tabla} WHERE base=? COLLATE NOCASE AND fecha_p_iso BETWEEN ? AND ?",
                               (base, desde, hasta)):
                x = out.setdefault(r["fecha_p_iso"], {"objetivo": None, "total": 0, "facturado": 0, "cargas": 0, "en_planta": 0, "n_planta": 0})
                n = _bultos(r["bl"])
                x["total"] += n; x["cargas"] += 1
                if r["facturada"] or tabla == "crono_historico":
                    x["facturado"] += n
                elif r["en_planta"]:                # unidad en planta, todavía sin facturar: se podría facturar
                    x["en_planta"] += n; x["n_planta"] += 1
        for r in c.execute("SELECT fecha, bultos FROM objetivos WHERE base=? COLLATE NOCASE AND fecha BETWEEN ? AND ?", (base, desde, hasta)):
            x = out.setdefault(r["fecha"], {"objetivo": None, "total": 0, "facturado": 0, "cargas": 0, "en_planta": 0, "n_planta": 0})
            x["objetivo"], x["del_dia"] = r["bultos"], True
        b = c.execute("SELECT objetivo_bultos FROM bases WHERE nombre=? COLLATE NOCASE", (base,)).fetchone()
    defecto = b["objetivo_bultos"] if b else None
    return {"defecto": defecto, "dias": dict(sorted(out.items()))}


def guardar_objetivo(base, fecha, bultos, usuario):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(fecha or "")):
        raise ValueError("Fecha inválida.")
    if not base:
        raise ValueError("Elegí la base.")
    b = _bultos(bultos) if str(bultos or "").strip() else None
    with closing(db.con()) as c, c:
        if b is None:
            c.execute("DELETE FROM objetivos WHERE base=? COLLATE NOCASE AND fecha=?", (base, fecha))
        else:
            c.execute("INSERT OR REPLACE INTO objetivos (base, fecha, bultos, por, actualizado) VALUES (?,?,?,?,?)",
                      (base, fecha, b, usuario, db.ahora_iso()))
    return b


def en_planta(ids, si, usuario):
    """Marca / desmarca «unidad en planta» (manual por ahora; la idea es que lo dé el satelital)."""
    ids = [int(i) for i in ids][:2000]
    if not ids:
        return 0
    with closing(db.con()) as c, c:
        filas = [dict(r) for r in c.execute(f"SELECT id, carga, base, transporte_id, transporte, tractor FROM crono WHERE id IN ({','.join('?' * len(ids))})", ids)]
        c.executemany("UPDATE crono SET en_planta=?, en_planta_por=? WHERE id=?",
                      [(db.ahora_iso() if si else None, usuario if si else None, f["id"]) for f in filas])
    for f in filas:
        registro.anotar("en_planta" if si else "salio_de_planta", usuario, "analista", (f["transporte_id"], f["transporte"]),
                        patente=f["tractor"] or None, carga=f["carga"], base=f["base"])
    return len(filas)


def facturacion(desde, hasta, base=None):
    """Facturación en bultos por día y por mes (últimos 12 meses hasta `hasta`), de una base o de todas.
    facturado = cargas facturadas (crono) + las del Histórico; planificado = todas las cargas del día; objetivo = el del día
    si se cambió, si no la estimación de la base (solo los días en que esa base tuvo cargas, así no suman fines de semana vacíos)."""
    from datetime import date
    h = date.fromisoformat(hasta)
    m0 = date(h.year - (1 if h.month < 12 else 0), (h.month % 12) + 1, 1).isoformat()     # 1º del mes, 11 meses antes
    d0 = min(desde, m0)
    with closing(db.con()) as c:
        bases = [base] if base else [r["nombre"] for r in c.execute("SELECT nombre FROM bases ORDER BY nombre COLLATE NOCASE")]
    dias = {}
    for b in bases:
        r = bultos_por_dia(b, d0, hasta)
        for f, x in r["dias"].items():
            obj = x["objetivo"] if x.get("del_dia") else (r["defecto"] if x["cargas"] and r["defecto"] else None)
            y = dias.setdefault(f, {"fecha": f, "facturado": 0, "planificado": 0, "objetivo": 0, "cargas": 0, "con_objetivo": False})
            y["facturado"] += x["facturado"]; y["planificado"] += x["total"]; y["cargas"] += x["cargas"]
            if obj:
                y["objetivo"] += obj; y["con_objetivo"] = True
    meses = {}
    for f, y in dias.items():
        if f < m0:
            continue
        m = meses.setdefault(f[:7], {"mes": f[:7], "facturado": 0, "planificado": 0, "objetivo": 0, "dias": 0, "dias_ok": 0})
        m["facturado"] += y["facturado"]; m["planificado"] += y["planificado"]; m["objetivo"] += y["objetivo"]; m["dias"] += 1
        if y["con_objetivo"] and y["facturado"] >= y["objetivo"]:
            m["dias_ok"] += 1
    serie = [y for f, y in sorted(dias.items()) if desde <= f <= hasta]
    fac = sum(y["facturado"] for y in serie)
    obj = sum(y["objetivo"] for y in serie)
    return {"desde": desde, "hasta": hasta, "base": base, "dias": serie, "meses": [meses[k] for k in sorted(meses)],
            "kpis": {"facturado": fac, "objetivo": obj, "planificado": sum(y["planificado"] for y in serie),
                     "cumplimiento": round(100 * fac / obj) if obj else None, "falta": max(0, obj - fac) if obj else None,
                     "dias": len(serie), "promedio": round(fac / len(serie)) if serie else 0,
                     "dias_con_objetivo": sum(1 for y in serie if y["con_objetivo"]),
                     "dias_ok": sum(1 for y in serie if y["con_objetivo"] and y["facturado"] >= y["objetivo"])}}


def mover_fecha(ids, fecha, usuario):
    """«📅 Factura hoy»: cambia la fecha de carga (FECHAP) de las seleccionadas (ej. planillas con día y mes cruzados)."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(fecha or "")):
        raise logica.Error("Fecha inválida.")
    ids = [int(i) for i in ids][:2000]
    if not ids:
        return 0
    dmy = f"{fecha[8:10]}/{fecha[5:7]}/{fecha[:4]}"
    with closing(db.con()) as c, c:
        filas = [dict(r) for r in c.execute(f"SELECT id, carga, base, fecha_p, transporte_id, transporte FROM crono WHERE id IN ({','.join('?' * len(ids))})", ids)]
        c.executemany("UPDATE crono SET fecha_p=?, fecha_p_iso=?, actualizado=?, actualizado_por=? WHERE id=?",
                      [(dmy, fecha, db.ahora_iso(), usuario, f["id"]) for f in filas])
    for f in filas:
        if f["fecha_p"] != dmy:
            registro.anotar("cambio_fecha_carga", usuario, "analista", (f["transporte_id"], f["transporte"]), carga=f["carga"], base=f["base"],
                            antes=f["fecha_p"] or None, ahora=dmy)
    return len(filas)


def reprogramar(ids, datos, usuario):
    """«🗓 Reprogramar»: turno de entrega (FECHAT / HORAT) y programación / preparación (FECHAP / HORAP) de las marcadas.
    Lo que viene vacío no se toca. Queda en el Registro el antes y el después de cada carga."""
    ids = [int(i) for i in ids][:500]
    if not ids:
        raise logica.Error("Marcá las cargas.")
    cambios = {}
    for k in ("fecha_t", "fecha_p"):
        v = str((datos or {}).get(k) or "").strip()
        if v:
            iso = _fecha_iso(v)
            if not iso:
                raise logica.Error("Revisá las fechas.")
            cambios[k] = f"{iso[8:10]}/{iso[5:7]}/{iso[:4]}"
            if k == "fecha_p":
                cambios["fecha_p_iso"] = iso
    hp = str((datos or {}).get("hora_p") or "").strip()
    if hp:
        m = re.fullmatch(r"(\d{1,2})[:.]?(\d{2})", hp)
        if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
            raise logica.Error("Revisá la hora de programación (ej. 14:00).")
        cambios["hora_p"] = f"{int(m.group(1)):02d}{m.group(2)}"       # mismo formato que la planilla (1400)
    ht = logica._txt((datos or {}).get("hora_t"), 200)
    if ht:
        cambios["hora_t"] = ht
    if not cambios:
        raise logica.Error("No cambiaste nada.")
    ahora = db.ahora_iso()
    with closing(db.con()) as c, c:
        filas = [dict(r) for r in c.execute(f"SELECT * FROM crono WHERE id IN ({','.join('?' * len(ids))})", ids)]
        for f in filas:
            c.execute(f"UPDATE crono SET {', '.join(k + '=?' for k in cambios)}, actualizado=?, actualizado_por=? WHERE id=?",
                      [*cambios.values(), ahora, usuario, f["id"]])
    for f in filas:
        antes = {k: f.get(k) for k in cambios if k != "fecha_p_iso" and f.get(k) != cambios[k]}
        if antes:
            registro.anotar("reprogramo_carga", usuario, "analista", (f["transporte_id"], f["transporte"]), carga=f["carga"], base=f["base"],
                            antes="; ".join(f"{k}: {v or '—'}" for k, v in antes.items()),
                            ahora="; ".join(f"{k}: {cambios[k]}" for k in antes))
    return len(filas)
