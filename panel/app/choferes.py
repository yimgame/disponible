"""Choferes de cada transporte (2026-12-07): la lista se arma sola con los DNI que el coordinador va informando en el
disponible (ya controlados con GCG: si el chofer no era suyo, no se pudo informar). El coordinador le agrega el celular
para mandarle la carga por WhatsApp. Cada chofer muestra su semáforo de GCG, lo que debe y si está bloqueado.
"""
import re
import unicodedata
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


def para_elegir(transporte_id, recientes):
    """Los sugeridos al informar una unidad: primero los que usó hace poco, después el resto de su lista por nombre."""
    g, u = _guardados(transporte_id), _usados(transporte_id)
    nombre = lambda d, n="": g.get(d, {}).get("nombre") or n or u.get(d, {}).get("nombre") or ""      # noqa: E731
    out = {r["dni"]: nombre(r["dni"], r["nombre"]) for r in recientes}
    for d in sorted({*g, *u} - set(out), key=lambda d: _orden(nombre(d))):
        out[d] = nombre(d)
    return [{"dni": d, "nombre": n} for d, n in out.items()]


def _orden(nombre):
    """Alfabético sin que pesen la coma ni las tildes; los sin nombre, al final."""
    return re.sub(r"[^a-z ]", "", unicodedata.normalize("NFD", nombre or "").lower()) or "~"


def leer_linea(linea):
    """Una fila pegada de un Excel o escrita a mano, con las columnas en cualquier orden → (dni, nombre, celular) o None."""
    dni, cel, nombre = "", "", []
    for celda in re.split(r"[\t;|]", linea):
        celda = celda.strip()
        numeros = [celda] if re.fullmatch(r"\+?[\d\s.()/-]+", celda) else re.findall(r"\+?\d[\d.-]*\d", celda)
        for n in numeros:
            d = re.sub(r"\D", "", re.sub(r"\.0$", "", n))
            if len(d) == 11 and d[:2] in ("20", "23", "24", "27") and not dni:      # CUIL
                dni = d[2:10].lstrip("0")
            elif 6 <= len(d) <= 9 and not dni:
                dni = d.lstrip("0")
            elif 10 <= len(d) <= 15 and not cel:
                cel = d
        texto = " ".join(re.sub(r"[^A-Za-zÀ-ÿ' ,.-]+", " ", celda).split()).strip(" ,.-")
        if len(texto) > 2 and texto.lower() not in ("dni", "cuil", "cel", "tel"):
            nombre.append(texto)
    return (dni, " ".join(nombre)[:80].upper(), cel) if dni and nombre else None


def agregar(t, texto):
    """El transporte pega su lista. Solo guarda DNI, nombre y celular: si el chofer es suyo y está en regla se controla al usarlo, como siempre."""
    lineas = [x for x in str(texto or "").splitlines() if x.strip()]
    if len(lineas) > 1000:
        raise logica.Error("Pegá hasta 1000 choferes por vez.")
    leidos, mal = {}, []
    for i, x in enumerate(lineas):
        r = leer_linea(x)
        if r:
            leidos[r[0]] = r
        elif i or re.search(r"\d{6}", re.sub(r"[.\s-]", "", x)) or not re.search(r"(?i)dni|nombre|chofer|documento", x):      # la fila de títulos no es un error
            mal.append(" ".join(x.split())[:60])
    if not leidos:
        raise logica.Error("No encontré ningún chofer: cada renglón lleva el DNI y el nombre (el celular es opcional).")
    hay = _guardados(t["id"])
    nuevos = [d for d in leidos if d not in hay]
    with closing(db.con()) as c, c:
        c.executemany("""INSERT INTO choferes_transporte (transporte_id, dni, nombre, celular, actualizado) VALUES (?,?,?,?,?)
                         ON CONFLICT(transporte_id, dni) DO UPDATE SET nombre=excluded.nombre, celular=COALESCE(excluded.celular, choferes_transporte.celular),
                         actualizado=excluded.actualizado""", [(t["id"], d, n, cel or None, db.ahora_iso()) for d, n, cel in leidos.values()])
    registro.anotar("cargo_choferes", f"Coordinador {t['nombre']}", "transporte", t, nuevos=len(nuevos), en_lista=len(leidos))
    return {"nuevos": len(nuevos), "actualizados": len(leidos) - len(nuevos), "no_leidos": mal[:20], "mal": len(mal)}


def sacar(t, dni):
    """Solo los que cargó y nunca usó: los demás son parte del historial."""
    dni = logica.norm_dni(dni)
    if dni in _usados(t["id"]):
        raise logica.Error("Ese chofer ya se usó en el disponible: queda en la lista.")
    with closing(db.con()) as c, c:
        c.execute("DELETE FROM choferes_transporte WHERE transporte_id=? AND dni=?", (t["id"], dni))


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
    # los que cargó en su lista y todavía no usó: sin consultar GCG uno por uno (se controla al informarlos)
    salida += sorted(({"dni": d, "nombre": g.get("nombre") or "", "celular": g.get("celular") or "", "ultima": None, "veces": 0, "gcg": {}, "bloqueos": [], "bloqueado": False}
                      for d, g in guardados.items() if d not in usados), key=lambda x: _orden(x["nombre"]))
    return salida


def norm_celular(v):
    d = re.sub(r"\D", "", str(v or ""))
    if d and not 8 <= len(d) <= 15:
        raise logica.Error("Revisá el celular: código de área + número, sin 0 ni 15 (ej. 1123456789).")
    return d


def guardar(t, dni, celular="", nombre=None):
    dni = logica.norm_dni(dni)
    if not dni or (dni not in _usados(t["id"]) and dni not in _guardados(t["id"])):
        raise logica.Error("Ese chofer no está en tu lista: agregalo arriba.")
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
