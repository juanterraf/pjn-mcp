/**
 * Capa de seguimiento local de expedientes en SQLite (sin red ni Playwright).
 *
 * Este módulo guarda, de forma privada y local, el mínimo estado necesario para
 * detectar novedades entre dos consultas a la "Lista de Expedientes Relacionados"
 * de SCW: por cada expediente se persiste su clave normalizada, el número crudo, la
 * carátula, la última actuación (fecha dd/MM/yyyy) y la situación conocidas, más una
 * marca de "seguido". NUNCA se almacenan credenciales ni datos sensibles de sesión.
 *
 * El diseño usa una única tabla `expedientes` con la clave como PK. La operación
 * {@link Tracker.seguir} marca el seguimiento sin pisar los datos de actuación, y
 * {@link Tracker.snapshot} actualiza los datos de actuación sin tocar la marca de
 * seguimiento. Toda consulta SQL usa parámetros ligados (jamás interpolación de
 * strings) para evitar inyección y problemas de escaping.
 */

import { DatabaseSync } from "node:sqlite";
import os from "node:os";
import path from "node:path";
import { mkdirSync } from "node:fs";

import {
  type Expediente,
  type Novedad,
  normalizarClave,
  claveDe,
} from "./models.js";

/**
 * Devuelve la ruta por defecto de la base de seguimiento.
 *
 * En Windows se usa `%LOCALAPPDATA%/pjn-mcp/seguimiento.sqlite`; en el resto de
 * plataformas `~/.local/share/pjn-mcp/seguimiento.sqlite` (respetando
 * `$XDG_DATA_HOME` si está definido). No crea ningún directorio: solo construye
 * la ruta. La creación del directorio queda a cargo de {@link Tracker}.
 */
export function defaultDbPath(): string {
  let root: string;
  if (process.platform === "win32") {
    const base = process.env["LOCALAPPDATA"];
    root = base ? base : path.join(os.homedir(), "AppData", "Local");
  } else {
    const base = process.env["XDG_DATA_HOME"];
    root = base ? base : path.join(os.homedir(), ".local", "share");
  }
  return path.join(root, "pjn-mcp", "seguimiento.sqlite");
}

/** Forma del último estado conocido devuelto por {@link Tracker.lastSeen}. */
export interface LastSeen {
  ultimaActuacion: string | null;
  situacion: string | null;
  numero: string;
  caratula: string;
}

/** Fila cruda de la tabla `expedientes` tal como la devuelve node:sqlite. */
interface FilaExpediente {
  clave: string;
  numero: string;
  caratula: string;
  ultima_actuacion: string | null;
  situacion: string | null;
  seguido: number;
  updated_at: string;
}

/**
 * Discrimina un {@link Expediente} de una clave (string) sin depender de
 * `instanceof` (los modelos Node son interfaces, no clases).
 */
function esExpediente(valor: string | Expediente): valor is Expediente {
  return typeof valor === "object" && valor !== null && "numero" in valor;
}

/**
 * Gestor de seguimiento local de expedientes sobre SQLite.
 *
 * Mantiene una única conexión por instancia. Acepta la ruta especial
 * `":memory:"` para tests en memoria. Para cualquier ruta de archivo se crea el
 * directorio contenedor y el schema si no existen.
 */
export class Tracker {
  /** Ruta efectiva de la base (archivo o `":memory:"`). */
  public readonly dbPath: string;

  /** Conexión SQLite subyacente; `null` tras {@link close}. */
  private conn: DatabaseSync | null;

  /**
   * Abre (o crea) la base de seguimiento e inicializa el schema.
   *
   * @param dbPath Ruta al archivo SQLite. Si se omite, se usa
   *   {@link defaultDbPath}. El valor especial `":memory:"` crea una base
   *   efímera en memoria (útil para tests).
   */
  constructor(dbPath?: string) {
    let target: string;
    if (dbPath === undefined) {
      target = defaultDbPath();
    } else if (dbPath === ":memory:") {
      target = ":memory:";
    } else {
      target = dbPath;
    }

    if (target !== ":memory:") {
      mkdirSync(path.dirname(target), { recursive: true });
    }

    this.dbPath = target;
    this.conn = new DatabaseSync(target);
    this.configure();
    this.createSchema();
  }

  /** Devuelve la conexión activa o lanza si ya fue cerrada. */
  private db(): DatabaseSync {
    if (this.conn === null) {
      throw new Error("Tracker ya fue cerrado");
    }
    return this.conn;
  }

