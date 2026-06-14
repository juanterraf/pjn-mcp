/**
 * Capa Playwright de pjn-mcp (Node).
 *
 * Este módulo es el ÚNICO con efectos de red: mantiene vivo UN `BrowserContext`
 * persistente entre llamadas (perfil en disco con las cookies de la sesión SSO
 * de Keycloak) y expone operaciones de alto nivel sobre el portal SCW del Poder
 * Judicial de la Nación:
 *
 * - {@link PjnBrowser.loginInteractivo} — abre el navegador con ventana para que
 *   el usuario haga login manual contra `sso.pjn.gov.ar`.
 * - {@link PjnBrowser.fetchListaRelacionados} — trae y parsea la "Lista de
 *   Expedientes Relacionados".
 * - {@link PjnBrowser.fetchDetallePorFila} — abre el detalle de una fila.
 *
 * Diseño:
 *  - Inicialización perezosa: importar este módulo NO lanza el navegador; el
 *    contexto recién se crea en el primer uso ({@link PjnBrowser.start}).
 *  - Serialización: todo acceso/recreación del contexto pasa por un mini-mutex
 *    async porque sólo puede haber un proceso por `userDataDir`.
 *  - Robustez: un flag `_alive` se actualiza desde el evento `close` del
 *    contexto; antes de cada operación se hace un health-check y, si murió, se
 *    recrea. Los locks huérfanos de Chromium (`SingletonLock` y compañía) se
 *    limpian al arrancar si el perfil no está en uso.
 *
 * Diferencia de diseño con la versión Python: por DEFECTO se usa el canal
 * `"chrome"` (Chrome del sistema), evitando descargar Chromium.
 *
 * No se testea en CI (no hay sesión SSO disponible), por eso está escrito de
 * forma defensiva contra la API real de Playwright.
 */

import { chromium, type BrowserContext, type Page } from "playwright-core";
import { promises as fs } from "node:fs";
import * as os from "node:os";
import * as path from "node:path";

import { SessionStatus, type ListaResult, type DetalleExpediente } from "./models.js";
import { detectSession, parseDetalle, parseListaRelacionados } from "./parsers.js";
import { extractViewstate, findRowSourceId } from "./forms.js";

// --------------------------------------------------------------------------- //
// Constantes
// --------------------------------------------------------------------------- //

/** Raíz del portal SCW. */
export const SCW_ROOT = "https://scw.pjn.gov.ar/scw";
/** Página privada (lista de expedientes relacionados). */
export const HOME_PRIVADO = SCW_ROOT + "/homePrivado.seam";
/** Sufijo de host del SSO de Keycloak; si aparece en la URL, hay que loguear. */
export const SSO_HOST_SUFFIX = "sso.pjn.gov.ar";

/**
 * Nombres de los lockfiles que Chromium deja en el `userDataDir` y que, si el
 * navegador se cerró de forma abrupta, impiden volver a abrir el perfil.
 */
const LOCK_FILES: readonly string[] = [
  "SingletonLock",
  "SingletonCookie",
  "SingletonSocket",
  "lockfile",
];

/**
 * Logging SIEMPRE a stderr: stdout está reservado para el protocolo stdio de
 * MCP. Nunca usar `console.log`.
 */
function log(message: string, ...args: unknown[]): void {
  console.error(`[pjn_mcp.browser] ${message}`, ...args);
}

/**
 * Devuelve el directorio de perfil por defecto según la plataforma.
 *
 * En Windows usa `%LOCALAPPDATA%/pjn-mcp/profile`; en el resto,
 * `~/.local/share/pjn-mcp/profile`.
 */
function defaultUserDataDir(): string {
  if (process.platform === "win32") {
    const base = process.env["LOCALAPPDATA"] || path.join(os.homedir(), "AppData", "Local");
    return path.join(base, "pjn-mcp", "profile");
  }
  return path.join(os.homedir(), ".local", "share", "pjn-mcp", "profile");
}

/** Directorio de perfil por defecto (cookies SSO persistentes). */
export const DEFAULT_USER_DATA_DIR: string = defaultUserDataDir();

