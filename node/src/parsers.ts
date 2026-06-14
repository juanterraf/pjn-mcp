/**
 * Parsers puros del Sistema de Consulta Web (SCW) del Poder Judicial de la Nación.
 *
 * Todas las funciones de este módulo son **puras**: reciben el HTML ya decodificado
 * a `string` (tal como lo devuelve `page.content()` de Playwright) y devuelven modelos
 * de dominio de {@link ./models.js}. No hacen red, no tocan disco y **nunca** lanzan
 * excepción por HTML inesperado: ante una estructura desconocida degradan a vacío
 * (`[]` / `null` / {@link SessionStatus.UNKNOWN}) en lugar de propagar el error.
 *
 * El contrato de selectores está verificado contra HTML real (ver
 * `tests/fixtures/scw_privado_sanitized.html`). Los ids autogenerados de JSF
 * (`j_idtNNN`) son frágiles entre releases, por lo que el anclaje se hace por
 * sufijos estables (`:dataTable`) y por clases CSS, nunca por el id completo.
 *
 * Port 1:1 de `src/pjn_mcp/parsers.py` usando cheerio.
 */

import * as cheerio from "cheerio";
import type { CheerioAPI, Cheerio } from "cheerio";
import type { AnyNode, Element } from "domhandler";

import {
  DetalleExpediente,
  Expediente,
  ListaResult,
  Movimiento,
  SessionStatus,
} from "./models.js";

/** Regex del contador "Se han encontrado un total de N expediente(s).". */
const TOTAL_RE = /total de\s+(\d+)\s+expediente/i;

/** Fecha dd/MM/yyyy (acepta día/mes de 1 o 2 dígitos, ej. "5/06/2026"). */
const FECHA_RE = /\b\d{1,2}\/\d{1,2}\/\d{4}\b/;

/**
 * Número de expediente "NNNNNN/AAAA" (con o sin sigla de cámara delante y sufijos).
 * Sirve para distinguir el `<span>` del número del de "(agregar/quitar...)" del favorito.
 */
const NUMERO_EXP_RE = /\d{3,}\/\d{4}/;

/**
 * Construye un {@link CheerioAPI} de forma tolerante.
 *
 * Si `html` no es un `string` utilizable o el parseo falla por cualquier motivo,
 * devuelve una sopa vacía para que el resto del pipeline degrade a vacío en lugar
 * de romper.
 *
 * @param html HTML decodificado (o cualquier valor).
 * @returns una instancia de cheerio (eventualmente sobre HTML vacío).
 */
function load(html: string): CheerioAPI {
  if (typeof html !== "string" || !html) {
    return cheerio.load("");
  }
  try {
    return cheerio.load(html);
  } catch {
    return cheerio.load("");
  }
}

/**
 * Texto normalizado de un nodo: colapsa whitespace y aplica trim.
 *
 * @param el selección cheerio de la celda/span/etc.
 * @returns el texto con espacios colapsados, o "" ante cualquier problema.
 */
function _cellText(el: Cheerio<AnyNode> | Cheerio<Element>): string {
  try {
    return el.text().split(/\s+/).filter(Boolean).join(" ");
  } catch {
    return "";
  }
}

/**
 * Texto de la página dividido por nodos de texto, equivalente a
 * BeautifulSoup `get_text(separator="\n")`: cada fragmento de texto queda en su
 * propia línea para poder matchear "Etiqueta: valor" línea por línea. cheerio
 * `.text()` concatena sin separadores (mezclaría "12345/2024Carátula: ..."), por
 * eso recolectamos los nodos de texto a mano.
 *
 * @param $ instancia cheerio de la página.
 * @returns líneas de texto no vacías, en orden de documento.
 */
function _textLines($: CheerioAPI): string[] {
  const out: string[] = [];
  // `$("*")` cubre todos los elementos del documento; cada nodo de texto es hijo
  // de exactamente un elemento, así que aparece una sola vez en sus contents.
  $("*")
    .contents()
    .each((_i, node) => {
      if ((node as AnyNode).type === "text") {
        const t = $(node).text().trim();
        if (t) {
          out.push(t);
        }
      }
    });
  return out;
}

