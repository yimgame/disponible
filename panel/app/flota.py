"""Flota de los transportes (del maestro de unidades = ABM de OTM). Los documentos NO salen del ABM: van en vivo por GCG.

Clases por capacidad nominal del tipo de equipo («CAMION_SEC_28_PL_27_TN» = 28 pallets; si el tipo no la dice, los
pallets de la unidad): chicas 8 a 18 (chasis, balancín), semis 19 a 35 (26/28/30), bitrenes 36 o más (cada caja es
una patente). Tractores no cargan: no cuentan. Acoplados, porta contenedores y camionetas van a «otras»."""
import re
from contextlib import closing

from . import db

CLASES = (("chica", 8, 18), ("semi", 19, 35), ("bitren", 36, 99))

def clase(tipo_equipo, pallets):
    te = (tipo_equipo or "").upper()
    if te.startswith("TRACTOR"):
        return None
    m = re.search(r"_(\d+)_PL", te)
    n = int(m.group(1)) if m else (0 if "ACOPLADO" in te or "PORTA" in te else (pallets or 0))
    return next((c for c, a, b in CLASES if a <= n <= b), "otra")


def resumen():
    """Por transporte activo (con nº de proveedor): unidades del maestro por clase y tipo (refri/seco).
    Cuenta las no bloqueadas; las bloqueadas van aparte."""
    with closing(db.con()) as c:
        ttes = [dict(r) for r in c.execute("""SELECT id, nombre, nro_proveedor FROM transportes
                                              WHERE activo=1 AND nro_proveedor IS NOT NULL AND nro_proveedor<>''
                                              AND COALESCE(tipo,'transporte')<>'custodia' ORDER BY nombre""")]
        unis = [dict(r) for r in c.execute("SELECT nro_proveedor, tipo, tipo_equipo, pallets, bloqueado FROM unidades")]
    por_prov = {}
    for u in unis:
        por_prov.setdefault(u["nro_proveedor"], []).append(u)
    filas = []
    for t in ttes:
        f = {"transporte": t["nombre"], "id": t["id"], "bloqueadas": 0, "total": 0, "tractores": 0}
        for c_, _, _ in CLASES:
            f[c_ + "_refri"] = f[c_ + "_seco"] = 0
        f["otra"] = 0
        for u in por_prov.get(t["nro_proveedor"], []):
            k = clase(u["tipo_equipo"], u["pallets"])
            if k is None:
                f["tractores"] += 1
                continue
            if u["bloqueado"]:
                f["bloqueadas"] += 1
                continue
            f["total"] += 1
            if k == "otra":
                f["otra"] += 1
            else:
                f[f"{k}_{'refri' if u['tipo'] == 'refri' else 'seco'}"] += 1
        filas.append(f)
    return {"ok": True, "filas": filas, "clases": [{"clase": c_, "desde": a, "hasta": b} for c_, a, b in CLASES]}
