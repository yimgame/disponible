"""Custodias (2026-12-08): qué cargas llevaron custodia y con qué empresa.

La empresa de custodia es "un transporte más que acompaña al camión": se da de alta en Transportes con tipo
«Custodia» (y su mail / celular). En el Crono se seleccionan cargas → «🛡 Custodia» → empresa; si alguna carga no trae
custodia (columna CUSTODIA vacía) pide el motivo. Quedan registradas acá; desde la página Custodias se le manda a cada
empresa sus cargas por mail (Excel con las columnas del crono, como a los transportes) o por WhatsApp.
"""
import json
import re
import secrets
from contextlib import closing

from . import crono, db, logica, registro

ESQUEMA = """
CREATE TABLE IF NOT EXISTS custodias (
    id INTEGER PRIMARY KEY AUTOINCREMENT, crono_id INTEGER NOT NULL, base TEXT, carga TEXT, fecha_p_iso TEXT,
    empresa_id INTEGER NOT NULL, empresa TEXT, motivo TEXT, foto TEXT, creado TEXT, usuario TEXT,
    enviado_en TEXT, enviado_por TEXT, enviado_a TEXT,
    UNIQUE (crono_id));
CREATE INDEX IF NOT EXISTS custodias_empresa ON custodias(empresa_id, fecha_p_iso);
"""


KM_MAX = 150                                  # los servicios de custodia son hasta 150 km (más km: autoriza el JRT)
_KM_RE = re.compile(r"^\s*([\d.,]+)\s*KM\s*$", re.I)


def _km(texto):
    """«1,152.8 KM» → 1152.8; None si el texto no es una distancia."""
    m = _KM_RE.match(str(texto or ""))
    if not m:
        return None
    n = m.group(1)
    if "," in n and "." in n:                     # el último separador es el decimal: 1,152.8 o 1.152,8
        n = n.replace(".", "").replace(",", ".") if n.rfind(",") > n.rfind(".") else n.replace(",", "")
    elif "," in n:
        n = n.replace(",", "") if len(n.split(",")[-1]) == 3 else n.replace(",", ".")
    try:
        return float(n)
    except ValueError:
        return None


def tope_km(fila):
    """Copia de la fila para mandarle a la empresa de custodia: las distancias de más de 150 km van como «150 KM»."""
    f = dict(fila)
    for k, v in fila.items():
        km = _km(v) if isinstance(v, str) else None
        if km is not None and km > KM_MAX:
            f[k] = f"{KM_MAX} KM"
    return f


def iniciar():
    with closing(db.con()) as c, c:
        c.executescript(ESQUEMA)
        cols = {r["name"] for r in c.execute("PRAGMA table_info(custodias)")}
        for col in ("fecha", "hora", "token",          # cuándo se pidió la custodia (2026-12-08); link de la planilla (12-09)
                    # el móvil que confirma la empresa desde su app (12-09): patente + chofer + acompañante (sin GCG ni bloqueos)
                    "movil_patente", "movil_dni1", "movil_nombre1", "movil_dni2", "movil_nombre2", "movil_obs",
                    "movil_confirmado", "movil_por", "visto_en", "rechazo_en", "rechazo_motivo"):
            if col not in cols:
                c.execute(f"ALTER TABLE custodias ADD COLUMN {col} TEXT")
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS custodias_token ON custodias(token)")


def sin_custodia(fila):
    return (fila.get("custodia") or "").strip() in ("", "-", "--", "0", "NO", "no")


MONITOREO = {"id": 0, "nombre": "📡 Monitoreo satelital (sin móvil)"}   # el analista decide no mandar custodia


def nota(empresa, fecha, hora):
    """Lo que se ve en el crono: «GSM 09/12/26 07:00 hs»."""
    f = f"{fecha[8:10]}/{fecha[5:7]}/{fecha[2:4]}" if fecha and len(fecha) == 10 else ""
    return " ".join(x for x in (empresa, f, f"{hora} hs" if hora else "") if x)


def _fh(fecha, hora):
    return (fecha if fecha and len(str(fecha)) == 10 else None, str(hora)[:5] if hora and ":" in str(hora) else None)


