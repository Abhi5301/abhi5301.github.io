#!/usr/bin/env python3
"""
Build a static PDF copy of the portfolio site.

Commands to install dependencies and run the script:

pip install playwright pypdf pillow

playwright install chromium

python tools/build_pdf.py
"""
import argparse, base64, mimetypes, re, shutil, sys, tempfile
from urllib.parse import unquote, urlsplit
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright
from pypdf import PdfReader, PdfWriter

LIVE_URL = "https://abhi5301.github.io"
TITLE = "Abhi Patel Portfolio"
AUTHOR = "Abhi Patel"
WIDTH_PX = 1000          # page width; height is fitted to the content
MAX_IMG_WIDTH = 1300     # downscale larger images to keep the PDF small

CSS = """
@page{margin:0}
html,body{background:#0e141b !important;-webkit-print-color-adjust:exact;print-color-adjust:exact}
.filters,.back,video,.video-embed,.nav nav,footer,.btn{display:none !important}
.hero{padding:56px 0 40px !important}
.live-note{color:#8fa0b5;font-size:.95rem;margin:14px 0 0}
.live-foot{max-width:1040px;margin:0 auto;padding:28px 24px 36px;color:#8fa0b5;font-size:.9rem;border-top:1px solid #25324a}
.live-foot a,.live-note a{color:#5cc8ff}
"""

JS = """([i, base, live])=>{
  const path = location.pathname.split('/__site__/')[1] || 'index.html';
  document.querySelectorAll('a[href]').forEach(a=>{
    const h=a.getAttribute('href');
    if(!/^(https?:|mailto:)/.test(h)) a.href=new URL(h, base+path).href;
  });
  if(i===0){
    const anchor=document.querySelector('.hero .lead')||document.querySelector('.hero h1');
    const p=document.createElement('p'); p.className='live-note';
    p.innerHTML='Static copy of my portfolio. Live site: <a href="'+live+'">'+live.replace('https://','')+'</a>';
    anchor.after(p);
  }
  const f=document.createElement('div'); f.className='live-foot';
  f.innerHTML='Live site with the latest version: <a href="'+live+'">'+live.replace('https://','')+'</a>';
  document.body.appendChild(f);
}"""


WAIT_JS = """async () => {
  // Pages use loading="lazy"; force every image to load, then wait for images and fonts.
  // Skip placeholder images with no src (e.g. the hidden lightbox image created by site-shared.js).
  const imgs = [...document.images].filter(im => im.getAttribute('src') && !im.closest('.gallery-modal'));
  imgs.forEach(im => { im.loading = 'eager'; });
  await Promise.all(imgs.map(im => im.complete && im.naturalWidth > 0 ? 0 :
    new Promise(r => { im.onload = r; im.onerror = r; setTimeout(r, 15000); })));
  if (document.fonts && document.fonts.ready) { try { await document.fonts.ready; } catch (e) {} }
  const broken = imgs.filter(im => !(im.complete && im.naturalWidth > 0)).map(im => im.getAttribute('src'));
  return broken;
}"""


def inline_images(html_path: Path) -> int:
    """Embed every <img> as a data URI and drop loading="lazy", so no image can fail to load."""
    text = html_path.read_text(encoding="utf-8")
    embedded = set()

    def fix_tag(m):
        tag = m.group(0)
        sm = re.search(r'\ssrc="([^"]*)"', tag)
        if not sm or not sm.group(1) or re.match(r"(https?:|data:)", sm.group(1)):
            return tag
        src = unquote(urlsplit(sm.group(1)).path)
        img = (html_path.parent / src).resolve()
        if not img.exists():
            print(f"  WARNING: {html_path.name}: image file not found: {sm.group(1)}")
            return tag
        mime = mimetypes.guess_type(img.name)[0] or "image/png"
        uri = f"data:{mime};base64," + base64.b64encode(img.read_bytes()).decode()
        tag = tag.replace(sm.group(0), f' src="{uri}"')
        tag = re.sub(r'\sloading="[^"]*"', "", tag)
        embedded.add(uri)
        return tag

    text = re.sub(r"<img\b[^>]*>", fix_tag, text)
    html_path.write_text(text, encoding="utf-8")
    return len(embedded)


