"""Capa de seguimiento local de expedientes en SQLite (sin red ni Playwright).

Este módulo guarda, de forma privada y local, el mínimo estado necesario para
detectar novedades entre dos consultas a la "Lista de Expedientes Relacionados"
de SCW: por cada expediente se persiste su clave normalizada, el número crudo, la
carátula, la última actuación (fecha dd/MM/yyyy) y la situación conocidas, más una
marca de "seguido". NUNCA se almacenan credenciales ni datos sensibles de sesión.

El diseño usa una única tabla ``expedientes`` con la clave como PK. La operación
:meth:`Tracker.seguir` marca el seguimiento sin pisar los datos de actuación, y
:meth:`Tracker.snapshot` actualiza los datos de actuación sin tocar la marca de
seguimiento. Toda consulta SQL usa parámetros ligados (jamás interpolación de
strings) para evitar inyección y problemas de escaping.
"""

from __future__ import annotations

import os
import sqlite3
import sys
from collections.abc import Iterable
from pathlib import Path

from pjn_mcp.models import Expediente, Novedad

__all__ = ["Tracker", "default_db_path"]


def default_db_path() -> Path:
    """Devuelve la ruta por defecto de la base de seguimiento.

    En Windows se usa ``%LOCALAPPDATA%/pjn-mcp/seguimiento.sqlite``; en el resto de
    plataformas ``~/.local/share/pjn-mcp/seguimiento.sqlite`` (respetando
    ``$XDG_DATA_HOME`` si está definido). No crea ningún directorio: solo construye
    la ruta. La creación del directorio queda a cargo de :class:`Tracker`.
    """
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA")
        root = Path(base) if base else Path.home() / "AppData" / "Local"
    else:
        base = os.environ.get("XDG_DATA_HOME")
        root = Path(base) if base else Path.home() / ".local" / "share"
    return root / "pjn-mcp" / "seguimiento.sqlite"


# Sentinela para distinguir "no se pasó db_path" de un valor explícito (incluido
# ":memory:"), sin evaluar default_db_path() en la firma del método.
_DEFAULT = object()


