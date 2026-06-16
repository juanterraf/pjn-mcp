"""Servidor FastMCP de pjn-mcp: expone las tools del flujo de seguimiento de expedientes.

Este módulo es el punto de entrada del servidor MCP (transporte stdio). Su diseño
clave es la **inicialización perezosa**: importar este módulo NO lanza el navegador
ni abre la base de datos de seguimiento. El navegador (Playwright) y el ``Tracker``
(SQLite) se crean on-demand la primera vez que una tool los necesita, y todo acceso
al navegador se serializa con un ``asyncio.Lock`` global porque Playwright usa un
único proceso por ``user_data_dir`` y las tools pueden invocarse concurrentemente.

Convenciones:
- Logging SIEMPRE a stderr (stdout está reservado para el protocolo stdio de MCP).
- Las tools nunca propagan excepciones crudas: ante un error devuelven un dict con
  la clave ``"error"`` para que el modelo pueda reaccionar.
- El "seguimiento" evita el captcha de la consulta pública: en vez de abrir cada
  expediente, compara la columna "Últ. Act." de la lista privada entre snapshots.
"""

from __future__ import annotations

import asyncio
import logging
import sys

from fastmcp import FastMCP

from pjn_mcp.browser import PjnBrowser
from pjn_mcp.models import SessionStatus
from pjn_mcp.tracking import Tracker

# --------------------------------------------------------------------------- #
# Logging a stderr (stdout es del protocolo stdio).
# --------------------------------------------------------------------------- #
logger = logging.getLogger("pjn_mcp.server")


# --------------------------------------------------------------------------- #
# Singletons perezosos a nivel módulo.
#
# No se instancian en el import: se crean la primera vez que una tool los pide.
# `_browser_lock` serializa TODO acceso al navegador (un proceso por user_data_dir).
# --------------------------------------------------------------------------- #
_browser: PjnBrowser | None = None
_tracker: Tracker | None = None
_browser_lock: asyncio.Lock = asyncio.Lock()


def _get_browser() -> PjnBrowser:
    """Devuelve el ``PjnBrowser`` global, creándolo perezosamente la primera vez.

    No lanza el navegador todavía: solo construye el objeto controlador. El proceso
    de Chromium se abre recién cuando una tool ejecuta una acción de navegación.
    """
    global _browser
    if _browser is None:
        logger.info("Creando instancia perezosa de PjnBrowser")
        _browser = PjnBrowser()
    return _browser


def _get_tracker() -> Tracker:
    """Devuelve el ``Tracker`` global, creándolo perezosamente la primera vez.

    El ``Tracker`` encapsula el almacenamiento local (SQLite) de snapshots y de la
    lista de expedientes seguidos. No depende del navegador.
    """
    global _tracker
    if _tracker is None:
        logger.info("Creando instancia perezosa de Tracker")
        _tracker = Tracker()
    return _tracker


# --------------------------------------------------------------------------- #
# Servidor MCP.
# --------------------------------------------------------------------------- #
mcp: FastMCP = FastMCP(
    "pjn-mcp",
    instructions=(
        "Asistente para seguir expedientes del Poder Judicial de la Nación (SCW). "
        "Flujo recomendado: 1) llamá login() UNA vez para iniciar sesión por SSO "
        "Keycloak (sin captcha); la sesión queda persistida. 2) listar_mis_expedientes() "
        "trae tu lista de expedientes relacionados. 3) marcá los que te interesan con "
        "seguir_expediente(clave) y revisá novedades con revisar_movimientos(): este "
        "compara la columna 'Últ. Act.' entre revisiones de la lista privada, así "
        "EVITA el captcha de la consulta pública. ver_expediente(row_index) abre el "
        "detalle de un expediente puntual de tu lista."
    ),
)


