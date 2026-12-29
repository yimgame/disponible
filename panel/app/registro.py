"""Registro de operaciones (2026-12-06): quién hizo qué, cuándo, con qué unidad, carga y base.

Todo lo que pone o saca disponible un transporte, las asignaciones de carga a transporte y de unidad a carga/base,
los quites, facturadas, ediciones, borrados e importaciones del crono. Lo ve el analista en Panel → Registro.
Nunca frena la operación: si no se puede anotar, sigue igual.
"""
import json
import re
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

from . import db

ESQUEMA = """
CREATE TABLE IF NOT EXISTS registro (
    id INTEGER PRIMARY KEY AUTOINCREMENT, cuando TEXT NOT NULL, quien TEXT, rol TEXT, accion TEXT NOT NULL,
    transporte_id INTEGER, transporte TEXT, patente TEXT, carga TEXT, base TEXT, detalle TEXT,
    carga_foto TEXT);                            -- la fila del crono en ese momento (JSON)
CREATE INDEX IF NOT EXISTS registro_cuando ON registro(cuando);
CREATE INDEX IF NOT EXISTS registro_patente ON registro(patente);
CREATE INDEX IF NOT EXISTS registro_carga ON registro(carga);
"""

CAMPOS = ("cuando", "quien", "rol", "accion", "transporte_id", "transporte", "patente", "carga", "base", "detalle", "carga_foto")

ACCIONES = {
    "puso_disponible": "Puso disponible", "saco_disponible": "Sacó del disponible",
    "rechazo_no_corresponde": "Intentó cargar una unidad/chofer que no es suyo",
    "asigno_carga_transporte": "Asignó la carga a un transporte", "cargo_choferes": "Cargó su lista de choferes", "quito_carga_transporte": "Sacó la carga del transporte", "rechazo_carga_transporte": "Rechazó la carga (transporte)",
    "asigno_unidad": "Asignó unidad (base / carga)", "quito_unidad": "Liberó / quitó la unidad (vuelve al disponible)",
    "reasigno_unidad": "Reasignó la carga a otra unidad", "edito_chofer": "Editó datos del chofer (celular)",
    "reconsulto_gcg": "Volvió a consultar GCG", "solicito_desbloqueo": "Solicitó el desbloqueo",
    "aprobo_desbloqueo": "Aprobó el desbloqueo (JRT)", "rechazo_desbloqueo": "Rechazó el desbloqueo (JRT)",
    "mando_mail_transporte": "Mandó el crono por mail al transporte", "cambio_suplente": "Cambió quién lo cubre en vacaciones", "confirmo_movil_custodia": "La empresa de custodia confirmó el móvil", "rechazo_custodia": "La empresa de custodia no puede cubrir la carga", "cambio_fecha_carga": "Cambió la fecha de carga (Factura hoy)", "reprogramo_carga": "Reprogramó la carga (turno / programación)", "cuit_mezclado": "CUIT mezclados (GCG con otro CUIT del transporte)", "cuit_alineado": "Marcó alineado un desvío de CUIT", "objetivo_bultos": "Cargó el objetivo de bultos del día", "en_planta": "Marcó la unidad en planta", "salio_de_planta": "Desmarcó «en planta»", "reasigno_liberacion": "Pasó una liberación a otro JRT", "edito_usuario": "Editó un usuario", "pidio_recupero_clave": "Pidió recuperar la contraseña (mail)", "recupero_clave": "Eligió contraseña nueva con el link del mail", "activo_2fa": "Activó la verificación en dos pasos", "quito_2fa": "Quitó la verificación en dos pasos", "uso_codigo_emergencia": "Entró con un código de emergencia (2FA)", "2fa_obligatoria": "Cambió si la verificación en dos pasos es obligatoria", "entro_2fa": "Entró con verificación en dos pasos", "borro_usuario": "Borró un usuario", "incidencia": "Informó una incidencia de la carga", "importo_custodias": "Cargó custodias del exporte de JD",
    "publico_difusion": "Publicó una difusión a los transportes", "cerro_difusion": "Cerró una difusión", "reabrio_difusion": "Reabrió una difusión",
    "respondio_difusion": "Respondió una difusión (tengo unidad)", "puso_unidad_difusion": "Puso una unidad en una difusión (extra a la cuota)", "retiro_respuesta_difusion": "Retiró su respuesta a una difusión",
    "envio_historico": "Mandó cargas al Histórico", "volvio_del_historico": "Volvió una carga del Histórico al crono",
    "asigno_custodia": "Asignó empresa de custodia", "mando_mail_custodia": "Mandó cargas a la empresa de custodia", "importo_bloqueados": "Actualizó la lista de bloqueados", "agrego_bloqueo": "Agregó un bloqueo manual", "quito_bloqueo": "Quitó un bloqueo manual",
    "facturada": "Marcó facturada", "no_facturada": "Quitó facturada", "edito_carga": "Editó la carga",
    "borro_carga": "Borró la carga", "importo_crono": "Cargó / actualizó el crono",
}
ROLES = {"analista": "Analista", "jrt": "JRT", "admin": "Administrador", "transporte": "Coordinador del transporte", "agente": "Agente (API)", "sistema": "Sistema"}


