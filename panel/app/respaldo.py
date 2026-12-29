"""Backup diario de la base (transportes, unidades, movimientos, usos, bloqueos, GCG y usuarios).

Copia con la API de backup de SQLite (consistente aunque se esté usando) a /data/respaldos/ (mismo volumen Docker que
la base): NO al NAS, porque el share de Samba es de acceso invitado y la base tiene datos personales y hashes de
contraseñas. Cubre errores y borrados; no cubre perder el disco. Se guardan los últimos 30 días.
El registro de operaciones va aparte (una base por año): ver _registro().
"""
import gzip
import os
import shutil
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

from . import db

CARPETA = Path(db.DB).parent / "respaldos"
DIAS = int(os.environ.get("RESPALDO_DIAS", "30"))
DIAS_REGISTRO = 10                              # el registro no cambia lo ya escrito: con pocas copias alcanza


def respaldar():
    CARPETA.mkdir(parents=True, exist_ok=True)
    destino = CARPETA / f"panel-{datetime.now():%Y%m%d}.db"
    if destino.exists():
        return None
    tmp = destino.with_suffix(".tmp")
    src, dst = sqlite3.connect(db.DB), sqlite3.connect(tmp)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    tmp.rename(destino)
    try:                                         # los mensajes viven en su propia base (mensajes.py)
        from . import mensajes
        mensajes.respaldar(CARPETA / f"mensajes-{datetime.now():%Y%m%d}.db")
    except Exception as e:                       # noqa: BLE001
        print(f"[respaldo] mensajes: {e}", flush=True)
    try:
        _registro()
    except Exception as e:                       # noqa: BLE001
        print(f"[respaldo] registro: {e}", flush=True)
    for patron, cuantos in (("panel-*.db", DIAS), ("mensajes-*.db", DIAS), ("registro-dia-*.db.gz", DIAS_REGISTRO)):
        for viejo in sorted(CARPETA.glob(patron))[:-cuantos]:
            viejo.unlink()
    return destino


def _registro():
    """El año en curso, comprimido, los últimos días. Un año cerrado se copia una sola vez (y de nuevo solo si cambió)."""
    from . import registro
    este = int(db.hoy()[:4])
    for anio in registro.anios():
        destino = CARPETA / (f"registro-dia-{datetime.now():%Y%m%d}.db.gz" if anio == este else f"registro-{anio}-completo.db.gz")
        with closing(registro.con(anio)) as src:
            marca = str(src.execute("SELECT COUNT(*) || '-' || COALESCE(MAX(id), 0) FROM registro").fetchone()[0])
            nota = destino.with_suffix(".txt")
            if anio != este and destino.exists() and nota.exists() and nota.read_text() == marca:
                continue
            tmp, gz = CARPETA / "registro.tmp", CARPETA / "registro.gz.tmp"
            with closing(sqlite3.connect(tmp)) as dst:
                src.backup(dst)
        with open(tmp, "rb") as f, gzip.open(gz, "wb", compresslevel=6) as g:
            shutil.copyfileobj(f, g)
        tmp.unlink()
        gz.rename(destino)
        if anio != este:
            nota.write_text(marca)


def _bucle():
    while True:
        try:
            r = respaldar()
            if r:
                print(f"[respaldo] {r.name} ({r.stat().st_size // 1024} KB)", flush=True)
        except Exception as e:                     # nunca tirar el panel por el backup
            print(f"[respaldo] error: {e}", flush=True)
        time.sleep(3600)


def iniciar():
    threading.Thread(target=_bucle, name="respaldo-db", daemon=True).start()
