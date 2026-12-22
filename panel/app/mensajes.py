"""Mensajes (2026-12-17): chat entre el panel (analistas, JRT, admin) y los coordinadores de los transportes.

Base APARTE (/data/mensajes.db, MENSAJES_DB): así la del disponible no crece con la charla.
Hilos (id de texto):
- "carga-<nº>"  : por carga del crono (la ven el panel y el transporte que tiene esa carga, en el crono o el histórico).
- "tte-<id>"    : general de un transporte con sus analistas.
- "equipo"      : interno del panel (los transportes no lo ven).
Cambio de transporte (2026-12-21): cada mensaje de un hilo de carga guarda el transporte que tenía la carga al
escribirse (tte_id). Un transporte ve SOLO los mensajes de cuando la carga era suya: si se la pasan a otro, el nuevo
arranca con el chat vacío y el anterior deja de verlo. El panel ve todo, con un separador «pasa a …».
Archivo (2026-12-22): cuando la carga pasa al histórico su chat se ARCHIVA solo (hilos.archivado): sale de las bandejas
y de los no leídos, queda de solo lectura y el transporte deja de verlo. El panel lo encuentra con el buscador de
archivados (texto de los mensajes, nº de carga, base, transporte, autor). Si la carga vuelve al crono, se desarchiva.
No leídos: cada lector («u:<usuario>» o «t:<transporte_id>») guarda hasta qué mensaje leyó en cada hilo. El panel es una
bandeja de equipo: cada usuario ve todos los hilos y lleva su propia marca de leído.
"""
import os
import re
import sqlite3
from contextlib import closing
from datetime import timedelta

from . import db

DB = os.environ.get("MENSAJES_DB") or os.path.join(os.path.dirname(db.DB) or ".", "mensajes.db")
MAX_TEXTO = 2000
POR_MINUTO = 20                                  # tope de mensajes por minuto de un mismo autor (anti-spam del link público)

ESQUEMA = """
CREATE TABLE IF NOT EXISTS hilos (
    id TEXT PRIMARY KEY, tipo TEXT NOT NULL, ref TEXT, titulo TEXT, creado TEXT NOT NULL, ultimo_id INTEGER, ultimo_en TEXT,
    archivado TEXT);
CREATE TABLE IF NOT EXISTS mensajes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, hilo TEXT NOT NULL, autor TEXT NOT NULL, autor_nombre TEXT, lado TEXT NOT NULL,
    texto TEXT NOT NULL, creado TEXT NOT NULL, tte_id INTEGER);
CREATE INDEX IF NOT EXISTS mensajes_hilo ON mensajes(hilo, id);
CREATE INDEX IF NOT EXISTS mensajes_autor ON mensajes(autor, id);
CREATE TABLE IF NOT EXISTS leidos (
    hilo TEXT NOT NULL, lector TEXT NOT NULL, ultimo_id INTEGER NOT NULL, PRIMARY KEY (hilo, lector));
"""
_HILO = re.compile(r"^(equipo|tte-\d{1,9}|carga-[A-Za-z0-9._-]{1,40})$")


class Error(ValueError):
    pass


def con():
    c = sqlite3.connect(DB, timeout=15)
    c.row_factory = sqlite3.Row
    return c


def iniciar():
    os.makedirs(os.path.dirname(DB) or ".", exist_ok=True)
    _iniciar()
    try:
        sincronizar_archivo()
    except sqlite3.Error:                        # base del disponible todavía sin crono (instalación nueva)
        pass


def _iniciar():
    with closing(con()) as c, c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(ESQUEMA)
        if "archivado" not in {r[1] for r in c.execute("PRAGMA table_info(hilos)")}:
            c.execute("ALTER TABLE hilos ADD COLUMN archivado TEXT")
        if "tte_id" not in {r[1] for r in c.execute("PRAGMA table_info(mensajes)")}:
            c.execute("ALTER TABLE mensajes ADD COLUMN tte_id INTEGER")
            # lo anterior: el transporte que escribió, o el que tiene hoy la carga
            for hilo, in c.execute("SELECT DISTINCT hilo FROM mensajes WHERE hilo LIKE 'carga-%'").fetchall():
                tid = transporte_de_carga(hilo[6:])
                c.execute("""UPDATE mensajes SET tte_id = CASE WHEN autor LIKE 't:%' THEN CAST(substr(autor, 3) AS INTEGER) ELSE ? END
                             WHERE hilo=?""", (tid, hilo))


def respaldar(destino):
    src, dst = con(), sqlite3.connect(destino)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


# ------------------------------------------------------------------ qué hilos existen / quién los ve
def _carga_filas(numero):
    with closing(db.con()) as c:
        filas = [dict(r) for r in c.execute("SELECT base, carga, transporte_id, transporte, fecha_p FROM crono WHERE carga=?", (numero,))]
        if not filas:
            filas = [dict(r) for r in c.execute("""SELECT base, carga, transporte_id, transporte, fecha_p FROM crono_historico
                                                   WHERE carga=? ORDER BY id DESC LIMIT 3""", (numero,))]
    return filas