def _archivo(anio):
    return Path(db.DB).parent / f"registro-{anio}.db"


def anios():
    """Los años que tienen archivo, del más nuevo al más viejo."""
    return sorted((int(m[1]) for f in Path(db.DB).parent.glob("registro-*.db") if (m := re.fullmatch(r"registro-(\d{4})\.db", f.name))), reverse=True)


def con(anio=None):
    """Una base por año (registro-2026.db…): el crono no carga con el historial y un año cerrado se respalda una sola vez."""
    anio = anio or int(db.hoy()[:4])
    nuevo = not _archivo(anio).exists()
    c = sqlite3.connect(_archivo(anio), timeout=15)
    c.row_factory = sqlite3.Row
    if nuevo:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(ESQUEMA)
    return c


def iniciar():
    with closing(con()):
        pass
    _separar()


def _separar():
    """Hasta el 29/12/2026 el registro era una tabla de la base principal: se pasa a los archivos por año. Se puede cortar y volver a correr."""
    with closing(db.con()) as c:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='registro'").fetchone():
            return
        tiene = {r["name"] for r in c.execute("PRAGMA table_info(registro)")}
        cols = [k for k in ("id", *CAMPOS) if k in tiene]
        filas = [tuple(r) for r in c.execute(f"SELECT {', '.join(cols)} FROM registro")]
    por = {}
    for f in filas:
        por.setdefault(int(f[cols.index("cuando")][:4]), []).append(f)
    for anio, fs in por.items():
        with closing(con(anio)) as r:
            clave = lambda: {(x[0], x[1], x[2]) for x in r.execute("SELECT id, cuando, accion FROM registro")}      # noqa: E731
            de = lambda f: (f[0], f[cols.index("cuando")], f[cols.index("accion")])      # noqa: E731
            with r:
                r.executemany(f"INSERT OR IGNORE INTO registro ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", fs)
                hay = clave()
                faltan = [f[1:] for f in fs if de(f) not in hay]            # ese número ya lo usó otra operación: entra con uno nuevo
                r.executemany(f"INSERT INTO registro ({', '.join(cols[1:])}) VALUES ({', '.join('?' * (len(cols) - 1))})", faltan)
            if len(clave()) < len(fs):
                print(f"[registro] {anio}: no se copió completo; queda donde estaba", flush=True)
                return
    with closing(db.con()) as c:
        with c:
            c.execute("DROP TABLE registro")
        c.execute("VACUUM")
    print(f"[registro] {len(filas)} operaciones pasadas a {', '.join(_archivo(a).name for a in sorted(por)) or 'su archivo'}", flush=True)