  // ----------------------------------------------------------------- setup
  /** Aplica PRAGMAs razonables para uso local concurrente. */
  private configure(): void {
    // WAL mejora la concurrencia de lectura/escritura en archivos; en bases en
    // memoria SQLite lo ignora silenciosamente, así que es seguro aplicarlo.
    this.db().exec("PRAGMA journal_mode=WAL");
    this.db().exec("PRAGMA busy_timeout=5000");
    this.db().exec("PRAGMA foreign_keys=ON");
  }

  /** Crea la tabla de expedientes si todavía no existe. */
  private createSchema(): void {
    this.db().exec(
      `
      CREATE TABLE IF NOT EXISTS expedientes (
          clave            TEXT PRIMARY KEY,
          numero           TEXT NOT NULL DEFAULT '',
          caratula         TEXT NOT NULL DEFAULT '',
          ultima_actuacion TEXT,
          situacion        TEXT,
          seguido          INTEGER NOT NULL DEFAULT 0,
          updated_at       TEXT NOT NULL DEFAULT (datetime('now'))
      )
      `,
    );
  }

  // ------------------------------------------------------------- lifecycle
  /** Cierra la conexión SQLite subyacente (idempotente). */
  close(): void {
    if (this.conn !== null) {
      this.conn.close();
      this.conn = null;
    }
  }

  // -------------------------------------------------------------- helpers
  /** Normaliza una clave igual que `claveDe`/`normalizarClave`. */
  private static normClave(clave: string): string {
    return normalizarClave(clave);
  }

  // ------------------------------------------------------------- following
  /**
   * Marca un expediente como seguido (idempotente, vía UPSERT).
   *
   * Acepta tanto la clave (string) como un {@link Expediente} completo; en este
   * último caso toma la clave, el número y la carátula del propio expediente (los
   * opts `numero`/`caratula` los sobrescriben si se pasan no vacíos). Si el
   * expediente ya existe, marca `seguido=1` y completa `numero`/`caratula` solo
   * con valores no vacíos (no pisa datos de actuación previos ni borra el
   * número/carátula existentes con strings vacíos).
   *
   * @param claveOrExp Clave del expediente o un `Expediente` del que derivarla.
   * @param opts.numero Número crudo opcional para registrar de entrada.
   * @param opts.caratula Carátula opcional para registrar de entrada.
   */
  seguir(
    claveOrExp: string | Expediente,
    opts?: { numero?: string; caratula?: string },
  ): void {
    let numero = opts?.numero ?? "";
    let caratula = opts?.caratula ?? "";
    let clave: string;

    if (esExpediente(claveOrExp)) {
      numero = numero || claveOrExp.numero;
      caratula = caratula || claveOrExp.caratula;
      clave = claveDe(claveOrExp);
    } else {
      clave = claveOrExp;
    }

    const key = Tracker.normClave(clave);
    const stmt = this.db().prepare(
      `
      INSERT INTO expedientes (clave, numero, caratula, seguido, updated_at)
      VALUES (?, ?, ?, 1, datetime('now'))
      ON CONFLICT(clave) DO UPDATE SET
          seguido    = 1,
          numero     = CASE WHEN excluded.numero   <> '' THEN excluded.numero   ELSE expedientes.numero   END,
          caratula   = CASE WHEN excluded.caratula <> '' THEN excluded.caratula ELSE expedientes.caratula END,
          updated_at = datetime('now')
      `,
    );
    stmt.run(key, numero, caratula);
  }

  /**
   * Desmarca el seguimiento de un expediente sin borrar su snapshot.
   *
   * Conserva la fila (y por ende `ultima_actuacion`/`situacion`) para no perder
   * el último estado conocido; solo pone `seguido=0`.
   */
  dejarDeSeguir(clave: string): void {
    const key = Tracker.normClave(clave);
    const stmt = this.db().prepare(
      "UPDATE expedientes SET seguido = 0, updated_at = datetime('now') WHERE clave = ?",
    );
    stmt.run(key);
  }

  /** Indica si la clave está actualmente seguida. */
  estaSiguiendo(clave: string): boolean {
    const key = Tracker.normClave(clave);
    const stmt = this.db().prepare(
      "SELECT seguido FROM expedientes WHERE clave = ?",
    );
    const row = stmt.get(key) as Pick<FilaExpediente, "seguido"> | undefined;
    return row !== undefined && Boolean(row.seguido);
  }

  /** Devuelve las claves seguidas en orden estable (alfabético por clave). */
  seguidos(): string[] {
    const stmt = this.db().prepare(
      "SELECT clave FROM expedientes WHERE seguido = 1 ORDER BY clave ASC",
    );
    const rows = stmt.all() as Array<Pick<FilaExpediente, "clave">>;
    return rows.map((row) => row.clave);
  }

