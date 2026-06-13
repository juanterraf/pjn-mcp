"""Capa Playwright (async) de pjn-mcp.

Este módulo es el ÚNICO con efectos de red: mantiene vivo UN ``BrowserContext``
persistente entre llamadas (perfil en disco con las cookies de la sesión SSO de
Keycloak) y expone operaciones de alto nivel sobre el portal SCW del Poder
Judicial de la Nación:

* :meth:`PjnBrowser.login_interactivo` — abre el navegador con ventana para que
  el usuario haga login manual contra ``sso.pjn.gov.ar``.
* :meth:`PjnBrowser.fetch_lista_relacionados` — trae y parsea la "Lista de
  Expedientes Relacionados".
* :meth:`PjnBrowser.fetch_detalle_por_fila` — abre el detalle de una fila.

Diseño:
    * Inicialización perezosa: importar este módulo NO lanza el navegador; el
      contexto recién se crea en el primer uso (``start`` / ``_ensure``).
    * Serialización: todo acceso/recreación del contexto pasa por un
      ``asyncio.Lock`` porque sólo puede haber un proceso por ``user_data_dir``.
    * Robustez: un flag ``_alive`` se actualiza desde el evento ``close`` del
      contexto; antes de cada operación se hace un health-check y, si murió, se
      recrea. Los locks huérfanos de Chromium (``SingletonLock`` y compañía) se
      limpian al arrancar si el perfil no está en uso.

No se testea en CI (no hay sesión SSO disponible), por eso está escrito de forma
defensiva contra la API real de Playwright 1.60.
"""

from __future__ import annotations

import asyncio
import atexit
import json
import logging
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from pjn_mcp.forms import extract_viewstate, find_row_source_id
from pjn_mcp.models import DetalleExpediente, ListaResult, SessionStatus
from pjn_mcp.parsers import detect_session, parse_detalle, parse_lista_relacionados

if TYPE_CHECKING:  # pragma: no cover - sólo para type checkers
    from os import PathLike

    from playwright.async_api import BrowserContext, Page


# --------------------------------------------------------------------------- #
# Constantes
# --------------------------------------------------------------------------- #
SCW_ROOT = "https://scw.pjn.gov.ar/scw"
HOME_PRIVADO = SCW_ROOT + "/homePrivado.seam"
SSO_HOST_SUFFIX = "sso.pjn.gov.ar"

#: Nombres de los lockfiles que Chromium deja en el ``user_data_dir`` y que, si
#: el navegador se cerró de forma abrupta, impiden volver a abrir el perfil.
_LOCK_FILES = ("SingletonLock", "SingletonCookie", "SingletonSocket", "lockfile")

#: Logger del módulo. SIEMPRE a stderr: stdout está reservado para el protocolo
#: stdio de MCP.
logger = logging.getLogger("pjn_mcp.browser")
if not logger.handlers:  # evita duplicar handlers si el módulo se reimporta
    _handler = logging.StreamHandler(sys.stderr)
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)


def _default_user_data_dir() -> Path:
    """Devuelve el directorio de perfil por defecto según la plataforma.

    En Windows usa ``%LOCALAPPDATA%/pjn-mcp/profile``; en el resto,
    ``~/.local/share/pjn-mcp/profile``.
    """
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "pjn-mcp" / "profile"
    return Path.home() / ".local" / "share" / "pjn-mcp" / "profile"


#: Directorio de perfil por defecto (cookies SSO persistentes).
DEFAULT_USER_DATA_DIR: Path = _default_user_data_dir()


