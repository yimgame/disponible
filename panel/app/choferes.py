"""Choferes de cada transporte (2026-12-07): la lista se arma sola con los DNI que el coordinador va informando en el
disponible (ya controlados con GCG: si el chofer no era suyo, no se pudo informar). El coordinador le agrega el celular
para mandarle la carga por WhatsApp. Cada chofer muestra su semáforo de GCG, lo que debe y si está bloqueado.
"""
import re
from contextlib import closing

from . import db, logica, registro

ESQUEMA = """
CREATE TABLE IF NOT EXISTS choferes_transporte (
    transporte_id INTEGER NOT NULL, dni TEXT NOT NULL, nombre TEXT, celular TEXT, actualizado TEXT,
    PRIMARY KEY (transporte_id, dni));
"""


def iniciar():
    with closing(db.con()) as c, c:
        c.executescript(ESQUEMA)


def _guardados(transporte_id):
    try:
        with closing(db.con()) as c:
            return {r["dni"]: dict(r) for r in c.execute("SELECT * FROM choferes_transporte WHERE transporte_id=?", (transporte_id,))}
    except Exception as e:                       # noqa: BLE001 — base vieja sin la tabla
        if "no such table" in str(e):
            iniciar()
            return {}
        raise


def _usados(transporte_id):
    """DNI que el transporte informó en el disponible: {dni: {nombre, ultima, veces}} (el más reciente primero)."""
    out = {}
    with closing(db.con()) as c:
        for r in c.execute("""SELECT chofer_dni, chofer_nombre, fecha FROM movimientos
                              WHERE transporte_id=? AND accion='agrega' AND chofer_dni IS NOT NULL AND chofer_dni<>''
                              ORDER BY fecha DESC, id DESC""", (transporte_id,)):
            x = out.setdefault(r["chofer_dni"], {"nombre": r["chofer_nombre"] or "", "ultima": r["fecha"], "veces": 0})
            x["veces"] += 1
            if not x["nombre"] and r["chofer_nombre"]:
                x["nombre"] = r["chofer_nombre"]
    return out


def celulares(transporte_id):
    return {d: g["celular"] for d, g in _guardados(transporte_id).items() if g.get("celular")}


def nombres(transporte_id):
    """Nombre de cada chofer (el que guardó el coordinador, el de GCG o el del disponible) para completar el crono."""
    out = {d: u["nombre"] for d, u in _usados(transporte_id).items() if u["nombre"]}
    out.update({d: g["nombre"] for d, g in _guardados(transporte_id).items() if g.get("nombre")})
    return out


def listar(t, con_gcg=True):
    usados, guardados = _usados(t["id"]), _guardados(t["id"])
    salida = []
    for dni, u in usados.items():
        g = guardados.get(dni, {})
        x = {"dni": dni, "nombre": g.get("nombre") or u["nombre"], "celular": g.get("celular") or "",
             "ultima": u["ultima"], "veces": u["veces"]}
        if con_gcg:
            dch = logica.dueno_chofer(dni, t, True)
            if dch and dch["nivel"] == "bloqueo":             # dejó de ser suyo en GCG: no se muestra nada de él
                continue
            det = logica.detalle_gcg([], dni).get("chofer") or {}
            ic = logica.info_chofer(dni)
            bloq = [b["motivo"] or "sin motivo" for b in ic["bloqueos"]]
            x.update(gcg=det, bloqueos=bloq, bloqueado=bool(bloq) or det.get("color") == "rojo")
            if not x["nombre"]:
                x["nombre"] = det.get("nombre") or (ic["gcg"] or {}).get("nombre") or ""   # GCG en vivo o el exporte
                if x["nombre"]:                                       # queda guardado para el crono y la próxima
                    with closing(db.con()) as c, c:
                        c.execute("""INSERT INTO choferes_transporte (transporte_id, dni, nombre, actualizado) VALUES (?,?,?,?)
                                     ON CONFLICT(transporte_id, dni) DO UPDATE SET nombre=COALESCE(choferes_transporte.nombre, excluded.nombre)""",
                                  (t["id"], dni, x["nombre"][:80], db.ahora_iso()))
        salida.append(x)
    return salida


def norm_celular(v):
    d = re.sub(r"\D", "", str(v or ""))
    if d and not 8 <= len(d) <= 15:
        raise logica.Error("Revisá el celular: código de área + número, sin 0 ni 15 (ej. 1123456789).")
    return d


def guardar(t, dni, celular="", nombre=None):
    dni = logica.norm_dni(dni)
    if not dni or dni not in _usados(t["id"]):
        raise logica.Error("Ese chofer no está en tu lista: aparece cuando lo informás en el disponible.")
    cel = norm_celular(celular)
    nom = (str(nombre).strip()[:80] or None) if nombre is not None else None
    antes = _guardados(t["id"]).get(dni, {})                  # (crea la tabla si falta)
    with closing(db.con()) as c, c:
        c.execute("""INSERT INTO choferes_transporte (transporte_id, dni, nombre, celular, actualizado) VALUES (?,?,?,?,?)
                     ON CONFLICT(transporte_id, dni) DO UPDATE SET celular=excluded.celular,
                     nombre=COALESCE(excluded.nombre, choferes_transporte.nombre), actualizado=excluded.actualizado""",
                  (t["id"], dni, nom, cel or None, db.ahora_iso()))
    if (antes.get("celular") or "") != cel or (nom and nom != antes.get("nombre")):
        cambios = {}
        if (antes.get("celular") or "") != cel:
            cambios["celular"] = {"antes": antes.get("celular") or "", "ahora": cel}
        if nom and nom != antes.get("nombre"):
            cambios["nombre"] = {"antes": antes.get("nombre") or "", "ahora": nom}
        registro.anotar("edito_chofer", f"Coordinador {t['nombre']}", "transporte", t, patente=f"chofer DNI {dni}", cambios=cambios)
    return {"dni": dni, "celular": cel}