def transporte_de_carga(numero):
    """Id del transporte que tiene hoy la carga (crono; si ya pasó, el histórico); None si no tiene."""
    return next((f["transporte_id"] for f in _carga_filas(numero) if f.get("transporte_id")), None)


def _tte_lector(lector, hilo):
    """Si el lector es un transporte y el hilo es de carga → su id (para filtrar los mensajes); si no, None (ve todo)."""
    if lector.startswith("t:") and hilo.startswith("carga-"):
        return int(lector[2:])
    return None


def _cargas_de(transporte_id):
    with closing(db.con()) as c:
        return {r[0] for r in c.execute("SELECT carga FROM crono WHERE transporte_id=? UNION SELECT carga FROM crono_historico WHERE transporte_id=?",
                                        (transporte_id, transporte_id))}


def _transporte(tid):
    with closing(db.con()) as c:
        r = c.execute("SELECT id, nombre FROM transportes WHERE id=?", (tid,)).fetchone()
    return dict(r) if r else None


def sincronizar_archivo():
    """Archiva los chats de las cargas que ya no están en el crono (pasaron al histórico) y desarchiva las que volvieron."""
    with closing(db.con()) as c:
        en_crono = {r[0] for r in c.execute("SELECT DISTINCT carga FROM crono")}
        en_hist = {r[0] for r in c.execute("SELECT DISTINCT carga FROM crono_historico")}
    ahora = db.ahora_iso()
    n = 0
    with closing(con()) as c, c:
        for hid, ref, arch in c.execute("SELECT id, ref, archivado FROM hilos WHERE tipo='carga'").fetchall():
            if ref in en_crono and arch:
                c.execute("UPDATE hilos SET archivado=NULL WHERE id=?", (hid,)); n += 1
            elif ref not in en_crono and ref in en_hist and not arch:
                c.execute("UPDATE hilos SET archivado=? WHERE id=?", (ahora, hid)); n += 1
    return n


def archivado(hilo):
    with closing(con()) as c:
        r = c.execute("SELECT archivado FROM hilos WHERE id=?", (hilo,)).fetchone()
    return r[0] if r else None


def buscar(q="", hilos=None, solo_archivados=False, lector=None, limite=60):
    """Buscador de chats. Con texto: los hilos que lo tienen en algún mensaje (texto o autor) o en el título (nº de carga,
    base, transporte), con hasta 3 mensajes que coinciden; sin texto: los últimos.
    hilos: lista permitida (None = todos, el panel). solo_archivados: solo el archivo.
    lector «t:<id>»: un transporte busca solo en lo suyo (no archivados, y en carga solo sus mensajes)."""
    q = str(q or "").strip()[:80]
    like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    tl = int(lector[2:]) if lector and lector.startswith("t:") else None
    cond, args = [], []
    if solo_archivados:
        cond.append("h.archivado IS NOT NULL")
    elif tl is not None:
        cond.append("h.archivado IS NULL")
    if hilos is not None:
        if not hilos:
            return []
        cond.append(f"h.id IN ({','.join('?' * len(hilos))})"); args += list(hilos)
    msj = "(m.hilo NOT LIKE 'carga-%' OR m.tte_id=?)" if tl is not None else "1=1"
    margs = [tl] if tl is not None else []
    where = " AND ".join(cond) or "1=1"
    with closing(con()) as c:
        if q:
            hs = [dict(r) for r in c.execute(f"""SELECT * FROM hilos h WHERE {where} AND (h.titulo LIKE ? ESCAPE '\\'
                     OR EXISTS (SELECT 1 FROM mensajes m WHERE m.hilo=h.id AND {msj}
                                AND (m.texto LIKE ? ESCAPE '\\' OR m.autor_nombre LIKE ? ESCAPE '\\')))
                     ORDER BY ultimo_id DESC LIMIT ?""", (*args, like, *margs, like, like, limite))]
        else:
            hs = [dict(r) for r in c.execute(f"SELECT * FROM hilos h WHERE {where} ORDER BY archivado DESC, ultimo_id DESC LIMIT ?",
                                             (*args, limite))]
        for h in hs:
            h["n"] = c.execute(f"SELECT COUNT(*) FROM mensajes m WHERE m.hilo=? AND {msj}", (h["id"], *margs)).fetchone()[0]
            if q:
                h["coinciden"] = [dict(r) for r in c.execute(f"""SELECT m.id, m.autor_nombre, m.texto, m.creado FROM mensajes m
                    WHERE m.hilo=? AND {msj} AND (m.texto LIKE ? ESCAPE '\\' OR m.autor_nombre LIKE ? ESCAPE '\\') ORDER BY m.id LIMIT 3""",
                    (h["id"], *margs, like, like))]
            u = c.execute(f"SELECT m.autor_nombre, m.texto, m.creado FROM mensajes m WHERE m.hilo=? AND {msj} ORDER BY m.id DESC LIMIT 1",
                          (h["id"], *margs)).fetchone()
            h["ultimo"] = dict(u) if u else None
    return [h for h in hs if h["n"]]


