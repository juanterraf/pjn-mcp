import json, time, traceback
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright

OUT = r"C:\tmp\pjn-recon"
DUMP = OUT + r"\recon5_contract.json"
RUN_SECONDS = 900
state = {"order": [], "endpoints": {}, "hosts": {}}
_attached = set()

def flush():
    try:
        with open(DUMP, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=2)
    except Exception:
        pass

def attach(page):
    if id(page) in _attached:
        return
    _attached.add(id(page))

    def on_response(resp):
        try:
            req = resp.request
            host = urlparse(resp.url).netloc
            if req.resource_type in ("xhr", "fetch"):
                state["hosts"][host] = state["hosts"].get(host, 0) + 1
            ct = resp.headers.get("content-type", "")
            if "json" not in ct:
                return
            if not host.endswith("pjn.gov.ar") or host.startswith("sso."):
                return
            path = urlparse(resp.url).path
            key = f"{req.method} {host}{path}"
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
                "query": urlparse(resp.url).query[:220], "body_sample": body,
            }
            flush()
            print(f"[capt] {key} ({resp.status})", flush=True)
        except Exception:
            pass

    page.on("response", on_response)

def main():
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp("http://localhost:9222")
        print("=== ATTACHED al Chrome debug. Capturando api.pjn.gov.ar ===", flush=True)
        start = time.time()
        while time.time() - start < RUN_SECONDS:
            for ctx in browser.contexts:
                for pg in ctx.pages:
                    attach(pg)
            time.sleep(2)
            flush()
    flush()
    print("=== FIN. endpoints:", len(state["endpoints"]), "| hosts:", state["hosts"], flush=True)

if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
    finally:
        flush()