class Tracker:
    """Gestor de seguimiento local de expedientes sobre SQLite.

    Mantiene una única conexión por instancia (re-entrante para la misma
    ``db_path`` dentro del proceso). Es usable como context manager::

        with Tracker(":memory:") as tracker:
            tracker.seguir("CNE 008485/2019")

    Acepta la ruta especial ``":memory:"`` para tests en memoria. Para cualquier
    ruta de archivo se crea el directorio contenedor y el schema si no existen.
    """

    def __init__(self, db_path: str | os.PathLike[str] = _DEFAULT) -> None:  # type: ignore[assignment]
        """Abre (o crea) la base de seguimiento e inicializa el schema.

        :param db_path: Ruta al archivo SQLite. Si se omite, se usa
            :func:`default_db_path`. El valor especial ``":memory:"`` crea una base
            efímera en memoria (útil para tests).
        """
        if db_path is _DEFAULT:
            resolved = default_db_path()
        elif isinstance(db_path, (str, os.PathLike)) and str(db_path) == ":memory:":
            resolved = ":memory:"
        else:
            resolved = Path(db_path)

        if isinstance(resolved, Path):
            resolved.parent.mkdir(parents=True, exist_ok=True)
            target = str(resolved)
        else:
            target = resolved  # ":memory:"

        self.db_path: str = target
        self._conn = sqlite3.connect(target)
        self._conn.row_factory = sqlite3.Row
        self._configure()
        self._create_schema()

    # ----------------------------------------------------------------- setup
    def _configure(self) -> None:
        """Aplica PRAGMAs razonables para uso local concurrente."""
        # WAL mejora la concurrencia de lectura/escritura en archivos; en bases en
        # memoria SQLite lo ignora silenciosamente, así que es seguro aplicarlo.
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute("PRAGMA foreign_keys=ON")

    def _create_schema(self) -> None:
        """Crea la tabla de expedientes si todavía no existe."""
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS expedientes (
                clave            TEXT PRIMARY KEY,
                numero           TEXT NOT NULL DEFAULT '',
                caratula         TEXT NOT NULL DEFAULT '',
                ultima_actuacion TEXT,
                situacion        TEXT,
                seguido          INTEGER NOT NULL DEFAULT 0,
                updated_at       TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """
        )
        self._conn.commit()

    # ------------------------------------------------------------- lifecycle
    def close(self) -> None:
        """Cierra la conexión SQLite subyacente (idempotente)."""
        if self._conn is not None:
            self._conn.close()
            self._conn = None  # type: ignore[assignment]

    def __enter__(self) -> "Tracker":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    # -------------------------------------------------------------- helpers
    @staticmethod
    def _norm_clave(clave: str) -> str:
        """Normaliza una clave igual que :pyattr:`Expediente.clave`."""
        return " ".join(clave.split()).upper()

    # ------------------------------------------------------------- following
    def seguir(
        self,
        clave: str | Expediente,
        *,
        numero: str = "",
        caratula: str = "",
    ) -> None:
        """Marca un expediente como seguido (idempotente, vía UPSERT).

        Acepta tanto la **clave** (str) como un :class:`~pjn_mcp.models.Expediente`
        completo; en este último caso toma la clave, el número y la carátula del
        propio expediente (los kwargs ``numero``/``caratula`` los sobrescriben si se
        pasan no vacíos). Si el expediente ya existe, marca ``seguido=1`` y completa
        ``numero``/``caratula`` solo con valores no vacíos (no pisa datos de
        actuación previos ni borra el número/carátula existentes con strings vacíos).

        :param clave: Clave del expediente o un ``Expediente`` del que derivarla.
        :param numero: Número crudo opcional para registrar de entrada.
        :param caratula: Carátula opcional para registrar de entrada.
        """
        if isinstance(clave, Expediente):
            numero = numero or clave.numero
            caratula = caratula or clave.caratula
            clave = clave.clave
        key = self._norm_clave(clave)
        self._conn.execute(
            """
            INSERT INTO expedientes (clave, numero, caratula, seguido, updated_at)
            VALUES (?, ?, ?, 1, datetime('now'))
            ON CONFLICT(clave) DO UPDATE SET
                seguido    = 1,
                numero     = CASE WHEN excluded.numero   <> '' THEN excluded.numero   ELSE expedientes.numero   END,
                caratula   = CASE WHEN excluded.caratula <> '' THEN excluded.caratula ELSE expedientes.caratula END,
                updated_at = datetime('now')
            """,
            (key, numero, caratula),
        )
        self._conn.commit()

    def dejar_de_seguir(self, clave: str) -> None:
        """Desmarca el seguimiento de un expediente sin borrar su snapshot.

        Conserva la fila (y por ende ``ultima_actuacion``/``situacion``) para no
        perder el último estado conocido; solo pone ``seguido=0``.
        """
        key = self._norm_clave(clave)
        self._conn.execute(
            "UPDATE expedientes SET seguido = 0, updated_at = datetime('now') WHERE clave = ?",
            (key,),
        )
        self._conn.commit()

    def esta_siguiendo(self, clave: str) -> bool:
        """Indica si la clave está actualmente seguida."""
        key = self._norm_clave(clave)
        row = self._conn.execute(
            "SELECT seguido FROM expedientes WHERE clave = ?",
            (key,),
        ).fetchone()
        return bool(row is not None and row["seguido"])

    def seguidos(self) -> list[str]:
        """Devuelve las claves seguidas en orden estable (alfabético por clave)."""
        rows = self._conn.execute(
            "SELECT clave FROM expedientes WHERE seguido = 1 ORDER BY clave ASC",
        ).fetchall()
        return [row["clave"] for row in rows]

    # -------------------------------------------------------------- snapshot
    def snapshot(self, expedientes: Iterable[Expediente]) -> None:
        """Guarda/actualiza el estado de actuación de cada expediente recibido.

        Hace un UPSERT por clave de ``numero``, ``caratula``, ``ultima_actuacion`` y
        ``situacion`` SIN tocar la marca ``seguido``. Procesa TODOS los expedientes
        pasados, estén o no seguidos. Si dos expedientes comparten clave en el mismo
        lote, gana el último (orden de iteración).

        :param expedientes: Iterable de :class:`~pjn_mcp.models.Expediente`.
        """
        rows = [
            (exp.clave, exp.numero, exp.caratula, exp.ultima_actuacion, exp.situacion)
            for exp in expedientes
        ]
        self._conn.executemany(
            """
            INSERT INTO expedientes
                (clave, numero, caratula, ultima_actuacion, situacion, seguido, updated_at)
            VALUES (?, ?, ?, ?, ?, 0, datetime('now'))
            ON CONFLICT(clave) DO UPDATE SET
                numero           = excluded.numero,
                caratula         = excluded.caratula,
                ultima_actuacion = excluded.ultima_actuacion,
                situacion        = excluded.situacion,
                updated_at       = datetime('now')
            """,
            rows,
        )
        self._conn.commit()

    def last_seen(self, clave: str) -> dict | None:
        """Devuelve el último estado conocido de una clave, o ``None`` si no existe.

        :returns: ``{"ultima_actuacion", "situacion", "numero", "caratula"}`` o
            ``None`` si nunca se guardó (ni por seguimiento ni por snapshot).
        """
        key = self._norm_clave(clave)
        row = self._conn.execute(
            "SELECT numero, caratula, ultima_actuacion, situacion FROM expedientes WHERE clave = ?",
            (key,),
        ).fetchone()
        if row is None:
            return None
        return {
            "ultima_actuacion": row["ultima_actuacion"],
            "situacion": row["situacion"],
            "numero": row["numero"],
            "caratula": row["caratula"],
        }

    # ------------------------------------------------------------- novedades
    def detectar_novedades(
        self,
        expedientes: Iterable[Expediente],
        *,
        solo_seguidos: bool = True,
    ) -> list[Novedad]:
        """Compara la última actuación de cada expediente con lo persistido.

        Esta operación SOLO LEE: no modifica la base. Para persistir el nuevo estado
        hay que llamar a :meth:`snapshot` por separado.

        Reglas:

        * Si ``solo_seguidos=True`` se consideran únicamente las claves devueltas
          por :meth:`seguidos`.
        * Si una clave (que corresponde considerar) no tiene snapshot previo, se
          emite una :class:`~pjn_mcp.models.Novedad` "primera vez" con
          ``fecha_anterior=None`` y ``situacion_anterior=None``.
        * Si la fecha guardada difiere de la nueva, se emite una novedad con la
          fecha y situación anteriores y las nuevas.
        * Si la fecha guardada coincide con la nueva, no es novedad.

        :param expedientes: Iterable de :class:`~pjn_mcp.models.Expediente`.
        :param solo_seguidos: Restringe a las claves seguidas si es ``True``.
        :returns: Novedades en el mismo orden en que aparecen los expedientes.
        """
        seguidas = set(self.seguidos()) if solo_seguidos else None
        novedades: list[Novedad] = []

        for exp in expedientes:
            clave = exp.clave
            if seguidas is not None and clave not in seguidas:
                continue

            previo = self.last_seen(clave)
            if previo is None:
                # Primera vez que se ve esta clave: novedad inicial.
                novedades.append(
                    Novedad(
                        clave=clave,
                        numero=exp.numero,
                        caratula=exp.caratula,
                        fecha_anterior=None,
                        fecha_nueva=exp.ultima_actuacion,
                        situacion_anterior=None,
                        situacion_nueva=exp.situacion,
                    )
                )
                continue

            fecha_guardada = previo["ultima_actuacion"]
            if fecha_guardada != exp.ultima_actuacion:
                novedades.append(
                    Novedad(
                        clave=clave,
                        numero=exp.numero,
                        caratula=exp.caratula,
                        fecha_anterior=fecha_guardada,
                        fecha_nueva=exp.ultima_actuacion,
                        situacion_anterior=previo["situacion"],
                        situacion_nueva=exp.situacion,
                    )
                )
            # fecha igual -> no es novedad.

        return novedades
