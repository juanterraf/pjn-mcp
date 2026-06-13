"""Parsers puros del Sistema de Consulta Web (SCW) del Poder Judicial de la Nación.

Todas las funciones de este módulo son **puras**: reciben el HTML ya decodificado
a `str` (tal como lo devuelve ``playwright page.content()``) y devuelven modelos de
dominio de :mod:`pjn_mcp.models`. No hacen red, no tocan disco y **nunca** lanzan
excepción por HTML inesperado: ante una estructura desconocida degradan a vacío
(``[]`` / ``None`` / :data:`SessionStatus.UNKNOWN`) en lugar de propagar el error.

El contrato de selectores está verificado contra HTML real (ver
``tests/fixtures/scw_privado_sanitized.html``). Los ids autogenerados de JSF
(``j_idtNNN``) son frágiles entre releases, por lo que el anclaje se hace por
sufijos estables (``:dataTable``) y por clases CSS, nunca por el id completo.

Notas de encoding: las páginas SCW declaran charset ISO-8859-1 (latin-1). Como acá
siempre se recibe ``str`` (Playwright ya decodificó), el encoding no afecta a estos
parsers; solo importaría si alguna vez se hiciera un fetch httpx crudo de bytes.
"""

from __future__ import annotations

import re

from bs4 import BeautifulSoup
from bs4.element import Tag

from pjn_mcp.models import (
    DetalleExpediente,
    Expediente,
    ListaResult,
    Movimiento,
    SessionStatus,
)

__all__ = [
    "detect_session",
    "parse_total_expedientes",
    "parse_lista_relacionados",
    "parse_detalle",
]

# Regex del contador "Se han encontrado un total de N expediente(s)."
_TOTAL_RE = re.compile(r"total de\s+(\d+)\s+expediente", re.IGNORECASE)

# Fecha dd/MM/yyyy (acepta día/mes de 1 o 2 dígitos, ej. "5/06/2026").
_FECHA_RE = re.compile(r"\b\d{1,2}/\d{1,2}/\d{4}\b")

# Número de expediente "NNNNNN/AAAA" (con o sin sigla de cámara delante y sufijos).
# Sirve para distinguir el <span> del número del de "(agregar/quitar...)" del favorito.
_NUMERO_EXP_RE = re.compile(r"\d{3,}/\d{4}")


def _soup(html: str) -> BeautifulSoup:
    """Construye un :class:`BeautifulSoup` con parser ``lxml`` de forma tolerante.

    Si ``html`` no es un ``str`` utilizable o el parseo falla por cualquier motivo,
    devuelve una sopa vacía para que el resto del pipeline degrade a vacío en lugar
    de romper.
    """
    if not isinstance(html, str) or not html:
        return BeautifulSoup("", "lxml")
    try:
        return BeautifulSoup(html, "lxml")
    except Exception:  # pragma: no cover - lxml es muy tolerante
        return BeautifulSoup("", "lxml")


def _find_datatable(soup: BeautifulSoup) -> Tag | None:
    """Localiza la ``<table>`` de expedientes cuyo ``id`` termina en ``:dataTable``.

    El id completo en producción es del tipo
    ``tablaConsultaLista:tablaConsultaForm:j_idtNNN:dataTable`` con ``j_idtNNN``
    autogenerado, por lo que se busca por sufijo estable y no por id literal.
    Devuelve ``None`` si no hay ninguna tabla que matchee.
    """
    try:
        for table in soup.find_all("table", id=True):
            table_id = table.get("id", "")
            if isinstance(table_id, str) and table_id.endswith(":dataTable"):
                return table
    except Exception:
        return None
    return None


def _has_viewstate(soup: BeautifulSoup) -> bool:
    """Indica si la página trae el ``input`` JSF ``javax.faces.ViewState``."""
    try:
        return soup.find("input", attrs={"name": "javax.faces.ViewState"}) is not None
    except Exception:
        return False


