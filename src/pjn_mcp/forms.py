"""Helpers PUROS para localizar postbacks JSF (Mojarra) y construir payloads de POST.

Este módulo NO realiza ninguna operación de red. Trabaja exclusivamente sobre el
HTML (str ya decodificado) de la página privada SCW
(``consultaListaRelacionados.seam``) y deriva, de forma defensiva, los
identificadores JSF reales en lugar de asumir ``j_idt`` fijos.

Todas las funciones públicas son tolerantes a fallos: ante HTML inesperado,
faltante o malformado devuelven ``None`` (o un dict consistente) en vez de
lanzar excepciones.

Convenciones SCW relevantes:
    * El ``ViewState`` JSF se publica en un ``<input name="javax.faces.ViewState">``
      y es compartido por todos los ``<form>`` de la página.
    * La tabla de expedientes vive en el form ``tablaConsultaLista:tablaConsultaForm``
      y su ``<table>`` tiene un id que termina en ``:dataTable``.
    * Cada fila expone postbacks Mojarra (``mojarra.jsfcljs(...)``) cuyo
      *source id* sigue el patrón
      ``...:dataTable:{N}:{comp}`` con ``N`` = índice de fila 0-based.
"""

from __future__ import annotations

import json
import re
from typing import Final

from bs4 import BeautifulSoup
from bs4.element import Tag

__all__ = [
    "VIEWSTATE_FIELD",
    "LISTA_FORM_ID",
    "extract_viewstate",
    "find_row_source_id",
    "build_jsfcljs_payload",
    "build_visualizar_payload",
    "build_consulta_numero_payload",
]

#: Nombre del campo oculto que transporta el ViewState JSF en cada POST.
VIEWSTATE_FIELD: Final[str] = "javax.faces.ViewState"

#: Id del ``<form>`` contenedor de la tabla de expedientes relacionados.
LISTA_FORM_ID: Final[str] = "tablaConsultaLista:tablaConsultaForm"

# Acciones soportadas por fila -> (clase del icono FontAwesome, sufijo j_idt de fallback).
# El sufijo de fallback solo se usa si no se puede derivar el id real del HTML.
_ACTION_ICON: Final[dict[str, str]] = {
    "visualizar": "fa-eye",
    "libro": "fa-desktop",
    "escrito": "fa-pencil",
}
_ACTION_FALLBACK_SUFFIX: Final[dict[str, str]] = {
    "visualizar": "j_idt230",
    "libro": "j_idt234",
    "escrito": "j_idt241",
}

# Regex para extraer el primer argumento-objeto de mojarra.jsfcljs(form, {obj}, target).
# Captura el bloque {...} (no codicioso hasta la primera llave de cierre de nivel simple).
_JSFCLJS_OBJ_RE: Final[re.Pattern[str]] = re.compile(
    r"mojarra\.jsfcljs\(\s*[^,]+,\s*(\{.*?\})\s*,", re.DOTALL
)

# Regex para el contador "Se han encontrado un total de N expediente(s)."
_TOTAL_RE: Final[re.Pattern[str]] = re.compile(r"total de\s+(\d+)\s+expediente")


def _make_soup(html: str) -> BeautifulSoup | None:
    """Parsea ``html`` con lxml devolviendo ``None`` si la entrada es inválida."""
    if not isinstance(html, str) or not html:
        return None
    try:
        return BeautifulSoup(html, "lxml")
    except Exception:  # pragma: no cover - lxml es muy tolerante
        return None


def extract_viewstate(html: str) -> str | None:
    """Extrae el valor del ``javax.faces.ViewState`` del HTML.

    El ViewState es compartido por todos los forms de la página SCW, por lo que
    basta con tomar el primer ``<input>`` que lo declare.

    Args:
        html: HTML completo (str decodificado) de la página SCW.

    Returns:
        El valor del ViewState (p.ej. ``"-5705046952430423321:-880418505925492142"``)
        o ``None`` si no aparece o el HTML es inválido.
    """
    soup = _make_soup(html)
    if soup is None:
        return None
    try:
        node = soup.find("input", attrs={"name": VIEWSTATE_FIELD})
        if not isinstance(node, Tag):
            return None
        value = node.get("value")
        if isinstance(value, str) and value:
            return value
        return None
    except Exception:
        return None