# --------------------------------------------------------------------------- #
# Tools.
# --------------------------------------------------------------------------- #
@mcp.tool
async def login() -> dict:
    """Inicia sesión en el PJN abriendo una ventana de Google Chrome.

    IMPORTANTE: al ejecutarse SE ABRE UNA VENTANA DE CHROME en la pantalla del
    usuario, con el login del PJN (SSO Keycloak). El usuario debe escribir su usuario
    y contraseña EN ESA VENTANA (nunca en el chat: la contraseña no se comparte con
    Claude). Antes o al llamarla, avisá al usuario: «Se va a abrir una ventana de
    Chrome; completá ahí tu usuario y contraseña del PJN». La sesión queda persistida
    (normalmente solo hace falta una vez) y no hay captcha.

    Returns:
        dict con ``session`` (estado de sesión detectado) y un ``mensaje`` de ayuda.
        Si algo falla, incluye la clave ``error``.
    """
    browser = _get_browser()
    try:
        async with _browser_lock:
            status = await browser.login_interactivo()
    except Exception as exc:  # noqa: BLE001 - las tools nunca propagan crudo
        logger.exception("Error en login()")
        return {"error": str(exc), "session": SessionStatus.UNKNOWN.value}

    status = _as_status(status)
    if status is SessionStatus.ACTIVE:
        mensaje = (
            "✅ Sesión iniciada correctamente. Ya podés pedirme que liste tus "
            "expedientes o que revise novedades."
        )
    elif status is SessionStatus.PUBLIC_CAPTCHA:
        mensaje = (
            "Se abrió la consulta pública (con captcha) en vez del acceso privado. "
            "Volvé a pedirme iniciar sesión e ingresá por tu usuario del PJN (SSO)."
        )
    else:
        # EXPIRED / UNKNOWN: el login no se confirmó (no se completó o la espera de
        # esta llamada se agotó). Guiá al usuario hacia la ventana de Chrome.
        mensaje = (
            "Se abrió una ventana de Google Chrome para iniciar sesión en el PJN. "
            "Si sigue abierta, escribí ahí tu usuario y contraseña. Si YA te logueaste, "
            "pedime que liste tus expedientes (la sesión pudo guardarse igual). Si la "
            "ventana se cerró, pedime de nuevo «iniciá sesión»."
        )
    return {"session": status.value, "mensaje": mensaje}


@mcp.tool
async def listar_mis_expedientes() -> dict:
    """Lista tus expedientes relacionados de la página privada del PJN.

    Devuelve, por expediente, su número/clave, carátula, dependencia, situación y la
    última actuación ("Últ. Act."). NO resuelve captcha: requiere sesión activa
    (corré ``login()`` antes si hace falta). Además toma un snapshot interno para que
    luego ``revisar_movimientos()`` pueda detectar cambios.

    Returns:
        dict serializable con ``expedientes``, ``total_declarado``, ``session`` y
        banderas útiles (``necesita_login``). Si falla, incluye ``error``.
    """
    browser = _get_browser()
    try:
        async with _browser_lock:
            res = await browser.fetch_lista_relacionados()
    except Exception as exc:  # noqa: BLE001
        logger.exception("Error en listar_mis_expedientes()")
        return {
            "error": str(exc),
            "session": SessionStatus.UNKNOWN.value,
            "necesita_login": True,
            "expedientes": [],
        }

    if res.session is not SessionStatus.ACTIVE:
        return {
            "session": res.session.value,
            "necesita_login": True,
            "expedientes": [],
            "total_declarado": res.total_declarado,
        }

    # Snapshot base para el seguimiento posterior (no debe romper la tool si falla).
    try:
        _get_tracker().snapshot(res.expedientes)
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo tomar snapshot de la lista")

    salida = res.to_dict()
    salida["necesita_login"] = False
    salida["total"] = len(res.expedientes)
    return salida


@mcp.tool
async def ver_expediente(row_index: int) -> dict:
    """Abre el detalle y los movimientos de un expediente de tu lista.

    Args:
        row_index: índice 0-based de la fila tal como lo devuelve
            ``listar_mis_expedientes()`` (campo ``row_index`` de cada expediente).

    Returns:
        dict con la cabecera del expediente y la lista de ``movimientos``. Si falla,
        incluye ``error``.
    """
    browser = _get_browser()
    try:
        async with _browser_lock:
            det = await browser.fetch_detalle_por_fila(row_index)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Error en ver_expediente(row_index=%s)", row_index)
        return {"error": str(exc), "row_index": row_index}

    return det.to_dict()


