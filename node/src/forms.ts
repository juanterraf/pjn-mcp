/**
 * Helpers PUROS para localizar postbacks JSF (Mojarra) y construir payloads de POST.
 *
 * Este módulo NO realiza ninguna operación de red. Trabaja exclusivamente sobre el
 * HTML (string ya decodificado) de la página privada SCW
 * (`consultaListaRelacionados.seam`) y deriva, de forma defensiva, los
 * identificadores JSF reales en lugar de asumir `j_idt` fijos.
 *
 * Todas las funciones públicas son tolerantes a fallos: ante HTML inesperado,
 * faltante o malformado devuelven `null` (o un dict consistente) en vez de
 * lanzar excepciones.
 *
 * Convenciones SCW relevantes:
 *   - El `ViewState` JSF se publica en un `<input name="javax.faces.ViewState">`
 *     y es compartido por todos los `<form>` de la página.
 *   - La tabla de expedientes vive en el form `tablaConsultaLista:tablaConsultaForm`
 *     y su `<table>` tiene un id que termina en `:dataTable`.
 *   - Cada fila expone postbacks Mojarra (`mojarra.jsfcljs(...)`) cuyo
 *     *source id* sigue el patrón `...:dataTable:{N}:{comp}` con `N` = índice de
 *     fila 0-based.
 *
 * Port 1:1 de `src/pjn_mcp/forms.py` (BeautifulSoup/lxml) sobre cheerio.
 */

import * as cheerio from "cheerio";
import type { CheerioAPI } from "cheerio";
import type { AnyNode, Element } from "domhandler";

/** Nombre del campo oculto que transporta el ViewState JSF en cada POST. */
export const VIEWSTATE_FIELD = "javax.faces.ViewState";

/** Id del `<form>` contenedor de la tabla de expedientes relacionados. */
export const LISTA_FORM_ID = "tablaConsultaLista:tablaConsultaForm";

/** Acciones soportadas por fila que se derivan de un icono FontAwesome. */
type AccionFila = "visualizar" | "libro" | "escrito" | "favorito";

/**
 * Acciones soportadas por fila -> clase del icono FontAwesome.
 * El sufijo de fallback (ver {@link ACTION_FALLBACK_SUFFIX}) solo se usa si no se
 * puede derivar el id real del HTML.
 */
const ACTION_ICON: Readonly<Record<string, string>> = {
  visualizar: "fa-eye",
  libro: "fa-desktop",
  escrito: "fa-pencil",
};

/** Sufijos `j_idt` conocidos para el fallback cuando el HTML está degradado. */
const ACTION_FALLBACK_SUFFIX: Readonly<Record<string, string>> = {
  visualizar: "j_idt230",
  libro: "j_idt234",
  escrito: "j_idt241",
};

/**
 * Regex para extraer el primer argumento-objeto de
 * `mojarra.jsfcljs(form, {obj}, target)`. Captura el bloque `{...}` (no codicioso
 * hasta la primera llave de cierre de nivel simple). Equivale a `re.DOTALL` con
 * el flag `s`.
 */
