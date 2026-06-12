import json, time, traceback
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright

OUT = r"C:\tmp\pjn-recon"
USERDATA = OUT + r"\userdata"
PORTAL = "https://portalpjn.pjn.gov.ar/"
RUN_SECONDS = 600
DUMP = OUT + r"\recon4_contract.json"

state = {"order": [], "endpoints": {}, "hosts": {}}

def flush():
    try:
        with open(DUMP, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=2)
    except Exception:
        pass

def main():
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            USERDATA, headless=False, locale="es-AR",
            viewport={"width": 1440, "height": 900}, args=["--start-maximized"],
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()

        def on_response(resp):
            try:
                req = resp.request
                host = urlparse(resp.url).netloc
                # contamos hosts de XHR/fetch para descubrir de donde salen los datos
                if req.resource_type in ("xhr", "fetch"):
                    state["hosts"][host] = state["hosts"].get(host, 0) + 1
                ct = resp.headers.get("content-type", "")
                # capturamos cualquier respuesta JSON de cualquier host *.pjn.gov.ar (menos el SSO/login)
                if "json" not in ct:
                    return
                if not host.endswith("pjn.gov.ar"):
                    return
                if host.startswith("sso."):
                    return  # no tocamos el flujo de login/token
                path = urlparse(resp.url).path
                key = f"{req.method} {host}{path}"
                auth = any(k.lower() == "authorization" for k in req.headers.keys())
                try:
                    body = json.dumps(resp.json(), ensure_ascii=False)[:6000]
                except Exception:
                    try:
                        body = resp.text()[:2000]
                    except Exception:
                        body = "<sin body>"
                if key not in state["endpoints"]:
                    state["order"].append(key)
                state["endpoints"][key] = {
                    "url": resp.url[:220], "status": resp.status,
                    "auth_header": auth, "query": urlparse(resp.url).query[:200],
                    "body_sample": body,
                }
                flush()  # guardamos en el acto
                print(f"[capt] {key}  ({resp.status})", flush=True)
            except Exception:
                pass

        ctx.on("response", on_response)
        try:
            page.goto(PORTAL, timeout=60000)
        except Exception as e:
            print("goto err:", repr(e), flush=True)
        print("=== NAVEGADOR ABIERTO. Si ya estas logueado, abri MIS EXPEDIENTES -> ABRI UN EXPEDIENTE -> NOTIFICACIONES ===", flush=True)

        start = time.time()
        while time.time() - start < RUN_SECONDS:
            time.sleep(3)
            flush()
        try:
            ctx.close()
        except Exception:
            pass
    flush()
    print("=== FIN. endpoints:", len(state["endpoints"]), "| hosts:", state["hosts"], flush=True)

if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
    finally:
        flush()
