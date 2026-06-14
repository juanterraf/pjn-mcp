/**
 * Tests de la construcción de postbacks JSF puros de `../src/forms.js`.
 *
 * Espejo de `tests/test_forms.py`. Verifican la extracción del ViewState
 * compartido, la derivación de los source-id por fila (visualizar, favorito) y el
 * armado del payload del postback de "visualizar". Todo se resuelve a partir del
 * HTML real del fixture, sin hardcodear los `j_idtNNN` autogenerados.
 *
 * Corrible con: `tsx --test tests/*.test.ts`.
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import {
  buildVisualizarPayload,
  extractViewstate,
  findRowSourceId,
} from "../src/forms.js";

/** Lee un fixture HTML (sanitizado) de `tests/fixtures/` como texto utf8. */
const fx = (n: string): string =>
  readFileSync(fileURLToPath(new URL("../../tests/fixtures/" + n, import.meta.url)), "utf8");

/** ViewState JSF: dos enteros (posiblemente negativos) separados por ':'. */
const VIEWSTATE_RE = /^-?\d+:-?\d+$/;

/** Id del form contenedor de la tabla de expedientes. */
const FORM_ID = "tablaConsultaLista:tablaConsultaForm";

const htmlPrivado = fx("scw_privado_sanitized.html");

/** Asserta que `src` es un source-id no nulo y devuelve el valor estrechado. */
function srcOf(value: string | null, mensaje: string): string {
  assert.ok(value, mensaje);
  return value as string;
}

// --------------------------------------------------------------------------- //
// extractViewstate
// --------------------------------------------------------------------------- //
test("extractViewstate: str no vacío con formato 'X:Y'", () => {
  const viewstate = extractViewstate(htmlPrivado);
  assert.equal(typeof viewstate, "string");
  assert.ok(viewstate);
  assert.ok((viewstate as string).includes(":"));
  assert.match(viewstate as string, VIEWSTATE_RE);
});

// --------------------------------------------------------------------------- //
// findRowSourceId
// --------------------------------------------------------------------------- //
test("findRowSourceId: visualizar fila 0 apunta a dataTable:0", () => {
  const sourceId = srcOf(findRowSourceId(htmlPrivado, 0, "visualizar"), "source-id fila 0");
  assert.ok(sourceId.includes("dataTable:0"));
  // Estructura del id: ...:dataTable:0:<comp>
  assert.match(sourceId, /:dataTable:0:[^:]+$/);
});

test("findRowSourceId: visualizar sin basura de escape (regresión)", () => {
  // El botón ojo va dentro de jsf.util.chain con comillas ESCAPADAS. El source-id
  // no debe arrastrar backslashes ni comillas residuales del onclick (bug
  // histórico: terminaba en 'j_idt230\\'). Debe ser un id JSF limpio cuyo último
  // segmento sea solo el componente (sin caracteres no-id).
  const sourceId = srcOf(findRowSourceId(htmlPrivado, 0, "visualizar"), "source-id fila 0");

  assert.ok(!sourceId.includes("\\"));
  assert.ok(!sourceId.includes("'") && !sourceId.includes('"'));
  // Cada segmento separado por ':' debe ser un identificador JSF válido.
  assert.match(sourceId, /^[A-Za-z0-9_:]+$/);
  // El último segmento es un identificador limpio (sin escapes ni comillas).
  const ultimo = sourceId.split(":").at(-1) as string;
  assert.match(ultimo, /^[A-Za-z_][A-Za-z0-9_]*$/);
});

test("findRowSourceId: visualizar fila 3 apunta a dataTable:3", () => {
  const sourceId = srcOf(findRowSourceId(htmlPrivado, 3, "visualizar"), "source-id fila 3");
  assert.ok(sourceId.includes("dataTable:3"));
});

test("findRowSourceId: favorito termina en :agregarAfavorito:outputLink", () => {
  const sourceId = srcOf(findRowSourceId(htmlPrivado, 0, "favorito"), "source-id favorito fila 0");
  assert.ok(sourceId.endsWith(":agregarAfavorito:outputLink"));
  assert.ok(sourceId.includes("dataTable:0"));
});

test("findRowSourceId: filas distintas producen source-ids distintos", () => {
  const a = srcOf(findRowSourceId(htmlPrivado, 0, "visualizar"), "source-id fila 0");
  const b = srcOf(findRowSourceId(htmlPrivado, 9, "visualizar"), "source-id fila 9");
  assert.notEqual(a, b);
  assert.ok(b.includes("dataTable:9"));
});

// --------------------------------------------------------------------------- //
// buildVisualizarPayload
// --------------------------------------------------------------------------- //
test("buildVisualizarPayload: incluye ViewState y marca del form contenedor", () => {
  const payload = buildVisualizarPayload(htmlPrivado, 0);

  assert.ok(payload);
  assert.equal(typeof payload, "object");
  assert.ok(
    Object.prototype.hasOwnProperty.call(payload, "javax.faces.ViewState"),
    "el payload incluye javax.faces.ViewState",
  );
  assert.ok((payload as Record<string, string>)["javax.faces.ViewState"]);
  // JSF requiere que el form se identifique a sí mismo en el postback.
  assert.ok(
    Object.prototype.hasOwnProperty.call(payload, FORM_ID),
    "el payload incluye la clave del form contenedor",
  );
});

test("buildVisualizarPayload: referencia el source-id de visualizar de la fila (dataTable:0)", () => {
  const payload = buildVisualizarPayload(htmlPrivado, 0);
  assert.ok(payload);
  const sourceId = srcOf(findRowSourceId(htmlPrivado, 0, "visualizar"), "source-id fila 0");
  // mojarra.jsfcljs incluye el source-id como clave (y valor) del postback.
  assert.ok(Object.prototype.hasOwnProperty.call(payload, sourceId), "el payload referencia el source-id");
});