def detect_session(html: str, url: str = "") -> SessionStatus:
    """Determina el estado de la sesión SCW a partir del HTML y la URL.

    Aplica la prioridad del contrato:
    ``EXPIRED (SSO) > PUBLIC_CAPTCHA > ACTIVE > UNKNOWN``. Se consideran señales
    tanto del cuerpo HTML como de la URL de la respuesta (útil cuando Keycloak
    redirige y el body todavía no es concluyente).

    :param html: HTML decodificado de la respuesta.
    :param url: URL final de la respuesta (opcional). Su host/path aporta señales.
    :returns: el :class:`SessionStatus` detectado; nunca lanza excepción.
    """
    html_l = html.lower() if isinstance(html, str) else ""
    url_l = url.lower() if isinstance(url, str) else ""
    soup = _soup(html)
    has_viewstate = _has_viewstate(soup)

    # --- 1) EXPIRED: redirección / pantalla de login de Keycloak (SSO) -----------
    # Señal por URL: el host termina en sso.pjn.gov.ar.
    host = ""
    m = re.match(r"[a-z]+://([^/]+)", url_l)
    if m:
        host = m.group(1).split(":", 1)[0]
    if host.endswith("sso.pjn.gov.ar"):
        return SessionStatus.EXPIRED
    # Señal por HTML: recursos/acciones del SSO o el formulario de login Keycloak,
    # siempre que NO haya ViewState JSF propio del SCW (una página SCW logueada
    # podría mencionar "iniciar sesión" en algún texto).
    sso_strong = "sso.pjn.gov.ar/auth" in html_l or 'id="kc-form-login"' in html_l
    sso_text = "iniciar sesión" in html_l or "inicie sesión" in html_l
    if sso_strong:
        return SessionStatus.EXPIRED
    if sso_text and not has_viewstate:
        return SessionStatus.EXPIRED

    # --- 2) PUBLIC_CAPTCHA: cayó a la consulta pública (home.seam) con captcha ----
    if (
        "pjn-captcha" in html_l
        or "captcha.pjn.gov.ar" in html_l
        or "sitekey=scw" in html_l
    ):
        return SessionStatus.PUBLIC_CAPTCHA

    # --- 3) ACTIVE: página privada con ViewState y tabla/menú de usuario ---------
    has_table = _find_datatable(soup) is not None
    active_markers = (
        has_table
        or "lista de expedientes relacionados" in html_l
        or "identity.logout" in html_l
    )
    if has_viewstate and active_markers:
        return SessionStatus.ACTIVE

    # --- 4) UNKNOWN: ninguna señal concluyente -----------------------------------
    return SessionStatus.UNKNOWN


def parse_total_expedientes(html: str) -> int | None:
    """Extrae el entero N del contador "Se han encontrado un total de N expediente(s).".

    :param html: HTML de la lista de expedientes relacionados.
    :returns: el total declarado como ``int``, o ``None`` si el contador no aparece
        o el número no es parseable.
    """
    if not isinstance(html, str) or not html:
        return None
    m = _TOTAL_RE.search(html)
    if m is None:
        return None
    try:
        return int(m.group(1))
    except (ValueError, TypeError):
        return None


def _cell_text(cell: Tag) -> str:
    """Texto normalizado de una celda: colapsa whitespace y aplica ``.strip()``."""
    try:
        return " ".join(cell.get_text(separator=" ", strip=True).split())
    except Exception:
        return ""


