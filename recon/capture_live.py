"""Captura EN VIVO del SCW privado: login manual + lista + ficha de detalle.

Abre Chromium con ventana (headed) reutilizando el perfil persistente del MCP
(%LOCALAPPDATA%/pjn-mcp/profile). El usuario inicia sesión a mano por SSO Keycloak
(sin captcha). Cuando la sesión queda activa:
  1. guarda el HTML de homePrivado (lista de expedientes relacionados),
  2. reporta total declarado, filas parseadas y si hay paginador,
  3. abre el detalle de la fila 0 (postback "visualizar") y guarda su HTML.

Los HTML quedan en recon/captures/ (gitignored: contienen datos personales reales).
Imprime progreso a stdout para poder monitorear el avance.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

# Permitir importar pjn_mcp sin instalar (src layout).
SRC = Path(__file__).resolve().parent.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from playwright.async_api import async_playwright  # noqa: E402

from pjn_mcp.browser import DEFAULT_USER_DATA_DIR, HOME_PRIVADO, SSO_HOST_SUFFIX  # noqa: E402
from pjn_mcp.forms import find_row_source_id  # noqa: E402
from pjn_mcp.parsers import detect_session, parse_lista_relacionados, parse_total_expedientes  # noqa: E402
from pjn_mcp.models import SessionStatus  # noqa: E402

OUT = Path(__file__).resolve().parent / "captures"
OUT.mkdir(parents=True, exist_ok=True)

LOGIN_TIMEOUT_S = 300  # 5 min para login manual


def _flush(msg: str) -> None:
    print(msg, flush=True)


async def _content_retry(page, intentos: int = 8, espera: float = 0.75) -> str:
    """Obtiene page.content() reintentando ante el error transitorio de navegación.

    Playwright lanza "Unable to retrieve content because the page is navigating"
    si se pide el HTML justo durante un redirect (típico durante el login SSO).
    """
    ultimo = ""
    for _ in range(intentos):
        try:
            return await page.content()
        except Exception as exc:  # noqa: BLE001
            ultimo = str(exc)
            await asyncio.sleep(espera)
    _flush(f"  (content() siguió fallando: {ultimo})")
    return ""


async def _click_visualizar(page, source_id: str) -> str:
    """Dispara el postback de visualizar localizando el <a> por substring del onclick."""
    selectors = [f'a[onclick*="{source_id}"]', "#" + source_id.replace(":", "\\:")]
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if await loc.count() == 0:
                continue
            async with page.expect_navigation(wait_until="domcontentloaded"):
                await loc.click(timeout=15_000)
            await asyncio.sleep(0.5)
            return await _content_retry(page)
        except Exception as exc:
            _flush(f"  selector {sel!r} falló: {exc}")
    # Fallback JS.
    async with page.expect_navigation(wait_until="domcontentloaded"):
        await page.evaluate(
            """(sid) => {
                for (const el of document.querySelectorAll('a[onclick]')) {
                    if ((el.getAttribute('onclick')||'').includes(sid)) { el.click(); return true; }
                }
                return false;
            }""",
            source_id,
        )
    await asyncio.sleep(0.5)
    return await _content_retry(page)


async def main() -> None:
    _flush(f"Perfil: {DEFAULT_USER_DATA_DIR}")
    DEFAULT_USER_DATA_DIR.mkdir(parents=True, exist_ok=True)
    pw = await async_playwright().start()
    ctx = await pw.chromium.launch_persistent_context(
        user_data_dir=str(DEFAULT_USER_DATA_DIR),
        channel="chromium",
        headless=False,
        viewport=None,
        args=["--disable-blink-features=AutomationControlled"],
        ignore_default_args=["--enable-automation"],
    )
    try:
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        _flush(f"Navegando a {HOME_PRIVADO} (headed). INICIÁ SESIÓN en la ventana...")
        await page.goto(HOME_PRIVADO, wait_until="domcontentloaded")

        # Esperar a que el usuario salga del SSO y vuelva a scw (login completado).
        # wait_for_url no sufre el error de "page navigating" como content().
        en_sso_inicial = SSO_HOST_SUFFIX in page.url
        _flush(f"  URL inicial: {page.url}  (en SSO={en_sso_inicial})")
        try:
            await page.wait_for_url(
                lambda u: (SSO_HOST_SUFFIX not in u) and ("scw.pjn.gov.ar" in u),
                timeout=LOGIN_TIMEOUT_S * 1000,
            )
        except Exception as exc:  # noqa: BLE001
            _flush(f"  wait_for_url no completó a tiempo: {exc}")

        # Estabilizar y verificar estado.
        try:
            await page.wait_for_load_state("domcontentloaded")
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(1.0)
        html = await _content_retry(page)
        status = detect_session(html, page.url)
        _flush(f"  estado tras login: {status.value} (url={page.url})")

        if status is not SessionStatus.ACTIVE:
            _flush(f"NO se detectó sesión activa (estado={status.value}). Abortando captura.")
            return

        _flush("LOGUEADO. Capturando lista...")
        # Releer homePrivado limpio.
        await page.goto(HOME_PRIVADO, wait_until="domcontentloaded")
        await asyncio.sleep(0.5)
        list_html = await _content_retry(page)
        (OUT / "homePrivado_live.html").write_text(list_html, encoding="utf-8")

        lista = parse_lista_relacionados(list_html)
        total = parse_total_expedientes(list_html)
        tiene_paginador = "divPagesAct" in list_html or 'class="pagination' in list_html
        _flush(
            f"LISTA: filas={len(lista.expedientes)} total_declarado={total} "
            f"session={lista.session.value} paginador={tiene_paginador}"
        )
        if lista.expedientes:
            e0 = lista.expedientes[0]
            _flush(f"  fila0: clave={e0.clave!r} ult_act={e0.ultima_actuacion!r} sit={e0.situacion!r}")

        # Detalle de la fila 0.
        if not lista.expedientes:
            _flush("Sin expedientes en la lista; no hay detalle que capturar.")
            return
        source_id = find_row_source_id(list_html, 0, "visualizar")
        _flush(f"Abriendo detalle fila 0 (source_id={source_id})...")
        if not source_id:
            _flush("No se pudo derivar el source_id de visualizar. Abortando detalle.")
            return
        detalle_html = await _click_visualizar(page, source_id)
        (OUT / "detalle_fila0_live.html").write_text(detalle_html, encoding="utf-8")
        _flush(
            f"DETALLE capturado: url={page.url} len={len(detalle_html)} "
            f"title={await page.title()!r}"
        )
        _flush("CAPTURA OK")
    finally:
        try:
            await ctx.close()
        finally:
            await pw.stop()


if __name__ == "__main__":
    asyncio.run(main())
