"""PLANILLA DE SOLICITUD Y CONTROL DE CUSTODIAS NACIONALES en PDF (2026-12-09).

Reemplaza la macro de Excel («Planillas de custodia.xlsm»: una hoja por carga copiada de la plantilla «Custodia»).
PDF armado a mano (sin dependencias): A4, Helvetica / Helvetica-Bold con WinAnsiEncoding (acentos y ñ), cuadros y texto.
generar([datos, datos, …]) → bytes de un PDF con una página por carga.
"""

# Anchos de Helvetica y Helvetica-Bold (AFM, /1000 em) para ASCII 32..126; el resto se estima.
_W = [278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556, 556, 556, 556, 556, 556,
      556, 278, 278, 584, 584, 584, 556, 1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778, 667, 778,
      722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556, 333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222,
      500, 222, 833, 556, 556, 556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584]
_WB = [278, 333, 474, 556, 556, 889, 722, 238, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556, 556, 556, 556, 556, 556,
       556, 333, 333, 584, 584, 584, 611, 975, 722, 722, 722, 722, 667, 611, 778, 722, 278, 556, 722, 611, 833, 722, 778, 667, 778,
       722, 667, 611, 722, 667, 944, 667, 667, 611, 333, 278, 333, 584, 556, 333, 556, 611, 556, 611, 556, 333, 611, 611, 278, 278,
       556, 278, 889, 611, 611, 611, 611, 389, 556, 333, 611, 556, 778, 556, 556, 500, 389, 280, 389, 584]
_SIN_ACENTO = str.maketrans("áéíóúÁÉÍÓÚñÑüÜ°", "aeiouAEIOUnNuUo")


def ancho(texto, tam, negrita=False):
    tabla = _WB if negrita else _W
    total = 0
    for ch in str(texto):
        o = ord(ch.translate(_SIN_ACENTO)[:1] or " ")
        total += tabla[o - 32] if 32 <= o <= 126 else 556
    return total * tam / 1000


def _pdf_txt(s):
    b = str(s).encode("cp1252", "replace")
    return b.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


class _Pagina:
    def __init__(self):
        self.ops = []

    def rect(self, x, y, w, h, borde=0.6, relleno=None):
        if relleno:
            self.ops.append(f"{relleno[0]:.3f} {relleno[1]:.3f} {relleno[2]:.3f} rg {x:.1f} {y:.1f} {w:.1f} {h:.1f} re f".encode())
        if borde:
            self.ops.append(f"0 0 0 RG {borde} w {x:.1f} {y:.1f} {w:.1f} {h:.1f} re S".encode())

    def linea(self, x1, y1, x2, y2, grosor=0.6):
        self.ops.append(f"0 0 0 RG {grosor} w {x1:.1f} {y1:.1f} m {x2:.1f} {y2:.1f} l S".encode())

    def texto(self, x, y, s, tam=9, negrita=False, ancho_max=None, centrado=False):
        s = str(s or "")
        if ancho_max:                                # achica la letra (hasta 6.5) y si no entra, corta
            while tam > 6.5 and ancho(s, tam, negrita) > ancho_max:
                tam -= 0.5
            while s and ancho(s, tam, negrita) > ancho_max:
                s = s[:-2] + "…" if len(s) > 2 else ""
        if centrado and ancho_max:
            x += (ancho_max - ancho(s, tam, negrita)) / 2
        self.ops.append(b"0 g BT /" + (b"F2" if negrita else b"F1") + f" {tam:g} Tf {x:.1f} {y:.1f} Td (".encode() + _pdf_txt(s) + b") Tj ET")

    def contenido(self):
        return b"\n".join(self.ops)


AMARILLO = (1, 1, 0)
CELESTE = (0.706, 0.776, 0.906)                       # el azul claro de los títulos de la plantilla


