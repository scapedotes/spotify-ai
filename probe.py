import asyncio
from playwright.async_api import async_playwright


async def probe(path):
    async with async_playwright() as pw:
        b = await pw.chromium.launch()
        pg = await b.new_page(viewport={"width": 412, "height": 915})
        await pg.goto("http://127.0.0.1:8765" + path, wait_until="networkidle")
        data = await pg.evaluate("""
() => {
  const out = [];
  const mc = document.querySelector('.main-content');
  for (const el of mc.children) {
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    out.push({cls: (el.className||'').toString().slice(0,44), top: Math.round(r.top), h: Math.round(r.height), mb: cs.marginBottom, gap: cs.gap, pt: cs.paddingTop, pb: cs.paddingBottom, fs: cs.fontSize});
  }
  return out;
}""")
        await b.close()
        return data


async def main():
    for path in [
        "/playlist/1",
        "/playlist/1/insights",
        "/track/17916",
        "/library",
        "/discover/discography",
        "/discover/discography/3677",
        "/artist/3677",
    ]:
        print("=====", path)
        for d in await probe(path):
            print(d)


asyncio.run(main())