def visible_project_pages(index_html: str):
    visible = re.sub(r"<!--.*?-->", "", index_html, flags=re.S)
    hrefs = re.findall(r'<a[^>]*class="[^"]*\bcard\b[^"]*"[^>]*href="([^"]+)"', visible)
    hrefs += re.findall(r'<a[^>]*href="([^"]+)"[^>]*class="[^"]*\bcard\b[^"]*"', visible)
    seen, out = set(), []
    for h in hrefs:
        if h not in seen and not h.startswith("http"):
            seen.add(h); out.append(h)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-o", "--output", default="dist/Abhi_Patel_Portfolio.pdf")
    ap.add_argument("--root", default=None, help="site root (default: parent of tools/)")
    a = ap.parse_args()

    root = Path(a.root).resolve() if a.root else Path(__file__).resolve().parent.parent
    if not (root / "index.html").exists():
        sys.exit(f"index.html not found in {root}")
    out = Path(a.output)
    if not out.is_absolute():
        out = root / out
    out.parent.mkdir(parents=True, exist_ok=True)

    pages = ["index.html", "about.html"] + visible_project_pages((root / "index.html").read_text(encoding="utf-8"))
    print("Pages:", *pages, sep="\n  ")

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        site = Path(tmp) / "__site__"
        shutil.copytree(root, site, ignore=shutil.ignore_patterns(".git", "dist", "tools", "node_modules"))
        for f in site.glob("assets/images/**/*"):
            if f.suffix.lower() in (".png", ".jpg", ".jpeg"):
                with Image.open(f) as src:
                    src.load()  # read fully so the file handle is released (Windows locks open files)
                    if src.width <= MAX_IMG_WIDTH:
                        continue
                    im = src.resize((MAX_IMG_WIDTH, int(src.height * MAX_IMG_WIDTH / src.width)), Image.LANCZOS)
                    if f.suffix.lower() != ".png":
                        im = im.convert("RGB")
                if f.suffix.lower() == ".png":
                    im.save(f, optimize=True)
                else:
                    im.save(f, quality=80, optimize=True)

        expected = {pg: inline_images(site / pg) for pg in pages}
        parts = []
        with sync_playwright() as p:
            browser = p.chromium.launch()
            for i, pg in enumerate(pages):
                page = browser.new_page(viewport={"width": WIDTH_PX, "height": 1200})
                page.goto((site / pg).as_uri())
                page.wait_for_load_state("load")
                broken = page.evaluate(WAIT_JS)
                if broken:
                    print(f"  WARNING: {pg}: images failed to load: {broken}")
                page.wait_for_timeout(500)
                page.add_style_tag(content=CSS)
                page.evaluate(JS, [i, LIVE_URL + "/", LIVE_URL])
                page.wait_for_timeout(200)
                h = page.evaluate("Math.ceil(document.documentElement.getBoundingClientRect().height)")
                f = Path(tmp) / f"part{i}.pdf"
                page.pdf(path=str(f), width=f"{WIDTH_PX}px", height=f"{h + 4}px", print_background=True,
                         margin={"top": "0", "bottom": "0", "left": "0", "right": "0"}, page_ranges="1")
                parts.append(f)
                page.close()
            browser.close()

        w = PdfWriter()
        for pg, f in zip(pages, parts):
            pdf_page = PdfReader(str(f)).pages[0]
            try:
                found = len(pdf_page.images)
            except Exception:
                found = None
            if found is not None and found < expected[pg]:
                print(f"  WARNING: {pg}: expected {expected[pg]} images, PDF contains {found}")
            w.add_page(pdf_page)
        w.add_metadata({"/Title": TITLE, "/Author": AUTHOR})
        with open(out, "wb") as fh:
            w.write(fh)

    print(f"\nWrote {out} ({out.stat().st_size / 1e6:.1f} MB, {len(pages)} pages)")


if __name__ == "__main__":
    main()