def _find_data_table(soup: BeautifulSoup) -> Tag | None:
    """Localiza la ``<table>`` cuyo id termina en ``:dataTable``."""
    try:
        for table in soup.find_all("table"):
            if not isinstance(table, Tag):
                continue
            tid = table.get("id")
            if isinstance(tid, str) and tid.endswith(":dataTable"):
                return table
        return None
    except Exception:
        return None


def _get_data_rows(soup: BeautifulSoup) -> list[Tag]:
    """Devuelve las filas de datos (``tbody > tr`` directas) de la tabla de expedientes."""
    table = _find_data_table(soup)
    if table is None:
        return []
    try:
        tbody = table.find("tbody", recursive=False)
        if not isinstance(tbody, Tag):
            return []
        return [tr for tr in tbody.find_all("tr", recursive=False) if isinstance(tr, Tag)]
    except Exception:
        return []


def _source_id_from_onclick(onclick: str) -> str | None:
    """Extrae el *source id* JSF (clave del objeto de mojarra.jsfcljs) de un ``onclick``.

    El patrón Mojarra es::

        mojarra.jsfcljs(document.getElementById('FORM'),{'SRC':'SRC',...},'TARGET')

    Se devuelve ``SRC`` (la primera clave del objeto), que es el id del componente
    que dispara el postback.

    Args:
        onclick: Contenido del atributo ``onclick`` del ``<a>``/control.

    Returns:
        El source id o ``None`` si no se puede parsear.
    """
    if not isinstance(onclick, str) or "mojarra.jsfcljs" not in onclick:
        return None
    match = _JSFCLJS_OBJ_RE.search(onclick)
    if match is None:
        return None
    raw = match.group(1)
    # Algunos botones (p.ej. "visualizar") envuelven el jsfcljs en jsf.util.chain,
    # por lo que el onclick trae las comillas ESCAPADAS (\' \") y BeautifulSoup las
    # entrega con el backslash literal. Hay que des-escaparlas ANTES de normalizar a
    # JSON; si no, json.loads falla y el fallback captura un backslash final espurio
    # en el source id, corrompiendo el POST del postback.
    raw = raw.replace("\\'", "'").replace('\\"', '"')
    # El JS usa comillas simples; normalizamos a JSON (comillas dobles) para parsear.
    candidate = raw.replace("'", '"')
    try:
        obj = json.loads(candidate)
    except (ValueError, TypeError):
        # Fallback: tomar la primera clave por regex sobre el bloque crudo. La clase
        # excluye también el backslash para no arrastrar comillas escapadas residuales.
        key_match = re.search(r"['\"]([^'\"\\]+)['\"]\s*:", raw)
        return key_match.group(1) if key_match else None
    if not isinstance(obj, dict) or not obj:
        return None
    # La primera clave (que NO sea conversationPropagation) es el source id real.
    for key in obj:
        if key != "conversationPropagation":
            return key if isinstance(key, str) and key else None
    return None


def _icon_link_source(row: Tag, icon_class: str) -> str | None:
    """Busca dentro de ``row`` el ``<a>`` que contiene un ``<i>`` con ``icon_class``.

    Devuelve el source id derivado de su ``onclick`` (mojarra.jsfcljs).
    """
    try:
        for anchor in row.find_all("a"):
            if not isinstance(anchor, Tag):
                continue
            icon = anchor.find("i", class_=lambda c: bool(c) and icon_class in c)
            if icon is None:
                continue
            onclick = anchor.get("onclick")
            if isinstance(onclick, str):
                src = _source_id_from_onclick(onclick)
                if src:
                    return src
        return None
    except Exception:
        return None


def _favorito_source(row: Tag) -> str | None:
    """Busca el ``<a>`` de favorito (id que termina en ``:agregarAfavorito:outputLink``)."""
    try:
        for anchor in row.find_all("a"):
            if not isinstance(anchor, Tag):
                continue
            aid = anchor.get("id")
            if isinstance(aid, str) and aid.endswith(":agregarAfavorito:outputLink"):
                return aid
        return None
    except Exception:
        return None


def _data_table_id(soup: BeautifulSoup) -> str | None:
    """Devuelve el id completo de la ``<table>`` ``:dataTable`` (para fallbacks)."""
    table = _find_data_table(soup)
    if table is None:
        return None
    tid = table.get("id")
    return tid if isinstance(tid, str) and tid else None


