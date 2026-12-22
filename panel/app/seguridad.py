"""Seguridad del login (2026-12-22): recuperar la contraseña por mail y verificación en dos pasos (2FA).

Recuperar contraseña
- «¿Olvidaste tu contraseña?» → usuario o mail. SIEMPRE la misma respuesta (no se revela si existe) y el mail sale en
  segundo plano (el tiempo de respuesta tampoco lo delata). Link de un solo uso, vence en 30 minutos; en la base solo
  queda el SHA-256 del token. Pedidos limitados por IP y por usuario. Al usarlo: contraseña nueva, se cierran todas las
  sesiones del usuario y los otros links pendientes dejan de servir. NO saltea el 2FA (lo pide igual al entrar).
- El mail de recuperación va solo al usuario (sin la copia a los administradores que llevan los demás mails).

2FA (contraseña de un solo uso, TOTP RFC 6238: Google Authenticator, Microsoft Authenticator, Authy…)
- Cada usuario lo activa en Mi cuenta (QR + confirmar con un código). Secreto cifrado con la clave del servidor
  (secretos.cifrar). 10 códigos de emergencia de un solo uso (solo su hash) por si pierde el celular.
- Al entrar: contraseña OK → paso 2 con un token de 5 minutos y 5 intentos (cookie aparte); recién con el código se
  crea la sesión. Anti-repetición: un código ya usado no vuelve a servir.
- El admin puede quitarle el 2FA a un usuario (celular perdido) y hacerlo obligatorio para todos.
"""
import base64
import hashlib
import hmac
import json
import re
import secrets
import struct
import threading
import time
from contextlib import closing
from urllib.parse import quote

from . import auth, mail, registro, secretos

EMISOR = "Disponible"
PASO = 30
RECUPERO_MIN = 30
PRE_MIN, PRE_INTENTOS = 5, 5
PEDIDOS_IP, PEDIDOS_VENTANA = 5, 15 * 60


