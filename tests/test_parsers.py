"""Tests de los parsers HTML puros (sin navegador) de ``pjn_mcp.parsers``.

Cubren la detección de estado de sesión, el conteo del total declarado, el
parseo de la lista de expedientes relacionados y el parseo tolerante del
detalle. Los asserts son robustos: no dependen de PII concreta (el fixture es
sintético), sino de invariantes estructurales del contrato SCW.
"""

from __future__ import annotations

import re

from pjn_mcp.models import DetalleExpediente, SessionStatus
from pjn_mcp.parsers import (
    detect_session,
    parse_detalle,
    parse_lista_relacionados,
    parse_total_expedientes,
)

# Patrón de fecha dd/MM/yyyy (admite día/mes de 1 o 2 dígitos, como en el fixture).
_FECHA_RE = re.compile(r"^\d{1,2}/\d{1,2}/\d{4}$")


# --------------------------------------------------------------------------- #
# detect_session
# --------------------------------------------------------------------------- #
def test_detect_session_active(html_privado: str) -> None:
    """La página privada con ViewState y tabla :dataTable es ACTIVE."""
    assert detect_session(html_privado) is SessionStatus.ACTIVE


def test_detect_session_expired_por_url_y_html(html_sso: str) -> None:
    """El login Keycloak es EXPIRED tanto con URL SSO como solo por HTML."""
    assert (
        detect_session(html_sso, "https://sso.pjn.gov.ar/auth/realms/pjn/protocol/openid-connect/auth")
        is SessionStatus.EXPIRED
    )
    # También debe detectarse solo a partir del HTML (sin pasar URL).
    assert detect_session(html_sso) is SessionStatus.EXPIRED


def test_detect_session_public_captcha(html_captcha: str) -> None:
    """La consulta pública con widget pjn-captcha es PUBLIC_CAPTCHA."""
    assert detect_session(html_captcha) is SessionStatus.PUBLIC_CAPTCHA


def test_detect_session_unknown_para_html_vacio() -> None:
    """Un HTML sin señales claras cae en UNKNOWN."""
    assert detect_session("<html><body>hola</body></html>") is SessionStatus.UNKNOWN


# --------------------------------------------------------------------------- #
# parse_total_expedientes
# --------------------------------------------------------------------------- #
def test_parse_total_expedientes(html_privado: str) -> None:
    """El contador "total de N expediente(s)" se parsea como entero 10."""
    assert parse_total_expedientes(html_privado) == 10


def test_parse_total_expedientes_sin_contador() -> None:
    """Si no hay contador, devuelve None (no lanza)."""
    assert parse_total_expedientes("<html></html>") is None


# --------------------------------------------------------------------------- #
# parse_lista_relacionados
# --------------------------------------------------------------------------- #
def test_parse_lista_relacionados_estructura(html_privado: str) -> None:
    """Parsea las 10 filas, sesión ACTIVE y total declarado 10."""
    resultado = parse_lista_relacionados(html_privado)

    assert len(resultado.expedientes) == 10
    assert resultado.session is SessionStatus.ACTIVE
    assert resultado.total_declarado == 10


def test_parse_lista_relacionados_fila_cero(html_privado: str) -> None:
    """La fila 0 tiene row_index 0 y datos normalizados coherentes."""
    expedientes = parse_lista_relacionados(html_privado).expedientes
    primero = expedientes[0]

    assert primero.row_index == 0
    # La clave normaliza el padding: ni espacio inicial ni espacios dobles.
    assert primero.clave == primero.clave.strip()
    assert "  " not in primero.clave
    assert not primero.clave.startswith(" ")
    # Última actuación: fecha dd/MM/yyyy no vacía.
    assert primero.ultima_actuacion
    assert _FECHA_RE.match(primero.ultima_actuacion)


def test_parse_lista_relacionados_row_index_consecutivos(html_privado: str) -> None:
    """Los row_index son consecutivos 0..9 y respetan el orden del HTML."""
    expedientes = parse_lista_relacionados(html_privado).expedientes
    assert [e.row_index for e in expedientes] == list(range(10))


def test_parse_lista_relacionados_situaciones_no_vacias(html_privado: str) -> None:
    """Toda situación viene no vacía (columna obligatoria del contrato)."""
    expedientes = parse_lista_relacionados(html_privado).expedientes
    assert all(e.situacion.strip() for e in expedientes)


def test_parse_lista_relacionados_claves_normalizadas(html_privado: str) -> None:
    """Ninguna clave conserva espacio inicial ni espacios dobles."""
    expedientes = parse_lista_relacionados(html_privado).expedientes
    for exp in expedientes:
        assert exp.clave == exp.clave.strip()
        assert "  " not in exp.clave
        # La clave del fixture viene en mayúsculas (normalización upper).
        assert exp.clave == exp.clave.upper()


# --------------------------------------------------------------------------- #
# parse_detalle
# --------------------------------------------------------------------------- #
def test_parse_detalle_html_vacio_no_lanza() -> None:
    """Sobre un HTML trivial no lanza y devuelve un DetalleExpediente sin movimientos."""
    detalle = parse_detalle("<html></html>")
    assert isinstance(detalle, DetalleExpediente)
    assert detalle.movimientos == []


def test_parse_detalle_ficha_real(html_detalle: str) -> None:
    """Sobre la ficha real (sanitizada) extrae cabecera y las 15 actuaciones."""
    d = parse_detalle(html_detalle)
    # Cabecera (anclada a labels/ids estables detailCover/detailSituation/...).
    assert "010001/2020" in d.numero          # número tras <label>Expediente:</label>
    assert d.situacion == "EN DESPACHO"
    assert d.caratula                          # carátula no vacía (detailCover)
    assert d.dependencia                       # dependencia no vacía
    assert d.jurisdiccion                      # jurisdicción (detailCamera)
    # Actuaciones de expediente:action-table.
    assert len(d.movimientos) == 15
    m0 = d.movimientos[0]
    assert _FECHA_RE.match(m0.fecha)           # fecha dd/MM/yyyy
    assert m0.oficina                          # OFICINA no vacía
    assert m0.tipo                             # TIPO no vacío
    assert m0.documento_url.startswith("/scw/viewer.seam")  # enlace al documento


def test_parse_detalle_no_confunde_etiqueta_por_prefijo() -> None:
    """Regresión: 'Expedientes Relacionados' NO debe poblar numero (prefijo 'Expediente').

    El matcher de cabecera anclaba por prefijo y capturaba 'Expedientes Relacionados'
    como si fuera el campo 'Expediente'. Con límite de palabra, ese texto se ignora y,
    si está la etiqueta real, se toma su valor.
    """
    html = (
        "<html><body>"
        "<h2>Lista de Expedientes Relacionados</h2>"
        "<div>Expediente: 12345/2024</div>"
        "<div>Carátula: ACTOR C/ DEMANDADO S/MATERIA</div>"
        "</body></html>"
    )
    detalle = parse_detalle(html)
    # No debe arrastrar basura del título "Expedientes Relacionados".
    assert "Relacionados" not in detalle.numero
    assert detalle.numero == "12345/2024"
    assert detalle.caratula.startswith("ACTOR")