def _foto_carga(carga, base):
    """La fila del crono de esa carga tal como estaba al momento de la operación (si existe)."""
    if not carga:
        return None
    try:
        from .crono import COLUMNAS               # import local: crono importa este módulo
        with closing(db.con()) as c:
            q, a = "SELECT * FROM crono WHERE carga=?", [str(carga).strip()]
            if base:
                q += " AND base=? COLLATE NOCASE"; a.append(base)
            r = c.execute(q + " ORDER BY id DESC LIMIT 1", a).fetchone()
        if not r:
            return None
        r = dict(r)
        foto = {"base": r.get("base")} | {campo: r.get(campo) for campo, _, _ in COLUMNAS}
        foto["_facturada"] = r.get("facturada")
        return json.dumps({k: v for k, v in foto.items() if v not in (None, "")}, ensure_ascii=False)
    except Exception:                            # noqa: BLE001 — sin crono (o base vieja): sin foto
        return None


def anotar(accion, quien, rol="analista", transporte=None, patente=None, carga=None, base=None, **detalle):
    """transporte: dict del transporte, o (id, nombre)."""
    tid, tnom = (transporte.get("id"), transporte.get("nombre")) if isinstance(transporte, dict) else (transporte or (None, None))
    fila = (db.ahora_iso(), quien, rol, accion, tid, tnom, patente, carga, base,
            json.dumps({k: v for k, v in detalle.items() if v not in (None, "")}, ensure_ascii=False) if detalle else None,
            _foto_carga(carga, base))
    try:
        with closing(con(int(fila[0][:4]))) as c, c:
            c.execute(f"INSERT INTO registro ({', '.join(CAMPOS)}) VALUES ({', '.join('?' * len(CAMPOS))})", fila)
    except Exception as e:                       # noqa: BLE001 — el registro nunca frena la operación
        print(f"[registro] no se pudo anotar {accion}: {e}", flush=True)


def listar(desde=None, hasta=None, transporte_id=None, accion="", texto="", limite=2000):
    hoy = date.fromisoformat(db.hoy())
    d0 = desde or (hoy - timedelta(days=6)).isoformat()
    d1 = hasta or hoy.isoformat()
    if d1 < d0:
        d0, d1 = d1, d0
    q, a = "FROM registro WHERE cuando >= ? AND cuando < ?", [d0, (date.fromisoformat(d1) + timedelta(days=1)).isoformat()]      # así usa el índice de fecha
    if transporte_id:
        q += " AND transporte_id=?"; a.append(transporte_id)
    if accion:
        q += " AND accion=?"; a.append(accion)
    if texto:
        t = f"%{texto.strip().upper()}%"
        q += " AND (upper(patente) LIKE ? OR upper(carga) LIKE ? OR upper(base) LIKE ? OR upper(quien) LIKE ? OR upper(detalle) LIKE ?)"
        a += [t] * 5
    filas, total = [], 0
    for anio in anios():                         # del más nuevo al más viejo, solo los años del rango
        if int(d0[:4]) <= anio <= int(d1[:4]):
            with closing(con(anio)) as c:
                total += c.execute("SELECT COUNT(*) " + q, a).fetchone()[0]
                if len(filas) < limite:
                    filas += [{**dict(r), "id": f"{anio}-{r['id']}"} for r in c.execute("SELECT * " + q + " ORDER BY cuando DESC, id DESC LIMIT ?", [*a, limite - len(filas)])]
    for f in filas:
        f["detalle"] = json.loads(f["detalle"]) if f.get("detalle") else {}
        f["carga_foto"] = json.loads(f["carga_foto"]) if f.get("carga_foto") else None
        f["accion_txt"] = ACCIONES.get(f["accion"], f["accion"])
        f["rol_txt"] = ROLES.get(f["rol"], f["rol"] or "")
    return {"desde": d0, "hasta": d1, "filas": filas, "total": total}