def parse_lista_relacionados(html: str) -> ListaResult:
    """Parsea la "Lista de Expedientes Relacionados" (consultaListaRelacionados.seam).

    Localiza la tabla cuyo ``id`` termina en ``:dataTable`` y, por cada fila del
    ``<tbody>``, toma las celdas ``td.column`` (las 5 primeras de datos:
    Expediente, Dependencia, Carátula, Situación, Últ. Act.). Cada texto se
    normaliza con ``.strip()`` y ``row_index`` es el índice 0-based de la fila.

    El ``session`` se obtiene de :func:`detect_session` y ``total_declarado`` de
    :func:`parse_total_expedientes`. Si no hay tabla y la sesión no es
    :data:`SessionStatus.ACTIVE`, devuelve ``ListaResult([], None, <estado>)``.

    :param html: HTML completo de la página privada de SCW.
    :returns: un :class:`ListaResult`; nunca lanza excepción.
    """
    session = detect_session(html)
    soup = _soup(html)
    table = _find_datatable(soup)

    if table is None:
        # Sin tabla: si además la sesión no está activa, devolvemos lista vacía con
        # total None para que el llamador sepa que no hubo datos que mostrar.
        total = parse_total_expedientes(html) if session is SessionStatus.ACTIVE else None
        return ListaResult([], total, session)

    expedientes: list[Expediente] = []
    try:
        tbody = table.find("tbody", recursive=False)
        rows = tbody.find_all("tr", recursive=False) if tbody is not None else []
    except Exception:
        rows = []

    for row_index, row in enumerate(rows):
        try:
            cells = row.find_all("td", class_="column", recursive=False)
        except Exception:
            cells = []
        if not cells:
            continue
        # Tomamos hasta 5 celdas de datos; rellenamos con "" si faltara alguna para
        # no romper ante filas con menos columnas de las esperadas.
        textos = [_cell_text(c) for c in cells[:5]]
        while len(textos) < 5:
            textos.append("")
        numero, dependencia, caratula, situacion, ultima_actuacion = textos[:5]
        expedientes.append(
            Expediente(
                numero=numero,
                dependencia=dependencia,
                caratula=caratula,
                situacion=situacion,
                ultima_actuacion=ultima_actuacion,
                row_index=row_index,
            )
        )

    total = parse_total_expedientes(html)
    return ListaResult(expedientes, total, session)


def _looks_like_header(text: str) -> bool:
    """Heurística: ¿el texto de una fila/encabezado parece la cabecera de actuaciones?"""
    t = text.lower()
    return (
        "fecha" in t
        and ("tipo" in t or "detalle" in t or "actuaci" in t or "descrip" in t)
    )


def _span_value(soup: BeautifulSoup, id_suffix: str) -> str:
    """Texto del primer ``<span>`` cuyo ``id`` termina en ``id_suffix`` (cabecera del detalle).

    La ficha de detalle (``expediente.seam``) publica los datos generales en spans
    con ids del tipo ``expediente:j_idtNNN:detailCover`` (carátula),
    ``...:detailDependencia``, ``...:detailSituation``, ``...:detailCamera``. El
    ``j_idtNNN`` es autogenerado, por eso anclamos por sufijo estable.
    """
    try:
        for span in soup.find_all("span", id=True):
            sid = span.get("id", "")
            if isinstance(sid, str) and sid.endswith(id_suffix):
                return _cell_text(span)
    except Exception:
        return ""
    return ""


def _numero_desde_label(soup: BeautifulSoup) -> str:
    """Extrae el número de expediente del bloque ``<label>Expediente:</label> <span>...``.

    En la ficha de detalle el número no tiene id propio: es el primer ``<span>`` del
    ``form-group`` cuyo ``<label>`` dice "Expediente". Se busca ese label y se toma
    el texto del span hermano dentro del mismo grupo.
    """
    try:
        for label in soup.find_all("label"):
            if _cell_text(label).rstrip(":").strip().lower() == "expediente":
                group = label.find_parent(class_="form-group") or label.parent
                if group is None:
                    continue
                for span in group.find_all("span"):
                    txt = _cell_text(span)
                    # El span del número trae el formato "<SIGLA> NNNNNN/AAAA"; evitamos
                    # el span del link de favorito ("(agregar/quitar...)").
                    if txt and _NUMERO_EXP_RE.search(txt):
                        return txt
    except Exception:
        return ""
    return ""


def _action_table(soup: BeautifulSoup) -> Tag | None:
    """Localiza la tabla de actuaciones cuyo ``id`` termina en ``:action-table``."""
    try:
        for table in soup.find_all("table", id=True):
            tid = table.get("id", "")
            if isinstance(tid, str) and tid.endswith(":action-table"):
                return table
    except Exception:
        return None
    return None


def _header_index_map(table: Tag) -> dict[str, int]:
    """Mapea nombre lógico de columna -> índice, leyendo el ``<thead>`` de la tabla.

    Tolerante al orden real de columnas (oficina/fecha/tipo/detalle/foja).
    """
    headers = [_cell_text(th) for th in table.find_all("th")]
    low = [h.lower() for h in headers]

    def _idx(*claves: str) -> int:
        for i, h in enumerate(low):
            if any(k in h for k in claves):
                return i
        return -1

    return {
        "oficina": _idx("oficina"),
        "fecha": _idx("fecha"),
        "tipo": _idx("tipo", "actuaci"),
        "detalle": _idx("descrip", "detalle"),
        "foja": _idx("a fs", "fs.", "foja"),
    }


