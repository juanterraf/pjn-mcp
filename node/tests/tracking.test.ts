/**
 * Tests del seguimiento persistente (SQLite) de `../src/tracking.js` (`Tracker`).
 *
 * Espejo de `tests/test_tracking.py`. Cubren el ABM de claves seguidas y la
 * detección de novedades a partir de snapshots de la fecha "Últ. Act.". Se usa
 * `new Tracker(":memory:")` para una base efímera por test. Los Expediente se
 * construyen a mano (datos sintéticos) para no depender de los fixtures HTML.
 *
 * Corrible con: `tsx --test tests/*.test.ts`.
 */

import { test } from "node:test";
import assert from "node:assert/strict";

import { Tracker } from "../src/tracking.js";
import { type Expediente, claveDe } from "../src/models.js";

/** Construye un Expediente sintético con la fecha "Últ. Act." dada. */
function exp(
  numero: string,
  fecha: string,
  situacion = "EN LETRA",
  rowIndex = 0,
): Expediente {
  return {
    numero,
    dependencia: "DEPENDENCIA DE PRUEBA",
    caratula: "CARATULA DE PRUEBA",
    situacion,
    ultimaActuacion: fecha,
    rowIndex,
  };
}

// --------------------------------------------------------------------------- //
// ABM de seguimiento
// --------------------------------------------------------------------------- //
test("seguir y consultar: aparece en seguidos y estaSiguiendo es true", () => {
  const tracker = new Tracker(":memory:");
  const e = exp("CNE 1/2020", "01/01/2026");
  const clave = claveDe(e);

  assert.equal(tracker.estaSiguiendo(clave), false);
  tracker.seguir(e);
  assert.equal(tracker.estaSiguiendo(clave), true);
  assert.ok(tracker.seguidos().includes(clave));
});

test("seguir idempotente: seguir dos veces no duplica la clave", () => {
  const tracker = new Tracker(":memory:");
  const e = exp("CNE 1/2020", "01/01/2026");
  tracker.seguir(e);
  tracker.seguir(e);
  const clave = claveDe(e);
  assert.equal(tracker.seguidos().filter((c) => c === clave).length, 1);
});

test("dejarDeSeguir: quita la clave del conjunto seguido", () => {
  const tracker = new Tracker(":memory:");
  const e = exp("CNE 1/2020", "01/01/2026");
  const clave = claveDe(e);
  tracker.seguir(e);
  tracker.dejarDeSeguir(clave);
  assert.equal(tracker.estaSiguiendo(clave), false);
  assert.ok(!tracker.seguidos().includes(clave));
});

// --------------------------------------------------------------------------- //
// Snapshot + detección de novedades
// --------------------------------------------------------------------------- //
test("detectarNovedades: primera vez genera 1 novedad con fechaAnterior null", () => {
  const tracker = new Tracker(":memory:");
  const e = exp("CNE 1/2020", "01/01/2026");
  tracker.seguir(e);

  const novedades = tracker.detectarNovedades([e], { soloSeguidos: true });

  assert.equal(novedades.length, 1);
  const novedad = novedades[0];
  assert.equal(novedad.clave, claveDe(e));
  assert.equal(novedad.fechaAnterior, null);
  assert.equal(novedad.fechaNueva, "01/01/2026");
});

test("detectarNovedades: sin cambio de fecha tras snapshot no genera novedad", () => {
  const tracker = new Tracker(":memory:");
  const e = exp("CNE 1/2020", "01/01/2026");
  tracker.seguir(e);

  // Primer pase: detecta la novedad inicial y luego persiste el snapshot.
  tracker.detectarNovedades([e], { soloSeguidos: true });
  tracker.snapshot([e]);

  // Segundo pase con la MISMA fecha: sin novedades.
  const novedades = tracker.detectarNovedades([e], { soloSeguidos: true });
  assert.deepEqual(novedades, []);
});

test("detectarNovedades: cambio de fecha genera 1 novedad con fechas correctas", () => {
  const tracker = new Tracker(":memory:");
  const viejo = exp("CNE 1/2020", "01/01/2026");
  tracker.seguir(viejo);
  tracker.detectarNovedades([viejo], { soloSeguidos: true });
  tracker.snapshot([viejo]); // persiste la fecha vieja como estado base

  const nuevo = exp("CNE 1/2020", "15/03/2026");
  const novedades = tracker.detectarNovedades([nuevo], { soloSeguidos: true });

  assert.equal(novedades.length, 1);
  const novedad = novedades[0];
  assert.equal(novedad.clave, claveDe(nuevo));
  assert.equal(novedad.fechaAnterior, "01/01/2026");
  assert.equal(novedad.fechaNueva, "15/03/2026");
});

test("detectarNovedades: no-seguido con soloSeguidos true no genera novedad", () => {
  const tracker = new Tracker(":memory:");
  const noSeguido = exp("CNE 99/2020", "01/01/2026");
  // No se llama a tracker.seguir(...).
  const novedades = tracker.detectarNovedades([noSeguido], { soloSeguidos: true });
  assert.deepEqual(novedades, []);
});
