import json
import os
from playwright.sync_api import sync_playwright

BASE = os.environ.get("SPOTRECAP_BASE", "http://127.0.0.1:8765")
OUT = "/home/hoffe/qa/parity"
os.makedirs(OUT, exist_ok=True)

ROUTES = [
    "/",
    "/chat",
    "/library",
    "/insights",
    "/year-in-review",
    "/explore",
    "/visualizer",
    "/history",
    "/time-machine",
    "/discover",
    "/discover/similar",
    "/discover/discography",
    "/discover/genres",
    "/discover/unknown",
    "/discover/releases",
    "/recommend",
    "/cultural",
    "/quiz",
    "/memory",
    "/compatibility",
    "/system-status",
    "/digest",
    "/jobs",
    "/settings",
    "/track/1",
    "/artist/1",
]

JS = r"""
() => {
  const vis = (el) => {
    const cs = getComputedStyle(el);
    const r = el.getBoundingClientRect();
    return cs.display !== 'none' && cs.visibility !== 'hidden' && r.width > 2 && r.height > 2;
  };
  const label = (el) => (el.innerText || el.getAttribute('aria-label') || el.getAttribute('title') || '').trim().replace(/\s+/g,' ').slice(0, 70);
  const controls = [...document.querySelectorAll('button,a[href],[role=button],input,select,textarea')].filter(vis);
  const small = controls.filter(el => {
    const r = el.getBoundingClientRect();
    return r.width < 40 || r.height < 40;
  }).map(el => ({tag: el.tagName, label: label(el), w: Math.round(el.getBoundingClientRect().width), h: Math.round(el.getBoundingClientRect().height)}));
  const overflow = [...document.querySelectorAll('body *')].filter(el => {
    if (!vis(el)) return false;
    const r = el.getBoundingClientRect();
    return r.right > window.innerWidth + 1 || r.left < -1;
  }).slice(0, 25).map(el => ({tag: el.tagName, cls: String(el.className).slice(0,60), label: label(el).slice(0,40), right: Math.round(el.getBoundingClientRect().right)}));
  const inputs = [...document.querySelectorAll('input,select,textarea')].filter(vis).map(el => ({tag: el.tagName, type: el.type||'', fs: getComputedStyle(el).fontSize, label: label(el)}));
  return {
    title: document.title,
    sw: document.documentElement.scrollWidth,
    iw: window.innerWidth,
    textLen: document.body.innerText.length,
    controls: controls.length,
    buttons: controls.filter(e=>e.tagName==='BUTTON').length,
    links: controls.filter(e=>e.tagName==='A').length,
    labels: [...new Set(controls.map(label).filter(Boolean))].slice(0,120),
    smallCount: small.length,
    small: small.slice(0,20),
    overflow,
    inputs,
    tabbar: !!document.querySelector('.tabbar'),
    sidebarVisible: (() => {const s=document.querySelector('.sidebar'); return s ? vis(s) : false;})(),
    buildPill: (document.querySelector('[data-testid=build-info]')||{}).innerText || '',
  };
}
"""

report = {}
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    for name, viewport, mobile in [
        ("desktop", {"width": 1440, "height": 900}, False),
        ("mobile", {"width": 390, "height": 844}, True),
    ]:
        ctx = browser.new_context(viewport=viewport, is_mobile=mobile)
        page = ctx.new_page()
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)[:160]))
        page.on(
            "console",
            lambda m: (
                errs.append("CONSOLE " + m.text[:160]) if m.type == "error" else None
            ),
        )
        report[name] = {}
        for route in ROUTES:
            try:
                resp = page.goto(BASE + route, wait_until="networkidle", timeout=45000)
                page.wait_for_timeout(700)
                data = page.evaluate(JS)
                data["status"] = resp.status if resp else None
                data["errors"] = list(errs)
                errs.clear()
                report[name][route] = data
                tag = route.strip("/").replace("/", "_") or "root"
                if route in (
                    "/",
                    "/chat",
                    "/library",
                    "/insights",
                    "/memory",
                    "/settings",
                    "/discover",
                    "/history",
                    "/track/1",
                    "/artist/1",
                ):
                    page.screenshot(
                        path=f"{OUT}/{name}_{tag}.jpg", type="jpeg", quality=45
                    )
            except Exception as exc:
                report[name][route] = {"error": str(exc)[:240]}
        ctx.close()
    browser.close()

pairs = {}
for route in ROUTES:
    d = report.get("desktop", {}).get(route, {})
    m = report.get("mobile", {}).get(route, {})
    dl = set(d.get("labels", []))
    ml = set(m.get("labels", []))
    pairs[route] = {
        "d_status": d.get("status"),
        "m_status": m.get("status"),
        "d_overflow": (d.get("sw", 0) > d.get("iw", 1)),
        "m_overflow": (m.get("sw", 0) > m.get("iw", 1)),
        "d_controls": d.get("controls"),
        "m_controls": m.get("controls"),
        "d_small": d.get("smallCount"),
        "m_small": m.get("smallCount"),
        "d_textLen": d.get("textLen"),
        "m_textLen": m.get("textLen"),
        "missing_mobile": sorted(dl - ml)[:25],
        "mobile_only": sorted(ml - dl)[:15],
        "d_errors": d.get("errors"),
        "m_errors": m.get("errors"),
        "m_input_small": [
            i
            for i in m.get("inputs", [])
            if float(str(i.get("fs", "16")).replace("px", "")) < 16
        ],
        "m_overflow_els": m.get("overflow", [])[:8],
    }

with open(f"{OUT}/parity.json", "w") as f:
    json.dump({"summary": pairs, "raw": report}, f, indent=1)
print("ROUTES", len(ROUTES))
for r, v in pairs.items():
    flags = []
    if v["m_overflow"] or v["d_overflow"]:
        flags.append("OVERFLOW")
    if v["d_errors"] or v["m_errors"]:
        flags.append("JSERR")
    if v["m_input_small"]:
        flags.append("INPUT<16")
    if len(v["missing_mobile"]) >= 3:
        flags.append(f"PARITY-{len(v['missing_mobile'])}")
    print(
        f"{r:28} d={v['d_controls']} m={v['m_controls']} text {v['d_textLen']}/{v['m_textLen']} {' '.join(flags)}"
    )