/**
 * Localiza la `<table>` de expedientes cuyo `id` termina en `:dataTable`.
 *
 * El id completo en producción es del tipo
 * `tablaConsultaLista:tablaConsultaForm:j_idtNNN:dataTable` con `j_idtNNN`
 * autogenerado, por lo que se busca por sufijo estable y no por id literal.
 *
 * @param $ instancia cheerio cargada.
 * @returns la selección de la primera tabla que matchee (vacía si no hay).
 */
function _findDatatable($: CheerioAPI): Cheerio<Element> {
  try {
    return $('table[id$=":dataTable"]').first();
  } catch {
    return $([] as Element[]);
  }
}

/** Indica si la página trae el `input` JSF `javax.faces.ViewState`. */
function _hasViewState($: CheerioAPI): boolean {
  try {
    return $('input[name="javax.faces.ViewState"]').length > 0;
  } catch {
    return false;
  }
}

/**
 * Determina el estado de la sesión SCW a partir del HTML y la URL.
 *
 * Aplica la prioridad del contrato:
 * `EXPIRED (SSO) > PUBLIC_CAPTCHA > ACTIVE > UNKNOWN`. Se consideran señales
 * tanto del cuerpo HTML como de la URL de la respuesta (útil cuando Keycloak
 * redirige y el body todavía no es concluyente).
 *
 * @param html HTML decodificado de la respuesta.
 * @param url URL final de la respuesta (opcional). Su host/path aporta señales.
 * @returns el {@link SessionStatus} detectado; nunca lanza excepción.
 */
export function detectSession(html: string, url = ""): SessionStatus {
  const htmlL = typeof html === "string" ? html.toLowerCase() : "";
  const urlL = typeof url === "string" ? url.toLowerCase() : "";
  const $ = load(html);
  const hasViewState = _hasViewState($);

  // --- 1) EXPIRED: redirección / pantalla de login de Keycloak (SSO) -----------
  // Señal por URL: el host termina en sso.pjn.gov.ar.
  let host = "";
  const m = /^[a-z]+:\/\/([^/]+)/.exec(urlL);
  if (m) {
    host = m[1].split(":", 1)[0];
  }
  if (host.endsWith("sso.pjn.gov.ar")) {
    return SessionStatus.EXPIRED;
  }
  // Señal por HTML: recursos/acciones del SSO o el formulario de login Keycloak,
  // siempre que NO haya ViewState JSF propio del SCW (una página SCW logueada
  // podría mencionar "iniciar sesión" en algún texto).
  const ssoStrong =
    htmlL.includes("sso.pjn.gov.ar/auth") || htmlL.includes('id="kc-form-login"');
  const ssoText =
    htmlL.includes("iniciar sesión") || htmlL.includes("inicie sesión");
  if (ssoStrong) {
    return SessionStatus.EXPIRED;
  }
  if (ssoText && !hasViewState) {
    return SessionStatus.EXPIRED;
  }

  // --- 2) PUBLIC_CAPTCHA: cayó a la consulta pública (home.seam) con captcha ----
  if (
    htmlL.includes("pjn-captcha") ||
    htmlL.includes("captcha.pjn.gov.ar") ||
    htmlL.includes("sitekey=scw")
  ) {
    return SessionStatus.PUBLIC_CAPTCHA;
  }

  // --- 3) ACTIVE: página privada con ViewState y tabla/menú de usuario ---------
  const hasTable = _findDatatable($).length > 0;
  const activeMarkers =
    hasTable ||
    htmlL.includes("lista de expedientes relacionados") ||
    htmlL.includes("identity.logout");
  if (hasViewState && activeMarkers) {
    return SessionStatus.ACTIVE;
  }

  // --- 4) UNKNOWN: ninguna señal concluyente -----------------------------------
  return SessionStatus.UNKNOWN;
}

/**
 * Extrae el entero N del contador "Se han encontrado un total de N expediente(s).".
 *
 * @param html HTML de la lista de expedientes relacionados.
 * @returns el total declarado como `number`, o `null` si el contador no aparece
 *   o el número no es parseable.
 */
export function parseTotalExpedientes(html: string): number | null {
  if (typeof html !== "string" || !html) {
    return null;
  }
  const m = TOTAL_RE.exec(html);
  if (m === null) {
    return null;
  }
  const n = Number.parseInt(m[1], 10);
  return Number.isNaN(n) ? null : n;
}