def asignar(ids, empresa_id, motivo, usuario, rol="analista", fecha=None, hora=None, horarios=None):
    """horarios = {crono_id: {"fecha", "hora"}}: la fecha y hora de la custodia de CADA carga (si falta, fecha/hora)."""
    """Registra las cargas con esa empresa de custodia (si ya tenían otra, la cambia). Devuelve cuántas.
    empresa_id "monitoreo": no va móvil, se controla por satélite (transferencias entre bases cercanas); pide motivo."""
    fecha, hora = _fh(fecha, hora)
    horarios = {str(k): v for k, v in (horarios or {}).items() if isinstance(v, dict)}
    if str(empresa_id) == "monitoreo":
        e = MONITOREO
    elif str(empresa_id).startswith("cross:"):          # carga cross docking: la custodia la pide la otra base
        e = {"id": -1, "nombre": f"🔀 Cross: pide {str(empresa_id)[6:].strip()[:60]}"}
    else:
        e = logica.transporte(int(empresa_id)) if str(empresa_id or "").isdigit() else None
        if not e or (e.get("tipo") or "transporte") != "custodia":
            raise logica.Error("Elegí una empresa de custodia (se dan de alta en Transportes con tipo «Custodia»).")
    filas = [crono.obtener(int(i)) for i in ids[:500]]
    if not filas:
        raise logica.Error("Seleccioná al menos una carga.")
    faltan = [f["carga"] for f in filas if sin_custodia(f)]
    motivo = (motivo or "").strip()[:300]
    if e is MONITOREO and len(motivo) < 3:
        raise logica.Error("Poné el motivo del monitoreo sin móvil (ej. transferencia Panamericana → Loginter).")
    if faltan and len(motivo) < 3 and e["id"] >= 0:        # «cross: pide otra base» no necesita motivo
        raise logica.Error(f"Estas cargas no traen custodia en el crono: {', '.join(faltan[:10])}. Poné el motivo.")
    ahora = db.ahora_iso()
    iniciar()
    with closing(db.con()) as c, c:
        for f in filas:
            h = horarios.get(str(f["id"]))
            fe, ho = _fh(h.get("fecha"), h.get("hora")) if h else (fecha, hora)
            c.execute("""INSERT INTO custodias (crono_id, base, carga, fecha_p_iso, empresa_id, empresa, motivo, foto, creado, usuario, fecha, hora)
                         VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                         ON CONFLICT(crono_id) DO UPDATE SET rechazo_en = NULL, rechazo_motivo = NULL,
                         enviado_en = CASE WHEN custodias.empresa_id = excluded.empresa_id THEN custodias.enviado_en END,
                         enviado_a = CASE WHEN custodias.empresa_id = excluded.empresa_id THEN custodias.enviado_a END,
                         visto_en = CASE WHEN custodias.empresa_id = excluded.empresa_id THEN custodias.visto_en END,
                         movil_patente = CASE WHEN custodias.empresa_id = excluded.empresa_id THEN custodias.movil_patente END,
                         movil_dni1 = CASE WHEN custodias.empresa_id = excluded.empresa_id THEN custodias.movil_dni1 END,
                         movil_nombre1 = CASE WHEN custodias.empresa_id = excluded.empresa_id THEN custodias.movil_nombre1 END,
                         movil_dni2 = CASE WHEN custodias.empresa_id = excluded.empresa_id THEN custodias.movil_dni2 END,
                         movil_nombre2 = CASE WHEN custodias.empresa_id = excluded.empresa_id THEN custodias.movil_nombre2 END,
                         movil_confirmado = CASE WHEN custodias.empresa_id = excluded.empresa_id THEN custodias.movil_confirmado END,
                         empresa_id=excluded.empresa_id, empresa=excluded.empresa,
                         motivo=COALESCE(NULLIF(excluded.motivo, ''), custodias.motivo), foto=excluded.foto,
                         creado=excluded.creado, usuario=excluded.usuario, fecha=excluded.fecha, hora=excluded.hora""",
                      (f["id"], f["base"], f["carga"], f.get("fecha_p_iso"), e["id"], e["nombre"],
                       motivo if (sin_custodia(f) or e is MONITOREO) else "", json.dumps(f, ensure_ascii=False, default=str), ahora, usuario,
                       fe, ho))
            f["_nota"] = nota(e["nombre"], fe, ho)
            c.execute("UPDATE crono SET custodia_nota=?, actualizado=?, actualizado_por=? WHERE id=?",
                      (f["_nota"], ahora, usuario, f["id"]))
    registro.anotar("asigno_custodia", usuario, rol, (e["id"] or None, e["nombre"]), carga=", ".join(f["carga"] for f in filas)[:300],
                    base=", ".join(sorted({f["base"] for f in filas})), cargas=len(filas),
                    motivo=motivo or None, sin_custodia_en_crono=", ".join(faltan) or None,
                    custodia="; ".join(f"{f['carga']}: {f['_nota']}" for f in filas)[:300] or None)
    return len(filas)


