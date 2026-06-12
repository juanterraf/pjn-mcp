import json, urllib.request
from websocket import create_connection
CDP = "http://localhost:9222"
data = json.load(urllib.request.urlopen(CDP + "/json/list", timeout=5))
pages = [t for t in data if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
t = next((p for p in pages if "portalpjn" in p.get("url", "")), pages[0])
ws = create_connection(t["webSocketDebuggerUrl"], suppress_origin=True, max_size=30_000_000)
ws.settimeout(12)
_id = 0
def call(method, params=None):
    global _id
    _id += 1
    mid = _id
    ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
    while True:
        msg = json.loads(ws.recv())
        if msg.get("id") == mid:
            return msg

exprs = {
    "perf": "JSON.stringify(performance.getEntriesByType('resource').map(e=>e.name))",
    "perf_count": "performance.getEntriesByType('resource').length",
    "href": "location.href",
    "storage_len": "localStorage.length + ',' + sessionStorage.length",
}
for name, e in exprs.items():
    r = call("Runtime.evaluate", {"expression": e, "returnByValue": True, "awaitPromise": True})
    print(f"--- {name} ---")
    print(json.dumps(r, ensure_ascii=False)[:800])
ws.close()
