/**
 * Servidor MCP de pjn-mcp: expone las tools del flujo de seguimiento de expedientes.
 *
 * Este módulo es el punto de entrada del servidor MCP (transporte stdio). Su diseño
 * clave es la **inicialización perezosa**: importar este módulo NO lanza el navegador
 * ni abre la base de datos de seguimiento. El navegador (Playwright) y el `Tracker`
 * (SQLite) se crean on-demand la primera vez que una tool los necesita, y todo acceso
 * al navegador se serializa con un mutex async global porque Playwright usa un único
 * proceso por `user_data_dir` y las tools pueden invocarse concurrentemente.
 *
 * Convenciones:
 * - Logging SIEMPRE a stderr con `console.error` (stdout está reservado para el
 *   protocolo stdio de MCP).
 * - Las tools nunca propagan excepciones crudas: ante un error devuelven un objeto con
 *   la clave `error` para que el modelo pueda reaccionar.
 * - El "seguimiento" evita el captcha de la consulta pública: en vez de abrir cada
 *   expediente, compara la columna "Últ. Act." de la lista privada entre snapshots.
 */

import { fileURLToPath } from "node:url";
import { resolve } from "node:path";

import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import { z } from "zod";

import { PjnBrowser } from "./browser.js";
import { SessionStatus } from "./models.js";
import { Tracker } from "./tracking.js";

// --------------------------------------------------------------------------- //
// Singletons perezosos a nivel módulo.
//
// No se instancian en el import: se crean la primera vez que una tool los pide.
// `browserLock()` serializa TODO acceso al navegador (un proceso por user_data_dir).
// --------------------------------------------------------------------------- //

/** Instancia perezosa única del navegador (creada on-demand). */
let browser: PjnBrowser | null = null;

/** Instancia perezosa única del tracker de seguimiento (creada on-demand). */
let tracker: Tracker | null = null;

/**
 * Cola de promesas que actúa como mutex async global para serializar el acceso al
 * navegador. Cada `runExclusive` encadena su trabajo al final de la cola, de modo
 * que dos tools concurrentes nunca tocan el contexto de Playwright a la vez.
 */
let browserLockChain: Promise<void> = Promise.resolve();

/**
 * Ejecuta `fn` en exclusión mutua respecto de cualquier otro acceso al navegador.
 *
 * Equivalente al `async with _browser_lock:` de la versión Python. Encadena la
 * tarea al final de `browserLockChain` y resuelve/rechaza con el resultado de `fn`,
 * liberando el lock pase lo que pase (éxito o error).
 *
 * @typeParam T - Tipo de retorno de la función protegida.
 * @param fn - Función async a ejecutar de forma serializada.
 * @returns El valor resuelto por `fn`.
 */
async function runExclusive<T>(fn: () => Promise<T>): Promise<T> {
  const previo = browserLockChain;
  let liberar!: () => void;
  // El próximo en la cola esperará a que terminemos (éxito o error).
  browserLockChain = new Promise<void>((res) => {
    liberar = res;
  });
  try {
    await previo;
    return await fn();
  } finally {
    liberar();
  }
}

/**
 * Devuelve el {@link PjnBrowser} global, creándolo perezosamente la primera vez.
 *
 * No lanza el navegador todavía: solo construye el objeto controlador. El proceso
 * de Chromium se abre recién cuando una tool ejecuta una acción de navegación.
 *
 * @returns La instancia única de `PjnBrowser`.
 */
function getBrowser(): PjnBrowser {
  if (browser === null) {
    console.error("Creando instancia perezosa de PjnBrowser");
    browser = new PjnBrowser();
  }
  return browser;
}

/**
 * Devuelve el {@link Tracker} global, creándolo perezosamente la primera vez.
 *
 * El `Tracker` encapsula el almacenamiento local (SQLite) de snapshots y de la
 * lista de expedientes seguidos. No depende del navegador.
 *
 * @returns La instancia única de `Tracker`.
 */
function getTracker(): Tracker {
  if (tracker === null) {
    console.error("Creando instancia perezosa de Tracker");
    tracker = new Tracker();
  }
  return tracker;
}

/**
 * Normaliza el resultado de `loginInteractivo` a un {@link SessionStatus}.
 *
 * Acepta tanto un `SessionStatus` como su valor string, para ser tolerante a
 * pequeñas variaciones de firma (degrada a `UNKNOWN` ante valores desconocidos).
 *
 * @param value - Valor devuelto por el login.
 * @returns El `SessionStatus` correspondiente.
 */
function asStatus(value: unknown): SessionStatus {
  if (
    value === SessionStatus.ACTIVE ||
    value === SessionStatus.EXPIRED ||
    value === SessionStatus.PUBLIC_CAPTCHA ||
    value === SessionStatus.UNKNOWN
  ) {
    return value;
  }
  if (typeof value === "string") {
    const match = Object.values(SessionStatus).find((s) => s === value);
    return (match as SessionStatus | undefined) ?? SessionStatus.UNKNOWN;
  }
  return SessionStatus.UNKNOWN;
}