def _pagina(d):
    """d: los datos de una carga (ver custodias.planilla). Mismo orden y textos que la plantilla «Custodia» del Excel."""
    p = _Pagina()
    X, W, CORTE, FILA = 62, 470, 62 + 268, 15.5        # columna de etiquetas / de valores
    y = 842 - 50

    # título
    p.rect(X, y - 38, W, 38, borde=1.2)
    p.texto(X, y - 23, "PLANILLA DE SOLICITUD Y CONTROL DE CUSTODIAS NACIONALES", 10, True, W, centrado=True)
    y -= 38 + 16

    def bloque(filas, titulo=None, espacio=12):
        """filas: (etiqueta, valor, opciones). opciones: amarillo, doble (alto doble con renglón), grande (valor en negrita)."""
        nonlocal y
        alto = (FILA if titulo else 0) + sum(FILA * (2 if (o or {}).get("doble") else 1) for _, _, o in filas)
        y0 = y
        if titulo:
            p.rect(X, y - FILA, W, FILA, borde=0.6, relleno=CELESTE)
            p.texto(X, y - FILA + 4.5, titulo, 8.5, True, W, centrado=True)
            y -= FILA
        for etiqueta, valor, o in filas:
            o = o or {}
            h = FILA * (2 if o.get("doble") else 1)
            if o.get("amarillo"):
                p.rect(CORTE, y - h, X + W - CORTE, h, borde=0, relleno=AMARILLO)
            p.linea(X, y - h, X + W, y - h)
            p.linea(CORTE, y, CORTE, y - h)
            if o.get("doble"):
                p.linea(CORTE, y - FILA, X + W, y - FILA, 0.4)
            p.texto(X + 4, y - (h / 2) - 3, etiqueta, 8.5, True, CORTE - X - 8)
            if valor not in (None, ""):
                p.texto(CORTE + 4, y - FILA + 4.5, valor, 11 if o.get("grande") else 9, bool(o.get("grande")),
                        X + W - CORTE - 8, centrado=True)
            y -= h
        p.rect(X, y0 - alto, W, alto, borde=1.2)
        y -= espacio

    bloque([("Solicitante (Apellido/Nombre):", d.get("solicitante"), None),
            ("Sector solicitante:", d.get("sector"), None)])
    bloque([("Fecha de solicitud:", d.get("fecha_solicitud"), None),
            ("Fecha del servicio:", d.get("fecha_servicio"), {"amarillo": True}),
            ("Hora de encuentro:", d.get("hora_encuentro"), {"amarillo": True})])
    bloque([("Transporte:", d.get("transporte"), None),
            ("Chófer (Apellido, Nombre y DNI):", d.get("chofer"), None),
            ("Dominio unidad primaria:", d.get("dominio1"), None),
            ("Dominio unidad secundaria:", d.get("dominio2"), None)])
    bloque([("Documento relacionado", d.get("documento"), {"grande": True}),
            ("Mercadería a transportar (no obligatorio):", d.get("mercaderia"), None),
            ("Empresa a facturar el servicio /CC / OC:", d.get("facturar"), None)], espacio=14)
    bloque([("Proveedor:", d.get("proveedor"), None),
            ("N° de pedido/N° de viaje original:", d.get("pedido"), None),
            ("Cantidad de móviles:", d.get("moviles"), None),
            ("Lugar del servicio:", d.get("lugar"), {"amarillo": True}),
            ("Destino final:", d.get("destino"), None)], titulo="DATOS DE LA CUSTODIA (Completar el solicitante).", espacio=18)
    bloque([("Fecha:", "", None), ("Hora de llegada de la custodia:", "", None), ("Hora de citación:", "", None),
            ("Hora de inicio de viaje:", "", None), ("Firma y Sello:", "", {"doble": True})],
           titulo="GUARDIA DE SEGURIDAD DADORA DE CARGA (Completar por el vigilador).", espacio=18)
    bloque([("Custodios (Apellido y nombre):", d.get("custodios"), None), ("Dominio del vehículo:", d.get("movil"), None), ("Satelital del vehículo:", "", None),
            ("Cantidad de kilómetros realizados:", "", None), ("Cantidad de horas de espera:", "", None),
            ("Motivo de horas de espera:", "", {"doble": True})],
           titulo="CUSTODIA ASIGNADA (Completar por los custodios).", espacio=18)
    bloque([("Fecha:", "", None), ("Hora de liberación de la custodia:", "", None), ("Satelital del camión:", "", None),
            ("Firma", "", {"doble": True})],
           titulo="CHOFER DEL TRANSPORTE CUSTODIADO (Completar por el chófer del transporte).", espacio=0)
    p.texto(X, 22, f"Carga {d.get('documento') or ''} · generado por el Disponible de unidades", 7, False)
    return p.contenido()


def generar(lista):
    """Un PDF con una página por carga."""
    paginas = [_pagina(d) for d in (lista or [{}])]
    objs = []                                        # cuerpo de cada objeto (1-based al numerar)

    def nuevo(cuerpo):
        objs.append(cuerpo)
        return len(objs)
    f1 = nuevo(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    f2 = nuevo(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
    raiz_paginas = nuevo(b"")                        # se completa al final (necesita los hijos)
    hijos = []
    for c in paginas:
        cont = nuevo(b"<< /Length " + str(len(c)).encode() + b" >>\nstream\n" + c + b"\nendstream")
        hijos.append(nuevo(f"<< /Type /Page /Parent {raiz_paginas} 0 R /MediaBox [0 0 595 842] /Contents {cont} 0 R "
                           f"/Resources << /Font << /F1 {f1} 0 R /F2 {f2} 0 R >> >> >>".encode()))
    objs[raiz_paginas - 1] = f"<< /Type /Pages /Kids [{' '.join(f'{h} 0 R' for h in hijos)}] /Count {len(hijos)} >>".encode()
    catalogo = nuevo(f"<< /Type /Catalog /Pages {raiz_paginas} 0 R >>".encode())
    salida = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offs = []
    for i, cuerpo in enumerate(objs, 1):
        offs.append(len(salida))
        salida += f"{i} 0 obj\n".encode() + cuerpo + b"\nendobj\n"
    xref = len(salida)
    salida += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    salida += b"".join(f"{o:010d} 00000 n \n".encode() for o in offs)
    salida += f"trailer\n<< /Size {len(objs) + 1} /Root {catalogo} 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(salida)
