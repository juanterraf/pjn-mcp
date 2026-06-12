"""Cosecha de contrato de API SIN activar el dominio Debugger (no congela la pagina).
CDP crudo (websocket) + solo Runtime.evaluate. Robusto: timeout y guardado incremental."""
import json, sys, urllib.request
from websocket import create_connection

OUT = r"C:\tmp\pjn-recon"
CDP = "http://localhost:9222"
_id = 0

def log(*a):
    print(*a, flush=True)

def get_target():
    data = json.load(urllib.request.urlopen(CDP + "/json/list", timeout=5))
    pages = [t for t in data if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
    for t in pages:
        if "portalpjn" in t.get("url", ""):
            return t
    return pages[0] if pages else None

def call(ws, method, params=None):
    global _id
    _id += 1
    ws.send(json.dumps({"id": _id, "method": method, "params": params or {}}))
    while True:
        msg = json.loads(ws.recv())
        if msg.get("id") == _id:
            return msg

def ev(ws, expr):
    try:
        r = call(ws, "Runtime.evaluate",
                 {"expression": expr, "returnByValue": True, "awaitPromise": True})
        return r["result"]["result"]["value"]
    except Exception as e:
        log("  ev err:", repr(e)[:120])
        return None

def save(obj):
    with open(OUT + r"\recon6_contract.json", "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)

def main():
    t = get_target()
    if not t:
        log("No hay pestana abierta."); return
    log("Pestana:", t["url"][:110])
    ws = create_connection(t["webSocketDebuggerUrl"], max_size=30_000_000, suppress_origin=True)
    ws.settimeout(15)

    out = {"page_url": t["url"], "api_urls": [], "contract": {}}

    raw = ev(ws, "JSON.stringify(performance.getEntriesByType('resource').map(e=>e.name))")
    res = json.loads(raw) if raw else []
    api = sorted(set(u for u in res if "api.pjn.gov.ar" in u))
    out["api_urls"] = api
    save(out)
    log(f"API URLs vistas: {len(api)}")
    for u in api:
        log("   ", u)

    raw2 = ev(ws, """(function(){var o={};
      try{for(var i=0;i<localStorage.length;i++){var k=localStorage.key(i);o['L:'+k]=localStorage.getItem(k);}}catch(e){}
      try{for(var i=0;i<sessionStorage.length;i++){var k=sessionStorage.key(i);o['S:'+k]=sessionStorage.getItem(k);}}catch(e){}
      return JSON.stringify(o);})()""")
    storage = json.loads(raw2) if raw2 else {}
    with open(OUT + r"\storage_keys.json", "w", encoding="utf-8") as fh:
        json.dump(sorted(storage.keys()), fh, ensure_ascii=False, indent=2)
    token = None
    for k, v in storage.items():
        if not isinstance(v, str) or not v:
            continue
        try:
            j = json.loads(v)
            if isinstance(j, dict):
                for tk in ("access_token", "accessToken", "token"):
                    if isinstance(j.get(tk), str) and j[tk].count(".") == 2:
                        token = j[tk]; break
        except Exception:
            if v.count(".") == 2 and len(v) > 60:
                token = v
        if token:
            break
    log("token encontrado:", bool(token), "| storage keys:", len(storage))

    for u in api:
        expr = ("(async()=>{try{const c=new AbortController();const id=setTimeout(()=>c.abort(),8000);"
                "const r=await fetch(%s,{headers:{'Authorization':'Bearer '+%s},signal:c.signal});"
                "clearTimeout(id);const t=await r.text();return JSON.stringify({status:r.status,body:t.slice(0,6000)});}"
                "catch(e){return JSON.stringify({err:String(e)});}})()" % (json.dumps(u), json.dumps(token or "")))
        val = ev(ws, expr)
        try:
            out["contract"][u] = json.loads(val)
        except Exception:
            out["contract"][u] = {"raw": str(val)[:300]}
        save(out)
        st = out["contract"][u].get("status") or out["contract"][u].get("err")
        log("  replay", u.split("api.pjn.gov.ar")[-1][:60], "->", st)

    log("GUARDADO: recon6_contract.json")
    try:
        ws.close()
    except Exception:
        pass

if __name__ == "__main__":
    main()