/**
 * Parsea la "Lista de Expedientes Relacionados" (consultaListaRelacionados.seam).
 *
 * Localiza la tabla cuyo `id` termina en `:dataTable` y, por cada fila del
 * `<tbody>`, toma las celdas `td.column` (las 5 primeras de datos:
 * Expediente, Dependencia, Carátula, Situación, Últ. Act.). Cada texto se
 * normaliza y `rowIndex` es el índice 0-based de la fila.
 *
 * El `session` se obtiene de {@link detectSession} y `totalDeclarado` de
 * {@link parseTotalExpedientes}. Si no hay tabla y la sesión no es
 * {@link SessionStatus.ACTIVE}, devuelve `{ expedientes: [], totalDeclarado: null, session }`.
 *
 * @param html HTML completo de la página privada de SCW.
 * @returns un {@link ListaResult}; nunca lanza excepción.
 */
export function parseListaRelacionados(html: string): ListaResult {
  const session = detectSession(html);
  const $ = load(html);
  const table = _findDatatable($);

  if (table.length === 0) {
    // Sin tabla: si además la sesión no está activa, devolvemos lista vacía con
    // total null para que el llamador sepa que no hubo datos que mostrar.
    const total =
      session === SessionStatus.ACTIVE ? parseTotalExpedientes(html) : null;
    return { expedientes: [], totalDeclarado: total, session };
  }

  const expedientes: Expediente[] = [];
  let rows: Cheerio<Element>;
  try {
    rows = table.find("tbody").first().children("tr");
  } catch {
    rows = $([] as Element[]);
  }

  rows.each((rowIndex, row) => {
    let cells: Cheerio<Element>;
    try {
      cells = $(row).children("td.column");
    } catch {
      cells = $([] as Element[]);
    }
    if (cells.length === 0) {
      return;
    }
    // Tomamos hasta 5 celdas de datos; rellenamos con "" si faltara alguna para
    // no romper ante filas con menos columnas de las esperadas.
    const textos: string[] = [];
    cells.slice(0, 5).each((_i, c) => {
      textos.push(_cellText($(c)));
    });
    while (textos.length < 5) {
      textos.push("");
    }
    const [numero, dependencia, caratula, situacion, ultimaActuacion] = textos;
    expedientes.push({
      numero,
      dependencia,
      caratula,
      situacion,
      ultimaActuacion,
      rowIndex,
    });
  });

  const total = parseTotalExpedientes(html);
  return { expedientes, totalDeclarado: total, session };
}

/** Heurística: ¿el texto de una fila/encabezado parece la cabecera de actuaciones? */
function _looksLikeHeader(text: string): boolean {
  const t = text.toLowerCase();
  return (
    t.includes("fecha") &&
    (t.includes("tipo") ||
      t.includes("detalle") ||
      t.includes("actuaci") ||
      t.includes("descrip"))
  );
}

/**
 * Texto del primer `<span>` cuyo `id` termina en `idSuffix` (cabecera del detalle).
 *
 * La ficha de detalle (`expediente.seam`) publica los datos generales en spans
 * con ids del tipo `expediente:j_idtNNN:detailCover` (carátula),
 * `...:detailDependencia`, `...:detailSituation`, `...:detailCamera`. El
 * `j_idtNNN` es autogenerado, por eso anclamos por sufijo estable.
 *
 * @param $ instancia cheerio cargada.
 * @param idSuffix sufijo del id a buscar (ej. "detailCover").
 * @returns el texto normalizado, o "" si no hay span.
 */
function _spanValue($: CheerioAPI, idSuffix: string): string {
  try {
    const span = $(`span[id$="${idSuffix}"]`).first();
    return span.length > 0 ? _cellText(span) : "";
  } catch {
    return "";
  }
}

/**
 * Extrae el número de expediente del bloque `<label>Expediente:</label> <span>...`.
 *
 * En la ficha de detalle el número no tiene id propio: es el primer `<span>` del
 * `form-group` cuyo `<label>` dice "Expediente". Se busca ese label y se toma
 * el texto del span hermano dentro del mismo grupo.
 *
 * @param $ instancia cheerio cargada.
 * @returns el texto del número (formato "<SIGLA> NNNNNN/AAAA"), o "".
 */
