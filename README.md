# PJN MCP — Consulta de Expedientes (Poder Judicial de la Nación)

MCP para seguir expedientes del PJN sin pelear con el captcha, apoyándose en la
sesión autenticada del usuario (SSO Keycloak).

> **Estado: reconocimiento terminado. El servidor MCP todavía NO está construido.**
> Este repo nace de una sesión de recon ejecutada el **2026-06-11** (10:16–11:44).
> Los artefactos de ese recon están en [`recon/`](recon/).
> Origen: la sesión corrió suelta desde `C:\Users\ROG BY NG` y escribió a
> `C:\tmp\pjn-recon`; acá quedó promovida a proyecto propio.

---

## Hallazgos del reconocimiento (lo importante)

El ecosistema PJN está detrás de **SSO Keycloak** (`sso.pjn.gov.ar`) y una API de
catálogo (`api.pjn.gov.ar`). El catálogo real de apps (de `GET https://api.pjn.gov.ar/usuario/apps`):

| client_id | App | Root | Notas |
|---|---|---|---|
| `pjn-portal` | Portal | `https://portalpjn.pjn.gov.ar` | **React, con protección anti-inspección** (congela la página). Evitar. |
| `pjn-scw` | **Sistema de Consultas Web** | `https://scw.pjn.gov.ar/scw` | JSF/Seam **viejo, SIN anti-debug**. Home privado: `/homePrivado.seam`. ← el camino bueno |
| `pjn-sne` | Notificaciones Electrónicas | `https://notif.pjn.gov.ar` | |
| `pjn-escritos` | Escritos Web | `https://escritos.pjn.gov.ar` | |
| `pjn-deox` | Diligenciamiento de Oficios | `https://deox.pjn.gov.ar/deox` | |
| `csjn-iwec` | Recursos Directos CSJN | `https://iwecs.csjn.gov.ar` | |
| `pjn-autorizados` | Autorizados | `https://autorizados.pjn.gov.ar` | |

### Las 5 conclusiones clave

1. **Login sin captcha.** Se entra una vez con usuario/clave vía Keycloak SSO. No
   hay captcha en el login. La sesión queda persistida en el perfil del navegador.
2. **"Mis Expedientes" = SCW autenticado, SIN captcha.** Logueado, `homePrivado.seam`
   lleva a la **lista de expedientes relacionados**. Por cada causa la tabla trae:
   Expediente (cámara + nro/año), Dependencia, Carátula, Situación (EN DESPACHO, EN
   LETRA…) y **Última actuación (fecha)** ← la columna clave.
3. **El seguimiento es casi gratis.** La columna "Últ. Act." permite detectar
   novedades **mirando solo la lista**: si cambia la fecha, hay movimiento; recién
   ahí se abre el expediente. `revisar_movimientos()` no necesita resolver captcha
   ni abrir N expedientes — compara fechas de una sola pantalla.
4. **Consulta pública (causas ajenas).** Sigue en `scw.pjn.gov.ar/scw/home.seam`,
   **con captcha de imagen** (`captcha.pjn.gov.ar`, `sitekey=SCW`). Queda como modo
   secundario opcional (captcha puntual resuelto por el usuario).
5. **Anti-inspección resuelto.** El portal React congela la página ante DevTools.
   Se esquiva trabajando sobre el SCW (parte vieja) y capturando vía el **dominio
   `Network` de CDP, NO el dominio `Debugger`** (que es lo que dispara el freeze).

---

## Arquitectura propuesta (MVP)

**Motor:** Playwright + perfil de Chrome persistente. El usuario se loguea **una vez**
(headed, sin captcha); la sesión persiste; cuando expira, se pide re-login.

| Tool | Qué hace |
|---|---|
| `login()` | Abre el navegador para que el usuario entre (una vez). |
| `listar_mis_expedientes()` | Lista de relacionados/favoritos: carátula, situación, última actuación. |
| `ver_expediente(cám, nro, año)` | Detalle + movimientos de una causa. |
| `seguir_expediente(...)` | Marca la causa para seguimiento (SQLite local). |
| `revisar_movimientos()` | Compara "Últ. Act." y devuelve **solo las causas con novedad**. |
| `consultar_publico(...)` *(opcional)* | Causas ajenas vía consulta pública (captcha puntual). |

**Privacidad:** todo local. El MCP guarda solo lo mínimo para el seguimiento
(carátula + fechas de las causas elegidas) y **nunca la contraseña** (solo la sesión).

---

## `recon/` — artefactos del reconocimiento

- `recon.py` … `recon9.py`, `diag.py`, `diag2.py` — sondas CDP incrementales.
- `recon8_contract.json` — **catálogo de apps PJN** (la tabla de arriba sale de acá).
- `recon.json` — captura del flujo de captcha de la consulta pública (`sitekey=SCW`).
- `recon9.py` — verificación de `homePrivado.seam` (SSO, sin captcha) vía dominio Network.
- `scw_privado.html`, `widget_rendered.html` — HTML capturado (SCW privado / widget captcha).
- `0*_*.png`, `10_portal_login.png` — capturas de pantalla del recon.

> Nota: el recon original usaba un Chrome con `--remote-debugging-port=9222` y un
> perfil persistente (`chromeprofile/`) que **no** se copió acá (ruido + datos de
> sesión). El `venv/` tampoco; recrear con Playwright al construir el server.

---

## Próximo paso

Construir el servidor MCP (Python + Playwright) implementando las 6 tools, empezando
por `login()` + `listar_mis_expedientes()` + `revisar_movimientos()` (el núcleo de
valor que evita el captcha por completo).
