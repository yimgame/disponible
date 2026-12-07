"""Usuarios del panel: contraseñas con Argon2id, sesiones en SQLite, freno a la fuerza bruta.

Roles (2026-12-07):
  admin     todo, incluidos los usuarios del panel
  jrt       todo lo del analista + APRUEBA las solicitudes de desbloqueo (Liberaciones)
  analista  todo (crono, asignar, transportes, importar…); en Liberaciones solicita, no aprueba
Los transportes (coordinadores) NO entran al panel: usan su link (token). Los roles viejos operador/consulta pasan a analista.
"""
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
        if "vista" not in cols:                       # preferencia de cada usuario: clasica | solapas
            c.execute("ALTER TABLE usuarios ADD COLUMN vista TEXT")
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
    """Devuelve el token de sesión o None. Tiempo parejo exista o no el usuario."""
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
        token = secrets.token_urlsafe(32)
        c.execute("DELETE FROM sesiones WHERE vence < ?", (time.time(),))
        c.execute("INSERT INTO sesiones VALUES (?,?,?)", (token, usuario, time.time() + SESION_HORAS * 3600))
        c.execute("UPDATE usuarios SET ultimo_ingreso=datetime('now') WHERE usuario=?", (usuario,))
        c.execute("DELETE FROM login_fallos WHERE ip=?", (ip,))
        return token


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
        return c.execute("""SELECT usuario, nombre, admin, rol, activo, ultimo_ingreso, mail, jrt FROM usuarios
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


def jrts():
    """Usuarios JRT activos: [{usuario, nombre, mail}]."""
    with closing(con()) as c:
        return [dict(r) for r in c.execute("SELECT usuario, nombre, mail FROM usuarios WHERE rol='jrt' AND activo=1 ORDER BY nombre, usuario")]


def analistas_de(jrt):
    with closing(con()) as c:
        return [dict(r) for r in c.execute("SELECT usuario, nombre, mail FROM usuarios WHERE rol='analista' AND activo=1 AND jrt=?", (jrt,))]


def datos(usuario):
    with closing(con()) as c:
        r = c.execute("SELECT usuario, nombre, rol, mail, jrt FROM usuarios WHERE usuario=?", (usuario,)).fetchone()
    return dict(r) if r else None


def blanquear(usuario):
    clave = secrets.token_urlsafe(9)
    with closing(con()) as c, c:
        c.execute("UPDATE usuarios SET clave_hash=?, cambiar_clave=1 WHERE usuario=?", (ph.hash(clave), usuario))
        c.execute("DELETE FROM sesiones WHERE usuario=?", (usuario,))
    return clave


def activar(usuario, activo):
    with closing(con()) as c, c:
        c.execute("UPDATE usuarios SET activo=? WHERE usuario=?", (1 if activo else 0, usuario))
        if not activo:
            c.execute("DELETE FROM sesiones WHERE usuario=?", (usuario,))


VISTAS = ("clasica", "solapas")


def guardar_vista(usuario, vista):
    if vista not in VISTAS:
        raise ValueError("Vista inválida.")
    with closing(con()) as c, c:
        c.execute("UPDATE usuarios SET vista=? WHERE usuario=?", (vista, usuario))