def _fila_viva(r):
    """La carga como está hoy (crono o, si ya se mandó al histórico, su fila del histórico); si no, la foto."""
    with closing(db.con()) as c:
        f = c.execute("SELECT * FROM crono WHERE id=?", (r["crono_id"],)).fetchone()
        if not f:
            try:
                f = c.execute("SELECT * FROM crono_historico WHERE orig_id=? ORDER BY id DESC LIMIT 1", (r["crono_id"],)).fetchone()
            except Exception:                    # noqa: BLE001 — sin tabla de histórico todavía
                f = None
    if f:
        return dict(f)
    try:
        return json.loads(r.get("foto") or "{}")
    except ValueError:
        return {}


def listar(desde=None, hasta=None, empresa_id=None, base="", texto=""):
    iniciar()
    q, a = "SELECT * FROM custodias WHERE 1=1", []
    if desde:
        q += " AND COALESCE(fecha_p_iso, substr(creado, 1, 10)) >= ?"; a.append(desde)
    if hasta:
        q += " AND COALESCE(fecha_p_iso, substr(creado, 1, 10)) <= ?"; a.append(hasta)
    if empresa_id is not None and empresa_id != "":
        q += " AND empresa_id=?"; a.append(0 if str(empresa_id) == "monitoreo" else -1 if str(empresa_id) == "cross" else int(empresa_id))
    if base:
        q += " AND base=? COLLATE NOCASE"; a.append(base)
    with closing(db.con()) as c:
        regs = [dict(r) for r in c.execute(q + " ORDER BY COALESCE(fecha_p_iso, creado) DESC, base, carga LIMIT 3000", a)]
    salida = []
    for r in regs:
        x = _armar(r)
        if texto and texto.strip().lower() not in json.dumps(x, ensure_ascii=False).lower():
            continue
        salida.append(x)
    return salida


def _armar(r):
    f = _fila_viva(r)
    return {**{k: f.get(k) for k, _, _ in crono.COLUMNAS}, "custodia_txt": crono.custodia_txt(f), "base": r["base"], "carga": r["carga"],
            "id": r["id"], "empresa_id": r["empresa_id"], "empresa": r["empresa"], "motivo": r["motivo"] or "",
            "custodia_fecha": (f"{r['fecha'][8:10]}/{r['fecha'][5:7]}/{r['fecha'][:4]}" if r.get("fecha") else ""), "custodia_hora": r.get("hora") or "",
            "registrada": r["creado"], "registro_por": r["usuario"], "enviado_en": r["enviado_en"], "enviado_a": r["enviado_a"],
            "token": r.get("token"), "crono_id": r["crono_id"], **estado(r),
            **{k: r.get(k) for k in ("movil_patente", "movil_dni1", "movil_nombre1", "movil_dni2", "movil_nombre2", "movil_obs",
                                     "movil_confirmado", "movil_por", "visto_en", "rechazo_en", "rechazo_motivo")}}


# ------------------------------------------------------------------ semáforo y app de la empresa (2026-12-09)
def _dmh(iso):
    return f"{iso[8:10]}/{iso[5:7]} {iso[11:16]}" if iso and len(iso) >= 16 else ""