class PjnBrowser:
    """Envoltorio async sobre un ``BrowserContext`` persistente de Chromium.

    Una sola instancia debe vivir durante toda la ejecución del servidor MCP. El
    contexto se crea perezosamente y se reutiliza entre tools; el acceso está
    serializado por un :class:`asyncio.Lock` para respetar la restricción de "un
    proceso por ``user_data_dir``".
    """

    def __init__(
        self,
        user_data_dir: "str | PathLike[str]" = DEFAULT_USER_DATA_DIR,
        *,
        channel: str = "chromium",
        headless: bool = True,
    ) -> None:
        """Configura el navegador sin lanzarlo todavía (init perezoso).

        Args:
            user_data_dir: Carpeta del perfil persistente de Chromium. Se crea si
                no existe en el primer ``start``.
            channel: Canal de Chromium a usar (``"chromium"`` por defecto).
            headless: Si arranca sin ventana. ``login_interactivo`` lo fuerza a
                ``False`` temporalmente.
        """
        self._user_data_dir = Path(user_data_dir)
        self._channel = channel
        self._headless = headless

        # Archivo donde se persisten las cookies de la sesión SSO. NECESARIO porque
        # Chromium NO guarda las cookies de sesión (sin expiración, como las de
        # Keycloak/JSESSIONID) en el perfil persistente entre cierres del contexto:
        # verificado en vivo (al reabrir headless la sesión figuraba "expired"). Las
        # guardamos/restauramos a mano para sobrevivir el switch headed->headless y
        # los reinicios del proceso. Vive en el dir del perfil (gitignored).
        self._session_file = self._user_data_dir / "session_cookies.json"

        self._pw = None  # instancia de async_playwright (Playwright)
        self._ctx: "BrowserContext | None" = None
        self._alive = False
        self._lock = asyncio.Lock()

        # Cierre best-effort al terminar el proceso. atexit no puede await, así
        # que sólo intentamos un cierre síncrono del transporte si quedó vivo.
        atexit.register(self._atexit_close)

    # ------------------------------------------------------------------ #
    # Ciclo de vida
    # ------------------------------------------------------------------ #
    async def start(self) -> None:
        """Lanza el contexto persistente si no está vivo (idempotente).

        Limpia locks huérfanos del perfil, crea el directorio si falta y registra
        el callback ``close`` que marca ``_alive = False`` cuando el navegador
        muere por cualquier motivo.
        """
        async with self._lock:
            await self._start_locked(headless=self._headless)

    async def _start_locked(self, *, headless: bool) -> None:
        """Implementación de :meth:`start` asumiendo el lock ya tomado."""
        if self._ctx is not None and self._alive:
            return

        # Si había restos de un contexto muerto, los descartamos primero.
        await self._teardown_locked()

        self._user_data_dir.mkdir(parents=True, exist_ok=True)
        self._clean_locks()

        # Import perezoso: importar este módulo no debe requerir Playwright.
        from playwright.async_api import async_playwright

        self._pw = await async_playwright().start()
        logger.info(
            "Lanzando contexto persistente (dir=%s, channel=%s, headless=%s)",
            self._user_data_dir,
            self._channel,
            headless,
        )
        self._ctx = await self._pw.chromium.launch_persistent_context(
            user_data_dir=str(self._user_data_dir),
            channel=self._channel,
            headless=headless,
            viewport=None,
            args=["--disable-blink-features=AutomationControlled"],
            ignore_default_args=["--enable-automation"],
        )
        self._headless = headless
        self._alive = True

        # El contexto puede morir por cierre del usuario, crash, etc. El callback
        # es síncrono (lo invoca Playwright) y sólo baja el flag.
        def _on_close(*_args: object) -> None:
            logger.warning("El BrowserContext se cerró (evento close).")
            self._alive = False

        self._ctx.on("close", _on_close)

        # Restaurar cookies de una sesión previa (si las hay) para no re-loguear.
        await self._restore_session_locked()

    async def _save_session(self) -> None:
        """Guarda las cookies actuales del contexto (sesión SSO) a disco.

        Se llama tras detectar una sesión ACTIVE para que sobreviva al cierre del
        contexto (switch headed->headless o reinicio del proceso). Best-effort.
        """
        ctx = self._ctx
        if ctx is None:
            return
        try:
            cookies = await ctx.cookies()
            if cookies:
                self._user_data_dir.mkdir(parents=True, exist_ok=True)
                self._session_file.write_text(
                    json.dumps(cookies, ensure_ascii=False), encoding="utf-8"
                )
                logger.info("Sesión guardada (%d cookies).", len(cookies))
        except Exception as exc:  # noqa: BLE001
            logger.debug("No se pudo guardar la sesión (ignorado): %s", exc)

    async def _restore_session_locked(self) -> None:
        """Inyecta en el contexto las cookies persistidas (si existen). Asume lock.

        Restaura la sesión SSO previa. Si el servidor de Keycloak todavía tiene viva
        la sesión, esto evita pedir login de nuevo. Best-effort: ante cualquier error
        simplemente no restaura y se pedirá login.
        """
        ctx = self._ctx
        if ctx is None or not self._session_file.exists():
            return
        try:
            cookies = json.loads(self._session_file.read_text(encoding="utf-8"))
            if cookies:
                await ctx.add_cookies(cookies)
                logger.info("Sesión restaurada (%d cookies).", len(cookies))
        except Exception as exc:  # noqa: BLE001
            logger.debug("No se pudo restaurar la sesión (ignorado): %s", exc)

    async def close(self) -> None:
        """Cierra el contexto y detiene Playwright (idempotente)."""
        async with self._lock:
            await self._teardown_locked()

    async def _teardown_locked(self) -> None:
        """Libera contexto y Playwright asumiendo el lock tomado. No relanza."""
        if self._ctx is not None:
            try:
                await self._ctx.close()
            except Exception as exc:  # noqa: BLE001 - cierre best-effort
                logger.debug("Error cerrando el contexto (ignorado): %s", exc)
            finally:
                self._ctx = None
        if self._pw is not None:
            try:
                await self._pw.stop()
            except Exception as exc:  # noqa: BLE001 - cierre best-effort
                logger.debug("Error deteniendo Playwright (ignorado): %s", exc)
            finally:
                self._pw = None
        self._alive = False

    def _atexit_close(self) -> None:
        """Hook de :mod:`atexit`: cierre best-effort sin loop async disponible.

        No podemos hacer ``await`` acá. Si el contexto sigue vivo, lo dejamos a
        cargo del SO (los subprocesos de Chromium se matan al terminar el
        proceso); sólo limpiamos los locks para no dejar el perfil bloqueado.
        """
        if not self._alive:
            try:
                self._clean_locks()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ #
    # Limpieza de locks huérfanos
    # ------------------------------------------------------------------ #
    def _clean_locks(self) -> None:
        """Borra los lockfiles de Chromium si el perfil no está en uso.

        Sólo se invoca cuando NO hay contexto vivo (al arrancar o desde
        ``atexit``); de lo contrario borraríamos locks legítimos.
        """
        if self._alive:
            return
        for name in _LOCK_FILES:
            path = self._user_data_dir / name
            try:
                # En Windows ``SingletonLock`` suele ser un symlink/junction;
                # ``missing_ok`` evita race con otro borrado.
                path.unlink(missing_ok=True)
            except OSError as exc:
                logger.debug("No se pudo borrar lock %s (ignorado): %s", path, exc)

    # ------------------------------------------------------------------ #
    # Acceso al contexto / página
    # ------------------------------------------------------------------ #
    async def _ensure(self, *, headless: bool | None = None) -> "BrowserContext":
        """Garantiza un contexto vivo bajo el lock; lo recrea si hace falta.

        Args:
            headless: Si se especifica y difiere del modo actual, fuerza la
                recreación del contexto en ese modo (usado por
                ``login_interactivo`` para alternar headed/headless).

        Returns:
            El ``BrowserContext`` activo.
        """
        async with self._lock:
            want_headless = self._headless if headless is None else headless
            needs_recreate = (
                self._ctx is None
                or not self._alive
                or want_headless != self._headless
            )
            if needs_recreate:
                if want_headless != self._headless and self._ctx is not None:
                    logger.info(
                        "Recreando contexto por cambio headless %s -> %s",
                        self._headless,
                        want_headless,
                    )
                await self._teardown_locked()
                await self._start_locked(headless=want_headless)
            assert self._ctx is not None  # garantizado por _start_locked
            return self._ctx

    async def _page(self) -> "Page":
        """Devuelve una :class:`Page` utilizable, reutilizando ``ctx.pages[0]``.

        Maneja el caso de ``ctx.pages`` vacío creando una página nueva.
        """
        ctx = await self._ensure()
        if ctx.pages:
            return ctx.pages[0]
        return await ctx.new_page()

    async def _goto(self, url: str) -> tuple[str, str]:
        """Navega a ``url`` y devuelve ``(html, final_url)``.

        Espera ``domcontentloaded`` (suficiente para el HTML server-side de JSF;
        no esperamos ``networkidle`` porque SCW deja conexiones abiertas).

        Returns:
            Tupla ``(html, final_url)`` con el contenido ya decodificado por
            Playwright y la URL final tras posibles redirects (clave para
            detectar la caída al SSO).
        """
        page = await self._page()
        logger.info("goto %s", url)
        await page.goto(url, wait_until="domcontentloaded")
        html = await page.content()
        return html, page.url

    # ------------------------------------------------------------------ #
    # Operaciones de alto nivel
    # ------------------------------------------------------------------ #
    async def login_interactivo(self, timeout_ms: int = 300_000) -> SessionStatus:
        """Abre el navegador con ventana para que el usuario haga login manual.

        Relanza el contexto en modo HEADED, navega a ``HOME_PRIVADO`` y, si cae en
        el SSO de Keycloak, espera hasta ``timeout_ms`` a que el usuario complete
        el login a mano (``page.wait_for_url`` sale del host ``sso.pjn.gov.ar``).
        Al terminar vuelve a modo headless y devuelve el estado final de la
        sesión.

        Args:
            timeout_ms: Tiempo máximo (ms) para que el usuario termine el login.

        Returns:
            El :class:`SessionStatus` detectado tras el login.
        """
        # Forzar headed para que el usuario vea la pantalla de Keycloak.
        await self._ensure(headless=False)
        page = await self._page()

        logger.info("Abriendo %s para login interactivo (headed)", HOME_PRIVADO)
        await page.goto(HOME_PRIVADO, wait_until="domcontentloaded")

        if SSO_HOST_SUFFIX in page.url:
            logger.info(
                "Página en SSO (%s). Esperando login manual hasta %d ms.",
                page.url,
                timeout_ms,
            )
            try:
                await page.wait_for_url(
                    lambda u: SSO_HOST_SUFFIX not in u,
                    timeout=timeout_ms,
                )
            except Exception as exc:  # noqa: BLE001 - timeout u otro error de espera
                logger.warning("No se completó el login a tiempo: %s", exc)

        # Recargar la página privada ya autenticado para tener un HTML/URL limpios.
        html, final_url = await self._goto(HOME_PRIVADO)
        status = detect_session(html, final_url)
        logger.info("Login (headed) finalizado con estado %s", status.value)

        if status is SessionStatus.ACTIVE:
            # CRÍTICO: persistir la sesión ANTES de cerrar el contexto headed. Si no,
            # el switch a headless (que destruye y recrea el contexto) pierde las
            # cookies de sesión de Keycloak y volvería a quedar deslogueado.
            async with self._lock:
                await self._save_session()

        # Volver a headless para operación normal en background (restaura cookies).
        await self._ensure(headless=True)

        # Verificar que la sesión efectivamente sobrevivió al pasaje a headless.
        html, final_url = await self._goto(HOME_PRIVADO)
        status = detect_session(html, final_url)
        logger.info("Login interactivo finalizado (headless) con estado %s", status.value)
        return status

    async def fetch_lista_relacionados(self) -> ListaResult:
        """Navega a ``HOME_PRIVADO`` y parsea la lista de expedientes.

        Si la sesión no está ``ACTIVE`` (cayó al SSO o al captcha público), igual
        devuelve un :class:`ListaResult` cuyo campo ``session`` refleja el estado
        real, para que el servidor decida si pedir login interactivo. El parser
        ya incorpora ese estado en el resultado.

        Returns:
            El :class:`ListaResult` con expedientes (posiblemente vacío),
            ``total_declarado`` y ``session``.
        """
        html, final_url = await self._goto(HOME_PRIVADO)
        status = detect_session(html, final_url)
        if status is not SessionStatus.ACTIVE:
            logger.warning(
                "Lista solicitada con sesión no activa: %s (url=%s)",
                status.value,
                final_url,
            )
        else:
            # Mantener frescas las cookies persistidas mientras la sesión esté viva.
            async with self._lock:
                await self._save_session()
        return parse_lista_relacionados(html)

    async def fetch_detalle_por_fila(self, row_index: int) -> DetalleExpediente:
        """Abre el detalle del expediente de la fila ``row_index`` (0-based).

        Asegura estar en la lista, localiza el ``<a>`` de "visualizar" de la fila
        vía :func:`find_row_source_id` y dispara su postback JSF; espera la
        navegación y parsea el detalle con :func:`parse_detalle`.

        Args:
            row_index: Índice 0-based de la fila en la página actual.

        Returns:
            El :class:`DetalleExpediente` parseado.

        Raises:
            ValueError: Si ``row_index`` es negativo, no se encuentra el botón de
                visualizar de esa fila, o no hay sesión activa para operar.
        """
        if row_index < 0:
            raise ValueError(f"row_index inválido: {row_index!r} (debe ser >= 0)")

        # Asegurar que estamos en la lista (HTML fresco para localizar la fila).
        html, final_url = await self._goto(HOME_PRIVADO)
        status = detect_session(html, final_url)
        if status is not SessionStatus.ACTIVE:
            raise ValueError(
                f"No se puede abrir el detalle: sesión {status.value} (url={final_url})."
            )

        source_id = find_row_source_id(html, row_index, "visualizar")
        if not source_id:
            raise ValueError(
                f"No se encontró el botón de visualizar de la fila {row_index}."
            )

        page = await self._page()
        viewstate = extract_viewstate(html)
        logger.info(
            "Abriendo detalle fila %d (source_id=%s, viewstate=%s)",
            row_index,
            source_id,
            "sí" if viewstate else "no",
        )

        detalle_html = await self._disparar_postback(page, source_id)
        return parse_detalle(detalle_html)

    async def _disparar_postback(self, page: "Page", source_id: str) -> str:
        """Dispara el postback JSF de un componente y devuelve el HTML resultante.

        El botón "visualizar" usa ``mojarra.jsfcljs(...)`` en su ``onclick`` para
        hacer submit del form ``tablaConsultaLista:tablaConsultaForm`` con el
        ``source_id`` como parámetro. La forma más robusta y resistente a cambios
        de los ``j_idtNNN`` es clickear el ancla por su atributo ``id`` (CSS
        escapando los ``:``) y esperar la navegación que produce el submit.

        Args:
            page: La página activa posicionada en la lista.
            source_id: El ``id`` del componente ``<a>`` de visualizar (con ``:``).

        Returns:
            El HTML del detalle tras la navegación.
        """
        # IMPORTANTE: para "visualizar"/"libro"/"escrito" el source_id es el NOMBRE
        # del parámetro Mojarra, NO un id de elemento del DOM: el <a> del botón ojo no
        # tiene atributo id (sólo href/onclick/class). Por eso lo localizamos por
        # substring de su onclick (que contiene el source_id literal). El selector por
        # id sólo sirve para acciones cuyo source_id ES un id real (p.ej. favorito).
        # source_id no contiene comillas dobles, así que es seguro embeberlo así.
        candidatos = [
            f'a[onclick*="{source_id}"]',          # visualizar/libro/escrito (sin id)
            "#" + source_id.replace(":", "\\:"),    # acciones con id real (favorito)
        ]
        for selector in candidatos:
            try:
                locator = page.locator(selector).first
                if await locator.count() == 0:
                    continue
                # Esperar la navegación que produce el submit del form.
                async with page.expect_navigation(wait_until="domcontentloaded"):
                    await locator.click(timeout=15_000)
                return await page.content()
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Postback por selector %r falló (%s); sigo con el próximo.",
                    selector,
                    exc,
                )

        # Fallback final: por JS, clickear el <a> cuyo onclick contiene el source_id.
        logger.warning("Selectores directos fallaron; intento fallback por onclick JS.")
        await self._click_via_onclick(page, source_id)
        return await page.content()

    async def _click_via_onclick(self, page: "Page", source_id: str) -> None:
        """Clickea por JS el ancla cuyo ``onclick`` contiene ``source_id`` (fallback).

        El ``<a>`` de "visualizar" de JSF sólo tiene lógica en ``onclick`` (no es un
        link navegable ni expone un id), así que lo buscamos por el ``onclick`` que
        contiene el ``source_id`` y disparamos su ``click()`` desde el DOM: eso ejecuta
        el ``mojarra.jsfcljs`` y hace el submit del form igual que un click real. Como
        red de seguridad, también intenta por ``getElementById`` (caso favorito).
        """
        try:
            async with page.expect_navigation(wait_until="domcontentloaded"):
                clicked = await page.evaluate(
                    """(sid) => {
                        for (const el of document.querySelectorAll('a[onclick]')) {
                            const oc = el.getAttribute('onclick') || '';
                            if (oc.includes(sid)) { el.click(); return true; }
                        }
                        const byId = document.getElementById(sid);
                        if (byId) { byId.click(); return true; }
                        return false;
                    }""",
                    source_id,
                )
            if not clicked:
                logger.error("No se halló ningún ancla para el source_id %s", source_id)
        except Exception as exc:  # noqa: BLE001
            logger.error("Fallback onclick también falló para %s: %s", source_id, exc)
            raise