/**
 * Tipo de cookie tal cual lo devuelve/consume Playwright (`ctx.cookies()` /
 * `ctx.addCookies()`). Se persiste tal cual a JSON.
 */
type StoredCookie = Awaited<ReturnType<BrowserContext["cookies"]>>[number];

/** Opciones de construcción de {@link PjnBrowser}. */
export interface PjnBrowserOptions {
  /** Carpeta del perfil persistente de Chromium. Default según plataforma. */
  userDataDir?: string;
  /** Canal del navegador a usar. Default `"chrome"` (Chrome del sistema). */
  channel?: string;
  /** Si arranca sin ventana. Default `true`. */
  headless?: boolean;
}

/**
 * Envoltorio async sobre un `BrowserContext` persistente de Chrome.
 *
 * Una sola instancia debe vivir durante toda la ejecución del servidor MCP. El
 * contexto se crea perezosamente y se reutiliza entre tools; el acceso está
 * serializado por un mini-mutex async para respetar la restricción de "un
 * proceso por `userDataDir`".
 */
export class PjnBrowser {
  /** Carpeta del perfil persistente. */
  private readonly userDataDir: string;
  /** Canal del navegador (Chrome del sistema por defecto). */
  private readonly channel: string;
  /** Modo headless actual del contexto vivo. */
  private headless: boolean;

  /**
   * Archivo donde se persisten las cookies de la sesión SSO. NECESARIO porque
   * Chromium NO guarda las cookies de sesión (sin expiración, como las de
   * Keycloak/JSESSIONID) en el perfil persistente entre cierres del contexto:
   * verificado en vivo (al reabrir headless la sesión figuraba "expired"). Las
   * guardamos/restauramos a mano para sobrevivir el switch headed->headless y
   * los reinicios del proceso. Vive en el dir del perfil (gitignored).
   */
  private readonly sessionFile: string;

  /** Contexto persistente vivo, o `null` si no se lanzó / murió. */
  private ctx: BrowserContext | null = null;
  /** Flag de salud actualizado desde el evento `close` del contexto. */
  private alive = false;

  /**
   * Cola del mini-mutex: cada sección crítica encadena su trabajo a la promesa
   * anterior. JS es single-thread, pero los `await` intercalan ejecución, así
   * que serializamos explícitamente la creación/recreación del contexto.
   */
  private lockChain: Promise<void> = Promise.resolve();

  /**
   * Configura el navegador sin lanzarlo todavía (init perezoso).
   *
   * @param opts - Opciones; ver {@link PjnBrowserOptions}.
   */
  constructor(opts: PjnBrowserOptions = {}) {
    this.userDataDir = opts.userDataDir ?? DEFAULT_USER_DATA_DIR;
    this.channel = opts.channel ?? "chrome";
    this.headless = opts.headless ?? true;
    this.sessionFile = path.join(this.userDataDir, "session_cookies.json");
  }

  // ------------------------------------------------------------------ //
  // Mini-mutex async
  // ------------------------------------------------------------------ //

  /**
   * Ejecuta `fn` en exclusión mutua respecto de otras secciones críticas.
   *
   * Encadena la promesa de `fn` a {@link lockChain} de modo que las secciones
   * corran de a una en orden de llegada. Los errores de una sección no rompen
   * la cadena para las siguientes.
   *
   * @typeParam T - Tipo de retorno de `fn`.
   * @param fn - Trabajo a serializar.
   * @returns El resultado de `fn`.
   */
  private async withLock<T>(fn: () => Promise<T>): Promise<T> {
    const run = this.lockChain.then(fn, fn);
    // Mantener la cadena viva sin propagar el rechazo a la próxima sección.
    this.lockChain = run.then(
      () => undefined,
      () => undefined,
    );
    return run;
  }

  // ------------------------------------------------------------------ //
  // Ciclo de vida
  // ------------------------------------------------------------------ //

