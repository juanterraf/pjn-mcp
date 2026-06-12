"""Captura limpia: pestana nueva + dominio Network (NO Debugger -> no dispara anti-debug)."""
import json, time, base64, urllib.request
from websocket import create_connection

OUT = r"C:\tmp\pjn-recon"
CDP = "http://localhost:9222"
INICIO = "https://portalpjn.pjn.gov.ar/inicio"

def http(path):
    return json.load(urllib.request.urlopen(CDP + path, timeout=6))

class Conn:
    def __init__(self, url):
        self.ws = create_connection(url, suppress_origin=True, max_size=60_000_000)
        self.ws.settimeout(20)
        self._id = 0
        self.events = []
    def call(self, method, params=None):
        self._id += 1; mid = self._id
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == mid:
                return msg
            self.events.append(msg)
    def drain(self, seconds):
        end = time.time() + seconds
        self.ws.settimeout(2)
        while time.time() < end:
            try:
                self.events.append(json.loads(self.ws.recv()))
            except Exception:
                pass
        self.ws.settimeout(20)

def main():
    ver = http("/json/version")
    browser_ws = ver["webSocketDebuggerUrl"]

    # cerrar pestana trabada + devtools
    for t in http("/json/list"):
        u = t.get("url", "")
        if t.get("type") == "page" and ("portalpjn" in u or u.startswith("devtools://")):
            try:
                urllib.request.urlopen(CDP + "/json/close/" + t["id"], timeout=5).read()
                print("cerrado:", u[:50])
            except Exception as e:
                print("close err:", e)
    time.sleep(1.5)

    bc = Conn(browser_ws)
    tid = bc.call("Target.createTarget", {"url": "about:blank"})["result"]["targetId"]
    print("nuevo target:", tid)
    time.sleep(1.2)
    tgt = next((t for t in http("/json/list") if t.get("id") == tid), None)
    if not tgt:
        print("no encontre el target nuevo"); return
    pc = Conn(tgt["webSocketDebuggerUrl"])
    pc.call("Network.enable")
    pc.call("Page.enable")
    pc.call("Page.navigate", {"url": INICIO})
    print("navegando a /inicio, capturando 15s...")
    pc.drain(15)

    meta = {}
    for e in pc.events:
        if e.get("method") == "Network.responseReceived":
            p = e["params"]; r = p["response"]
            if "api.pjn.gov.ar" in r["url"]:
                meta[p["requestId"]] = {"url": r["url"], "status": r["status"], "mime": r.get("mimeType")}
    print("respuestas api.pjn.gov.ar:", len(meta))

    contract = {}
    for rid, m in meta.items():
        entry = {"status": m["status"], "mime": m["mime"]}
        try:
            b = pc.call("Network.getResponseBody", {"requestId": rid})["result"]
            body = b.get("body", "")
            if b.get("base64Encoded"):
                body = base64.b64decode(body).decode("utf-8", "replace")
            entry["body"] = body[:8000]
        except Exception as ex:
            entry["err"] = str(ex)[:120]
        contract[m["url"]] = entry
        print("  ", m["status"], m["url"].split("api.pjn.gov.ar")[-1][:70])

    with open(OUT + r"\recon8_contract.json", "w", encoding="utf-8") as fh:
        json.dump(contract, fh, ensure_ascii=False, indent=2)
    print("OK -> recon8_contract.json")

if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback; traceback.print_exc()