def movil_txt(r):
    p = [r.get("movil_patente") or ""]
    for n, d in ((r.get("movil_nombre1"), r.get("movil_dni1")), (r.get("movil_nombre2"), r.get("movil_dni2"))):
        if n or d:
            p.append(" ".join(x for x in ((n or "").strip(), f"DNI {d}" if d else "") if x))
    return " · ".join(x for x in p if x)


def estado(r):
    """rojo = no se le informó a la empresa · amarillo = se le informó (mail) o ya la vio en su app · verde = confirmó el móvil.
    Monitoreo satelital / cross no llevan móvil de esta base: «na»."""
    if (r.get("empresa_id") or 0) <= 0:
        return {"estado": "na", "estado_txt": r.get("empresa") or ""}
    if r.get("rechazo_en"):
        return {"estado": "rojo", "rechazada": True,
                "estado_txt": f"✖ {r.get('empresa') or 'La empresa'} no puede cubrir ({_dmh(r['rechazo_en'])}): {r.get('rechazo_motivo') or ''} — asigná otra empresa"}
    if r.get("movil_confirmado"):
        return {"estado": "verde", "estado_txt": f"✔ Móvil confirmado {_dmh(r['movil_confirmado'])}: {movil_txt(r)}"}
    if r.get("enviado_en") or r.get("visto_en"):
        q = []
        if r.get("enviado_en"):
            q.append(f"informada por mail {_dmh(r['enviado_en'])}")
        if r.get("visto_en"):
            q.append(f"vista en la app {_dmh(r['visto_en'])}")
        return {"estado": "amarillo", "estado_txt": "Esperando el móvil: " + ", ".join(q)}
    return {"estado": "rojo", "estado_txt": "Sin informar a la empresa"}


def por_crono(crono_ids):
    """{crono_id: {estado, estado_txt, empresa, movil}} para pintar el crono."""
    ids = [int(i) for i in crono_ids][:5000]
    if not ids:
        return {}
    iniciar()
    with closing(db.con()) as c:
        regs = [dict(r) for r in c.execute(f"SELECT * FROM custodias WHERE crono_id IN ({','.join('?' * len(ids))})", ids)]
    return {r["crono_id"]: {**estado(r), "empresa": r["empresa"], "movil": movil_txt(r), "id": r["id"]} for r in regs}


def _dia(r):
    """Día de la custodia (o de la carga si no tiene; o el de registro)."""
    return (r.get("fecha") or r.get("fecha_p_iso") or (r.get("creado") or "")[:10] or "")[:10]


def _vigente(r):
    return _dia(r) >= db.hoy()


def de_empresa(tid, marcar_visto=True):
    """Lo que ve la empresa de custodia en su app: SOLO sus cargas de hoy y a futuro (las de ayer ya no las ve)."""
    iniciar()
    with closing(db.con()) as c, c:
        regs = [dict(r) for r in c.execute("""SELECT * FROM custodias WHERE empresa_id=?
                     AND COALESCE(fecha, fecha_p_iso, substr(creado, 1, 10)) >= ? ORDER BY COALESCE(fecha, fecha_p_iso), hora, carga LIMIT 300""",
                                              (tid, db.hoy()))]
        if marcar_visto:
            ahora = db.ahora_iso()
            for r in regs:
                if not r.get("visto_en"):
                    c.execute("UPDATE custodias SET visto_en=? WHERE id=?", (ahora, r["id"]))
                    r["visto_en"] = ahora
    salida = []
    for r in regs:
        x = _armar(r)
        x["destino"] = destino_final(x.get("cliente"))
        x["km"] = tope_km(x).get("pk") if x.get("pk") else ""
        salida.append(x)
    return salida