@mcp.tool
async def seguir_expediente(clave: str) -> dict:
    """Marca un expediente para seguimiento local.

    Args:
        clave: el texto de la columna Expediente normalizado (mayúsculas y espacios
            colapsados), tal como aparece en el campo ``clave`` de cada expediente
            devuelto por ``listar_mis_expedientes()``.

    Returns:
        dict con la lista actualizada de claves seguidas (``siguiendo``). Si falla,
        incluye ``error``.
    """
    try:
        tracker = _get_tracker()
        tracker.seguir(clave)
        return {"siguiendo": tracker.seguidos(), "clave": clave}
    except Exception as exc:  # noqa: BLE001
        logger.exception("Error en seguir_expediente(clave=%r)", clave)
        return {"error": str(exc), "clave": clave}


@mcp.tool
async def dejar_de_seguir(clave: str) -> dict:
    """Deja de seguir un expediente.

    Args:
        clave: la clave normalizada del expediente (ver ``seguir_expediente``).

    Returns:
        dict con la lista actualizada de claves seguidas (``siguiendo``). Si falla,
        incluye ``error``.
    """
    try:
        tracker = _get_tracker()
        tracker.dejar_de_seguir(clave)
        return {"siguiendo": tracker.seguidos(), "clave": clave}
    except Exception as exc:  # noqa: BLE001
        logger.exception("Error en dejar_de_seguir(clave=%r)", clave)
        return {"error": str(exc), "clave": clave}


@mcp.tool
async def revisar_movimientos() -> dict:
    """Revisa la lista privada y avisa qué expedientes seguidos cambiaron.

    Solo lee la lista de expedientes relacionados (sin abrir cada expediente ni
    resolver captcha) y compara la columna "Últ. Act." de los expedientes que estás
    siguiendo contra el último snapshot. Tras comparar, actualiza el snapshot.

    Returns:
        dict con ``novedades`` (expedientes seguidos cuya última actuación cambió),
        ``revisados`` (cantidad de expedientes en la lista) y ``session``. Si la
        sesión no está activa devuelve ``necesita_login``. Si falla, incluye ``error``.
    """
    browser = _get_browser()
    try:
        async with _browser_lock:
            res = await browser.fetch_lista_relacionados()
    except Exception as exc:  # noqa: BLE001
        logger.exception("Error en revisar_movimientos()")
        return {
            "error": str(exc),
            "session": SessionStatus.UNKNOWN.value,
            "necesita_login": True,
            "novedades": [],
            "revisados": 0,
        }

    if res.session is not SessionStatus.ACTIVE:
        return {
            "session": res.session.value,
            "necesita_login": True,
            "novedades": [],
            "revisados": 0,
        }

    try:
        tracker = _get_tracker()
        novedades = tracker.detectar_novedades(res.expedientes, solo_seguidos=True)
        tracker.snapshot(res.expedientes)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Error detectando novedades")
        return {
            "error": str(exc),
            "session": res.session.value,
            "novedades": [],
            "revisados": len(res.expedientes),
        }

    return {
        "novedades": [n.to_dict() for n in novedades],
        "revisados": len(res.expedientes),
        "session": res.session.value,
    }


# --------------------------------------------------------------------------- #
# Utilidades internas.
# --------------------------------------------------------------------------- #
def _as_status(value: object) -> SessionStatus:
    """Normaliza el resultado de ``login_interactivo`` a un ``SessionStatus``.

    Acepta tanto un ``SessionStatus`` como su valor string o un objeto que exponga
    el atributo ``session``, para ser tolerante a pequeñas variaciones de firma.
    """
    if isinstance(value, SessionStatus):
        return value
    inner = getattr(value, "session", None)
    if isinstance(inner, SessionStatus):
        return inner
    if isinstance(value, str):
        try:
            return SessionStatus(value)
        except ValueError:
            return SessionStatus.UNKNOWN
    return SessionStatus.UNKNOWN


# --------------------------------------------------------------------------- #
# Entry point.
# --------------------------------------------------------------------------- #
def main() -> None:
    """Configura el logging a stderr y arranca el servidor MCP por stdio."""
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    root = logging.getLogger("pjn_mcp")
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    root.propagate = False

    logger.info("Iniciando servidor pjn-mcp (stdio)")
    mcp.run()


if __name__ == "__main__":
    main()