const JSFCLJS_OBJ_RE = /mojarra\.jsfcljs\(\s*[^,]+,\s*(\{[\s\S]*?\})\s*,/;

/**
 * Parsea `html` con cheerio devolviendo `null` si la entrada es inválida.
 *
 * @param html - HTML a parsear.
 * @returns El API de cheerio o `null` si la entrada no es un string no vacío.
 */
function makeSoup(html: string): CheerioAPI | null {
  if (typeof html !== "string" || !html) {
    return null;
  }
  try {
    return cheerio.load(html);
  } catch {
    return null;
  }
}

/**
 * Extrae el valor del `javax.faces.ViewState` del HTML.
 *
 * El ViewState es compartido por todos los forms de la página SCW, por lo que
 * basta con tomar el primer `<input>` que lo declare.
 *
 * @param html - HTML completo (string decodificado) de la página SCW.
 * @returns El valor del ViewState (p.ej.
 *   `"-5705046952430423321:-880418505925492142"`) o `null` si no aparece o el
 *   HTML es inválido.
 */
export function extractViewstate(html: string): string | null {
  const $ = makeSoup(html);
  if ($ === null) {
    return null;
  }
  try {
    const node = $(`input[name="${VIEWSTATE_FIELD}"]`).first();
    if (node.length === 0) {
      return null;
    }
    const value = node.attr("value");
    if (typeof value === "string" && value) {
      return value;
    }
    return null;
  } catch {
    return null;
  }
}

/**
 * Localiza la `<table>` cuyo id termina en `:dataTable`.
 *
 * @param $ - API de cheerio cargado.
 * @returns El elemento `<table>` o `null` si no existe.
 */
function findDataTable($: CheerioAPI): Element | null {
  try {
    let found: Element | null = null;
    $("table").each((_i, el) => {
      if (found !== null) {
        return;
      }
      const tid = $(el).attr("id");
      if (typeof tid === "string" && tid.endsWith(":dataTable")) {
        found = el as Element;
      }
    });
    return found;
  } catch {
    return null;
  }
}

/**
 * Devuelve las filas de datos (`tbody > tr` directas) de la tabla de expedientes.
 *
 * @param $ - API de cheerio cargado.
 * @returns Lista de elementos `<tr>` (posiblemente vacía).
 */
function getDataRows($: CheerioAPI): Element[] {
  const table = findDataTable($);
  if (table === null) {
    return [];
  }
  try {
    const tbody = $(table).children("tbody").first();
    if (tbody.length === 0) {
      return [];
    }
    const rows: Element[] = [];
    tbody.children("tr").each((_i, el) => {
      rows.push(el as Element);
    });
    return rows;
  } catch {
    return [];
  }
}

/**
 * Extrae el *source id* JSF (clave del objeto de `mojarra.jsfcljs`) de un `onclick`.
 *
 * El patrón Mojarra es:
 *
 *   mojarra.jsfcljs(document.getElementById('FORM'),{'SRC':'SRC',...},'TARGET')
 *
 * Se devuelve `SRC` (la primera clave del objeto, ignorando
 * `conversationPropagation`), que es el id del componente que dispara el postback.
 *
 * @param onclick - Contenido del atributo `onclick` del `<a>`/control.
 * @returns El source id o `null` si no se puede parsear.
 */
function sourceIdFromOnclick(onclick: string): string | null {
  if (typeof onclick !== "string" || !onclick.includes("mojarra.jsfcljs")) {
    return null;
  }
  const match = JSFCLJS_OBJ_RE.exec(onclick);
  if (match === null) {
    return null;
  }
  const raw = match[1];
  if (raw === undefined) {
    return null;
  }
  // Algunos botones (p.ej. "visualizar") envuelven el jsfcljs en jsf.util.chain,
  // por lo que el onclick trae las comillas ESCAPADAS (\' \") y el parser HTML las
  // entrega con el backslash literal. Hay que des-escaparlas ANTES de normalizar a
  // JSON; si no, JSON.parse falla y el fallback captura un backslash final espurio
  // en el source id, corrompiendo el POST del postback.
  const unescaped = raw.replace(/\\'/g, "'").replace(/\\"/g, '"');
  // El JS usa comillas simples; normalizamos a JSON (comillas dobles) para parsear.
  const candidate = unescaped.replace(/'/g, '"');
  let obj: unknown;
  try {
    obj = JSON.parse(candidate);
  } catch {
    // Fallback: tomar la primera clave por regex sobre el bloque crudo (sin
    // des-escapar). La clase excluye también el backslash para no arrastrar
    // comillas escapadas residuales.
    const keyMatch = /['"]([^'"\\]+)['"]\s*:/.exec(unescaped);
    return keyMatch && keyMatch[1] ? keyMatch[1] : null;
  }
  if (typeof obj !== "object" || obj === null || Array.isArray(obj)) {
    return null;
  }
  const keys = Object.keys(obj as Record<string, unknown>);
  if (keys.length === 0) {
    return null;
  }
  // La primera clave (que NO sea conversationPropagation) es el source id real.
  for (const key of keys) {
    if (key !== "conversationPropagation") {
      return key ? key : null;
    }
  }
  return null;
}

/**
 * Busca dentro de `row` el `<a>` que contiene un `<i>` con `iconClass`.
 *
 * @param $ - API de cheerio cargado.
 * @param row - Elemento `<tr>` de la fila.
 * @param iconClass - Clase FontAwesome a buscar (p.ej. `fa-eye`).
 * @returns El source id derivado de su `onclick` (mojarra.jsfcljs) o `null`.
 */
function iconLinkSource($: CheerioAPI, row: Element, iconClass: string): string | null {
  try {
    let found: string | null = null;
    $(row)
      .find("a")
      .each((_i, anchorNode) => {
        if (found !== null) {
          return;
        }
        const anchor = $(anchorNode as AnyNode);
        // <i> cuya lista de clases contiene iconClass (subcadena, como el lambda Python).
        const icon = anchor.find("i").filter((_j, iconNode) => {
          const cls = $(iconNode as AnyNode).attr("class");
          return typeof cls === "string" && cls.includes(iconClass);
        });
        if (icon.length === 0) {
          return;
        }
        const onclick = anchor.attr("onclick");
        if (typeof onclick === "string") {
          const src = sourceIdFromOnclick(onclick);
          if (src) {
            found = src;
          }
        }
      });
    return found;
  } catch {
    return null;
  }
}

/**
 * Busca el `<a>` de favorito (id que termina en `:agregarAfavorito:outputLink`).
 *
 * @param $ - API de cheerio cargado.
 * @param row - Elemento `<tr>` de la fila.
 * @returns El id del anchor de favorito o `null`.
 */
function favoritoSource($: CheerioAPI, row: Element): string | null {
  try {
    let found: string | null = null;
    $(row)
      .find("a")
      .each((_i, anchorNode) => {
        if (found !== null) {
          return;
        }
        const aid = $(anchorNode as AnyNode).attr("id");
        if (typeof aid === "string" && aid.endsWith(":agregarAfavorito:outputLink")) {
          found = aid;
        }
      });
    return found;
  } catch {
    return null;
  }
}

/**
 * Devuelve el id completo de la `<table>` `:dataTable` (para fallbacks).
 *
 * @param $ - API de cheerio cargado.
 * @returns El id de la tabla o `null`.
 */
function dataTableId($: CheerioAPI): string | null {
  const table = findDataTable($);
  if (table === null) {
    return null;
  }
  const tid = $(table).attr("id");
  return typeof tid === "string" && tid ? tid : null;
}

/**
 * Deriva el *source id* JSF de una acción de fila a partir del HTML real.
 *
 * Para cada acción se busca el control adecuado dentro de la fila `rowIndex`:
 *   - `"visualizar"`: `<a>` con icono `fa-eye`.
 *   - `"libro"`: `<a>` con icono `fa-desktop` (Libro digital).
 *   - `"escrito"`: `<a>` con icono `fa-pencil` (Presentar escrito).
 *   - `"favorito"`: `<a>` cuyo id termina en `:agregarAfavorito:outputLink`.
 *
 * Si no se puede derivar del HTML (HTML degradado), se construye el id con los
 * sufijos `j_idt` conocidos como último recurso, anclando al id real de la tabla.
 *
 * @param html - HTML completo de la página SCW privada.
 * @param rowIndex - Índice de fila 0-based.
 * @param action - Una de `{"visualizar", "libro", "escrito", "favorito"}`.
 * @returns El source id completo (p.ej.
 *   `"tablaConsultaLista:tablaConsultaForm:j_idt179:dataTable:0:j_idt230"`) o
 *   `null` si la acción es desconocida o no se puede resolver.
 */
export function findRowSourceId(
  html: string,
  rowIndex: number,
  action: "visualizar" | "libro" | "escrito" | "favorito",
): string | null {
  if (!Number.isInteger(rowIndex) || rowIndex < 0) {
    return null;
  }
  const acciones: ReadonlySet<AccionFila> = new Set<AccionFila>([
    "visualizar",
    "libro",
    "escrito",
    "favorito",
  ]);
  if (!acciones.has(action)) {
    return null;
  }

  const $ = makeSoup(html);
  if ($ === null) {
    return null;
  }

  const rows = getDataRows($);
  if (rowIndex < rows.length) {
    const row = rows[rowIndex];
    if (row !== undefined) {
      let src: string | null;
      if (action === "favorito") {
        src = favoritoSource($, row);
      } else {
        const iconClass = ACTION_ICON[action];
        src = iconClass ? iconLinkSource($, row, iconClass) : null;
      }
      if (src) {
        return src;
      }
    }
  }

  // Fallback: construir el id con sufijos conocidos anclando al id de la tabla.
  const tableId = dataTableId($);
  if (!tableId) {
    return null;
  }
  if (action === "favorito") {
    return `${tableId}:${rowIndex}:agregarAfavorito:outputLink`;
  }
  const suffix = ACTION_FALLBACK_SUFFIX[action];
  if (!suffix) {
    return null;
  }
  return `${tableId}:${rowIndex}:${suffix}`;
}

/**
 * Reproduce el cuerpo del POST que genera `mojarra.jsfcljs`.
 *
 * Mojarra serializa el form `formId` añadiendo un par `{sourceId: sourceId}`
 * (el botón "presionado") más el ViewState. Este helper construye ese objeto.
 *
 * @param formId - Id del `<form>` contenedor (p.ej. {@link LISTA_FORM_ID}).
 * @param sourceId - Id del componente que dispara el postback.
 * @param viewstate - Valor del ViewState JSF.
 * @param extra - Pares adicionales (p.ej. `{"conversationPropagation": "join"}`).
 * @returns Objeto `string -> string` listo para enviar como `form-urlencoded`.
 */
export function buildJsfcljsPayload(
  formId: string,
  sourceId: string,
  viewstate: string,
  extra?: Record<string, string>,
): Record<string, string> {
  const payload: Record<string, string> = {
    [formId]: formId,
    [sourceId]: sourceId,
    [VIEWSTATE_FIELD]: viewstate,
  };
  if (extra) {
    for (const [key, value] of Object.entries(extra)) {
      if (typeof key === "string") {
        payload[key] = value === null || value === undefined ? "" : String(value);
      }
    }
  }
  return payload;
}

/**
 * Construye el payload del postback "visualizar" (botón ojo) de una fila.
 *
 * Combina {@link findRowSourceId} (acción `"visualizar"`),
 * {@link extractViewstate} y {@link buildJsfcljsPayload} sobre el form
 * {@link LISTA_FORM_ID}.
 *
 * @param html - HTML completo de la página SCW privada.
 * @param rowIndex - Índice de fila 0-based.
 * @returns El objeto del POST o `null` si falta el source id o el ViewState.
 */
export function buildVisualizarPayload(
  html: string,
  rowIndex: number,
): Record<string, string> | null {
  const sourceId = findRowSourceId(html, rowIndex, "visualizar");
  if (!sourceId) {
    return null;
  }
  const viewstate = extractViewstate(html);
  if (!viewstate) {
    return null;
  }
  return buildJsfcljsPayload(LISTA_FORM_ID, sourceId, viewstate);
}

/**
 * Localiza el `<form>` de búsqueda por número (id que termina en
 * `:consultaExpediente`).
 *
 * @param $ - API de cheerio cargado.
 * @returns El elemento `<form>` o `null`.
 */
function findConsultaForm($: CheerioAPI): Element | null {
  try {
    let found: Element | null = null;
    $("form").each((_i, el) => {
      if (found !== null) {
        return;
      }
      const fid = $(el).attr("id");
      if (typeof fid === "string" && fid.endsWith(":consultaExpediente")) {
        found = el as Element;
      }
    });
    return found;
  } catch {
    return null;
  }
}

/**
 * Devuelve el `name` de un control dentro de `form` cuyo name termina en `suffix`.
 *
 * @param $ - API de cheerio cargado.
 * @param form - Elemento `<form>`.
 * @param suffix - Sufijo del atributo `name` a buscar.
 * @returns El `name` encontrado o `null`.
 */
function inputNameEndswith($: CheerioAPI, form: Element, suffix: string): string | null {
  try {
    let found: string | null = null;
    $(form)
      .find("input, select, textarea")
      .each((_i, el) => {
        if (found !== null) {
          return;
        }
        const name = $(el as AnyNode).attr("name");
        if (typeof name === "string" && name.endsWith(suffix)) {
          found = name;
        }
      });
    return found;
  } catch {
    return null;
  }
}

/**
 * Construye el payload de la búsqueda por número (form `...:consultaExpediente`).
 *
 * Deriva el prefijo real del form desde el HTML y mapea los campos a sus `name`
 * reales (Jurisdicción `camara`, `numero`, `anio`, `caratula`, `situation`,
 * checkbox "Ver todos" `j_idt132` y el submit `consultaFiltroSearchButtonSAU`),
 * añadiendo el ViewState compartido.
 *
 * Si algún campo opcional no se puede derivar del HTML, se reconstruye con los
 * ids del contrato anclados al prefijo del form.
 *
 * @param html - HTML completo de la página SCW privada.
 * @param opts - Parámetros de la búsqueda.
 * @param opts.camara - Value numérico de la jurisdicción (p.ej. `"4"` CNE, `"27"` FTU).
 * @param opts.numero - Número de expediente.
 * @param opts.anio - Año del expediente.
 * @param opts.caratula - Texto de carátula (opcional).
 * @param opts.situacion - Value de situación del `<select>` (opcional).
 * @param opts.verTodos - Si `true`, marca el checkbox "Ver todos los expedientes".
 * @returns El objeto del POST o `null` si no se halla el form o el ViewState.
 */
export function buildConsultaNumeroPayload(
  html: string,
  opts: {
    camara: string;
    numero: string;
    anio: string;
    caratula?: string;
    situacion?: string;
    verTodos?: boolean;
  },
): Record<string, string> | null {
  const $ = makeSoup(html);
  if ($ === null) {
    return null;
  }

  const form = findConsultaForm($);
  if (form === null) {
    return null;
  }

  const formId = $(form).attr("id");
  if (typeof formId !== "string" || !formId) {
    return null;
  }

  const viewstate = extractViewstate(html);
  if (!viewstate) {
    return null;
  }

  const { camara, numero, anio } = opts;
  const caratula = opts.caratula ?? "";
  const situacion = opts.situacion ?? "";
  const verTodos = opts.verTodos ?? false;

  // Resolución de names: preferir el real del HTML, con fallback al id de contrato.
  const nameCamara = inputNameEndswith($, form, ":camara") ?? `${formId}:camara`;
  const nameNumero = inputNameEndswith($, form, ":numero") ?? `${formId}:j_idt116:numero`;
  const nameAnio = inputNameEndswith($, form, ":anio") ?? `${formId}:j_idt118:anio`;
  const nameCaratula = inputNameEndswith($, form, ":caratula") ?? `${formId}:caratula`;
  const nameSituacion = inputNameEndswith($, form, ":situation") ?? `${formId}:situation`;
  const nameSubmit =
    inputNameEndswith($, form, ":consultaFiltroSearchButtonSAU") ??
    `${formId}:consultaFiltroSearchButtonSAU`;

  const payload: Record<string, string> = {
    // Marcador del form (JSF publica name=value con el id del form).
    [formId]: formId,
    [nameCamara]: camara === null || camara === undefined ? "" : String(camara),
    [nameNumero]: numero === null || numero === undefined ? "" : String(numero),
    [nameAnio]: anio === null || anio === undefined ? "" : String(anio),
    [nameCaratula]: caratula || "",
    [nameSituacion]: situacion || "",
    [nameSubmit]: "Consultar",
    [VIEWSTATE_FIELD]: viewstate,
  };

  // El checkbox solo se envía si está marcado (semántica HTML estándar).
  if (verTodos) {
    let nameCheckbox = inputNameEndswith($, form, ":j_idt132");
    if (!nameCheckbox) {
      // Buscar cualquier checkbox del form como heurística antes del fallback fijo.
      try {
        const cb = $(form).find('input[type="checkbox"]').first();
        const cbName = cb.attr("name");
        if (cb.length > 0 && typeof cbName === "string") {
          nameCheckbox = cbName;
        }
      } catch {
        nameCheckbox = null;
      }
    }
    if (!nameCheckbox) {
      nameCheckbox = `${formId}:j_idt132`;
    }
    payload[nameCheckbox] = "on";
  }

  return payload;
}
