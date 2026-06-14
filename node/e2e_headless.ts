/** Smoke mecánico de browser.ts (Node): lanza Chrome (channel=chrome) headless,
 * restaura cookies guardadas y detecta sesión. No requiere login. */
import { PjnBrowser } from "./src/browser.js";

const b = new PjnBrowser({ headless: true }); // channel "chrome" por defecto
try {
  await b.start();
  const res = await b.fetchListaRelacionados();
  console.error("LISTA: session=" + res.session + " filas=" + res.expedientes.length);
  console.error("OK mecánico: browser.ts lanza Chrome, restaura cookies y detecta sesión");
} catch (e) {
  console.error("ERROR:", e);
  process.exitCode = 1;
} finally {
  await b.close();
}
