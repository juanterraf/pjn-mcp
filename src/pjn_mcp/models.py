"""Modelos de dominio compartidos por todos los módulos de pjn-mcp.

Estos dataclasses son el contrato entre la capa de parsing (HTML → datos), la
capa de seguimiento (SQLite) y el servidor MCP. No dependen de Playwright ni de
ninguna librería de red: son datos puros, serializables a dict para las tools.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from enum import Enum


class SessionStatus(str, Enum):
    """Estado de la sesión SCW detectado a partir de una respuesta HTML/URL."""

    ACTIVE = "active"           # homePrivado/consultaListaRelacionados con ViewState y expedientes
    EXPIRED = "expired"         # redirect a sso.pjn.gov.ar o pantalla de login Keycloak
    PUBLIC_CAPTCHA = "captcha"  # cayó a la consulta pública (home.seam) con captcha
    UNKNOWN = "unknown"         # no se pudo determinar


@dataclass(frozen=True, slots=True)
class Expediente:
    """Una fila de la "Lista de Expedientes Relacionados" (homePrivado.seam).

    `numero` es el texto crudo de la columna Expediente (ej. "CNE 008485/2019",
    "026793/2012"). `ultima_actuacion` es la fecha dd/MM/yyyy de la columna clave
    "Últ. Act." usada para detectar novedades. `row_index` es el índice 0-based de
    la fila en la página actual, necesario para construir el postback de detalle.
    """

    numero: str
    dependencia: str
    caratula: str
    situacion: str
    ultima_actuacion: str
    row_index: int = -1

    @property
    def clave(self) -> str:
        """Identificador estable del expediente para el seguimiento local.

        Se normaliza el texto de la columna Expediente (colapsa espacios y pasa a
        mayúsculas) para que sea estable entre snapshots aunque cambie el padding.
        """
        return " ".join(self.numero.split()).upper()

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class Movimiento:
    """Una actuación/movimiento de la ficha de detalle del expediente.

    Mapea una fila de la tabla ``expediente:action-table``: OFICINA, FECHA, TIPO,
    DESCRIPCIÓN/DETALLE y "A FS." (``foja``). ``documento_url`` es el enlace al
    documento asociado (``/scw/viewer.seam?id=...&tipoDoc=...``) cuando la actuación
    lo tiene; vacío si no hay documento descargable.
    """

    fecha: str
    tipo: str
    detalle: str
    oficina: str = ""
    foja: str = ""
    documento_url: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class DetalleExpediente:
    """Detalle de un expediente: cabecera + movimientos."""

    numero: str
    caratula: str
    dependencia: str
    situacion: str
    jurisdiccion: str = ""
    movimientos: list[Movimiento] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        return d


@dataclass(frozen=True, slots=True)
class Novedad:
    """Un expediente cuya "Últ. Act." cambió respecto del último snapshot."""

    clave: str
    numero: str
    caratula: str
    fecha_anterior: str | None
    fecha_nueva: str
    situacion_anterior: str | None = None
    situacion_nueva: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class ListaResult:
    """Resultado de parsear la lista de expedientes relacionados.

    `total_declarado` viene del contador "Se han encontrado un total de N
    expediente(s)." y permite validar que se trajo la lista completa (vs paginada).
    """

    expedientes: list[Expediente]
    total_declarado: int | None
    session: SessionStatus

    def to_dict(self) -> dict:
        return {
            "expedientes": [e.to_dict() for e in self.expedientes],
            "total_declarado": self.total_declarado,
            "session": self.session.value,
        }