def find_row_source_id(html: str, row_index: int, action: str) -> str | None:
    """Deriva el *source id* JSF de una acción de fila a partir del HTML real.

    Para cada acción se busca el control adecuado dentro de la fila ``row_index``:
        * ``"visualizar"``: ``<a>`` con icono ``fa-eye``.
        * ``"libro"``: ``<a>`` con icono ``fa-desktop`` (Libro digital).
        * ``"escrito"``: ``<a>`` con icono ``fa-pencil`` (Presentar escrito).
        * ``"favorito"``: ``<a>`` cuyo id termina en ``:agregarAfavorito:outputLink``.

    Si no se puede derivar del HTML (HTML degradado), se construye el id con los
    sufijos ``j_idt`` conocidos como último recurso, anclando al id real de la tabla.

    Args:
        html: HTML completo de la página SCW privada.
        row_index: Índice de fila 0-based.
        action: Una de ``{"visualizar", "libro", "escrito", "favorito"}``.

    Returns:
        El source id completo (p.ej.
        ``"tablaConsultaLista:tablaConsultaForm:j_idt179:dataTable:0:j_idt230"``)
        o ``None`` si la acción es desconocida o no se puede resolver.
    """
    if not isinstance(row_index, int) or row_index < 0:
        return None
    if action not in {"visualizar", "libro", "escrito", "favorito"}:
        return None

    soup = _make_soup(html)
    if soup is None:
        return None

    rows = _get_data_rows(soup)
    if row_index < len(rows):
        row = rows[row_index]
        if action == "favorito":
            src = _favorito_source(row)
        else:
            src = _icon_link_source(row, _ACTION_ICON[action])
        if src:
            return src

    # Fallback: construir el id con sufijos conocidos anclando al id de la tabla.
    table_id = _data_table_id(soup)
    if not table_id:
        return None
    if action == "favorito":
        return f"{table_id}:{row_index}:agregarAfavorito:outputLink"
    suffix = _ACTION_FALLBACK_SUFFIX.get(action)
    if not suffix:
        return None
    return f"{table_id}:{row_index}:{suffix}"