  // -------------------------------------------------------------- snapshot
  /**
   * Guarda/actualiza el estado de actuación de cada expediente recibido.
   *
   * Hace un UPSERT por clave de `numero`, `caratula`, `ultima_actuacion` y
   * `situacion` SIN tocar la marca `seguido`. Procesa TODOS los expedientes
   * pasados, estén o no seguidos. Si dos expedientes comparten clave en el mismo
   * lote, gana el último (orden de iteración).
   *
   * @param expedientes Iterable de {@link Expediente}.
   */
  snapshot(expedientes: Iterable<Expediente>): void {
    const stmt = this.db().prepare(
      `
      INSERT INTO expedientes
          (clave, numero, caratula, ultima_actuacion, situacion, seguido, updated_at)
      VALUES (?, ?, ?, ?, ?, 0, datetime('now'))
      ON CONFLICT(clave) DO UPDATE SET
          numero           = excluded.numero,
          caratula         = excluded.caratula,
          ultima_actuacion = excluded.ultima_actuacion,
          situacion        = excluded.situacion,
          updated_at       = datetime('now')
      `,
    );
    for (const exp of expedientes) {
      stmt.run(
        claveDe(exp),
        exp.numero,
        exp.caratula,
        exp.ultimaActuacion,
        exp.situacion,
      );
    }
  }

  /**
   * Devuelve el último estado conocido de una clave, o `null` si no existe.
   *
   * @returns `{ ultimaActuacion, situacion, numero, caratula }` o `null` si
   *   nunca se guardó (ni por seguimiento ni por snapshot).
   */
  lastSeen(clave: string): LastSeen | null {
    const key = Tracker.normClave(clave);
    const stmt = this.db().prepare(
      "SELECT numero, caratula, ultima_actuacion, situacion FROM expedientes WHERE clave = ?",
    );
    const row = stmt.get(key) as
      | Pick<
          FilaExpediente,
          "numero" | "caratula" | "ultima_actuacion" | "situacion"
        >
      | undefined;
    if (row === undefined) {
      return null;
    }
    return {
      ultimaActuacion: row.ultima_actuacion,
      situacion: row.situacion,
      numero: row.numero,
      caratula: row.caratula,
    };
  }

  // ------------------------------------------------------------- novedades
  /**
   * Compara la última actuación de cada expediente con lo persistido.
   *
   * Esta operación SOLO LEE: no modifica la base. Para persistir el nuevo estado
   * hay que llamar a {@link snapshot} por separado.
   *
   * Reglas:
   *
   * - Si `soloSeguidos=true` se consideran únicamente las claves devueltas por
   *   {@link seguidos}.
   * - Si una clave (que corresponde considerar) no tiene snapshot previo, se
   *   emite una {@link Novedad} "primera vez" con `fechaAnterior=null` y
   *   `situacionAnterior=null`.
   * - Si la fecha guardada difiere de la nueva, se emite una novedad con la
   *   fecha y situación anteriores y las nuevas.
   * - Si la fecha guardada coincide con la nueva, no es novedad.
   *
   * @param expedientes Iterable de {@link Expediente}.
   * @param opts.soloSeguidos Restringe a las claves seguidas si es `true`
   *   (default `true`).
   * @returns Novedades en el mismo orden en que aparecen los expedientes.
   */
  detectarNovedades(
    expedientes: Iterable<Expediente>,
    opts?: { soloSeguidos?: boolean },
  ): Novedad[] {
    const soloSeguidos = opts?.soloSeguidos ?? true;
    const seguidas = soloSeguidos ? new Set(this.seguidos()) : null;
    const novedades: Novedad[] = [];

    for (const exp of expedientes) {
      const clave = claveDe(exp);
      if (seguidas !== null && !seguidas.has(clave)) {
        continue;
      }

      const previo = this.lastSeen(clave);
      if (previo === null) {
        // Primera vez que se ve esta clave: novedad inicial.
        novedades.push({
          clave,
          numero: exp.numero,
          caratula: exp.caratula,
          fechaAnterior: null,
          fechaNueva: exp.ultimaActuacion,
          situacionAnterior: null,
          situacionNueva: exp.situacion,
        });
        continue;
      }

      const fechaGuardada = previo.ultimaActuacion;
      if (fechaGuardada !== exp.ultimaActuacion) {
        novedades.push({
          clave,
          numero: exp.numero,
          caratula: exp.caratula,
          fechaAnterior: fechaGuardada,
          fechaNueva: exp.ultimaActuacion,
          situacionAnterior: previo.situacion,
          situacionNueva: exp.situacion,
        });
      }
      // fecha igual -> no es novedad.
    }

    return novedades;
  }
}