def buscar_archivo(q="", limite=60):
    return buscar(q, solo_archivados=True, limite=limite)


def describir(hilo):
    """→ (tipo, ref, título) o Error si el hilo no es válido / no existe lo que nombra."""
    if not _HILO.match(hilo or ""):
        raise Error("Conversación inválida.")
    if hilo == "equipo":
        return "equipo", None, "👥 Equipo (interno del panel)"
    tipo, ref = hilo.split("-", 1)
    if tipo == "tte":
        t = _transporte(int(ref))
        if not t:
            raise Error("Ese transporte no existe.")
        return "tte", ref, f"🚚 {t['nombre']}"
    filas = _carga_filas(ref)
    if not filas:
        raise Error("Esa carga no está en el crono ni en el histórico.")
    bases = " / ".join(dict.fromkeys(f["base"] for f in filas))
    tte = next((f["transporte"] for f in filas if f.get("transporte")), "")
    return "carga", ref, f"📦 Carga {ref} · {bases}" + (f" · {tte}" if tte else "")


def puede_transporte(t, hilo):
    if hilo == f"tte-{t['id']}":
        return True
    if hilo.startswith("carga-"):
        if archivado(hilo):                      # la carga pasó al histórico: el transporte ya no ve el chat
            return False
        return hilo[6:] in _cargas_de(t["id"])
    return False


def hilos_transporte(t):
    """Los hilos que puede ver un transporte: el general suyo y los de sus cargas que ya tengan mensajes."""
    ids = [f"tte-{t['id']}"] + [f"carga-{n}" for n in _cargas_de(t["id"])]
    return ids


# ------------------------------------------------------------------ leer / escribir
def escribir(hilo, autor, autor_nombre, lado, texto):
    """autor: «u:<usuario>» o «t:<id>»; lado: panel | transporte."""
    texto = str(texto or "").strip()
    if not texto:
        raise Error("Escribí el mensaje.")
    if len(texto) > MAX_TEXTO:
        raise Error(f"El mensaje es muy largo (máximo {MAX_TEXTO} letras).")
    tipo, ref, titulo = describir(hilo)
    if archivado(hilo):
        raise Error("La carga pasó al histórico: el chat está archivado (solo lectura).")
    ahora = db.ahora_iso()
    tte_id = None
    if tipo == "carga":
        tte_id = int(autor[2:]) if autor.startswith("t:") else transporte_de_carga(ref)
    with closing(con()) as c, c:
        desde = (db.ahora() - timedelta(seconds=60)).isoformat(timespec="seconds")
        if c.execute("SELECT COUNT(*) FROM mensajes WHERE autor=? AND creado > ?", (autor, desde)).fetchone()[0] >= POR_MINUTO:
            raise Error("Mandaste muchos mensajes seguidos: esperá un minuto.")
        mid = c.execute("INSERT INTO mensajes (hilo, autor, autor_nombre, lado, texto, creado, tte_id) VALUES (?,?,?,?,?,?,?)",
                        (hilo, autor, (autor_nombre or "")[:80], lado, texto, ahora, tte_id)).lastrowid
        c.execute("""INSERT INTO hilos (id, tipo, ref, titulo, creado, ultimo_id, ultimo_en) VALUES (?,?,?,?,?,?,?)
                     ON CONFLICT (id) DO UPDATE SET titulo=excluded.titulo, ultimo_id=excluded.ultimo_id, ultimo_en=excluded.ultimo_en""",
                  (hilo, tipo, ref, titulo, ahora, mid, ahora))
        _marcar(c, hilo, autor, mid)             # lo propio queda leído
    return mid


def _marcar(c, hilo, lector, mid):
    c.execute("""INSERT INTO leidos (hilo, lector, ultimo_id) VALUES (?,?,?)
                 ON CONFLICT (hilo, lector) DO UPDATE SET ultimo_id=MAX(ultimo_id, excluded.ultimo_id)""", (hilo, lector, mid))