function _numeroDesdeLabel($: CheerioAPI): string {
  try {
    let resultado = "";
    $("label").each((_i, labelEl) => {
      if (resultado) {
        return;
      }
      const label = $(labelEl);
      const txt = _cellText(label).replace(/:+$/, "").trim().toLowerCase();
      if (txt !== "expediente") {
        return;
      }
      let group = label.closest(".form-group");
      if (group.length === 0) {
        group = label.parent();
      }
      if (group.length === 0) {
        return;
      }
      group.find("span").each((_j, spanEl) => {
        if (resultado) {
          return;
        }
        const stext = _cellText($(spanEl));
        // El span del número trae el formato "<SIGLA> NNNNNN/AAAA"; evitamos
        // el span del link de favorito ("(agregar/quitar...)").
        if (stext && NUMERO_EXP_RE.test(stext)) {
          resultado = stext;
        }
      });
    });
    return resultado;
  } catch {
    return "";
  }
}

/**
 * Localiza la tabla de actuaciones cuyo `id` termina en `:action-table`.
 *
 * @param $ instancia cheerio cargada.
 * @returns la selección de la tabla (vacía si no hay).
 */
function _actionTable($: CheerioAPI): Cheerio<Element> {
  try {
    return $('table[id$=":action-table"]').first();
  } catch {
    return $([] as Element[]);
  }
}

/** Mapa lógico de columnas de actuaciones -> índice. */
interface ColumnMap {
  oficina: number;
  fecha: number;
  tipo: number;
  detalle: number;
  foja: number;
}

/**
 * Mapea nombre lógico de columna -> índice, leyendo el `<thead>` de la tabla.
 *
 * Tolerante al orden real de columnas (oficina/fecha/tipo/detalle/foja).
 *
 * @param $ instancia cheerio cargada.
 * @param table selección de la tabla de actuaciones.
 * @returns el mapa de columnas (índice -1 si no se halla la columna).
 */
function _headerIndexMap($: CheerioAPI, table: Cheerio<Element>): ColumnMap {
  const low: string[] = [];
  table.find("th").each((_i, th) => {
    low.push(_cellText($(th)).toLowerCase());
  });

  const idx = (...claves: string[]): number => {
    for (let i = 0; i < low.length; i++) {
      if (claves.some((k) => low[i].includes(k))) {
        return i;
      }
    }
    return -1;
  };

  return {
    oficina: idx("oficina"),
    fecha: idx("fecha"),
    tipo: idx("tipo", "actuaci"),
    detalle: idx("descrip", "detalle"),
    foja: idx("a fs", "fs.", "foja"),
  };
}

/**
 * Texto "real" de una celda de actuación, descartando los `<span class="sr-only">`.
 *
 * Cada celda trae `<span class="sr-only">Fecha: </span><span class="font-color-black">VALOR</span>`;
 * nos quedamos con el contenido del span de valor (o el texto sin el rótulo sr-only).
 *
 * @param $ instancia cheerio cargada.
 * @param cell selección de la celda `<td>`.
 * @returns el texto de valor normalizado.
 */
function _cellValueText($: CheerioAPI, cell: Cheerio<Element>): string {
  try {
    const valor = cell.find("span.font-color-black").first();
    if (valor.length > 0) {
      return _cellText(valor);
    }
    // Sin span de valor: tomar el texto quitando los sr-only (rótulos accesibles).
    const clone = cell.clone();
    clone.find("span.sr-only").remove();
    return _cellText(clone);
  } catch {
    return _cellText(cell);
  }
}

/**
 * Extrae el enlace al documento de una celda de acciones (`viewer.seam`).
 *
 * Prefiere el enlace de "ver" (sin `download=true`); si no, el de descarga.
 * Devuelve la ruta relativa tal cual aparece (`/scw/viewer.seam?...`) o "".
 *
 * @param $ instancia cheerio cargada.
 * @param cell selección de la celda de acciones `<td>`.
 * @returns la URL del documento, o "".
 */