def iniciar():
    with closing(auth.con()) as c, c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS recuperos (token_hash TEXT PRIMARY KEY, usuario TEXT NOT NULL, creado REAL NOT NULL,
            vence REAL NOT NULL, usado REAL, ip TEXT);
        CREATE TABLE IF NOT EXISTS recupero_pedidos (ip TEXT NOT NULL, cuando REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS login_2fa (token_hash TEXT PRIMARY KEY, usuario TEXT NOT NULL, vence REAL NOT NULL,
            intentos INTEGER NOT NULL DEFAULT 0);
        """)
        cols = {r["name"] for r in c.execute("PRAGMA table_info(usuarios)")}
        for col, tipo in (("totp_secreto", "TEXT"), ("totp_pendiente", "TEXT"), ("totp_activo", "INTEGER NOT NULL DEFAULT 0"),
                          ("totp_codigos", "TEXT"), ("totp_paso", "INTEGER NOT NULL DEFAULT 0")):
            if col not in cols:
                c.execute(f"ALTER TABLE usuarios ADD COLUMN {col} {tipo}")


def _h(x):
    return hashlib.sha256(x.encode()).hexdigest()


# ------------------------------------------------------------------ recuperar contraseña
def pedir_recupero(identificador, ip):
    """Manda (en segundo plano) el link para elegir una contraseña nueva, si el usuario existe, está activo y tiene mail.
    No devuelve nada: la respuesta al navegador es siempre la misma."""
    ident = (identificador or "").strip().lower()[:120]
    ahora = time.time()
    with closing(auth.con()) as c, c:
        c.execute("DELETE FROM recupero_pedidos WHERE cuando < ?", (ahora - PEDIDOS_VENTANA,))
        c.execute("DELETE FROM recuperos WHERE vence < ?", (ahora - 86400,))
        if c.execute("SELECT COUNT(*) FROM recupero_pedidos WHERE ip=?", (ip,)).fetchone()[0] >= PEDIDOS_IP:
            return
        c.execute("INSERT INTO recupero_pedidos VALUES (?,?)", (ip, ahora))
        if not ident:
            return
        u = c.execute("SELECT usuario, nombre, mail FROM usuarios WHERE activo=1 AND (usuario=? OR lower(mail)=?)",
                      (ident, ident)).fetchall()
        if len(u) != 1 or not u[0]["mail"]:
            return
        u = dict(u[0])
        # uno cada 2 minutos por usuario (si no, cualquiera le llena la casilla)
        if c.execute("SELECT 1 FROM recuperos WHERE usuario=? AND creado > ?", (u["usuario"], ahora - 120)).fetchone():
            return
        token = secrets.token_urlsafe(32)
        c.execute("UPDATE recuperos SET usado=? WHERE usuario=? AND usado IS NULL", (ahora, u["usuario"]))   # el anterior ya no sirve
        c.execute("INSERT INTO recuperos VALUES (?,?,?,?,NULL,?)", (_h(token), u["usuario"], ahora, ahora + RECUPERO_MIN * 60, ip))
    link = mail.enlace(f"/panel/recuperar/{token}")
    if not link:
        return
    nombre = u["nombre"] or u["usuario"]
    html = (f"<p>Hola {nombre}:</p><p>Pediste una contraseña nueva para el <b>Disponible de unidades</b> (usuario <b>{u['usuario']}</b>).</p>"
            f'<p><a href="{link}" style="display:inline-block;background:#1f7a4d;color:#fff;padding:.6rem 1rem;border-radius:6px;text-decoration:none">'
            f"Elegir contraseña nueva</a></p><p>El link sirve <b>una sola vez</b> y vence en {RECUPERO_MIN} minutos.</p>"
            "<p style=\"color:#888\">Si no lo pediste vos, ignorá este mail: tu contraseña no cambia.</p>")
    texto = (f"Hola {nombre}: pediste una contraseña nueva para el Disponible de unidades (usuario {u['usuario']}).\n"
             f"Entrá acá (sirve una vez, vence en {RECUPERO_MIN} minutos): {link}\nSi no lo pediste vos, ignorá este mail.")
    threading.Thread(target=mail.enviar, args=(u["mail"], "Disponible: elegir contraseña nueva", html, texto),
                     kwargs={"copia_admin": False}, daemon=True).start()
    registro.anotar("pidio_recupero_clave", u["usuario"], "usuario", None, ip=ip)


def usuario_de_recupero(token):
    with closing(auth.con()) as c:
        r = c.execute("SELECT usuario FROM recuperos WHERE token_hash=? AND usado IS NULL AND vence > ?",
                      (_h(token or ""), time.time())).fetchone()
    return r["usuario"] if r else None


def usar_recupero(token, nueva, repetida, ip):
    """Devuelve (usuario, None) o (None, error)."""
    if len(nueva or "") < 10:
        return None, "La contraseña nueva tiene que tener al menos 10 caracteres."
    if nueva != repetida:
        return None, "Las dos contraseñas no coinciden."
    ahora = time.time()
    with closing(auth.con()) as c, c:
        r = c.execute("SELECT usuario FROM recuperos WHERE token_hash=? AND usado IS NULL AND vence > ?", (_h(token or ""), ahora)).fetchone()
        if not r:
            return None, "El link ya se usó o venció. Pedí uno nuevo."
        usuario = r["usuario"]
        c.execute("UPDATE usuarios SET clave_hash=?, cambiar_clave=0 WHERE usuario=? AND activo=1", (auth.ph.hash(nueva), usuario))
        c.execute("UPDATE recuperos SET usado=? WHERE usuario=? AND usado IS NULL", (ahora, usuario))
        c.execute("DELETE FROM sesiones WHERE usuario=?", (usuario,))          # cualquier sesión abierta se cierra
        c.execute("DELETE FROM login_fallos WHERE ip=?", (ip,))
    registro.anotar("recupero_clave", usuario, "usuario", None, ip=ip)
    return usuario, None


# ------------------------------------------------------------------ TOTP
def _totp(secreto_b32, paso):
    k = base64.b32decode(secreto_b32 + "=" * (-len(secreto_b32) % 8))
    d = hmac.new(k, struct.pack(">Q", paso), hashlib.sha1).digest()
    o = d[-1] & 0x0F
    return "%06d" % ((struct.unpack(">I", d[o:o + 4])[0] & 0x7FFFFFFF) % 1_000_000)


def _paso_valido(secreto_b32, codigo, ultimo=0):
    """Paso (time step) en que el código es válido (±30 s de tolerancia) y posterior al último usado; si no, None."""
    codigo = re.sub(r"\D", "", codigo or "")
    if len(codigo) != 6:
        return None
    ahora = int(time.time() // PASO)
    for p in (ahora - 1, ahora, ahora + 1):
        if p > (ultimo or 0) and hmac.compare_digest(_totp(secreto_b32, p), codigo):
            return p
    return None


def _datos(usuario):
    with closing(auth.con()) as c:
        r = c.execute("SELECT usuario, nombre, totp_secreto, totp_pendiente, totp_activo, totp_codigos, totp_paso FROM usuarios WHERE usuario=?",
                      (usuario,)).fetchone()
    return dict(r) if r else None


def tiene_2fa(usuario):
    d = _datos(usuario)
    return bool(d and d["totp_activo"])


def obligatoria():
    return secretos.get("2fa_obligatoria", "0") == "1"


def poner_obligatoria(si, por):
    secretos.poner("2fa_obligatoria", "1" if si else "0", por)
    registro.anotar("2fa_obligatoria", por, "admin", None, valor="sí" if si else "no")


def empezar_2fa(usuario):
    """Secreto nuevo (pendiente hasta confirmar con un código). → (secreto, uri otpauth)."""
    s = base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
    with closing(auth.con()) as c, c:
        c.execute("UPDATE usuarios SET totp_pendiente=? WHERE usuario=?", (secretos.cifrar(s), usuario))
    return s, uri(usuario, s)


def pendiente(usuario):
    d = _datos(usuario)
    if not d or not d["totp_pendiente"]:
        return None
    s = secretos.descifrar(d["totp_pendiente"])
    return s, uri(usuario, s)


def uri(usuario, s):
    etiqueta = quote(f"{EMISOR}:{usuario}")
    return f"otpauth://totp/{etiqueta}?secret={s}&issuer={quote(EMISOR)}&algorithm=SHA1&digits=6&period={PASO}"


def _codigos_nuevos():
    alfa = "abcdefghjkmnpqrstuvwxyz23456789"
    cods = ["".join(secrets.choice(alfa) for _ in range(4)) + "-" + "".join(secrets.choice(alfa) for _ in range(4)) for _ in range(10)]
    return cods, json.dumps([_h(x) for x in cods])


def confirmar_2fa(usuario, codigo):
    """Activa el 2FA si el código del secreto pendiente es correcto. → (códigos de emergencia, None) o (None, error)."""
    d = _datos(usuario)
    if not d or not d["totp_pendiente"]:
        return None, "Empezá de nuevo: tocá «Activar»."
    s = secretos.descifrar(d["totp_pendiente"])
    p = _paso_valido(s, codigo)
    if p is None:
        return None, "El código no es correcto. Fijate que la hora del celular esté bien y probá con el que sigue."
    cods, hashes = _codigos_nuevos()
    with closing(auth.con()) as c, c:
        c.execute("""UPDATE usuarios SET totp_secreto=?, totp_pendiente=NULL, totp_activo=1, totp_codigos=?, totp_paso=?
                     WHERE usuario=?""", (d["totp_pendiente"], hashes, p, usuario))
    registro.anotar("activo_2fa", usuario, "usuario", None)
    return cods, None


def _verificar(usuario, codigo):
    """Código de la app o de emergencia. → (True, tipo) / (False, None). Consume el de emergencia y marca el paso usado."""
    d = _datos(usuario)
    if not d or not d["totp_activo"] or not d["totp_secreto"]:
        return False, None
    s = secretos.descifrar(d["totp_secreto"])
    p = _paso_valido(s, codigo, d["totp_paso"])
    if p is not None:
        with closing(auth.con()) as c, c:
            c.execute("UPDATE usuarios SET totp_paso=? WHERE usuario=? AND totp_paso < ?", (p, usuario, p))
        return True, "app"
    limpio = (codigo or "").strip().lower().replace(" ", "")
    if re.fullmatch(r"[a-z0-9]{4}-?[a-z0-9]{4}", limpio):
        limpio = limpio[:4] + "-" + limpio[-4:]
        hs = json.loads(d["totp_codigos"] or "[]")
        if _h(limpio) in hs:
            hs.remove(_h(limpio))
            with closing(auth.con()) as c, c:
                c.execute("UPDATE usuarios SET totp_codigos=? WHERE usuario=?", (json.dumps(hs), usuario))
            registro.anotar("uso_codigo_emergencia", usuario, "usuario", None, quedan=len(hs))
            return True, "emergencia"
    return False, None


def codigos_restantes(usuario):
    d = _datos(usuario)
    return len(json.loads(d["totp_codigos"] or "[]")) if d else 0


def regenerar_codigos(usuario, codigo):
    ok, _ = _verificar(usuario, codigo)
    if not ok:
        return None, "El código no es correcto."
    cods, hashes = _codigos_nuevos()
    with closing(auth.con()) as c, c:
        c.execute("UPDATE usuarios SET totp_codigos=? WHERE usuario=?", (hashes, usuario))
    return cods, None


def desactivar_2fa(usuario, clave, codigo):
    """El propio usuario: con su contraseña y un código."""
    with closing(auth.con()) as c:
        u = c.execute("SELECT clave_hash FROM usuarios WHERE usuario=?", (usuario,)).fetchone()
    try:
        auth.ph.verify(u["clave_hash"], clave or "")
    except Exception:                            # noqa: BLE001
        return "La contraseña no es correcta."
    ok, _ = _verificar(usuario, codigo)
    if not ok:
        return "El código no es correcto."
    if obligatoria():
        return "La verificación en dos pasos es obligatoria: no se puede desactivar (sí podés volver a configurarla con otro celular: pedíselo a un administrador)."
    _quitar(usuario)
    registro.anotar("quito_2fa", usuario, "usuario", None)
    return None


def quitar_por_admin(usuario, por):
    _quitar(usuario)
    with closing(auth.con()) as c, c:
        c.execute("DELETE FROM sesiones WHERE usuario=?", (usuario,))
    registro.anotar("quito_2fa", por, "admin", None, usuario=usuario)


def _quitar(usuario):
    with closing(auth.con()) as c, c:
        c.execute("""UPDATE usuarios SET totp_secreto=NULL, totp_pendiente=NULL, totp_activo=0, totp_codigos=NULL, totp_paso=0
                     WHERE usuario=?""", (usuario,))


# ------------------------------------------------------------------ login en dos pasos
def crear_pre(usuario):
    """Contraseña OK y el usuario tiene 2FA: token del paso 2 (5 minutos, 5 intentos)."""
    t = secrets.token_urlsafe(32)
    with closing(auth.con()) as c, c:
        c.execute("DELETE FROM login_2fa WHERE vence < ? OR usuario=?", (time.time(), usuario))
        c.execute("INSERT INTO login_2fa VALUES (?,?,?,0)", (_h(t), usuario, time.time() + PRE_MIN * 60))
    return t


def usuario_pre(token):
    with closing(auth.con()) as c:
        r = c.execute("SELECT usuario FROM login_2fa WHERE token_hash=? AND vence > ? AND intentos < ?",
                      (_h(token or ""), time.time(), PRE_INTENTOS)).fetchone()
    return r["usuario"] if r else None


def completar_pre(token, codigo, ip):
    """→ (sesión, tipo, None) o (None, None, error). Cada código mal suma a los intentos y a los fallos de la IP."""
    usuario = usuario_pre(token)
    if not usuario:
        return None, None, "Se venció el paso 2 (5 minutos). Ingresá de nuevo."
    ok, tipo = _verificar(usuario, codigo)
    with closing(auth.con()) as c, c:
        if not ok:
            c.execute("UPDATE login_2fa SET intentos=intentos+1 WHERE token_hash=?", (_h(token),))
            c.execute("INSERT INTO login_fallos VALUES (?,?)", (ip, time.time()))
            quedan = PRE_INTENTOS - c.execute("SELECT intentos FROM login_2fa WHERE token_hash=?", (_h(token),)).fetchone()[0]
            return None, None, ("Código incorrecto." + (f" Te quedan {quedan} intento(s)." if quedan > 0 else " Ingresá de nuevo."))
        c.execute("DELETE FROM login_2fa WHERE token_hash=?", (_h(token),))
    return auth.crear_sesion(usuario, ip), tipo, None
