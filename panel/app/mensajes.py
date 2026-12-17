"""Mensajes (2026-12-17): chat entre el panel (analistas, JRT, admin) y los coordinadores de los transportes.

Base APARTE (/data/mensajes.db, MENSAJES_DB): así la del disponible no crece con la charla.
Hilos (id de texto):
- "carga-<nº>"  : por carga del crono (la ven el panel y el transporte que tiene esa carga, en el crono o el histórico).
- "tte-<id>"    : general de un transporte con sus analistas.
- "equipo"      : interno del panel (los transportes no lo ven).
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
    id TEXT PRIMARY KEY, tipo TEXT NOT NULL, ref TEXT, titulo TEXT, creado TEXT NOT NULL, ultimo_id INTEGER, ultimo_en TEXT);
CREATE TABLE IF NOT EXISTS mensajes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, hilo TEXT NOT NULL, autor TEXT NOT NULL, autor_nombre TEXT, lado TEXT NOT NULL,
    texto TEXT NOT NULL, creado TEXT NOT NULL);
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
    with closing(con()) as c, c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(ESQUEMA)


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


def _cargas_de(transporte_id):
    with closing(db.con()) as c:
        return {r[0] for r in c.execute("SELECT carga FROM crono WHERE transporte_id=? UNION SELECT carga FROM crono_historico WHERE transporte_id=?",
                                        (transporte_id, transporte_id))}


def _transporte(tid):
    with closing(db.con()) as c:
        r = c.execute("SELECT id, nombre FROM transportes WHERE id=?", (tid,)).fetchone()
    return dict(r) if r else None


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
    ahora = db.ahora_iso()
    with closing(con()) as c, c:
        desde = (db.ahora() - timedelta(seconds=60)).isoformat(timespec="seconds")
        if c.execute("SELECT COUNT(*) FROM mensajes WHERE autor=? AND creado > ?", (autor, desde)).fetchone()[0] >= POR_MINUTO:
            raise Error("Mandaste muchos mensajes seguidos: esperá un minuto.")
        mid = c.execute("INSERT INTO mensajes (hilo, autor, autor_nombre, lado, texto, creado) VALUES (?,?,?,?,?,?)",
                        (hilo, autor, (autor_nombre or "")[:80], lado, texto, ahora)).lastrowid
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
    with closing(con()) as c, c:
        if desde:
            filas = [dict(r) for r in c.execute("SELECT * FROM mensajes WHERE hilo=? AND id>? ORDER BY id", (hilo, desde))]
        else:
            filas = [dict(r) for r in c.execute("SELECT * FROM mensajes WHERE hilo=? ORDER BY id DESC LIMIT 300", (hilo,))][::-1]
        if marcar and filas:
            _marcar(c, hilo, lector, filas[-1]["id"])
    for f in filas:
        f["mio"] = f["autor"] == lector
    return {"hilo": hilo, "tipo": tipo, "titulo": titulo, "mensajes": filas}


def _no_leidos_sql(filtro=""):
    return f"""SELECT m.hilo, COUNT(*) n FROM mensajes m LEFT JOIN leidos l ON l.hilo=m.hilo AND l.lector=?
               WHERE m.id > COALESCE(l.ultimo_id, 0) AND m.autor<>? {filtro} GROUP BY m.hilo"""


def no_leidos(lector, hilos=None):
    """{hilo: n} de lo que el lector no leyó (hilos=None → todos: bandeja del panel)."""
    with closing(con()) as c:
        if hilos is None:
            return {r["hilo"]: r["n"] for r in c.execute(_no_leidos_sql(), (lector, lector))}
        if not hilos:
            return {}
        q = ",".join("?" * len(hilos))
        return {r["hilo"]: r["n"] for r in c.execute(_no_leidos_sql(f"AND m.hilo IN ({q})"), (lector, lector, *hilos))}


def lista(lector, hilos=None, limite=200):
    """Hilos con mensajes (los más recientes primero), su último mensaje y los no leídos del lector."""
    nl = no_leidos(lector, hilos)
    with closing(con()) as c:
        if hilos is None:
            hs = [dict(r) for r in c.execute("SELECT * FROM hilos ORDER BY ultimo_id DESC LIMIT ?", (limite,))]
        elif hilos:
            q = ",".join("?" * len(hilos))
            hs = [dict(r) for r in c.execute(f"SELECT * FROM hilos WHERE id IN ({q}) ORDER BY ultimo_id DESC", hilos)]
        else:
            hs = []
        for h in hs:
            u = c.execute("SELECT autor_nombre, lado, texto, creado FROM mensajes WHERE id=?", (h["ultimo_id"],)).fetchone()
            h["ultimo"] = dict(u) if u else None
            h["no_leidos"] = nl.get(h["id"], 0)
    return hs


def por_carga(lector, cargas=None):
    """{nº de carga: [total, no leídos]} de las cargas con mensajes (para marcar el 💬 del crono)."""
    nl = no_leidos(lector)
    with closing(con()) as c:
        filas = c.execute("""SELECT h.ref, COUNT(m.id) FROM hilos h JOIN mensajes m ON m.hilo=h.id WHERE h.tipo='carga' GROUP BY h.ref""").fetchall()
    out = {r[0]: [r[1], nl.get(f"carga-{r[0]}", 0)] for r in filas}
    if cargas is not None:
        out = {k: v for k, v in out.items() if k in cargas}
    return out