/**
 * Extrae un mensaje legible de un error desconocido para devolverlo en `error`.
 *
 * @param exc - Valor capturado en un `catch` (puede no ser un `Error`).
 * @returns El texto del error.
 */
function errorMessage(exc: unknown): string {
  return exc instanceof Error ? exc.message : String(exc);
}

/**
 * Envuelve un objeto serializable en el formato de respuesta de una tool MCP.
 *
 * @param obj - Objeto a serializar como único bloque de texto JSON.
 * @returns La estructura `{ content: [{ type: "text", text }] }` esperada por MCP.
 */
function jsonResult(obj: unknown): { content: Array<{ type: "text"; text: string }> } {
  return { content: [{ type: "text", text: JSON.stringify(obj, null, 2) }] };
}

// --------------------------------------------------------------------------- //
// Servidor MCP.
// --------------------------------------------------------------------------- //

/** Servidor MCP (creado en el import; NO lanza navegador ni DB). */
const server = new McpServer({ name: "pjn-mcp", version: "0.1.1" });

// --------------------------------------------------------------------------- //
// Tools.
// --------------------------------------------------------------------------- //

server.registerTool(
  "login",
  {
    description:
      "Inicia sesión en el PJN. IMPORTANTE: al ejecutarla SE ABRE UNA VENTANA DE " +
      "GOOGLE CHROME en la pantalla del usuario, con el login del PJN (SSO Keycloak). " +
      "El usuario debe escribir SU usuario y contraseña EN ESA VENTANA (nunca en el " +
      "chat: la contraseña no se comparte con vos ni con Claude). Antes o al llamarla, " +
      "AVISÁ al usuario: «Se va a abrir una ventana de Chrome; completá ahí tu usuario " +
      "y contraseña del PJN». La sesión queda persistida y normalmente solo hace falta " +
      "una vez. Sin captcha. Puede tardar mientras el usuario completa el login.",
  },
  async () => {
    try {
      const b = getBrowser();
      const raw = await runExclusive(() => b.loginInteractivo());
      const status = asStatus(raw);
      let mensaje: string;
      if (status === SessionStatus.ACTIVE) {
        mensaje =
          "✅ Sesión iniciada correctamente. Ya podés pedirme que liste tus " +
          "expedientes o que revise novedades.";
      } else if (status === SessionStatus.PUBLIC_CAPTCHA) {
        mensaje =
          "Se abrió la consulta pública (con captcha) en vez del acceso privado. " +
          "Volvé a pedirme iniciar sesión y, en la ventana de Chrome, ingresá por tu " +
          "usuario del PJN (SSO).";
      } else {
        // EXPIRED / UNKNOWN: el login no se confirmó (no se completó, o la espera de
        // esta llamada se agotó). Guiá al usuario hacia la ventana de Chrome.
        mensaje =
          "Se abrió una ventana de Google Chrome para iniciar sesión en el PJN. " +
          "Si sigue abierta, escribí ahí tu usuario y contraseña. Si YA te logueaste, " +
          "pedime que liste tus expedientes (la sesión pudo guardarse igual). Si la " +
          "ventana se cerró, pedime de nuevo «iniciá sesión».";
      }
      return jsonResult({ session: status, mensaje });
    } catch (exc) {
      console.error("Error en login()", exc);
      return jsonResult({ error: errorMessage(exc), session: SessionStatus.UNKNOWN });
    }
  },
);

server.registerTool(
  "listar_mis_expedientes",
  {
    description:
      "Lista tus expedientes relacionados de la página privada del PJN (número/clave, " +
      "carátula, dependencia, situación y última actuación). Requiere sesión activa (no " +
      "resuelve captcha). Toma un snapshot interno para que revisar_movimientos() pueda " +
      "detectar cambios.",
  },
  async () => {
    try {
      const b = getBrowser();
      const res = await runExclusive(() => b.fetchListaRelacionados());

      if (res.session !== SessionStatus.ACTIVE) {
        return jsonResult({
          session: res.session,
          necesitaLogin: true,
          expedientes: [],
          totalDeclarado: res.totalDeclarado,
        });
      }

      // Snapshot base para el seguimiento posterior (no debe romper la tool si falla).
      try {
        getTracker().snapshot(res.expedientes);
      } catch (exc) {
        console.error("No se pudo tomar snapshot de la lista", exc);
      }

      return jsonResult({
        expedientes: res.expedientes,
        totalDeclarado: res.totalDeclarado,
        session: res.session,
        necesitaLogin: false,
        total: res.expedientes.length,
      });
    } catch (exc) {
      console.error("Error en listar_mis_expedientes()", exc);
      return jsonResult({
        error: errorMessage(exc),
        session: SessionStatus.UNKNOWN,
        necesitaLogin: true,
        expedientes: [],
      });
    }
  },
);

