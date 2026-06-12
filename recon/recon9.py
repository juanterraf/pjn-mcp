"""Verifica SCW privado (homePrivado.seam): autenticado por SSO, sin captcha, lista de expedientes."""
import json, time, base64, urllib.request
from websocket import create_connection

OUT = r"C:\tmp\pjn-recon"
CDP = "http://localhost:9222"
URL = "https://scw.pjn.gov.ar/scw/homePrivado.seam"

def http(path):
    return json.load(urllib.request.urlopen(CDP + path, timeout=6))

class Conn:
    def __init__(self, url):
        self.ws = create_connection(url, suppress_origin=True, max_size=80_000_000)
        self.ws.settimeout(20); self._id = 0; self.events = []
    def call(self, method, params=None):
        self._id += 1; mid = self._id
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == mid: return msg
            self.events.append(msg)
    def drain(self, seconds):
        end = time.time() + seconds; self.ws.settimeout(2)
        while time.time() < end:
            try: self.events.append(json.loads(self.ws.recv()))
            except Exception: pass
        self.ws.settimeout(20)

def main():
    browser_ws = http("/json/version")["webSocketDebuggerUrl"]
    bc = Conn(browser_ws)
    tid = bc.call("Target.createTarget", {"url": "about:blank"})["result"]["targetId"]
    time.sleep(1.2)
    tgt = next((t for t in http("/json/list") if t.get("id") == tid), None)
    pc = Conn(tgt["webSocketDebuggerUrl"])
    pc.call("Network.enable"); pc.call("Page.enable")
    pc.call("Page.navigate", {"url": URL})
    print("navegando a homePrivado.seam, capturando 16s...")
    pc.drain(16)

    # URL final + responses
    final_url = None
    docs = {}
    apis = {}
    for e in pc.events:
        if e.get("method") == "Network.responseReceived":
            p = e["params"]; r = p["response"]; u = r["url"]
            if r.get("mimeType") == "text/html" and "scw.pjn.gov.ar" in u:
                docs[p["requestId"]] = {"url": u, "status": r["status"]}
            if "api.pjn.gov.ar" in u and "json" in (r.get("mimeType") or ""):
                apis[p["requestId"]] = {"url": u, "status": r["status"]}
        if e.get("method") == "Page.frameNavigated":
            fr = e["params"]["frame"]
            if not fr.get("parentId"):
                final_url = fr.get("url")
    print("URL final:", final_url)

    # cuerpo del documento principal scw
    main_html = None
    for rid, m in docs.items():
        try:
            b = pc.call("Network.getResponseBody", {"requestId": rid})["result"]
            body = b.get("body", "")
            if b.get("base64Encoded"): body = base64.b64decode(body).decode("utf-8", "replace")
            if "homePrivado" in m["url"] or main_html is None:
                main_html = body
                with open(OUT + r"\scw_privado.html", "w", encoding="utf-8") as fh:
                    fh.write(body)
        except Exception as ex:
            print("body err", ex)
    print("docs scw:", len(docs), "| api json:", len(apis))

    # chequeos rapidos sobre el HTML
    if main_html:
        low = main_html.lower()
        print("LEN html:", len(main_html))
        print("tiene pjn-captcha?:", "pjn-captcha" in low)
        print("tiene 'homePrivado'/'mis expedientes'?:", ("expediente" in low))
        print("tiene ViewState?:", "javax.faces.viewstate" in low)
        print("login/sso redirect?:", "sso.pjn.gov.ar" in low or "iniciar sesión" in low or "inicie sesión" in low)
    # guardar lista de apis vistas
    with open(OUT + r"\recon9_apis.json", "w", encoding="utf-8") as fh:
        json.dump([m["url"] for m in apis.values()], fh, ensure_ascii=False, indent=2)
    print("guardado scw_privado.html + recon9_apis.json")

if __name__ == "__main__":
    try: main()
    except Exception:
        import traceback; traceback.print_exc()