function _documentoUrl($: CheerioAPI, cell: Cheerio<Element>): string {
  try {
    let ver = "";
    let descarga = "";
    cell.find("a[href]").each((_i, a) => {
      const href = $(a).attr("href") ?? "";
      if (typeof href !== "string" || !href.includes("viewer.seam")) {
        return;
      }
      if (href.includes("download=true")) {
        descarga = descarga || href;
      } else {
        ver = ver || href;
      }
    });
    return ver || descarga;
  } catch {
    return "";
  }
}

/**
 * Extrae las actuaciones de la ficha de detalle.
 *
 * Estrategia principal (anclada a HTML real): la tabla `expediente:action-table`
 * con columnas [acciones, OFICINA, FECHA, TIPO, DESCRIPCIÓN/DETALLE, A FS.]. Se
 * mapean las columnas por el `<thead>` (tolerante al orden) y se toma el texto de
 * valor de cada celda (ignorando los rótulos `sr-only`), más el enlace al
 * documento de la columna de acciones.
 *
 * Fallback best-effort (otras vistas): tabla con headers reconocibles, y por último
 * cualquier `<tr>` cuya primera celda sea una fecha dd/MM/yyyy. Nunca lanza.
 *
 * @param $ instancia cheerio cargada.
 * @returns la lista de movimientos (eventualmente vacía).
 */
function _parseMovimientos($: CheerioAPI): Movimiento[] {
  // --- Estrategia principal: expediente:action-table -----------------------------
  const table = _actionTable($);
  if (table.length > 0) {
    try {
      const cols = _headerIndexMap($, table);
      let body = table.find("tbody").first();
      if (body.length === 0) {
        body = table;
      }
      let trs = body.children("tr");
      if (trs.length === 0) {
        trs = body.find("tr");
      }
      const movs: Movimiento[] = [];
      trs.each((_i, trEl) => {
        const tds = $(trEl).children("td");
        if (tds.length === 0) {
          return;
        }
        const val = (clave: keyof ColumnMap): string => {
          const i = cols[clave];
          return i >= 0 && i < tds.length
            ? _cellValueText($, tds.eq(i))
            : "";
        };
        const fecha = val("fecha");
        const tipo = val("tipo");
        const detalle = val("detalle");
        const oficina = val("oficina");
        const foja = val("foja");
        // La columna de acciones (índice 0 habitual) trae el link al documento.
        const doc = tds.length > 0 ? _documentoUrl($, tds.eq(0)) : "";
        // Saltar filas vacías (sin ningún dato).
        if (!(fecha || tipo || detalle || oficina || doc)) {
          return;
        }
        movs.push({
          fecha,
          tipo,
          detalle,
          oficina,
          foja,
          documentoUrl: doc,
        });
      });
      if (movs.length > 0) {
        return movs;
      }
    } catch {
      // cae al fallback best-effort
    }
  }

  // --- Fallback 1: tabla con headers reconocibles --------------------------------
  let movimientos: Movimiento[] = [];
  try {
    const tablas = $("table").toArray();
    for (const tableEl of tablas) {
      const tableSel = $(tableEl);
      const headers: string[] = [];
      tableSel.find("th").each((_i, th) => {
        headers.push(_cellText($(th)));
      });
      if (headers.length === 0) {
        const firstTr = tableSel.find("tr").first();
        if (firstTr.length > 0) {
          firstTr.children("td").each((_i, td) => {
            headers.push(_cellText($(td)));
          });
        }
      }
      const joined = headers.join(" ");
      if (!_looksLikeHeader(joined)) {
        continue;
      }
      const low = headers.map((h) => h.toLowerCase());

      const idx = (...claves: string[]): number => {
        for (let i = 0; i < low.length; i++) {
          if (claves.some((k) => low[i].includes(k))) {
            return i;
          }
        }
        return -1;
      };

      const iFecha = idx("fecha");
      const iTipo = idx("tipo", "actuaci");
      const iDetalle = idx("detalle", "descrip");
      const iOficina = idx("oficina", "depend");

      let body = tableSel.find("tbody").first();
      if (body.length === 0) {
        body = tableSel;
      }
      body.find("tr").each((_i, trEl) => {
        const tds = $(trEl).find("td");
        if (tds.length === 0) {
          return;
        }
        const vals: string[] = [];
        tds.each((_j, td) => {
          vals.push(_cellValueText($, $(td)));
        });
        const get = (i: number): string =>
          i >= 0 && i < vals.length ? vals[i] : "";
        const fecha = get(iFecha);
        if (!FECHA_RE.test(fecha)) {
          return;
        }
        movimientos.push({
          fecha,
          tipo: get(iTipo),
          detalle: get(iDetalle),
          oficina: get(iOficina),
          foja: "",
          documentoUrl: "",
        });
      });
      if (movimientos.length > 0) {
        return movimientos;
      }
    }
  } catch {
    movimientos = [];
  }

  // --- Fallback 2: filas cuya primera celda es una fecha dd/MM/yyyy --------------
  try {
    $("tr").each((_i, trEl) => {
      const tds = $(trEl).find("td");
      if (tds.length === 0) {
        return;
      }
      const vals: string[] = [];
      tds.each((_j, td) => {
        vals.push(_cellText($(td)));
      });
      if (!FECHA_RE.test(vals[0])) {
        return;
      }
      movimientos.push({
        fecha: vals[0],
        tipo: vals.length > 1 ? vals[1] : "",
        detalle: vals.length > 2 ? vals[2] : "",
        oficina: vals.length > 3 ? vals[3] : "",
        foja: "",
        documentoUrl: "",
      });
    });
  } catch {
    return [];
  }

  return movimientos;
}

