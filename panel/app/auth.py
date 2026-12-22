"""Usuarios del panel: contraseñas con Argon2id, sesiones en SQLite, freno a la fuerza bruta.

Roles (2026-12-07):
  admin     todo, incluidos los usuarios del panel
  jrt       todo lo del analista + APRUEBA las solicitudes de desbloqueo (Liberaciones)
  analista  todo (crono, asignar, transportes, importar…); en Liberaciones solicita, no aprueba
Los transportes (coordinadores) NO entran al panel: usan su link (token). Los roles viejos operador/consulta pasan a analista.
"""
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

DB = os.environ.get("PANEL_DB", "/data/panel.db")
SESION_HORAS = 12
MAX_FALLOS, VENTANA = 8, 15 * 60          # 8 intentos fallidos por IP cada 15 minutos

# Argon2id (por defecto en argon2-cffi): 3 pasadas, 64 MiB, 4 hilos — parámetros recomendados (RFC 9106).
ph = PasswordHasher()
_HASH_FALSO = ph.hash(secrets.token_urlsafe(16))


def con():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c


def iniciar():
    with closing(con()) as c, c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS usuarios (
            usuario TEXT PRIMARY KEY, nombre TEXT, clave_hash TEXT NOT NULL,
            admin INTEGER NOT NULL DEFAULT 0, activo INTEGER NOT NULL DEFAULT 1,
            cambiar_clave INTEGER NOT NULL DEFAULT 1, creado TEXT DEFAULT CURRENT_TIMESTAMP,
            ultimo_ingreso TEXT);
        CREATE TABLE IF NOT EXISTS sesiones (
            token TEXT PRIMARY KEY, usuario TEXT NOT NULL, vence REAL NOT NULL);
        -- intentos de login fallidos (en la base, así reset_admin puede liberar la espera sin reiniciar)
        CREATE TABLE IF NOT EXISTS login_fallos (ip TEXT NOT NULL, cuando REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS login_fallos_ip ON login_fallos(ip);
        """)
        cols = {r["name"] for r in c.execute("PRAGMA table_info(usuarios)")}
        if "rol" not in cols:
            c.execute("ALTER TABLE usuarios ADD COLUMN rol TEXT")
            c.execute("UPDATE usuarios SET rol = CASE WHEN admin=1 THEN 'admin' ELSE 'analista' END")
        c.execute("UPDATE usuarios SET rol='analista' WHERE rol IN ('operador', 'consulta') OR rol IS NULL AND admin=0")
        if "transporte_id" not in cols:
            c.execute("ALTER TABLE usuarios ADD COLUMN transporte_id INTEGER")
        if "mail" not in cols:                        # 2026-12-07: avisos de Liberaciones (JRT: para, analistas: en copia)
            c.execute("ALTER TABLE usuarios ADD COLUMN mail TEXT")
        if "jrt" not in cols:                         # analista → usuario del JRT que le corresponde
            c.execute("ALTER TABLE usuarios ADD COLUMN jrt TEXT")
        for col in ("suplente", "suplente_desde", "suplente_hasta"):   # 2026-12-09: quién lo cubre en vacaciones
            if col not in cols:
                c.execute(f"ALTER TABLE usuarios ADD COLUMN {col} TEXT")
        if "vista" not in cols:                       # preferencia de cada usuario: clasica | solapas
            c.execute("ALTER TABLE usuarios ADD COLUMN vista TEXT")
        if "cliente_corto" not in cols:               # 2026-12-22: columna Cliente en una línea (completo con el mouse encima)
            c.execute("ALTER TABLE usuarios ADD COLUMN cliente_corto INTEGER NOT NULL DEFAULT 0")
        if "anchos" not in cols:                      # 2026-12-22: ancho de columnas de las tablas, por usuario (JSON)
            c.execute("ALTER TABLE usuarios ADD COLUMN anchos TEXT")
        if not c.execute("SELECT 1 FROM usuarios").fetchone():
            usuario = os.environ.get("PANEL_ADMIN_USER", "admin")
            clave = os.environ.get("PANEL_ADMIN_PASSWORD")
            if clave:
                c.execute("INSERT INTO usuarios (usuario, nombre, clave_hash, admin, rol) VALUES (?,?,?,1,'admin')",
                          (usuario, "Administrador", ph.hash(clave)))


def bloqueado(ip):
    with closing(con()) as c, c:
        c.execute("DELETE FROM login_fallos WHERE cuando < ?", (time.time() - VENTANA,))
        return c.execute("SELECT COUNT(*) FROM login_fallos WHERE ip=?", (ip,)).fetchone()[0] >= MAX_FALLOS


def desbloquear_todo():
    """Libera la espera por intentos fallidos (todas las IP). Devuelve cuántos intentos se borraron."""
    with closing(con()) as c, c:
        return c.execute("DELETE FROM login_fallos").rowcount


def ingresar(usuario, clave, ip):
    """Devuelve el token de sesión o None (sin 2FA; el login del panel usa verificar_clave + crear_sesion)."""
    u = verificar_clave(usuario, clave, ip)
    return crear_sesion(u, ip) if u else None


def crear_sesion(usuario, ip):
    token = secrets.token_urlsafe(32)
    with closing(con()) as c, c:
        c.execute("DELETE FROM sesiones WHERE vence < ?", (time.time(),))
        c.execute("INSERT INTO sesiones VALUES (?,?,?)", (token, usuario, time.time() + SESION_HORAS * 3600))
        c.execute("UPDATE usuarios SET ultimo_ingreso=datetime('now') WHERE usuario=?", (usuario,))
        c.execute("DELETE FROM login_fallos WHERE ip=?", (ip,))
    return token


def verificar_clave(usuario, clave, ip):
    """Usuario (normalizado) si la contraseña es correcta; si no, None y suma un fallo a la IP. Tiempo parejo exista o no."""
    usuario = (usuario or "").strip().lower()
    with closing(con()) as c, c:
        u = c.execute("SELECT * FROM usuarios WHERE usuario=? AND activo=1", (usuario,)).fetchone()
        try:
            ph.verify(u["clave_hash"] if u else _HASH_FALSO, clave or "")
            ok = u is not None
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            ok = False
        if not ok:
            c.execute("INSERT INTO login_fallos VALUES (?,?)", (ip, time.time()))
            return None
        if ph.check_needs_rehash(u["clave_hash"]):
            c.execute("UPDATE usuarios SET clave_hash=? WHERE usuario=?", (ph.hash(clave), usuario))
        return usuario


def usuario_de(token):
    if not token:
        return None
    with closing(con()) as c:
        return c.execute("""SELECT u.* FROM sesiones s JOIN usuarios u ON u.usuario = s.usuario
                            WHERE s.token=? AND s.vence > ? AND u.activo=1""", (token, time.time())).fetchone()


def salir(token):
    with closing(con()) as c, c:
        c.execute("DELETE FROM sesiones WHERE token=?", (token,))


def cambiar_clave(usuario, actual, nueva):
    with closing(con()) as c, c:
        u = c.execute("SELECT clave_hash FROM usuarios WHERE usuario=?", (usuario,)).fetchone()
        try:
            ph.verify(u["clave_hash"], actual)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return "La contraseña actual no es correcta."
        if len(nueva) < 10:
            return "La nueva contraseña tiene que tener al menos 10 caracteres."
        c.execute("UPDATE usuarios SET clave_hash=?, cambiar_clave=0 WHERE usuario=?", (ph.hash(nueva), usuario))
        return None


def listar():
    with closing(con()) as c:
        return c.execute("""SELECT usuario, nombre, admin, rol, activo, ultimo_ingreso, mail, jrt, suplente, suplente_desde, suplente_hasta, totp_activo FROM usuarios
                            ORDER BY usuario""").fetchall()


ROLES = {"admin": "Administrador", "jrt": "JRT", "analista": "Analista"}
PERMISOS = {                       # qué puede hacer cada rol
    "usuarios": {"admin"},
    "gestion": {"admin", "jrt", "analista"},   # todo lo operativo: crono, asignar, transportes, importar
    "aprobar": {"admin", "jrt"},               # aprobar / rechazar solicitudes de desbloqueo
}


def perfil(u):
    """Fila de usuarios -> dict con el rol y los permisos (lo usan main.py y las plantillas)."""
    if not u:
        return None
    d = dict(u)
    d["rol"] = d.get("rol") or ("admin" if d.get("admin") else "analista")
    if d["rol"] not in ROLES:
        d["rol"] = "analista"
    d["admin"] = d["rol"] == "admin"
    d["puede"] = {k for k, roles in PERMISOS.items() if d["rol"] in roles}
    d["rol_nombre"] = ROLES[d["rol"]]
    return d


def cambiar_rol(usuario, rol, transporte_id=None):
    if rol not in ROLES:
        raise ValueError("Rol inválido.")
    with closing(con()) as c, c:
        c.execute("UPDATE usuarios SET rol=?, admin=? WHERE usuario=?", (rol, 1 if rol == "admin" else 0, usuario))


def crear(usuario, nombre, rol, transporte_id=None):
    """Crea el usuario con una contraseña temporal (que tiene que cambiar al entrar) y la devuelve."""
    usuario = (usuario or "").strip().lower()
    if not usuario.replace(".", "").replace("_", "").isalnum() or len(usuario) < 3:
        raise ValueError("El usuario tiene que tener 3 o más letras/números (se permiten . y _).")
    if rol not in ROLES:
        raise ValueError("Rol inválido.")
    clave = secrets.token_urlsafe(9)
    with closing(con()) as c, c:
        if c.execute("SELECT 1 FROM usuarios WHERE usuario=?", (usuario,)).fetchone():
            raise ValueError("Ese usuario ya existe.")
        c.execute("INSERT INTO usuarios (usuario, nombre, clave_hash, admin, rol) VALUES (?,?,?,0,'analista')",
                  (usuario, nombre.strip()[:80], ph.hash(clave)))
    cambiar_rol(usuario, rol, transporte_id)
    return clave


def _mail_ok(m):
    m = (m or "").strip().lower()
    if m and not re.fullmatch(r"[^@\s,;]+@[^@\s,;]+\.[a-z]{2,}", m):
        raise ValueError("Revisá el mail (ej. nombre@empresa.com).")
    return m or None


def guardar_datos(usuario, mail=None, jrt=None):
    """Mail del usuario y, si es analista, el JRT que le corresponde ('' = ninguno)."""
    m = _mail_ok(mail)
    with closing(con()) as c, c:
        u = c.execute("SELECT rol FROM usuarios WHERE usuario=?", (usuario,)).fetchone()
        if not u:
            raise ValueError("No existe ese usuario.")
        j = (jrt or "").strip().lower() or None
        if j and not c.execute("SELECT 1 FROM usuarios WHERE usuario=? AND rol='jrt' AND activo=1", (j,)).fetchone():
            raise ValueError("Ese JRT no existe o no tiene rol JRT.")
        c.execute("UPDATE usuarios SET mail=?, jrt=? WHERE usuario=?", (m, j if u["rol"] == "analista" else None, usuario))


# ------------------------------------------------------------------ suplente (vacaciones)
# Cada usuario elige quién lo cubre y desde / hasta cuándo. Mientras dure, los mails que le tocan a él también le
# llegan al suplente (al JRT: las solicitudes de desbloqueo; al analista: las copias). Al JRT lo cubre otro JRT o un
# administrador (tienen que poder aprobar); al analista, cualquier usuario activo.
def candidatos_suplente(usuario):
    yo = datos(usuario)
    if not yo:
        return []
    roles = ("jrt", "admin") if yo["rol"] == "jrt" else ("jrt", "admin", "analista")
    with closing(con()) as c:
        return [dict(r) for r in c.execute(
            f"SELECT usuario, nombre, rol, mail FROM usuarios WHERE activo=1 AND usuario<>? AND rol IN ({','.join('?' * len(roles))}) "
            "ORDER BY nombre, usuario", (usuario, *roles))]


def guardar_suplente(usuario, suplente, desde="", hasta=""):
    """suplente '' = nadie. desde / hasta = AAAA-MM-DD (vacío = desde ya / hasta que lo saque)."""
    s = (suplente or "").strip().lower() or None
    desde, hasta = (desde or "").strip()[:10] or None, (hasta or "").strip()[:10] or None
    for f in (desde, hasta):
        if f and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", f):
            raise ValueError("Revisá las fechas.")
    if desde and hasta and hasta < desde:
        raise ValueError("La fecha «hasta» es anterior a «desde».")
    if s and s not in {x["usuario"] for x in candidatos_suplente(usuario)}:
        raise ValueError("Ese usuario no puede cubrirte (a un JRT lo cubre otro JRT o un administrador).")
    with closing(con()) as c, c:
        c.execute("UPDATE usuarios SET suplente=?, suplente_desde=?, suplente_hasta=? WHERE usuario=?",
                  (s, desde if s else None, hasta if s else None, usuario))


def suplente_activo(usuario, hoy=None):
    """El usuario que hoy cubre a `usuario` ({usuario, nombre, mail, desde, hasta}) o None."""
    from . import db
    hoy = hoy or db.hoy()
    with closing(con()) as c:
        r = c.execute("""SELECT s.usuario, s.nombre, s.mail, u.suplente_desde AS desde, u.suplente_hasta AS hasta
                         FROM usuarios u JOIN usuarios s ON s.usuario = u.suplente AND s.activo = 1
                         WHERE u.usuario=?""", (usuario,)).fetchone()
    if not r or (r["desde"] and hoy < r["desde"]) or (r["hasta"] and hoy > r["hasta"]):
        return None
    return dict(r)


def mails_de(usuarios):
    """Mails de esos usuarios (dicts con usuario/mail) más los de quien los esté cubriendo hoy."""
    salida = []
    for x in usuarios:
        if x.get("mail"):
            salida.append(x["mail"])
        s = suplente_activo(x["usuario"])
        if s and s.get("mail"):
            salida.append(s["mail"])
    return salida


def _norm_nombre(s):
    import unicodedata
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", s).split())


def jrt_por_nombre(nombre):
    """El usuario JRT cuyo nombre (o usuario) coincide con el JRT del maestro («Javier Perret» = «javier perret»)."""
    n = _norm_nombre(nombre)
    if not n:
        return None
    for j in jrts():
        if n in (_norm_nombre(j["nombre"]), _norm_nombre(j["usuario"])):
            return j
    return None


def jrts():
    """Usuarios JRT activos: [{usuario, nombre, mail}]."""
    with closing(con()) as c:
        return [dict(r) for r in c.execute("SELECT usuario, nombre, mail FROM usuarios WHERE rol='jrt' AND activo=1 ORDER BY nombre, usuario")]


def analistas_de(jrt):
    with closing(con()) as c:
        return [dict(r) for r in c.execute("SELECT usuario, nombre, mail FROM usuarios WHERE rol='analista' AND activo=1 AND jrt=?", (jrt,))]


def datos(usuario):
    with closing(con()) as c:
        r = c.execute("SELECT usuario, nombre, rol, mail, jrt, suplente, suplente_desde, suplente_hasta FROM usuarios WHERE usuario=?",
                      (usuario,)).fetchone()
    return dict(r) if r else None


def blanquear(usuario):
    clave = secrets.token_urlsafe(9)
    with closing(con()) as c, c:
        c.execute("UPDATE usuarios SET clave_hash=?, cambiar_clave=1 WHERE usuario=?", (ph.hash(clave), usuario))
        c.execute("DELETE FROM sesiones WHERE usuario=?", (usuario,))
    return clave


def _otras_tablas(sql, args):
    """bases.jrt vive en la base del disponible (puede ser otro archivo que la de usuarios)."""
    from . import db
    try:
        with closing(db.con()) as c, c:
            c.execute(sql, args)
    except Exception as e:                        # noqa: BLE001 — base vieja sin la columna
        print(f"[auth] {e}", flush=True)


def renombrar(usuario, nuevo=None, nombre=None):
    """Cambia el nombre visible y, si viene, el usuario (login). Arrastra las referencias (JRT de analistas, suplentes, bases)."""
    nuevo = (nuevo or "").strip().lower() or usuario
    with closing(con()) as c, c:
        if not c.execute("SELECT 1 FROM usuarios WHERE usuario=?", (usuario,)).fetchone():
            raise ValueError("No existe ese usuario.")
        if nombre is not None:
            c.execute("UPDATE usuarios SET nombre=? WHERE usuario=?", ((nombre or "").strip()[:80], usuario))
        if nuevo != usuario:
            if not nuevo.replace(".", "").replace("_", "").isalnum() or len(nuevo) < 3:
                raise ValueError("El usuario tiene que tener 3 o más letras/números (se permiten . y _).")
            if c.execute("SELECT 1 FROM usuarios WHERE usuario=?", (nuevo,)).fetchone():
                raise ValueError(f"Ya existe el usuario «{nuevo}».")
            c.execute("UPDATE usuarios SET usuario=? WHERE usuario=?", (nuevo, usuario))
            c.execute("UPDATE sesiones SET usuario=? WHERE usuario=?", (nuevo, usuario))
            c.execute("UPDATE usuarios SET jrt=? WHERE jrt=?", (nuevo, usuario))
            c.execute("UPDATE usuarios SET suplente=? WHERE suplente=?", (nuevo, usuario))
    if nuevo != usuario:
        _otras_tablas("UPDATE bases SET jrt=? WHERE jrt=?", (nuevo, usuario))
    return nuevo


def borrar(usuario):
    """Borra el usuario (lo que hizo sigue en el Registro con su nombre). No deja borrar al último administrador."""
    with closing(con()) as c, c:
        x = c.execute("SELECT rol FROM usuarios WHERE usuario=?", (usuario,)).fetchone()
        if not x:
            raise ValueError("No existe ese usuario.")
        if x["rol"] == "admin" and c.execute("SELECT COUNT(*) FROM usuarios WHERE rol='admin' AND activo=1 AND usuario<>?",
                                            (usuario,)).fetchone()[0] == 0:
            raise ValueError("Es el único administrador: no se puede borrar.")
        c.execute("DELETE FROM sesiones WHERE usuario=?", (usuario,))
        c.execute("UPDATE usuarios SET jrt=NULL WHERE jrt=?", (usuario,))
        c.execute("UPDATE usuarios SET suplente=NULL, suplente_desde=NULL, suplente_hasta=NULL WHERE suplente=?", (usuario,))
        c.execute("DELETE FROM usuarios WHERE usuario=?", (usuario,))
    _otras_tablas("UPDATE bases SET jrt=NULL WHERE jrt=?", (usuario,))


def activar(usuario, activo):
    with closing(con()) as c, c:
        c.execute("UPDATE usuarios SET activo=? WHERE usuario=?", (1 if activo else 0, usuario))
        if not activo:
            c.execute("DELETE FROM sesiones WHERE usuario=?", (usuario,))


VISTAS = ("clasica", "solapas")


def anchos(usuario):
    """{tabla: {columna: px}} que guardó el usuario."""
    with closing(con()) as c:
        r = c.execute("SELECT anchos FROM usuarios WHERE usuario=?", (usuario,)).fetchone()
    try:
        d = json.loads(r[0]) if r and r[0] else {}
    except ValueError:
        d = {}
    return d if isinstance(d, dict) else {}


def guardar_anchos(usuario, tabla, cols):
    """Guarda los anchos de UNA tabla (cols vacío/None = volver al automático). Con topes, que viene del navegador."""
    tabla = str(tabla or "").strip()[:120]
    if not tabla:
        raise ValueError("Falta la tabla.")
    limpio = {}
    for k, v in list((cols or {}).items())[:80]:
        try:
            px = int(float(v))
        except (TypeError, ValueError):
            continue
        if str(k).strip():
            limpio[str(k).strip()[:60]] = max(30, min(1500, px))
    d = anchos(usuario)
    if limpio:
        d[tabla] = limpio
    else:
        d.pop(tabla, None)
    if len(d) > 150:                              # tope: se van las más viejas
        d = dict(list(d.items())[-150:])
    with closing(con()) as c, c:
        c.execute("UPDATE usuarios SET anchos=? WHERE usuario=?", (json.dumps(d, ensure_ascii=False), usuario))
    return d


def guardar_cliente_corto(usuario, corto):
    with closing(con()) as c, c:
        c.execute("UPDATE usuarios SET cliente_corto=? WHERE usuario=?", (1 if corto else 0, usuario))


def guardar_vista(usuario, vista):
    if vista not in VISTAS:
        raise ValueError("Vista inválida.")
    with closing(con()) as c, c:
        c.execute("UPDATE usuarios SET vista=? WHERE usuario=?", (vista, usuario))
