import json, traceback
from playwright.sync_api import sync_playwright

OUT = r"C:\tmp\pjn-recon"
URL = "https://scw.pjn.gov.ar/scw/home.seam"

def main():
    res = {"requests": [], "frames": [], "notes": []}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(
            user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"),
            locale="es-AR",
            viewport={"width": 1280, "height": 1000},
        )
        page = ctx.new_page()

        def on_req(req):
            if "captcha" in req.url or "challenge" in req.url:
                res["requests"].append({"m": req.method, "url": req.url, "t": req.resource_type})
        page.on("request", on_req)

        page.goto(URL, wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(2500)
        page.screenshot(path=OUT + r"\01_home.png", full_page=True)

        for f in page.frames:
            res["frames"].append({"name": f.name, "url": f.url})

        cap = next((f for f in page.frames if "widget" in f.url), None)
        if not cap:
            res["notes"].append("NO widget frame found (WAF/bot block?)")
        else:
            res["notes"].append("widget frame: " + cap.url)
            try:
                el = page.query_selector("div.pjn-captcha")
                if el:
                    el.screenshot(path=OUT + r"\02_captcha_before.png")
            except Exception as e:
                res["notes"].append("before-shot err: " + repr(e))
            try:
                with open(OUT + r"\widget_rendered.html", "w", encoding="utf-8") as fh:
                    fh.write(cap.content())
            except Exception as e:
                res["notes"].append("dump err: " + repr(e))
            try:
                btn = cap.query_selector("button, [role=button], .btn, input[type=button], a")
                if btn:
                    res["notes"].append("clicking widget button")
                    btn.click()
                    page.wait_for_timeout(4000)
                    el = page.query_selector("div.pjn-captcha")
                    if el:
                        el.screenshot(path=OUT + r"\03_captcha_challenge.png")
                    imgs = cap.query_selector_all("img")
                    inps = cap.query_selector_all("input")
                    res["notes"].append(f"after click: {len(imgs)} img, {len(inps)} input in widget")
                    for im in imgs:
                        res["notes"].append("img src=" + (im.get_attribute("src") or "")[:90])
                    for ip in inps:
                        res["notes"].append(f"input type={ip.get_attribute('type')} ph={ip.get_attribute('placeholder')}")
                else:
                    res["notes"].append("no button in widget frame")
            except Exception as e:
                res["notes"].append("interact err: " + repr(e))
        browser.close()

    with open(OUT + r"\recon.json", "w", encoding="utf-8") as fh:
        json.dump(res, fh, ensure_ascii=False, indent=2)
    print(json.dumps(res, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