server.registerTool(
  "ver_expediente",
  {
    description:
      "Abre el detalle y los movimientos de un expediente de tu lista. row_index es el " +
      "índice 0-based de la fila tal como lo devuelve listar_mis_expedientes() (campo " +
      "rowIndex de cada expediente).",
    inputSchema: { rowIndex: z.number().int().min(0) },
  },
  async ({ rowIndex }) => {
    try {
      const b = getBrowser();
      const det = await runExclusive(() => b.fetchDetallePorFila(rowIndex));
      return jsonResult(det);
    } catch (exc) {
      console.error(`Error en ver_expediente(rowIndex=${rowIndex})`, exc);
      return jsonResult({ error: errorMessage(exc), rowIndex });
    }
  },
);

server.registerTool(
  "seguir_expediente",
  {
    description:
      "Marca un expediente para seguimiento local. clave es el texto de la columna " +
      "Expediente normalizado (mayúsculas y espacios colapsados), tal como aparece en " +
      "el campo clave de cada expediente. Devuelve la lista actualizada de claves seguidas.",
    inputSchema: { clave: z.string() },
  },
  async ({ clave }) => {
    try {
      const t = getTracker();
      t.seguir(clave);
      return jsonResult({ siguiendo: t.seguidos(), clave });
    } catch (exc) {
      console.error(`Error en seguir_expediente(clave=${JSON.stringify(clave)})`, exc);
      return jsonResult({ error: errorMessage(exc), clave });
    }
  },
);

server.registerTool(
  "dejar_de_seguir",
  {
    description:
      "Deja de seguir un expediente. clave es la clave normalizada del expediente. " +
      "Devuelve la lista actualizada de claves seguidas.",
    inputSchema: { clave: z.string() },
  },
  async ({ clave }) => {
    try {
      const t = getTracker();
      t.dejarDeSeguir(clave);
      return jsonResult({ siguiendo: t.seguidos(), clave });
    } catch (exc) {
      console.error(`Error en dejar_de_seguir(clave=${JSON.stringify(clave)})`, exc);
      return jsonResult({ error: errorMessage(exc), clave });
    }
  },
);

server.registerTool(
  "revisar_movimientos",
  {
    description:
      "Revisa la lista privada y avisa qué expedientes seguidos cambiaron. Solo lee la " +
      "lista (sin abrir cada expediente ni resolver captcha) y compara la columna 'Últ. " +
      "Act.' de los seguidos contra el último snapshot; luego actualiza el snapshot.",
  },
  async () => {
    try {
      const b = getBrowser();
      const res = await runExclusive(() => b.fetchListaRelacionados());

      if (res.session !== SessionStatus.ACTIVE) {
        return jsonResult({
          session: res.session,
          necesitaLogin: true,
          novedades: [],
          revisados: 0,
        });
      }

      try {
        const t = getTracker();
        const novedades = t.detectarNovedades(res.expedientes, { soloSeguidos: true });
        t.snapshot(res.expedientes);
        return jsonResult({
          novedades,
          revisados: res.expedientes.length,
          session: res.session,
        });
      } catch (exc) {
        console.error("Error detectando novedades", exc);
        return jsonResult({
          error: errorMessage(exc),
          session: res.session,
          novedades: [],
          revisados: res.expedientes.length,
        });
      }
    } catch (exc) {
      console.error("Error en revisar_movimientos()", exc);
      return jsonResult({
        error: errorMessage(exc),
        session: SessionStatus.UNKNOWN,
        necesitaLogin: true,
        novedades: [],
        revisados: 0,
      });
    }
  },
);

// --------------------------------------------------------------------------- //
// Entry point.
// --------------------------------------------------------------------------- //

/**
 * Conecta el transporte stdio y arranca el servidor MCP.
 *
 * Loguea el inicio a stderr (stdout está reservado para el protocolo stdio).
 * No bloquea el import: solo se ejecuta cuando este archivo es el entry-point.
 */
export async function main(): Promise<void> {
  console.error("Iniciando servidor pjn-mcp (stdio)");
  const transport = new StdioServerTransport();
  await server.connect(transport);
}

// Detección de entry-point en ESM: comparar el script invocado (process.argv[1])
// con la ruta de este módulo. Solo arranca el servidor si se ejecutó directamente.
const invocado = process.argv[1] ? resolve(process.argv[1]) : "";
const esteModulo = resolve(fileURLToPath(import.meta.url));
if (invocado === esteModulo) {
  main().catch((exc: unknown) => {
    console.error("Fallo fatal en main()", exc);
    process.exitCode = 1;
  });
}
