"""Flota de los transportes (del maestro de unidades = ABM de OTM) y documentos de la unidad.

Clases por capacidad nominal del tipo de equipo («CAMION_SEC_28_PL_27_TN» = 28 pallets; si el tipo no la dice, los
pallets de la unidad): chicas 8 a 18 (chasis, balancín), semis 19 a 35 (26/28/30), bitrenes 36 o más (cada caja es
una patente). Tractores no cargan: no cuentan. Acoplados, porta contenedores y camionetas van a «otras»."""
import datetime as dt
import re
from contextlib import closing

from . import db

CLASES = (("chica", 8, 18), ("semi", 19, 35), ("bitren", 36, 99))

# Códigos de documento del ABM de OTM (campo «Documento vencido»: «011|270627-012|120127-…» = código|vencimiento ddmmaa).
# nota: «critico» = lo controla la carga; el resto es informativo.
DOCS = {
    1: ("Licencia de conducir", "critico"), 2: ("Form. 931 y rec. de pago", "critico"),
    3: ("Constancia de remuneración", "critico"), 4: ("LiNTI - Lic. nac. tpte. inter.", "Deprecado (Decreto 196/2025)"),
    5: ("Libreta sanitaria", ""), 6: ("Libre deuda sindical", ""), 7: ("Pago Sindicato Camionero", "critico"),
    8: ("Libre deuda obra social", ""), 9: ("Planilla de kilometraje", "critico"),
    10: ("Ticket dpto. bancario haberes", "critico"), 11: ("Inspección técnica vehicular (VTV/RTO)", "critico"),
    12: ("Póliza de seguro automotor", "critico"), 14: ("R.U.T.A. - Reg. único tte. aut.", "Deprecado (Decreto 196/2025)"),
    15: ("Seguimiento satelital", ""), 16: ("Formulario alta y medidas", "Bloqueado por medidas"),
    17: ("SENASA", "Crítico si carga pescadería"), 18: ("SEDRONAR", ""),
    20: ("Sustancias alimenticias", "Crítico: lo pide el abasto"), 21: ("Título del automotor", ""),
    22: ("Cuota de seguro automotor", "critico"), 23: ("Tarjeta verde", ""), 24: ("Dec. jurada de titularidad dominial", ""),
    25: ("Doc. legal impositiva tpte.", ""), 40: ("Certificado cobertura ART", "critico"),
    41: ("Pago Federación Camioneros", "critico"), 42: ("Póliza accid. personales", "critico"),
    43: ("Alta temprana AFIP", ""), 45: ("Cuota accid. personales", "critico"), 46: ("Pago a subcontratista", "critico"),
    47: ("Curso CNRT", ""), 48: ("Aguinaldo", "critico"), 49: ("Curso CAP 1 seg. tpte. cargas", ""),
    50: ("Permiso internac. Uruguay", ""), 60: ("Permiso internac. Brasil", ""), 70: ("Permiso internac. Paraguay", ""),
    80: ("Permiso internac. Bolivia", ""), 90: ("Permiso internac. Chile", ""),
    91: ("Curso CAP 2 Accidente cero", ""), 92: ("Curso CAP 3 prev. acc. viales", ""), 97: ("Carta adhesión", ""),
    98: ("Carta oferta", ""), 99: ("Activo / inactivo", "Crítico: impide asignar por sistema"),
}


def clase(tipo_equipo, pallets):
    te = (tipo_equipo or "").upper()
    if te.startswith("TRACTOR"):
        return None
    m = re.search(r"_(\d+)_PL", te)
    n = int(m.group(1)) if m else (0 if "ACOPLADO" in te or "PORTA" in te else (pallets or 0))
    return next((c for c, a, b in CLASES if a <= n <= b), "otra")


def documentos(texto, hoy=None):
    """«011|270627-012|120127» → [{cod, nombre, nota, critico, vence (iso o ''), vencido}], vencidos primero.
    31/12/99, 31/12/29 y 01/01/01 son «sin vencimiento» (fechas de relleno del ABM)."""
    hoy = hoy or dt.date.today()
    out = []
    for cod, f in re.findall(r"(\d{1,3})\|(\d{6})", texto or ""):
        n = int(cod)
        nombre, nota = DOCS.get(n, (f"Documento {n}", ""))
        try:
            d = dt.datetime.strptime(f, "%d%m%y").date()
        except ValueError:
            d = None
        if d and (f in ("311299", "311229", "010101") or d.year >= 2090):
            d = None
        out.append({"cod": f"{n:03d}", "nombre": nombre, "critico": nota.lower().startswith(("crit", "crít")),
                    "nota": "" if nota == "critico" else nota,
                    "vence": d.isoformat() if d else "", "vencido": bool(d and d < hoy)})
    out.sort(key=lambda x: (not x["vencido"], not x["critico"], x["vence"] or "9999", x["cod"]))
    return out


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