def build_jsfcljs_payload(
    form_id: str,
    source_id: str,
    viewstate: str,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    """Reproduce el cuerpo del POST que genera ``mojarra.jsfcljs``.

    Mojarra serializa el form ``form_id`` añadiendo un par ``{source_id: source_id}``
    (el botón "presionado") más el ViewState. Este helper construye ese diccionario.

    Args:
        form_id: Id del ``<form>`` contenedor (p.ej. :data:`LISTA_FORM_ID`).
        source_id: Id del componente que dispara el postback.
        viewstate: Valor del ViewState JSF.
        extra: Pares adicionales (p.ej. ``{"conversationPropagation": "join"}``).

    Returns:
        Diccionario ``str -> str`` listo para enviar como ``form-urlencoded``.
    """
    payload: dict[str, str] = {
        form_id: form_id,
        source_id: source_id,
        VIEWSTATE_FIELD: viewstate,
    }
    if extra:
        for key, value in extra.items():
            if isinstance(key, str):
                payload[key] = "" if value is None else str(value)
    return payload


def build_visualizar_payload(html: str, row_index: int) -> dict[str, str] | None:
    """Construye el payload del postback "visualizar" (botón ojo) de una fila.

    Combina :func:`find_row_source_id` (acción ``"visualizar"``),
    :func:`extract_viewstate` y :func:`build_jsfcljs_payload` sobre el form
    :data:`LISTA_FORM_ID`.

    Args:
        html: HTML completo de la página SCW privada.
        row_index: Índice de fila 0-based.

    Returns:
        El diccionario del POST o ``None`` si falta el source id o el ViewState.
    """
    source_id = find_row_source_id(html, row_index, "visualizar")
    if not source_id:
        return None
    viewstate = extract_viewstate(html)
    if not viewstate:
        return None
    return build_jsfcljs_payload(LISTA_FORM_ID, source_id, viewstate)


def _find_consulta_form(soup: BeautifulSoup) -> Tag | None:
    """Localiza el ``<form>`` de búsqueda por número (id que termina en ``:consultaExpediente``)."""
    try:
        for form in soup.find_all("form"):
            if not isinstance(form, Tag):
                continue
            fid = form.get("id")
            if isinstance(fid, str) and fid.endswith(":consultaExpediente"):
                return form
        return None
    except Exception:
        return None


def _input_name_endswith(form: Tag, suffix: str) -> str | None:
    """Devuelve el ``name`` de un control dentro de ``form`` cuyo name termina en ``suffix``."""
    try:
        for ctrl in form.find_all(["input", "select", "textarea"]):
            if not isinstance(ctrl, Tag):
                continue
            name = ctrl.get("name")
            if isinstance(name, str) and name.endswith(suffix):
                return name
        return None
    except Exception:
        return None


def build_consulta_numero_payload(
    html: str,
    *,
    camara: str,
    numero: str,
    anio: str,
    caratula: str = "",
    situacion: str = "",
    ver_todos: bool = False,
) -> dict[str, str] | None:
    """Construye el payload de la búsqueda por número (form ``...:consultaExpediente``).

    Deriva el prefijo real del form desde el HTML y mapea los campos a sus ``name``
    reales (Jurisdicción ``camara``, ``numero``, ``anio``, ``caratula``,
    ``situation``, checkbox "Ver todos" ``j_idt132`` y el submit
    ``consultaFiltroSearchButtonSAU``), añadiendo el ViewState compartido.

    Si algún campo opcional no se puede derivar del HTML, se reconstruye con los
    ids del contrato anclados al prefijo del form.

    Args:
        html: HTML completo de la página SCW privada.
        camara: Value numérico de la jurisdicción (p.ej. ``"4"`` CNE, ``"27"`` FTU).
        numero: Número de expediente.
        anio: Año del expediente.
        caratula: Texto de carátula (opcional).
        situacion: Value de situación del ``<select>`` (opcional).
        ver_todos: Si ``True``, marca el checkbox "Ver todos los expedientes".

    Returns:
        El diccionario del POST o ``None`` si no se halla el form o el ViewState.
    """
    soup = _make_soup(html)
    if soup is None:
        return None

    form = _find_consulta_form(soup)
    if form is None:
        return None

    form_id = form.get("id")
    if not isinstance(form_id, str) or not form_id:
        return None
    # Prefijo del panel padre (p.ej. "j_idt83") -> form_id == "<prefix>:consultaExpediente".
    prefix = form_id[: -len(":consultaExpediente")] if form_id.endswith(":consultaExpediente") else ""

    viewstate = extract_viewstate(html)
    if not viewstate:
        return None

    # Resolución de names: preferir el real del HTML, con fallback al id de contrato.
    name_camara = _input_name_endswith(form, ":camara") or f"{form_id}:camara"
    name_numero = _input_name_endswith(form, ":numero") or f"{form_id}:j_idt116:numero"
    name_anio = _input_name_endswith(form, ":anio") or f"{form_id}:j_idt118:anio"
    name_caratula = _input_name_endswith(form, ":caratula") or f"{form_id}:caratula"
    name_situacion = _input_name_endswith(form, ":situation") or f"{form_id}:situation"
    name_submit = (
        _input_name_endswith(form, ":consultaFiltroSearchButtonSAU")
        or f"{form_id}:consultaFiltroSearchButtonSAU"
    )

    payload: dict[str, str] = {
        # Marcador del form (JSF publica name=value con el id del form).
        form_id: form_id,
        name_camara: "" if camara is None else str(camara),
        name_numero: "" if numero is None else str(numero),
        name_anio: "" if anio is None else str(anio),
        name_caratula: caratula or "",
        name_situacion: situacion or "",
        name_submit: "Consultar",
        VIEWSTATE_FIELD: viewstate,
    }

    # El checkbox solo se envía si está marcado (semántica HTML estándar).
    if ver_todos:
        name_checkbox = _input_name_endswith(form, ":j_idt132")
        if not name_checkbox:
            # Buscar cualquier checkbox del form como heurística antes del fallback fijo.
            try:
                cb = form.find("input", attrs={"type": "checkbox"})
                if isinstance(cb, Tag) and isinstance(cb.get("name"), str):
                    name_checkbox = cb.get("name")
            except Exception:
                name_checkbox = None
        if not name_checkbox:
            name_checkbox = f"{form_id}:j_idt132"
        payload[name_checkbox] = "on"

    return payload
