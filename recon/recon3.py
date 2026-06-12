import json, time, traceback
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright

OUT = r"C:\tmp\pjn-recon"
USERDATA = OUT + r"\userdata"
PORTAL = "https://portalpjn.pjn.gov.ar/"
API_HOST = "api.pjn.gov.ar"
RUN_SECONDS = 420  # ~7 min para loguearte y navegar

def main():
    captured = {}
    order = []
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            USERDATA,
            headless=False,
            locale="es-AR",
            viewport={"width": 1440, "height": 900},
            args=["--start-maximized"],
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()

        def on_response(resp):
            try:
                req = resp.request
                if urlparse(resp.url).netloc != API_HOST:
                    return  # SOLO api.pjn.gov.ar; ignoramos el login/SSO (no tocamos tu password/token)
                path = urlparse(resp.url).path
                key = req.method + " " + path
                ct = resp.headers.get("content-type", "")
                auth = any(k.lower() == "authorization" for k in req.headers.keys())
                body = ""
                if "json" in ct:
                    try:
                        body = json.dumps(resp.json(), ensure_ascii=False)[:4000]
                    except Exception:
                        try:
                            body = resp.text()[:1500]
                        except Exception:
                            body = "<sin body>"
                if key not in captured:
                    order.append(key)
                captured[key] = {
                    "url": resp.url[:200],
                    "status": resp.status,
                    "auth_header": auth,
                    "content_type": ct,
                    "body_sample": body,
                }
            except Exception:
                pass

        ctx.on("response", on_response)
        try:
            page.goto(PORTAL, timeout=60000)
        except Exception as e:
            print("goto err:", repr(e), flush=True)
        print("=== NAVEGADOR ABIERTO. Logueate y navega: Mis Expedientes -> abri uno -> Notificaciones ===", flush=True)

        start = time.time()
        last_n = 0
        while time.time() - start < RUN_SECONDS:
            time.sleep(4)
            n = len(captured)
            if n != last_n:
                print(f"[{int(time.time()-start)}s] endpoints: {n} | ultimo: {order[-1]}", flush=True)
                last_n = n
            with open(OUT + r"\recon3_contract.json", "w", encoding="utf-8") as fh:
                json.dump({"order": order, "endpoints": captured}, fh, ensure_ascii=False, indent=2)
        try:
            ctx.close()
        except Exception:
            pass
    print("=== FIN. total endpoints:", len(captured), "->", order, flush=True)

if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
