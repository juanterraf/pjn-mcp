import json, traceback
from playwright.sync_api import sync_playwright

OUT = r"C:\tmp\pjn-recon"
URL = "https://portalpjn.pjn.gov.ar/"

def main():
    res = {"xhr": [], "all_hosts": {}, "notes": [], "captcha_dom": [], "inputs": []}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(
            user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"),
            locale="es-AR", viewport={"width": 1366, "height": 900},
        )
        page = ctx.new_page()

        def on_req(req):
            from urllib.parse import urlparse
            h = urlparse(req.url).netloc
            res["all_hosts"][h] = res["all_hosts"].get(h, 0) + 1
            if req.resource_type in ("xhr", "fetch"):
                res["xhr"].append({"m": req.method, "url": req.url[:160]})
        page.on("request", on_req)

        page.goto(URL, wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(4000)
        page.screenshot(path=OUT + r"\10_portal_login.png", full_page=True)

        # captcha presence
        for sel in ["div.pjn-captcha", "iframe[src*=captcha]", "iframe[src*=recaptcha]",
                    ".g-recaptcha", "[data-sitekey]"]:
            n = len(page.query_selector_all(sel))
            if n:
                res["captcha_dom"].append(f"{sel} -> {n}")
        # input fields (login form shape)
        for ip in page.query_selector_all("input"):
            res["inputs"].append({
                "type": ip.get_attribute("type"),
                "name": ip.get_attribute("name"),
                "ph": ip.get_attribute("placeholder"),
                "id": ip.get_attribute("id"),
            })
        # visible text snippet
        try:
            res["notes"].append("body_text=" + (page.inner_text("body")[:400]))
        except Exception as e:
            res["notes"].append("text err: " + repr(e))
        browser.close()

    with open(OUT + r"\recon2.json", "w", encoding="utf-8") as fh:
        json.dump(res, fh, ensure_ascii=False, indent=2)
    print(json.dumps(res, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
