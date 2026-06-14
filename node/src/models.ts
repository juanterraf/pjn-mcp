/**
 * Modelos de dominio compartidos por todos los módulos de pjn-mcp (Node).
 *
 * Espejo de `src/pjn_mcp/models.py`. Son datos puros, serializables a objeto
 * plano para las tools MCP. No dependen de Playwright ni de red.
 */

/** Estado de la sesión SCW detectado a partir de una respuesta HTML/URL. */
export enum SessionStatus {
  /** homePrivado/consultaListaRelacionados con ViewState y expedientes. */
  ACTIVE = "active",
  /** redirect a sso.pjn.gov.ar o pantalla de login Keycloak. */
  EXPIRED = "expired",
  /** cayó a la consulta pública (home.seam) con captcha. */
  PUBLIC_CAPTCHA = "captcha",
  /** no se pudo determinar. */
  UNKNOWN = "unknown",
}

/**
 * Una fila de la "Lista de Expedientes Relacionados" (homePrivado.seam).
 *
 * `numero` es el texto crudo de la columna Expediente (ej. "CNE 008485/2019").
 * `ultimaActuacion` es la fecha dd/MM/yyyy de la columna "Últ. Act." (clave del
 * seguimiento). `rowIndex` es el índice 0-based de la fila en la página actual.
 */
export interface Expediente {
  numero: string;
  dependencia: string;
  caratula: string;
  situacion: string;
  ultimaActuacion: string;
  rowIndex: number;
}

/** Una actuación/movimiento de la ficha de detalle del expediente. */
export interface Movimiento {
  fecha: string;
  tipo: string;
  detalle: string;
  oficina: string;
  foja: string;
  /** Enlace al documento asociado (/scw/viewer.seam?...) o "" si no hay. */
  documentoUrl: string;
}

/** Detalle de un expediente: cabecera + movimientos. */
export interface DetalleExpediente {
  numero: string;
  caratula: string;
  dependencia: string;
  situacion: string;
  jurisdiccion: string;
  movimientos: Movimiento[];
}

/** Un expediente cuya "Últ. Act." cambió respecto del último snapshot. */
export interface Novedad {
  clave: string;
  numero: string;
  caratula: string;
  fechaAnterior: string | null;
  fechaNueva: string;
  situacionAnterior: string | null;
  situacionNueva: string;
}

/** Resultado de parsear la lista de expedientes relacionados. */
export interface ListaResult {
  expedientes: Expediente[];
  /** Del contador "Se han encontrado un total de N expediente(s)." */
  totalDeclarado: number | null;
  session: SessionStatus;
}

/**
 * Identificador estable del expediente para el seguimiento local: normaliza el
 * texto de la columna Expediente (colapsa espacios y pasa a mayúsculas).
 * Equivalente a `Expediente.clave` en la versión Python.
 */
export function normalizarClave(numero: string): string {
  return numero.split(/\s+/).filter(Boolean).join(" ").toUpperCase();
}

/** Clave de un Expediente (atajo sobre {@link normalizarClave}). */
export function claveDe(exp: Pick<Expediente, "numero">): string {
  return normalizarClave(exp.numero);
}