def leer(hilo, lector, desde=0, marcar=True):
    """Mensajes del hilo (desde el id «desde», exclusivo; los últimos 300 si es 0) y lo marca leído."""
    tipo, ref, titulo = describir(hilo)
    tl = _tte_lector(lector, hilo)
    solo = " AND tte_id=?" if tl is not None else ""
    extra = (tl,) if tl is not None else ()
    with closing(con()) as c, c:
        if desde:
            filas = [dict(r) for r in c.execute(f"SELECT * FROM mensajes WHERE hilo=? AND id>?{solo} ORDER BY id", (hilo, desde, *extra))]
        else:
            filas = [dict(r) for r in c.execute(f"SELECT * FROM mensajes WHERE hilo=?{solo} ORDER BY id DESC LIMIT 300", (hilo, *extra))][::-1]
        if marcar and filas:
            _marcar(c, hilo, lector, filas[-1]["id"])
    nombres = {}
    for f in filas:
        f["mio"] = f["autor"] == lector
        if tl is not None:
            f.pop("tte_id", None)                # al transporte no se le dice nada de otros
        elif f.get("tte_id"):
            if f["tte_id"] not in nombres:
                nombres[f["tte_id"]] = (_transporte(f["tte_id"]) or {}).get("nombre", f"transporte {f['tte_id']}")
            f["tte"] = nombres[f["tte_id"]]
    return {"hilo": hilo, "tipo": tipo, "titulo": titulo, "mensajes": filas, "archivado": archivado(hilo)}


def _no_leidos_sql(filtro=""):
    # un transporte (lector «t:<id>») no cuenta los mensajes de carga de cuando la carga era de otro
    return f"""SELECT m.hilo, COUNT(*) n FROM mensajes m LEFT JOIN leidos l ON l.hilo=m.hilo AND l.lector=?
               WHERE m.id > COALESCE(l.ultimo_id, 0) AND m.autor<>?
                 AND m.hilo NOT IN (SELECT id FROM hilos WHERE archivado IS NOT NULL)
                 AND (? NOT LIKE 't:%' OR m.hilo NOT LIKE 'carga-%' OR m.tte_id = CAST(substr(?, 3) AS INTEGER)) {filtro}
               GROUP BY m.hilo"""


def no_leidos(lector, hilos=None):
    """{hilo: n} de lo que el lector no leyó (hilos=None → todos: bandeja del panel)."""
    with closing(con()) as c:
        if hilos is None:
            return {r["hilo"]: r["n"] for r in c.execute(_no_leidos_sql(), (lector, lector, lector, lector))}
        if not hilos:
            return {}
        q = ",".join("?" * len(hilos))
        return {r["hilo"]: r["n"] for r in c.execute(_no_leidos_sql(f"AND m.hilo IN ({q})"), (lector, lector, lector, lector, *hilos))}


def lista(lector, hilos=None, limite=200):
    """Hilos con mensajes (los más recientes primero), su último mensaje y los no leídos del lector."""
    nl = no_leidos(lector, hilos)
    with closing(con()) as c:
        if hilos is None:
            hs = [dict(r) for r in c.execute("SELECT * FROM hilos WHERE archivado IS NULL ORDER BY ultimo_id DESC LIMIT ?", (limite,))]
        elif hilos:
            q = ",".join("?" * len(hilos))
            hs = [dict(r) for r in c.execute(f"SELECT * FROM hilos WHERE id IN ({q}) AND archivado IS NULL ORDER BY ultimo_id DESC", hilos)]
        else:
            hs = []
        for h in hs:
            tl = _tte_lector(lector, h["id"])
            if tl is not None:                   # el último mensaje de SU parte de la charla
                u = c.execute("""SELECT id, autor_nombre, lado, texto, creado FROM mensajes WHERE hilo=? AND tte_id=?
                                 ORDER BY id DESC LIMIT 1""", (h["id"], tl)).fetchone()
                if not u:
                    h["ultimo"], h["no_leidos"], h["_vacio"] = None, 0, True
                    continue
                h["ultimo_id"], h["ultimo_en"] = u["id"], u["creado"]
            else:
                u = c.execute("SELECT autor_nombre, lado, texto, creado FROM mensajes WHERE id=?", (h["ultimo_id"],)).fetchone()
            h["ultimo"] = dict(u) if u else None
            h["no_leidos"] = nl.get(h["id"], 0)
    hs = [h for h in hs if not h.pop("_vacio", False)]
    return sorted(hs, key=lambda h: h["ultimo_id"] or 0, reverse=True)


def por_carga(lector, cargas=None):
    """{nº de carga: [total, no leídos]} de las cargas con mensajes (para marcar el 💬 del crono)."""
    nl = no_leidos(lector)
    with closing(con()) as c:
        filas = c.execute("""SELECT h.ref, COUNT(m.id) FROM hilos h JOIN mensajes m ON m.hilo=h.id WHERE h.tipo='carga' GROUP BY h.ref""").fetchall()
    out = {r[0]: [r[1], nl.get(f"carga-{r[0]}", 0)] for r in filas}
    if cargas is not None:
        out = {k: v for k, v in out.items() if k in cargas}
    return out
