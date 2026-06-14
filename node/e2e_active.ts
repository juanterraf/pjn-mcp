/** E2E ACTIVE de la versión Node: login real (headed) -> switch headless ->
 * lista + detalle, usando el MISMO PjnBrowser que el server MCP. channel=chrome. */
import { PjnBrowser } from "./src/browser.js";
import { SessionStatus } from "./src/models.js";

const b = new PjnBrowser({ headless: true }); // channel "chrome" por defecto
try {
  console.error(">> login_interactivo: se abrirá una ventana de Chrome. INICIÁ SESIÓN...");
  const status = await b.loginInteractivo();
  console.error(">> estado tras switch a HEADLESS: " + status);
  if (status !== SessionStatus.ACTIVE) {
    console.error(">> FALLA: la sesión no quedó activa.");
    process.exitCode = 1;
  } else {
    const res = await b.fetchListaRelacionados();
    console.error(`>> LISTA headless: session=${res.session} filas=${res.expedientes.length}`);
    const det = await b.fetchDetallePorFila(0);
    console.error(
      `>> DETALLE headless: numero=${JSON.stringify(det.numero)} movimientos=${det.movimientos.length}`,
    );
    if (det.movimientos[0]) {
      const m = det.movimientos[0];
      console.error(`>> m0: ${m.fecha} | ${m.oficina} | ${m.tipo} | doc=${Boolean(m.documentoUrl)}`);
    }
    console.error(">> OK: E2E ACTIVE Node (login persiste + lista + detalle)");
  }
} catch (e) {
  console.error("ERROR:", e);
  process.exitCode = 1;
} finally {
  await b.close();
}
