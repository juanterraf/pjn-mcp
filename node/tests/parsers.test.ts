/**
 * Tests de los parsers HTML puros (sin navegador) de `../src/parsers.js`.
 *
 * Espejo de `tests/test_parsers.py`. Cubren la detección de estado de sesión, el
 * conteo del total declarado, el parseo de la lista de expedientes relacionados y
 * el parseo tolerante del detalle. Los asserts son robustos: no dependen de PII
 * concreta (los fixtures son sintéticos) sino de invariantes estructurales del
 * contrato SCW.
 *
 * Corrible con: `tsx --test tests/*.test.ts`.
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import {
  detectSession,
  parseDetalle,
  parseListaRelacionados,
  parseTotalExpedientes,
} from "../src/parsers.js";
import { SessionStatus } from "../src/models.js";

/** Lee un fixture HTML (sanitizado) de `tests/fixtures/` como texto utf8. */
const fx = (n: string): string =>
  readFileSync(fileURLToPath(new URL("../../tests/fixtures/" + n, import.meta.url)), "utf8");

/** Patrón de fecha dd/MM/yyyy (día/mes de 1 o 2 dígitos, como en el fixture). */
const FECHA_RE = /^\d{1,2}\/\d{1,2}\/\d{4}$/;

const htmlPrivado = fx("scw_privado_sanitized.html");
const htmlSso = fx("sso_login.html");
const htmlCaptcha = fx("home_publico_captcha.html");
const htmlDetalle = fx("expediente_detalle_sanitized.html");

// --------------------------------------------------------------------------- //
// detectSession
// --------------------------------------------------------------------------- //
test("detectSession: página privada con ViewState y :dataTable es ACTIVE", () => {
  assert.equal(detectSession(htmlPrivado), SessionStatus.ACTIVE);
});

test("detectSession: login Keycloak es EXPIRED por URL SSO y solo por HTML", () => {
  assert.equal(
    detectSession(
      htmlSso,
      "https://sso.pjn.gov.ar/auth/realms/pjn/protocol/openid-connect/auth",
    ),
    SessionStatus.EXPIRED,
  );
  // También debe detectarse solo a partir del HTML (sin pasar URL).
  assert.equal(detectSession(htmlSso), SessionStatus.EXPIRED);
});

test("detectSession: consulta pública con widget pjn-captcha es PUBLIC_CAPTCHA", () => {
  assert.equal(detectSession(htmlCaptcha), SessionStatus.PUBLIC_CAPTCHA);
});

test("detectSession: HTML sin señales claras cae en UNKNOWN", () => {
  assert.equal(detectSession("<html><body>hola</body></html>"), SessionStatus.UNKNOWN);
});

// --------------------------------------------------------------------------- //
// parseTotalExpedientes
// --------------------------------------------------------------------------- //
test("parseTotalExpedientes: el contador se parsea como entero 10", () => {
  assert.equal(parseTotalExpedientes(htmlPrivado), 10);
});

test("parseTotalExpedientes: sin contador devuelve null (no lanza)", () => {
  assert.equal(parseTotalExpedientes("<html></html>"), null);
});

// --------------------------------------------------------------------------- //
// parseListaRelacionados
// --------------------------------------------------------------------------- //
test("parseListaRelacionados: 10 filas, sesión ACTIVE y total declarado 10", () => {
  const resultado = parseListaRelacionados(htmlPrivado);

  assert.equal(resultado.expedientes.length, 10);
  assert.equal(resultado.session, SessionStatus.ACTIVE);
  assert.equal(resultado.totalDeclarado, 10);
});

test("parseListaRelacionados: la fila 0 tiene rowIndex 0 y datos coherentes", () => {
  const expedientes = parseListaRelacionados(htmlPrivado).expedientes;
  const primero = expedientes[0];

  assert.equal(primero.rowIndex, 0);
  // Última actuación: fecha dd/MM/yyyy no vacía.
  assert.ok(primero.ultimaActuacion);
  assert.match(primero.ultimaActuacion, FECHA_RE);
  // El número no conserva espacios dobles ni padding inicial tras normalizar.
  assert.equal(primero.numero, primero.numero.trim());
  assert.ok(!primero.numero.includes("  "));
});

test("parseListaRelacionados: rowIndex consecutivos 0..9 en orden del HTML", () => {
  const expedientes = parseListaRelacionados(htmlPrivado).expedientes;
  assert.deepEqual(
    expedientes.map((e) => e.rowIndex),
    Array.from({ length: 10 }, (_, i) => i),
  );
});

test("parseListaRelacionados: toda situación viene no vacía", () => {
  const expedientes = parseListaRelacionados(htmlPrivado).expedientes;
  assert.ok(expedientes.every((e) => e.situacion.trim().length > 0));
});

test("parseListaRelacionados: ninguna clave conserva espacio inicial ni espacios dobles", () => {
  const expedientes = parseListaRelacionados(htmlPrivado).expedientes;
  for (const exp of expedientes) {
    assert.equal(exp.numero, exp.numero.trim());
    assert.ok(!exp.numero.includes("  "));
    assert.ok(!exp.numero.startsWith(" "));
  }
});

// --------------------------------------------------------------------------- //
// parseDetalle
// --------------------------------------------------------------------------- //
test("parseDetalle: HTML trivial no lanza y movimientos es []", () => {
  const detalle = parseDetalle("<html></html>");
  assert.ok(detalle);
  assert.deepEqual(detalle.movimientos, []);
});

test("parseDetalle: sobre la ficha real extrae cabecera y las 15 actuaciones", () => {
  const d = parseDetalle(htmlDetalle);

  // Cabecera (anclada a labels/ids estables detailCover/detailSituation/...).
  assert.ok(d.numero.includes("010001/2020")); // número tras <label>Expediente:</label>
  assert.equal(d.situacion, "EN DESPACHO");
  assert.ok(d.caratula); // carátula no vacía (detailCover)
  assert.ok(d.dependencia); // dependencia no vacía
  assert.ok(d.jurisdiccion); // jurisdicción (detailCamera)

  // Actuaciones de expediente:action-table.
  assert.equal(d.movimientos.length, 15);
  const m0 = d.movimientos[0];
  assert.match(m0.fecha, FECHA_RE); // fecha dd/MM/yyyy
  assert.ok(m0.oficina); // OFICINA no vacía
  assert.ok(m0.tipo); // TIPO no vacío
  assert.ok(m0.documentoUrl.startsWith("/scw/viewer.seam")); // enlace al documento
});

test("parseDetalle: 'Expedientes Relacionados' NO contamina numero (regresión por prefijo)", () => {
  // El matcher de cabecera anclaba por prefijo y capturaba 'Expedientes
  // Relacionados' como si fuera el campo 'Expediente'. Con límite de palabra ese
  // texto se ignora y, si está la etiqueta real, se toma su valor.
  const html =
    "<html><body>" +
    "<h2>Lista de Expedientes Relacionados</h2>" +
    "<div>Expediente: 12345/2024</div>" +
    "<div>Carátula: ACTOR C/ DEMANDADO S/MATERIA</div>" +
    "</body></html>";
  const detalle = parseDetalle(html);

  assert.ok(!detalle.numero.includes("Relacionados"));
  assert.equal(detalle.numero, "12345/2024");
  assert.ok(detalle.caratula.startsWith("ACTOR"));
});
