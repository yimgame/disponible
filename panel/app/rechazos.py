"""Análisis de las cargas que rechazaron los transportes (2026-12-29): quién, qué clientes y localidades, con qué motivo y si se pudieron reubicar.
El período es el de la fecha en que se rechazó. El % compara contra las cargas subidas al crono en ese mismo período."""
import re
from contextlib import closing

from . import crono, db


def paradas(cliente):
    """«1°: 1154037 - GLOBALPIN S.R.L. - BUENOS AIRES - 2°: …» → [(nombre, localidad)]. Un texto sin ese formato es un solo cliente."""
    t = " ".join(str(cliente or "").split())
    if not re.search(r"\d+\s*[°º]\s*:", t):
        return [(t, "")] if t else []
    out = []
    for p in re.split(r"\d+\s*[°º]\s*:", t):
        x = [y.strip(" -") for y in p.strip(" -").split(" - ")]
        if len(x) >= 2 and x[1]:
            out.append((x[1].upper(), " - ".join(x[2:]).upper()))
        elif x[0]:
            out.append((x[0].upper(), ""))
    return out


def _motivo(m):
    """El motivo de la lista; lo que se escribió después de « — » es el detalle."""
    b = (m or "").split(" — ")[0].strip()
    return b if b in crono.MOTIVOS_RECHAZO else "Otro"


def analisis(desde, hasta, transporte_id=None, base=None):
    with closing(db.con()) as c:
        filas = [dict(r) for r in c.execute("SELECT * FROM crono_rechazos WHERE substr(creado, 1, 10) BETWEEN ? AND ? ORDER BY id DESC", (desde, hasta))]
        cargas = [dict(r) for r in c.execute("""SELECT id AS orig, carga, base, cliente, temp, fecha_p, hora_p, transporte_id, transporte, facturada, substr(creado, 1, 10) dia FROM crono
                                                UNION ALL SELECT orig_id, carga, base, cliente, temp, fecha_p, hora_p, transporte_id, transporte, facturada, substr(creado, 1, 10) FROM crono_historico""")]
        nombres = {r["id"]: r["nombre"] for r in c.execute("SELECT id, nombre FROM transportes")}
    hoy = {x["orig"]: x for x in cargas}
    # cross docking: el mismo rechazo está una vez por base; se cuenta una sola
    vistos, lista = set(), []
    for f in filas:
        k = (f["carga"], f["transporte_id"], f["creado"])
        if (base and f["base"].lower() != base.lower()) or (transporte_id and f["transporte_id"] != transporte_id) or k in vistos:
            continue
        vistos.add(k)
        x = hoy.get(f["crono_id"]) or {}
        ps = paradas(f["cliente"] or x.get("cliente"))
        lista.append({"id": f["id"], "creado": f["creado"], "carga": f["carga"], "base": f["base"], "transporte": nombres.get(f["transporte_id"]) or f["transporte"] or "", "transporte_id": f["transporte_id"],
                      "motivo": _motivo(f["motivo"]), "detalle": f["motivo"], "clientes": list(dict.fromkeys(n for n, _ in ps)), "localidades": list(dict.fromkeys(l for _, l in ps if l)),
                      "cliente": f["cliente"] or x.get("cliente") or "", "temp": x.get("temp") or "", "turno": f"{x.get('fecha_p') or ''} {x.get('hora_p') or ''}".strip(),
                      "quedo": x.get("transporte") if x and x.get("transporte_id") else "" if x else None})
    subidas = {}                                  # cargas del período (una por número), para sacar los porcentajes
    for x in cargas:
        if desde <= (x["dia"] or "") <= hasta and (not base or x["base"].lower() == base.lower()):
            subidas.setdefault(x["carga"], x)
    tomadas, con_cliente, con_loc = {}, {}, {}
    for n, x in subidas.items():
        if x["transporte_id"]:
            tomadas.setdefault(x["transporte_id"], set()).add(n)
        if not transporte_id or x["transporte_id"] == transporte_id:
            for nom, loc in set(paradas(x["cliente"])):
                con_cliente.setdefault(nom, set()).add(n)
                if loc:
                    con_loc.setdefault(loc, set()).add(n)

    def contar(claves, total=None):
        out = {}
        for f in lista:
            for k in claves(f) or ["(sin dato)"]:
                x = out.setdefault(k, {"nombre": k, "cargas": set(), "n": 0, "motivos": {}, "ttes": {}})
                x["n"] += 1
                x["cargas"].add(f["carga"])
                x["motivos"][f["motivo"]] = x["motivos"].get(f["motivo"], 0) + 1
                x["ttes"][f["transporte"]] = x["ttes"].get(f["transporte"], 0) + 1
        mayor = lambda d: max(d.items(), key=lambda kv: kv[1])[0] if d else ""      # noqa: E731
        sal = []
        for x in sorted(out.values(), key=lambda x: (-x["n"], x["nombre"])):
            t = len(total(x["nombre"]) | x["cargas"]) if total else None
            sal.append({"nombre": x["nombre"], "n": x["n"], "cargas": len(x["cargas"]), "de": t, "pct": round(100 * len(x["cargas"]) / t) if t else None, "principal": mayor(x["motivos"]), "transporte": mayor(x["ttes"])})
        return sal

    ids = {n: i for i, n in nombres.items()}
    dias, veces = {}, {}
    for f in lista:
        dias[f["creado"][:10]] = dias.get(f["creado"][:10], 0) + 1
        veces[f["carga"]] = veces.get(f["carga"], 0) + 1
    ult = {}
    for f in lista:                               # la lista viene del más nuevo al más viejo
        ult.setdefault(f["carga"], f["quedo"])
    todas = set().union(*tomadas.values(), veces) if not transporte_id else tomadas.get(transporte_id, set()) | set(veces)
    return {"ok": True, "desde": desde, "hasta": hasta,
            "kpis": {"total": len(lista), "cargas": len(veces), "de": len(todas), "pct": round(100 * len(veces) / len(todas)) if todas else 0,
                     "transportes": len({f["transporte_id"] for f in lista}), "varias": sum(v > 1 for v in veces.values()),
                     "reubicadas": sum(1 for v in ult.values() if v), "pendientes": sum(1 for v in ult.values() if v == "")},
            "por_motivo": contar(lambda f: [f["motivo"]]), "por_transporte": contar(lambda f: [f["transporte"]], lambda n: tomadas.get(ids.get(n), set())),
            "por_cliente": contar(lambda f: f["clientes"], lambda n: con_cliente.get(n, set()))[:100], "por_localidad": contar(lambda f: f["localidades"], lambda n: con_loc.get(n, set()))[:100],
            "por_base": contar(lambda f: [f["base"]]), "por_dia": [{"fecha": k, "n": v} for k, v in sorted(dias.items())], "lista": lista[:1000]}
