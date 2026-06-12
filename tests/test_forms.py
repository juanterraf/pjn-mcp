"""Tests de la construcción de postbacks JSF puros de ``pjn_mcp.forms``.

Verifican la extracción del ViewState compartido, la derivación de los source-id
por fila (visualizar, libro, presentar, favorito) y el armado del payload del
postback de "visualizar". Todo se resuelve a partir del HTML real del fixture,
sin hardcodear los ``j_idtNNN`` autogenerados.
"""

from __future__ import annotations

import re

from pjn_mcp.forms import (
    build_visualizar_payload,
    extract_viewstate,
    find_row_source_id,
)

# ViewState JSF: dos enteros (posiblemente negativos) separados por ':'.
_VIEWSTATE_RE = re.compile(r"^-?\d+:-?\d+$")

# Id del form contenedor de la tabla de expedientes.
_FORM_ID = "tablaConsultaLista:tablaConsultaForm"


# --------------------------------------------------------------------------- #
# extract_viewstate
# --------------------------------------------------------------------------- #
def test_extract_viewstate_formato(html_privado: str) -> None:
    """El ViewState es un str no vacío con formato "X:Y"."""
    viewstate = extract_viewstate(html_privado)
    assert isinstance(viewstate, str)
    assert viewstate
    assert ":" in viewstate
    assert _VIEWSTATE_RE.match(viewstate)


# --------------------------------------------------------------------------- #
# find_row_source_id
# --------------------------------------------------------------------------- #
def test_find_row_source_id_visualizar_fila_cero(html_privado: str) -> None:
    """El source-id de visualizar de la fila 0 apunta a dataTable:0."""
    source_id = find_row_source_id(html_privado, 0, "visualizar")
    assert "dataTable:0" in source_id
    # Estructura del id: ...:dataTable:0:<comp>
    assert re.search(r":dataTable:0:[^:]+$", source_id)


def test_find_row_source_id_visualizar_sin_basura_de_escape(html_privado: str) -> None:
    """Regresión: el botón ojo va dentro de jsf.util.chain con comillas ESCAPADAS.

    El source-id no debe arrastrar backslashes ni comillas residuales del onclick
    (bug histórico: terminaba en 'j_idt230\\\\'). Debe ser un id JSF limpio cuyo
    último segmento sea sólo el componente (sin caracteres no-id).
    """
    source_id = find_row_source_id(html_privado, 0, "visualizar")
    assert "\\" not in source_id
    assert "'" not in source_id and '"' not in source_id
    # Cada segmento separado por ':' debe ser un identificador JSF válido.
    assert re.fullmatch(r"[A-Za-z0-9_:]+", source_id)
    assert source_id.split(":")[-1].isidentifier()


def test_find_row_source_id_visualizar_fila_tres(html_privado: str) -> None:
    """El source-id de visualizar de la fila 3 apunta a dataTable:3."""
    source_id = find_row_source_id(html_privado, 3, "visualizar")
    assert "dataTable:3" in source_id


def test_find_row_source_id_favorito(html_privado: str) -> None:
    """El source-id de favorito termina en :agregarAfavorito:outputLink."""
    source_id = find_row_source_id(html_privado, 0, "favorito")
    assert source_id.endswith(":agregarAfavorito:outputLink")
    assert "dataTable:0" in source_id


def test_find_row_source_id_filas_distintas_difieren(html_privado: str) -> None:
    """Filas distintas producen source-ids distintos para la misma acción."""
    a = find_row_source_id(html_privado, 0, "visualizar")
    b = find_row_source_id(html_privado, 9, "visualizar")
    assert a != b
    assert "dataTable:9" in b


# --------------------------------------------------------------------------- #
# build_visualizar_payload
# --------------------------------------------------------------------------- #
def test_build_visualizar_payload_incluye_viewstate_y_form(html_privado: str) -> None:
    """El payload incluye el ViewState y la marca del form contenedor."""
    payload = build_visualizar_payload(html_privado, 0)

    assert isinstance(payload, dict)
    assert "javax.faces.ViewState" in payload
    assert payload["javax.faces.ViewState"]
    # JSF requiere que el form se identifique a sí mismo en el postback.
    assert _FORM_ID in payload


def test_build_visualizar_payload_referencia_source_id(html_privado: str) -> None:
    """El payload referencia el source-id de visualizar de esa fila (dataTable:0)."""
    payload = build_visualizar_payload(html_privado, 0)
    source_id = find_row_source_id(html_privado, 0, "visualizar")
    # mojarra.jsfcljs incluye el source-id como clave (y valor) del postback.
    assert source_id in payload
