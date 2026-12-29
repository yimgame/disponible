"""Registro de operaciones (2026-12-06): quién hizo qué, cuándo, con qué unidad, carga y base.

Todo lo que pone o saca disponible un transporte, las asignaciones de carga a transporte y de unidad a carga/base,
los quites, facturadas, ediciones, borrados e importaciones del crono. Lo ve el analista en Panel → Registro.
Nunca frena la operación: si no se puede anotar, sigue igual.
"""
import json
from contextlib import closing
from datetime import date, timedelta

from . import db

ESQUEMA = """
CREATE TABLE IF NOT EXISTS registro (
    id INTEGER PRIMARY KEY AUTOINCREMENT, cuando TEXT NOT NULL, quien TEXT, rol TEXT, accion TEXT NOT NULL,
    transporte_id INTEGER, transporte TEXT, patente TEXT, carga TEXT, base TEXT, detalle TEXT);
CREATE INDEX IF NOT EXISTS registro_cuando ON registro(cuando);
CREATE INDEX IF NOT EXISTS registro_patente ON registro(patente);
CREATE INDEX IF NOT EXISTS registro_carga ON registro(carga);
"""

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


def iniciar():
    with closing(db.con()) as c, c:
        c.executescript(ESQUEMA)
        if "carga_foto" not in {r["name"] for r in c.execute("PRAGMA table_info(registro)")}:
            c.execute("ALTER TABLE registro ADD COLUMN carga_foto TEXT")   # la fila del crono en ese momento (JSON)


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
    for intento in (1, 2):
        try:
            with closing(db.con()) as c, c:
                c.execute("""INSERT INTO registro (cuando, quien, rol, accion, transporte_id, transporte, patente, carga, base, detalle, carga_foto)
                             VALUES (?,?,?,?,?,?,?,?,?,?,?)""", fila)
            return
        except Exception as e:                   # noqa: BLE001 — el registro nunca frena la operación
            if intento == 1 and ("no such table" in str(e) or "carga_foto" in str(e)):
                iniciar()
                continue
            print(f"[registro] no se pudo anotar {accion}: {e}", flush=True)
            return


def listar(desde=None, hasta=None, transporte_id=None, accion="", texto="", limite=2000):
    hoy = date.fromisoformat(db.hoy())
    d0 = desde or (hoy - timedelta(days=6)).isoformat()
    d1 = hasta or hoy.isoformat()
    q, a = "SELECT * FROM registro WHERE substr(cuando, 1, 10) BETWEEN ? AND ?", [d0, d1]
    if transporte_id:
        q += " AND transporte_id=?"; a.append(transporte_id)
    if accion:
        q += " AND accion=?"; a.append(accion)
    if texto:
        t = f"%{texto.strip().upper()}%"
        q += " AND (upper(patente) LIKE ? OR upper(carga) LIKE ? OR upper(base) LIKE ? OR upper(quien) LIKE ? OR upper(detalle) LIKE ?)"
        a += [t] * 5
    q += " ORDER BY cuando DESC, id DESC LIMIT ?"
    a.append(limite)
    with closing(db.con()) as c:
        filas = [dict(r) for r in c.execute(q, a)]
    for f in filas:
        f["detalle"] = json.loads(f["detalle"]) if f.get("detalle") else {}
        f["carga_foto"] = json.loads(f["carga_foto"]) if f.get("carga_foto") else None
        f["accion_txt"] = ACCIONES.get(f["accion"], f["accion"])
        f["rol_txt"] = ROLES.get(f["rol"], f["rol"] or "")
    return {"desde": d0, "hasta": d1, "filas": filas}