def confirmar_movil(t, cid, datos):
    """La empresa de custodia confirma el móvil: patente + DNI (y nombre) del chofer y del acompañante. Sin GCG ni bloqueos."""
    with closing(db.con()) as c:
        r = c.execute("SELECT * FROM custodias WHERE id=? AND empresa_id=?", (int(cid), t["id"])).fetchone()
    if r and not _vigente(dict(r)):
        raise logica.Error("Esa custodia ya pasó: no se puede cambiar.")
    if not r:
        raise logica.Error("Esa carga no es de tu empresa.")
    pat = logica.norm_patente(datos.get("patente"))
    if not logica.patente_valida(pat):
        raise logica.Error("Revisá la patente del móvil (ej. AB123CD o ABC123).")
    d1, d2 = logica.norm_dni(datos.get("dni1")), logica.norm_dni(datos.get("dni2"))
    if not d1 or not re.fullmatch(r"\d{7,8}", d1):
        raise logica.Error("Poné el DNI del chofer del móvil (7 u 8 números).")
    if not d2 or not re.fullmatch(r"\d{7,8}", d2):
        raise logica.Error("Poné el DNI del acompañante (7 u 8 números).")
    if d1 == d2:
        raise logica.Error("El chofer y el acompañante no pueden tener el mismo DNI.")
    n1, n2 = logica._txt(datos.get("nombre1"), 80), logica._txt(datos.get("nombre2"), 80)
    ahora = db.ahora_iso()
    with closing(db.con()) as c, c:
        c.execute("""UPDATE custodias SET movil_patente=?, movil_dni1=?, movil_nombre1=?, movil_dni2=?, movil_nombre2=?, movil_obs=?,
                     movil_confirmado=?, movil_por=?, visto_en=COALESCE(visto_en, ?), rechazo_en=NULL, rechazo_motivo=NULL WHERE id=?""",
                  (pat, d1, n1 or None, d2, n2 or None, logica._txt(datos.get("obs"), 200) or None, ahora, "app", ahora, r["id"]))
    registro.anotar("confirmo_movil_custodia", t["nombre"], "custodia", t, patente=pat, carga=r["carga"], base=r["base"],
                    chofer_dni=d1, acompanante_dni=d2, chofer=n1 or None, acompanante=n2 or None)
    return por_ids([r["id"]])[0]


# ------------------------------------------------------------------ planilla en PDF (reemplaza la macro del Excel, 2026-12-09)
def por_ids(ids):
    ids = [int(i) for i in ids][:500]
    if not ids:
        return []
    iniciar()
    with closing(db.con()) as c:
        regs = [dict(r) for r in c.execute(f"SELECT * FROM custodias WHERE id IN ({','.join('?' * len(ids))})", ids)]
    orden = {i: n for n, i in enumerate(ids)}
    return [_armar(r) for r in sorted(regs, key=lambda r: orden.get(r["id"], 0))]


def token(cid):
    """Link único de la planilla de esa carga (para la empresa de custodia)."""
    with closing(db.con()) as c, c:
        t = (c.execute("SELECT token FROM custodias WHERE id=?", (cid,)).fetchone() or {"token": None})["token"]
        if not t:
            t = secrets.token_urlsafe(12)
            c.execute("UPDATE custodias SET token=? WHERE id=?", (t, cid))
    return t


def por_token(tk):
    iniciar()
    with closing(db.con()) as c:
        r = c.execute("SELECT * FROM custodias WHERE token=?", (str(tk or ""),)).fetchone()
    return _armar(dict(r)) if r else None


def destino_final(cliente):
    """De «1°: 2 - CD_PANAMERICANA - EL TALAR … - 3°: 98913 - LM JAB S.R.L. - SAN ANTONIO OESTE -» → «SAN ANTONIO OESTE»."""
    partes = [p.strip() for p in str(cliente or "").split(" - ") if p.strip(" -")]
    return partes[-1].strip(" -") if partes else ""