  /**
   * Lanza el contexto persistente si no está vivo (idempotente).
   *
   * Limpia locks huérfanos del perfil, crea el directorio si falta, registra el
   * callback `close` que marca `_alive = false` cuando el navegador muere por
   * cualquier motivo, y restaura las cookies guardadas de una sesión previa.
   */
  async start(): Promise<void> {
    await this.withLock(() => this.startLocked(this.headless));
  }

  /**
   * Implementación de {@link start} asumiendo el lock ya tomado.
   *
   * @param headless - Modo en que lanzar el contexto.
   */
  private async startLocked(headless: boolean): Promise<void> {
    if (this.ctx !== null && this.alive) {
      return;
    }

    // Si había restos de un contexto muerto, los descartamos primero.
    await this.teardownLocked();

    await fs.mkdir(this.userDataDir, { recursive: true });
    await this.cleanLocks();

    log(
      "Lanzando contexto persistente (dir=%s, channel=%s, headless=%s)",
      this.userDataDir,
      this.channel,
      headless,
    );
    this.ctx = await chromium.launchPersistentContext(this.userDataDir, {
      channel: this.channel,
      headless,
      viewport: null,
      args: ["--disable-blink-features=AutomationControlled"],
      ignoreDefaultArgs: ["--enable-automation"],
    });
    this.headless = headless;
    this.alive = true;

    // El contexto puede morir por cierre del usuario, crash, etc. El callback
    // sólo baja el flag.
    this.ctx.on("close", () => {
      log("El BrowserContext se cerró (evento close).");
      this.alive = false;
    });

    // Restaurar cookies de una sesión previa (si las hay) para no re-loguear.
    await this.restoreSessionLocked();
  }

  /**
   * Guarda las cookies actuales del contexto (sesión SSO) a disco.
   *
   * Se llama tras detectar una sesión ACTIVE para que sobreviva al cierre del
   * contexto (switch headed->headless o reinicio del proceso). Best-effort.
   */
  private async saveSession(): Promise<void> {
    const ctx = this.ctx;
    if (ctx === null) {
      return;
    }
    try {
      const cookies = await ctx.cookies();
      if (cookies.length > 0) {
        await fs.mkdir(this.userDataDir, { recursive: true });
        await fs.writeFile(this.sessionFile, JSON.stringify(cookies), { encoding: "utf-8" });
        log("Sesión guardada (%d cookies).", cookies.length);
      }
    } catch (exc) {
      log("No se pudo guardar la sesión (ignorado): %s", exc);
    }
  }

  /**
   * Inyecta en el contexto las cookies persistidas (si existen). Asume lock.
   *
   * Restaura la sesión SSO previa. Si el servidor de Keycloak todavía tiene
   * viva la sesión, esto evita pedir login de nuevo. Best-effort: ante
   * cualquier error simplemente no restaura y se pedirá login.
   */
  private async restoreSessionLocked(): Promise<void> {
    const ctx = this.ctx;
    if (ctx === null) {
      return;
    }
    try {
      const raw = await fs.readFile(this.sessionFile, { encoding: "utf-8" });
      const cookies = JSON.parse(raw) as StoredCookie[];
      if (Array.isArray(cookies) && cookies.length > 0) {
        await ctx.addCookies(cookies);
        log("Sesión restaurada (%d cookies).", cookies.length);
      }
    } catch (exc) {
      // ENOENT (no hay archivo aún) u otro error: no restaura, se pedirá login.
      log("No se pudo restaurar la sesión (ignorado): %s", exc);
    }
  }

  /** Cierra el contexto (idempotente). */
  async close(): Promise<void> {
    await this.withLock(() => this.teardownLocked());
  }

  /** Libera el contexto asumiendo el lock tomado. No relanza. */
  private async teardownLocked(): Promise<void> {
    if (this.ctx !== null) {
      try {
        await this.ctx.close();
      } catch (exc) {
        log("Error cerrando el contexto (ignorado): %s", exc);
      } finally {
        this.ctx = null;
      }
    }
    this.alive = false;
  }

  // ------------------------------------------------------------------ //
  // Limpieza de locks huérfanos
  // ------------------------------------------------------------------ //

