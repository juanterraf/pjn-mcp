"""Fixtures pytest compartidas por la suite de lógica pura de pjn-mcp.

Estos fixtures cargan el texto (str) de los HTML sanitizados que viven en
``tests/fixtures/``. Los parsers reciben ``str`` (Playwright ya decodifica el
contenido), por lo que aquí se leen los archivos como UTF-8 y se devuelve el
texto crudo, sin tocar la red ni instanciar un navegador.
"""

from __future__ import annotations

from pathlib import Path

import pytest

# Directorio de fixtures HTML, resuelto de forma relativa a este archivo para que
# la suite corra igual desde cualquier working directory.
_FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


def _leer_fixture(nombre: str) -> str:
    """Devuelve el texto completo de un fixture HTML dado su nombre de archivo.

    :param nombre: nombre del archivo dentro de ``tests/fixtures``.
    :returns: contenido del archivo decodificado como UTF-8.
    """
    return (_FIXTURES_DIR / nombre).read_text(encoding="utf-8")


@pytest.fixture
def fixtures_dir() -> Path:
    """Ruta absoluta al directorio de fixtures HTML."""
    return _FIXTURES_DIR


@pytest.fixture
def html_privado() -> str:
    """HTML de la página privada SCW (consultaListaRelacionados, sesión ACTIVE)."""
    return _leer_fixture("scw_privado_sanitized.html")


@pytest.fixture
def html_sso() -> str:
    """HTML de la pantalla de login Keycloak (sesión EXPIRED)."""
    return _leer_fixture("sso_login.html")


@pytest.fixture
def html_captcha() -> str:
    """HTML de la consulta pública con captcha (PUBLIC_CAPTCHA)."""
    return _leer_fixture("home_publico_captcha.html")


@pytest.fixture
def html_detalle() -> str:
    """HTML de la ficha de detalle de un expediente (expediente.seam, sanitizado)."""
    return _leer_fixture("expediente_detalle_sanitized.html")