/**
 * Parsea la ficha de detalle de un expediente (`expediente.seam`).
 *
 * Anclado a la estructura real capturada: la cabecera "Datos Generales" expone el
 * número (tras `<label>Expediente:</label>`), la jurisdicción (`detailCamera`),
 * la dependencia (`detailDependencia`), la situación (`detailSituation`) y la
 * carátula (`detailCover`); las actuaciones viven en `expediente:action-table`.
 *
 * Es defensivo: si la estructura difiere (otra vista o HTML degradado), cae a una
 * extracción best-effort por etiquetas/headers y **nunca lanza**: devuelve los
 * campos disponibles ("" si no se hallan) y `movimientos: []`.
 *
 * @param html HTML de la ficha de detalle.
 * @returns un {@link DetalleExpediente}; nunca lanza excepción.
 */
export function parseDetalle(html: string): DetalleExpediente {
  const $ = load(html);

  // --- Cabecera: primero por ids estables; fallback por etiqueta:valor en texto ---
  let numero = _numeroDesdeLabel($);
  let jurisdiccion = _spanValue($, "detailCamera");
  let dependencia = _spanValue($, "detailDependencia");
  let situacion = _spanValue($, "detailSituation");
  let caratula = _spanValue($, "detailCover");

  if (!(numero || caratula || dependencia || situacion)) {
    // Fallback: pares "etiqueta: valor" en el texto (vistas alternativas).
    try {
      const lineas = _textLines($);

      const campo = (...etiquetas: string[]): string => {
        for (const et of etiquetas) {
          // \b: "Expediente" NO debe matchear "Expedientes Relacionados"
          // (prefijo) y contaminar la cabecera con basura.
          const patron = new RegExp(
            `${escapeRegExp(et)}\\b\\s*:?\\s*(.+)`,
            "i",
          );
          for (const lineaRaw of lineas) {
            const linea = lineaRaw.trim();
            if (!linea) {
              continue;
            }
            const m = patron.exec(linea);
            if (m) {
              const valor = m[1].split(/\s+/).filter(Boolean).join(" ");
              if (valor) {
                return valor;
              }
            }
          }
        }
        return "";
      };

      numero = numero || campo("Expediente", "N° de Expediente", "Número");
      caratula = caratula || campo("Carátula", "Caratula");
      dependencia = dependencia || campo("Dependencia", "Oficina", "Juzgado");
      situacion = situacion || campo("Situación", "Sit. Actual", "Situacion");
      jurisdiccion =
        jurisdiccion || campo("Jurisdicción", "Jurisdiccion", "Cámara");
    } catch {
      // degradar: dejamos los valores actuales
    }
  }

  const movimientos = _parseMovimientos($);

  return {
    numero,
    caratula,
    dependencia,
    situacion,
    jurisdiccion,
    movimientos,
  };
}

/**
 * Escapa los metacaracteres de una cadena para usarla literal en una expresión regular.
 *
 * @param s cadena a escapar.
 * @returns la cadena con los metacaracteres regex escapados.
 */
function escapeRegExp(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}