def _cell_value_text(cell: Tag) -> str:
    """Texto "real" de una celda de actuación, descartando los ``<span class="sr-only">``.

    Cada celda trae ``<span class="sr-only">Fecha: </span><span class="font-color-black">VALOR</span>``;
    nos quedamos con el contenido del span de valor (o el texto sin el rótulo sr-only).
    """
    try:
        valor = cell.find("span", class_="font-color-black")
        if valor is not None:
            return _cell_text(valor)
        # Sin span de valor: tomar el texto quitando los sr-only (rótulos accesibles).
        for sr in cell.find_all("span", class_="sr-only"):
            sr.extract()
        return _cell_text(cell)
    except Exception:
        return _cell_text(cell)


def _documento_url(cell: Tag) -> str:
    """Extrae el enlace al documento de una celda de acciones (``viewer.seam``).

    Prefiere el enlace de "ver" (sin ``download=true``); si no, el de descarga.
    Devuelve la ruta relativa tal cual aparece (``/scw/viewer.seam?...``) o ``""``.
    """
    try:
        ver = ""
        descarga = ""
        for a in cell.find_all("a", href=True):
            href = a.get("href", "")
            if not isinstance(href, str) or "viewer.seam" not in href:
                continue
            if "download=true" in href:
                descarga = descarga or href
            else:
                ver = ver or href
        return ver or descarga
    except Exception:
        return ""


def _parse_movimientos(soup: BeautifulSoup) -> list[Movimiento]:
    """Extrae las actuaciones de la ficha de detalle.

    Estrategia principal (anclada a HTML real): la tabla ``expediente:action-table``
    con columnas [acciones, OFICINA, FECHA, TIPO, DESCRIPCIÓN/DETALLE, A FS.]. Se
    mapean las columnas por el ``<thead>`` (tolerante al orden) y se toma el texto de
    valor de cada celda (ignorando los rótulos ``sr-only``), más el enlace al
    documento de la columna de acciones.

    Fallback best-effort (otras vistas): tabla con headers reconocibles, y por último
    cualquier ``<tr>`` cuya primera celda sea una fecha dd/MM/yyyy. Nunca lanza.
    """
    # --- Estrategia principal: expediente:action-table -----------------------------
    table = _action_table(soup)
    if table is not None:
        try:
            cols = _header_index_map(table)
            body = table.find("tbody") or table
            movs: list[Movimiento] = []
            for tr in body.find_all("tr", recursive=False) or body.find_all("tr"):
                tds = tr.find_all("td", recursive=False)
                if not tds:
                    continue

                def _val(clave: str) -> str:
                    i = cols.get(clave, -1)
                    return _cell_value_text(tds[i]) if 0 <= i < len(tds) else ""

                fecha = _val("fecha")
                tipo = _val("tipo")
                detalle = _val("detalle")
                oficina = _val("oficina")
                foja = _val("foja")
                # La columna de acciones (índice 0 habitual) trae el link al documento.
                doc = _documento_url(tds[0]) if tds else ""
                # Saltar filas vacías (sin ningún dato).
                if not any((fecha, tipo, detalle, oficina, doc)):
                    continue
                movs.append(
                    Movimiento(
                        fecha=fecha,
                        tipo=tipo,
                        detalle=detalle,
                        oficina=oficina,
                        foja=foja,
                        documento_url=doc,
                    )
                )
            if movs:
                return movs
        except Exception:
            pass  # cae al fallback best-effort

    # --- Fallback 1: tabla con headers reconocibles --------------------------------
    movimientos: list[Movimiento] = []
    try:
        for table in soup.find_all("table"):
            headers = [
                _cell_text(th) for th in table.find_all("th")
            ] or [
                _cell_text(td)
                for td in (
                    table.find("tr").find_all("td") if table.find("tr") else []
                )
            ]
            joined = " ".join(headers)
            if not _looks_like_header(joined):
                continue
            low = [h.lower() for h in headers]

            def _idx(*claves: str) -> int:
                for i, h in enumerate(low):
                    if any(k in h for k in claves):
                        return i
                return -1

            i_fecha = _idx("fecha")
            i_tipo = _idx("tipo", "actuaci")
            i_detalle = _idx("detalle", "descrip")
            i_oficina = _idx("oficina", "depend")

            body = table.find("tbody") or table
            for tr in body.find_all("tr"):
                tds = tr.find_all("td")
                if not tds:
                    continue
                vals = [_cell_value_text(td) for td in tds]

                def _get(i: int) -> str:
                    return vals[i] if 0 <= i < len(vals) else ""

                fecha = _get(i_fecha)
                if not _FECHA_RE.search(fecha):
                    continue
                movimientos.append(
                    Movimiento(
                        fecha=fecha,
                        tipo=_get(i_tipo),
                        detalle=_get(i_detalle),
                        oficina=_get(i_oficina),
                    )
                )
            if movimientos:
                return movimientos
    except Exception:
        movimientos = []

    # --- Fallback 2: filas cuya primera celda es una fecha dd/MM/yyyy --------------
    try:
        for tr in soup.find_all("tr"):
            tds = tr.find_all("td")
            if not tds:
                continue
            vals = [_cell_text(td) for td in tds]
            if not _FECHA_RE.search(vals[0]):
                continue
            movimientos.append(
                Movimiento(
                    fecha=vals[0],
                    tipo=vals[1] if len(vals) > 1 else "",
                    detalle=vals[2] if len(vals) > 2 else "",
                    oficina=vals[3] if len(vals) > 3 else "",
                )
            )
    except Exception:
        return []

    return movimientos