  /**
   * Borra los lockfiles de Chromium si el perfil no está en uso.
   *
   * Sólo se invoca cuando NO hay contexto vivo (al arrancar); de lo contrario
   * borraríamos locks legítimos.
   */
  private async cleanLocks(): Promise<void> {
    if (this.alive) {
      return;
    }
    for (const name of LOCK_FILES) {
      const target = path.join(this.userDataDir, name);
      try {
        // En Windows `SingletonLock` suele ser un symlink/junction; `force`
        // evita el error si no existe (equivalente a missing_ok).
        await fs.rm(target, { force: true });
      } catch (exc) {
        log("No se pudo borrar lock %s (ignorado): %s", target, exc);
      }
    }
  }

  // ------------------------------------------------------------------ //
  // Acceso al contexto / página
  // ------------------------------------------------------------------ //

  /**
   * Garantiza un contexto vivo bajo el lock; lo recrea si hace falta.
   *
   * @param headless - Si se especifica y difiere del modo actual, fuerza la
   *   recreación del contexto en ese modo (usado por {@link loginInteractivo}
   *   para alternar headed/headless).
   * @returns El `BrowserContext` activo.
   */
  private async ensure(headless?: boolean): Promise<BrowserContext> {
    return this.withLock(async () => {
      const wantHeadless = headless === undefined ? this.headless : headless;
      const needsRecreate =
        this.ctx === null || !this.alive || wantHeadless !== this.headless;
      if (needsRecreate) {
        if (wantHeadless !== this.headless && this.ctx !== null) {
          log("Recreando contexto por cambio headless %s -> %s", this.headless, wantHeadless);
        }
        await this.teardownLocked();
        await this.startLocked(wantHeadless);
      }
      if (this.ctx === null) {
        // Garantizado por startLocked, pero el tipado estricto lo requiere.
        throw new Error("El contexto no pudo inicializarse.");
      }
      return this.ctx;
    });
  }

  /**
   * Devuelve una `Page` utilizable, reutilizando la primera página del contexto.
   *
   * Maneja el caso de `ctx.pages()` vacío creando una página nueva.
   */
  private async page(): Promise<Page> {
    const ctx = await this.ensure();
    const pages = ctx.pages();
    if (pages.length > 0) {
      return pages[0]!;
    }
    return ctx.newPage();
  }

  /**
   * Navega a `url` y devuelve `[html, finalUrl]`.
   *
   * Espera `domcontentloaded` (suficiente para el HTML server-side de JSF; no
   * esperamos `networkidle` porque SCW deja conexiones abiertas).
   *
   * @param url - URL destino.
   * @returns Tupla `[html, finalUrl]` con el contenido decodificado y la URL
   *   final tras posibles redirects (clave para detectar la caída al SSO).
   */
  private async goto(url: string): Promise<[string, string]> {
    const page = await this.page();
    log("goto %s", url);
    await page.goto(url, { waitUntil: "domcontentloaded" });
    const html = await page.content();
    return [html, page.url()];
  }

  // ------------------------------------------------------------------ //
  // Operaciones de alto nivel
  // ------------------------------------------------------------------ //