def planilla(x):
    """Los campos de la PLANILLA DE SOLICITUD Y CONTROL DE CUSTODIAS NACIONALES (mismos que la macro del Excel)."""
    from . import auth
    quien = (auth.datos(x.get("registro_por")) or {}) if x.get("registro_por") else {}
    e = logica.transporte(x["empresa_id"]) if (x.get("empresa_id") or 0) > 0 else None
    reg = x.get("registrada") or ""
    proveedor = x.get("empresa") or ""
    if e and e.get("nro_proveedor"):
        proveedor += f" ({e['nro_proveedor']})"
    chofer = " · ".join(v for v in ((x.get("chofer") or "").strip(), f"DNI {x['dni']}" if x.get("dni") else "") if v)
    return {"solicitante": quien.get("nombre") or x.get("registro_por") or "", "sector": x.get("base") or "",
            "fecha_solicitud": f"{int(reg[8:10])}/{int(reg[5:7])}/{reg[:4]}" if len(reg) >= 10 else "",
            "fecha_servicio": x.get("custodia_fecha") or "", "hora_encuentro": x.get("custodia_hora") or "",
            "transporte": x.get("transporte") or "", "chofer": chofer,
            "dominio1": x.get("tractor") or "", "dominio2": x.get("semi") or "",
            "documento": x.get("carga") or "", "mercaderia": "", "facturar": "",
            "proveedor": proveedor, "pedido": x.get("carga") or "", "moviles": 1,
            "custodios": " / ".join(" ".join(v for v in ((x.get(f"movil_nombre{i}") or "").strip(), f"DNI {x[f'movil_dni{i}']}" if x.get(f"movil_dni{i}") else "") if v)
                                    for i in (1, 2) if x.get(f"movil_dni{i}") or x.get(f"movil_nombre{i}")),
            "movil": x.get("movil_patente") or "",
            "lugar": x.get("base") or "", "destino": destino_final(x.get("cliente"))}


def pdf(filas):
    from . import pdf_planilla
    return pdf_planilla.generar([planilla(x) for x in filas])


def marcar_enviado(ids, usuario, a_quien):
    with closing(db.con()) as c, c:
        for i in ids:
            c.execute("UPDATE custodias SET enviado_en=?, enviado_por=?, enviado_a=? WHERE id=?", (db.ahora_iso(), usuario, a_quien[:200], int(i)))


def rechazar(t, cid, motivo):
    """La empresa de custodia no puede cubrir la carga: queda en rojo con el motivo y se le avisa al analista que la asignó
    (y a los administradores) para que asigne otra empresa."""
    motivo = logica._txt(motivo, 200)
    if len(motivo) < 3:
        raise logica.Error("Poné el motivo (ej. no tenemos móvil disponible para ese horario).")
    with closing(db.con()) as c:
        r = c.execute("SELECT * FROM custodias WHERE id=? AND empresa_id=?", (int(cid), t["id"])).fetchone()
    if r and not _vigente(dict(r)):
        raise logica.Error("Esa custodia ya pasó: no se puede cambiar.")
    if not r:
        raise logica.Error("Esa carga no es de tu empresa.")
    ahora = db.ahora_iso()
    with closing(db.con()) as c, c:
        c.execute("""UPDATE custodias SET rechazo_en=?, rechazo_motivo=?, movil_confirmado=NULL, visto_en=COALESCE(visto_en, ?) WHERE id=?""",
                  (ahora, motivo, ahora, r["id"]))
    registro.anotar("rechazo_custodia", t["nombre"], "custodia", t, carga=r["carga"], base=r["base"], motivo=motivo)
    from . import auth, mail
    if mail.config()["activo"]:
        quien = auth.datos(r["usuario"]) or {}
        para = [quien["mail"]] if quien.get("mail") else mail.admins()
        if para:
            e = mail.e
            html = (f'<div style="font-family:Arial,sans-serif;font-size:14px"><p><b style="color:#b3261e">✖ {e(t["nombre"])} no puede cubrir</b> la custodia de la '
                    f'carga <b>{e(r["carga"])}</b> ({e(r["base"])}, {e((r["fecha"] or "")[8:10])}/{e((r["fecha"] or "")[5:7])} {e(r["hora"] or "")}).</p>'
                    f'<p>Motivo: <b>{e(motivo)}</b></p><p>Hay que asignar otra empresa: en el Crono, marcá la carga → 🛡 Custodia.</p></div>')
            mail.enviar_luego(para, f"Custodia rechazada: carga {r['carga']} · {t['nombre']} no puede cubrir", html,
                              f"{t['nombre']} no puede cubrir la custodia de la carga {r['carga']} ({r['base']}). Motivo: {motivo}. Asigná otra empresa.")
    return por_ids([r["id"]])[0]