def parse_detalle(html: str) -> DetalleExpediente:
    """Parsea la ficha de detalle de un expediente (``expediente.seam``).

    Anclado a la estructura real capturada: la cabecera "Datos Generales" expone el
    número (tras ``<label>Expediente:</label>``), la jurisdicción (``detailCamera``),
    la dependencia (``detailDependencia``), la situación (``detailSituation``) y la
    carátula (``detailCover``); las actuaciones viven en ``expediente:action-table``.

    Es defensivo: si la estructura difiere (otra vista o HTML degradado), cae a una
    extracción best-effort por etiquetas/headers y **nunca lanza**: devuelve los
    campos disponibles ("" si no se hallan) y ``movimientos=[]``.

    :param html: HTML de la ficha de detalle.
    :returns: un :class:`DetalleExpediente`; nunca lanza excepción.
    """
    soup = _soup(html)

    # --- Cabecera: primero por ids estables; fallback por etiqueta:valor en texto ---
    numero = _numero_desde_label(soup)
    jurisdiccion = _span_value(soup, "detailCamera")
    dependencia = _span_value(soup, "detailDependencia")
    situacion = _span_value(soup, "detailSituation")
    caratula = _span_value(soup, "detailCover")

    if not any((numero, caratula, dependencia, situacion)):
        # Fallback: pares "etiqueta: valor" en el texto (vistas alternativas).
        try:
            texto = soup.get_text(separator="\n")

            def _campo(*etiquetas: str) -> str:
                for et in etiquetas:
                    # re.escape + \b: "Expediente" NO debe matchear "Expedientes
                    # Relacionados" (prefijo) y contaminar la cabecera con basura.
                    patron = re.compile(rf"{re.escape(et)}\b\s*:?\s*(.+)", re.IGNORECASE)
                    for linea in texto.splitlines():
                        linea = linea.strip()
                        if not linea:
                            continue
                        m = patron.match(linea)
                        if m:
                            valor = " ".join(m.group(1).split())
                            if valor:
                                return valor
                return ""

            numero = numero or _campo("Expediente", "N° de Expediente", "Número")
            caratula = caratula or _campo("Carátula", "Caratula")
            dependencia = dependencia or _campo("Dependencia", "Oficina", "Juzgado")
            situacion = situacion or _campo("Situación", "Sit. Actual", "Situacion")
            jurisdiccion = jurisdiccion or _campo("Jurisdicción", "Jurisdiccion", "Cámara")
        except Exception:
            pass

    movimientos = _parse_movimientos(soup)

    return DetalleExpediente(
        numero=numero,
        caratula=caratula,
        dependencia=dependencia,
        situacion=situacion,
        jurisdiccion=jurisdiccion,
        movimientos=movimientos,
    )