  /**
   * Abre el navegador con ventana para que el usuario haga login manual.
   *
   * Relanza el contexto en modo HEADED, navega a {@link HOME_PRIVADO} y, si cae
   * en el SSO de Keycloak, espera hasta `timeoutMs` a que el usuario complete el
   * login a mano (`page.waitForURL` sale del host `sso.pjn.gov.ar`). Al terminar
   * vuelve a modo headless y devuelve el estado final de la sesión.
   *
   * @param timeoutMs - Tiempo máximo (ms) para que el usuario termine el login.
   * @returns El {@link SessionStatus} detectado tras el login.
   */
  async loginInteractivo(timeoutMs = 300_000): Promise<SessionStatus> {
    // Forzar headed para que el usuario vea la pantalla de Keycloak.
    await this.ensure(false);
    const page = await this.page();

    log("Abriendo %s para login interactivo (headed)", HOME_PRIVADO);
    await page.goto(HOME_PRIVADO, { waitUntil: "domcontentloaded" });

    if (page.url().includes(SSO_HOST_SUFFIX)) {
      log("Página en SSO (%s). Esperando login manual hasta %d ms.", page.url(), timeoutMs);
      try {
        await page.waitForURL((u) => !u.toString().includes(SSO_HOST_SUFFIX), {
          timeout: timeoutMs,
        });
      } catch (exc) {
        log("No se completó el login a tiempo: %s", exc);
      }
    }

    // Recargar la página privada ya autenticado para tener un HTML/URL limpios.
    let [html, finalUrl] = await this.goto(HOME_PRIVADO);
    let status = detectSession(html, finalUrl);
    log("Login (headed) finalizado con estado %s", status);

    if (status === SessionStatus.ACTIVE) {
      // CRÍTICO: persistir la sesión ANTES de cerrar el contexto headed. Si no,
      // el switch a headless (que destruye y recrea el contexto) pierde las
      // cookies de sesión de Keycloak y volvería a quedar deslogueado.
      await this.withLock(() => this.saveSession());
    }

    // Volver a headless para operación normal en background (restaura cookies).
    await this.ensure(true);

    // Verificar que la sesión efectivamente sobrevivió al pasaje a headless.
    [html, finalUrl] = await this.goto(HOME_PRIVADO);
    status = detectSession(html, finalUrl);
    log("Login interactivo finalizado (headless) con estado %s", status);
    return status;
  }

  /**
   * Navega a {@link HOME_PRIVADO} y parsea la lista de expedientes.
   *
   * Si la sesión no está ACTIVE (cayó al SSO o al captcha público), igual
   * devuelve un {@link ListaResult} cuyo campo `session` refleja el estado real,
   * para que el servidor decida si pedir login interactivo. El parser ya
   * incorpora ese estado en el resultado.
   *
   * @returns El {@link ListaResult} con expedientes (posiblemente vacío),
   *   `totalDeclarado` y `session`.
   */
  async fetchListaRelacionados(): Promise<ListaResult> {
    const [html, finalUrl] = await this.goto(HOME_PRIVADO);
    const status = detectSession(html, finalUrl);
    if (status !== SessionStatus.ACTIVE) {
      log("Lista solicitada con sesión no activa: %s (url=%s)", status, finalUrl);
    } else {
      // Mantener frescas las cookies persistidas mientras la sesión esté viva.
      await this.withLock(() => this.saveSession());
    }
    return parseListaRelacionados(html);
  }

  /**
   * Abre el detalle del expediente de la fila `rowIndex` (0-based).
   *
   * Asegura estar en la lista, localiza el `<a>` de "visualizar" de la fila vía
   * {@link findRowSourceId} y dispara su postback JSF; espera la navegación y
   * parsea el detalle con {@link parseDetalle}.
   *
   * @param rowIndex - Índice 0-based de la fila en la página actual.
   * @returns El {@link DetalleExpediente} parseado.
   * @throws Error - Si `rowIndex` es negativo, no se encuentra el botón de
   *   visualizar de esa fila, o no hay sesión activa para operar.
   */
  async fetchDetallePorFila(rowIndex: number): Promise<DetalleExpediente> {
    if (rowIndex < 0) {
      throw new Error(`row_index inválido: ${rowIndex} (debe ser >= 0)`);
    }

    // Asegurar que estamos en la lista (HTML fresco para localizar la fila).
    const [html, finalUrl] = await this.goto(HOME_PRIVADO);
    const status = detectSession(html, finalUrl);
    if (status !== SessionStatus.ACTIVE) {
      throw new Error(`No se puede abrir el detalle: sesión ${status} (url=${finalUrl}).`);
    }

    const sourceId = findRowSourceId(html, rowIndex, "visualizar");
    if (!sourceId) {
      throw new Error(`No se encontró el botón de visualizar de la fila ${rowIndex}.`);
    }

    const page = await this.page();
    const viewstate = extractViewstate(html);
    log(
      "Abriendo detalle fila %d (source_id=%s, viewstate=%s)",
      rowIndex,
      sourceId,
      viewstate ? "sí" : "no",
    );

    const detalleHtml = await this.dispararPostback(page, sourceId);
    return parseDetalle(detalleHtml);
  }

