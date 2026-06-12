import json, urllib.request
from websocket import create_connection
CDP = "http://localhost:9222"
data = json.load(urllib.request.urlopen(CDP + "/json/list", timeout=5))
pages = [t for t in data if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
print("PAGES:", [(p.get("url","")[:60]) for p in pages])
t = next((p for p in pages if "portalpjn" in p.get("url", "")), pages[0])
print("TARGET URL:", t["url"][:80])
ws = create_connection(t["webSocketDebuggerUrl"], suppress_origin=True)
ws.settimeout(10)
def snd(i, m, p=None):
    ws.send(json.dumps({"id": i, "method": m, "params": p or {}}))
    print(f"REPLY {i} ({m}):", ws.recv()[:400])
snd(1, "Runtime.evaluate", {"expression": "1+1", "returnByValue": True})
snd(2, "Runtime.enable")
snd(3, "Runtime.evaluate", {"expression": "location.href", "returnByValue": True})
ws.close()