  /**
   * Dispara el postback JSF de un componente y devuelve el HTML resultante.
   *
   * El botón "visualizar" usa `mojarra.jsfcljs(...)` en su `onclick` para hacer
   * submit del form `tablaConsultaLista:tablaConsultaForm` con el `sourceId`
   * como parámetro.
   *
   * IMPORTANTE: para "visualizar"/"libro"/"escrito" el `sourceId` es el NOMBRE
   * del parámetro Mojarra, NO un id de elemento del DOM: el `<a>` del botón ojo
   * no tiene atributo id (sólo href/onclick/class). Por eso lo localizamos por
   * substring de su `onclick` (que contiene el `sourceId` literal). El selector
   * por id sólo sirve para acciones cuyo `sourceId` ES un id real (p.ej.
   * favorito). `sourceId` no contiene comillas dobles, así que es seguro
   * embeberlo así.
   *
   * @param page - La página activa posicionada en la lista.
   * @param sourceId - El id/nombre del componente que dispara el postback.
   * @returns El HTML del detalle tras la navegación.
   */
  private async dispararPostback(page: Page, sourceId: string): Promise<string> {
    const candidatos = [
      `a[onclick*="${sourceId}"]`, // visualizar/libro/escrito (sin id)
      "#" + sourceId.replace(/:/g, "\\:"), // acciones con id real (favorito)
    ];

    for (const selector of candidatos) {
      try {
        const locator = page.locator(selector).first();
        if ((await locator.count()) === 0) {
          continue;
        }
        // Esperar la navegación que produce el submit del form. waitForNavigation
        // está deprecado pero sigue funcionando; lo lanzamos en paralelo al click.
        await Promise.all([
          page.waitForNavigation({ waitUntil: "domcontentloaded" }),
          locator.click({ timeout: 15_000 }),
        ]);
        return await page.content();
      } catch (exc) {
        log("Postback por selector %s falló (%s); sigo con el próximo.", selector, exc);
      }
    }

    // Fallback final: por JS, clickear el <a> cuyo onclick contiene el sourceId.
    log("Selectores directos fallaron; intento fallback por onclick JS.");
    await this.clickViaOnclick(page, sourceId);
    return page.content();
  }

  /**
   * Clickea por JS el ancla cuyo `onclick` contiene `sourceId` (fallback).
   *
   * El `<a>` de "visualizar" de JSF sólo tiene lógica en `onclick` (no es un
   * link navegable ni expone un id), así que lo buscamos por el `onclick` que
   * contiene el `sourceId` y disparamos su `click()` desde el DOM: eso ejecuta
   * el `mojarra.jsfcljs` y hace el submit del form igual que un click real. Como
   * red de seguridad, también intenta por `getElementById` (caso favorito).
   *
   * @param page - La página activa.
   * @param sourceId - El id/nombre del componente buscado en los `onclick`.
   */
  private async clickViaOnclick(page: Page, sourceId: string): Promise<void> {
    try {
      const [, clicked] = await Promise.all([
        page.waitForNavigation({ waitUntil: "domcontentloaded" }),
        page.evaluate((sid: string) => {
          for (const el of Array.from(document.querySelectorAll("a[onclick]"))) {
            const oc = el.getAttribute("onclick") || "";
            if (oc.includes(sid)) {
              (el as HTMLElement).click();
              return true;
            }
          }
          const byId = document.getElementById(sid);
          if (byId) {
            byId.click();
            return true;
          }
          return false;
        }, sourceId),
      ]);
      if (!clicked) {
        log("No se halló ningún ancla para el source_id %s", sourceId);
      }
    } catch (exc) {
      log("Fallback onclick también falló para %s: %s", sourceId, exc);
      throw exc;
    }
  }
}
