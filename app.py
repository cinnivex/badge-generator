"""
Employee Badge Generator — Flask web app
Run via the START script — do not run directly.
"""

import fitz
import csv
import io
import os
import re
import zipfile
import threading
import numpy as np
import json
from flask import Flask, request, send_file, jsonify, render_template, Response, stream_with_context
from PIL import Image, ImageDraw, ImageOps
import barcode
from barcode.writer import ImageWriter
import xml.etree.ElementTree as ET
from typing import Optional

# ── remove.bg API key ─────────────────────────────────────────────────────────
# Store your remove.bg API key in a file called ".env" next to app.py:
#   REMOVEBG_API_KEY=your_key_here
# Get a free key at https://www.remove.bg/api (50 free calls/month)
def _load_removebg_key() -> str:
    """Load remove.bg API key from .env file or environment variable."""
    # Check environment variable first
    key = os.environ.get("REMOVEBG_API_KEY", "").strip()
    if key:
        return key
    # Check .env file next to app.py
    env_path = os.path.join(os.path.dirname(__file__), ".env")
    if os.path.exists(env_path):
        with open(env_path) as f:
            for line in f:
                line = line.strip()
                if line.startswith("REMOVEBG_API_KEY="):
                    return line.split("=", 1)[1].strip()
    return ""

REMOVEBG_API_KEY = _load_removebg_key()

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024

TEMPLATES_DIR = os.path.join(os.path.dirname(__file__), "templates_svg")

COMPANIES = {
    "Northwind": "Northwind.svg",
    "Meridian":  "Meridian.svg",
    "Everpeak":  "Everpeak.svg",
    "Cobalt":    "Cobalt.svg",
    "Summit":    "Summit.svg",
}

TENURE_COLOURS = [
    (0,  "#8AC200"),
    (5,  "#FF9902"),
    (10, "#ff5757"),
    (15, "#cb6ce6"),
    (20, "__lowpoly_silver__"),   # grey/silver low-poly pattern
    (30, "__lowpoly__"),          # teal/green low-poly pattern
]

TEAL_ORIGINAL     = "#0097b2"
TEAL_ORIGINAL_RGB = "rgb(0,151,178)"  # same colour, alternate format used in new SVGs

TARGET_W = TARGET_H = 1888.0   # matches SVG viewBox and template PDF page size

# ── New single-card layout (Ogden_Blue_NEW.svg and future templates) ──────────
# Page is 1888×1888pt square. White content area: x=311-1212, y=97-870. Centre y=483.5.
# Content reads portrait (rotated 270°). Columns stack left-right: barcode, ID, name, photo.
# DESIGN_SHIFT_UP shifts the entire design (background + photo + text + barcode) up by
# this many pixels in the landscape render space (i.e. up on the badge as printed).
DESIGN_SHIFT_UP = 8
CARD1_WHITE_CY = 483.5 - DESIGN_SHIFT_UP
CARD2_WHITE_CY = 483.5 - DESIGN_SHIFT_UP  # unused for single-card layout but kept for compatibility

PHOTO_CX = 945.0
PHOTO_R  = 247.5  # scaled +10%

NAME_X        = 620.0
NAME_FS_MAX   = 61.0
NAME_FS_MIN   = 33.0
NAME_MAX_SPAN = 722.0

ID_X   = 542.0
ID_FS  = 30.5

BC_X0       = 311.0
BC_X1       = 536.0
BC_HALF_LEN = 344.0

BLACK = (0, 0, 0)

_SVG_NS   = "http://www.w3.org/2000/svg"
_XLINK_NS = "http://www.w3.org/1999/xlink"

ET.register_namespace("",      _SVG_NS)
ET.register_namespace("xlink", _XLINK_NS)

# ── FIX 1: Cache the bulk zip so bulk_download just serves it ────────────────
_bulk_zip_cache      = None   # bytes of the last generated zip
_bulk_zip_cache_lock = threading.Lock()

# ── FIX 6: Hex colour validation ─────────────────────────────────────────────
import re as _re
_HEX_RE = _re.compile(r'^#[0-9a-fA-F]{6}$')

def _normalise_id(raw: str) -> str:
    """Ensure employee ID always has EMP prefix. '600' -> 'EMP600', 'EMP600' -> 'EMP600'."""
    raw = (raw or "").strip()
    digits = raw[3:].strip() if raw.upper().startswith("EMP") else raw
    return f"EMP{digits}" if digits else ""


def validate_hex_colour(colour: str) -> str:
    """Return the colour if valid hex, raise ValueError otherwise."""
    if not colour:
        return colour
    if not _HEX_RE.match(colour):
        raise ValueError(f"Invalid background colour '{colour}'. Must be a 6-digit hex colour like #7BA1C6.")
    return colour



# ── Helpers ───────────────────────────────────────────────────────────────────

def tenure_to_colour(years: int) -> str:
    colour = TENURE_COLOURS[0][1]
    for min_yrs, col in TENURE_COLOURS:
        if years >= min_yrs:
            colour = col
    return colour


def hex_to_rgb_string(colour: str) -> str:
    if colour.startswith("#"):
        h = colour.lstrip("#")
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        return f"rgb({r},{g},{b})"
    return colour


def _parse_svg_matrix(t_str: str) -> np.ndarray:
    m = re.match(r"matrix\(([^)]+)\)", t_str)
    if m:
        vals = re.split(r"[,\s]+", m.group(1).strip())
        a, b, c, d, e, f = (float(v) for v in vals)
        return np.array([[a, c, e], [b, d, f], [0, 0, 1]])
    t = re.match(r"translate\(([^,)]+)(?:,([^)]+))?\)", t_str)
    if t:
        tx = float(t.group(1)); ty = float(t.group(2) or 0)
        return np.array([[1, 0, tx], [0, 1, ty], [0, 0, 1]])
    return np.eye(3)


def name_font_size(name_str: str) -> float:
    # Shrink from the max size until the name fits within NAME_MAX_SPAN.
    # NAME_FS_MIN is the preferred floor, but for very long names we keep
    # shrinking below it (down to a hard 18pt readability limit) so the name
    # always fits on the badge rather than being clipped/truncated.
    fs = NAME_FS_MAX
    while fs >= NAME_FS_MIN:
        if fitz.get_text_length(name_str, fontname="hebo", fontsize=fs) <= NAME_MAX_SPAN:
            return fs
        fs = round(fs - 0.5, 1)
    # Below the preferred minimum: keep shrinking for exceptionally long names
    while fs >= 18.0:
        if fitz.get_text_length(name_str, fontname="hebo", fontsize=fs) <= NAME_MAX_SPAN:
            return fs
        fs = round(fs - 0.5, 1)
    return 18.0


def _expand_uses(svg_content: str, vb_scale: float) -> str:
    tree = ET.fromstring(svg_content)
    img_map: dict = {}
    for elem in tree.iter():
        if elem.tag.split("}")[-1] == "defs":
            for child in list(elem):
                if child.tag.split("}")[-1] == "image":
                    img_id = child.get("id", "")
                    href   = child.get(f"{{{_XLINK_NS}}}href") or child.get("href", "")
                    w_str  = re.sub(r"[^\d.]", "", child.get("width",  "0"))
                    h_str  = re.sub(r"[^\d.]", "", child.get("height", "0"))
                    if img_id:
                        img_map[img_id] = {"href": href,
                                           "w_px": float(w_str or 0),
                                           "h_px": float(h_str or 0)}
    parent_map: dict = {}
    def _build(e):
        for child in e:
            parent_map[child] = e
            _build(child)
    _build(tree)
    def _full_M(elem) -> np.ndarray:
        chain = []; cur = elem
        while cur in parent_map:
            t = cur.get("transform", "")
            if t: chain.insert(0, t)
            cur = parent_map[cur]
        M = np.eye(3)
        for t in chain: M = M @ _parse_svg_matrix(t)
        return M
    to_add = []
    for elem in list(tree.iter()):
        if elem.tag.split("}")[-1] != "use": continue
        hid = (elem.get(f"{{{_XLINK_NS}}}href") or elem.get("href", "")).lstrip("#")
        if hid not in img_map: continue
        img  = img_map[hid]
        uw   = float(re.sub(r"[^\d.]", "", elem.get("width",  "0")) or img["w_px"])
        uh   = float(re.sub(r"[^\d.]", "", elem.get("height", "0")) or img["h_px"])
        M    = _full_M(elem)
        cors = [M @ np.array([cx, cy, 1]) for cx, cy in [(0,0),(uw,0),(uw,uh),(0,uh)]]
        xs   = [c[0]/vb_scale for c in cors]; ys = [c[1]/vb_scale for c in cors]
        parent_map[elem].remove(elem)
        if (max(xs)-min(xs)) > 100 and (max(ys)-min(ys)) > 100: continue
        a=M[0,0]; c_=M[0,1]; e_=M[0,2]; b=M[1,0]; d=M[1,1]; f=M[1,2]
        to_add.append((img["href"], uw, uh,
                       f"matrix({a:.6f},{b:.6f},{c_:.6f},{d:.6f},{e_:.6f},{f:.6f})"))
    for href, uw, uh, tfm in to_add:
        ni = ET.Element(f"{{{_SVG_NS}}}image")
        ni.set("x","0"); ni.set("y","0")
        ni.set("width",str(uw)); ni.set("height",str(uh))
        ni.set("transform",tfm)
        ni.set(f"{{{_XLINK_NS}}}href",href)
        ni.set("preserveAspectRatio","none")
        tree.append(ni)
    return ET.tostring(tree, encoding="unicode", xml_declaration=False)


def _extract_svg_image(svg: str, image_id: str) -> Optional[bytes]:
    """Extract a base64-encoded image from SVG defs by ID. Returns PNG bytes or None."""
    import base64
    pattern = rf'<image id="{image_id}"[^>]*xlink:href="data:image/png;base64,([^"]+)"'
    m = re.search(pattern, svg)
    if not m:
        return None
    clean = m.group(1).replace("\n", "").replace(" ", "").replace("\r", "")
    pad = 4 - len(clean) % 4
    if pad != 4:
        clean += "=" * pad
    return base64.b64decode(clean)


def _make_lowpoly_border_pattern(width: int, height: int, seed: int = 42,
                                  palette_type: str = "teal_green") -> Image.Image:
    """Generate an abstract low-poly gradient pattern (no scipy needed)."""
    import random
    from PIL import ImageFilter
    rng = random.Random(seed)
    np.random.seed(seed)

    if palette_type == "silver":
        palette = [
            (235,235,235),(245,245,245),(220,220,220),(255,255,255),(210,210,210),  # bright silver
            (200,200,200),(190,190,190),(215,215,215),(230,230,230),(205,205,205),  # mid silver
            (175,175,175),(160,160,160),(145,145,145),(170,170,170),(155,155,155),  # dark silver
            (240,240,240),(250,250,250),(180,180,180),(165,165,165),(150,150,150),  # range ends
        ]
        bg = (200, 200, 200)
    else:  # teal_green
        palette = [
            (  0,151,178),(  0,130,155),(  0,170,200),(  0,115,140),(  0,105,130),
            ( 20,160,185),( 40,175,195),( 10,140,165),( 30,155,180),(  5,120,148),
            (138,194,  0),(120,175,  0),(155,210,  0),(105,158,  0),( 90,145,  0),
            (160,215, 20),(145,200, 10),(170,220, 30),(130,185,  5),(115,168,  0),
        ]
        bg = (0, 145, 172)

    img = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(img)
    cols_n, rows_n = 12, 8
    cw, rh = width / cols_n, height / rows_n
    def jpt(c, r):
        x = c * cw + rng.uniform(-cw * 0.4, cw * 0.4)
        y = r * rh + rng.uniform(-rh * 0.4, rh * 0.4)
        return (max(0, min(width,  x)),
                max(0, min(height, y)))
    grid = [[jpt(c, r) for c in range(cols_n + 1)] for r in range(rows_n + 1)]
    for r in range(rows_n):
        for c in range(cols_n):
            tl = grid[r  ][c  ]; tr = grid[r  ][c+1]
            bl = grid[r+1][c  ]; br = grid[r+1][c+1]
            cx = (tl[0]+tr[0]+bl[0]+br[0]) / 4 / width
            cy = (tl[1]+tr[1]+bl[1]+br[1]) / 4 / height
            t  = cx * 0.6 + cy * 0.4
            for tri in [(tl, tr, br), (tl, br, bl)]:
                base_idx = rng.randint(0,9) if t < 0.5 else rng.randint(10, len(palette)-1)
                colour = tuple(max(0,min(255,v+rng.randint(-10,15))) for v in palette[base_idx])
                draw.polygon(tri, fill=colour, outline=colour)
    return img.filter(ImageFilter.GaussianBlur(radius=1.2))


def load_svg_as_pdf(company: str, border_colour: str) -> fitz.Document:
    filename = COMPANIES.get(company, "Vision_Graphics.svg")
    path     = os.path.join(TEMPLATES_DIR, filename)
    with open(path) as f: svg = f.read()
    # For lowpoly patterns, render with teal so we can detect border pixels later
    is_lowpoly = border_colour in ("__lowpoly__", "__lowpoly_silver__")
    render_colour = TEAL_ORIGINAL_RGB if is_lowpoly else border_colour
    svg = svg.replace(TEAL_ORIGINAL, hex_to_rgb_string(render_colour))
    svg = svg.replace(TEAL_ORIGINAL_RGB, hex_to_rgb_string(render_colour))
    vb    = re.search(r'viewBox="0 0 (\d+) (\d+)"', svg)
    vb_w  = float(vb.group(1)) if vb else TARGET_W
    vb_scale = vb_w / TARGET_W
    svg_exp  = _expand_uses(svg, vb_scale)
    svg_doc  = fitz.open("svg", svg_exp.encode())
    svg_page = svg_doc[0]
    zoom = TARGET_W / svg_page.rect.width
    mat  = fitz.Matrix(zoom, zoom)
    pix  = svg_page.get_pixmap(matrix=mat, alpha=False)
    svg_doc.close()
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    y_card_in_render = int(105 * zoom)
    y_card_in_target = 45
    y_crop_start = y_card_in_render - y_card_in_target + DESIGN_SHIFT_UP
    # Crop the card region onto a white page. The crop window can run past the
    # bottom of the rendered SVG (y_crop_start + TARGET_H > render height); PIL
    # fills any out-of-bounds area with black, which put a black strip on every
    # PDF and made the live-preview auto-crop include the whole page.
    src = img.crop((0, y_crop_start, int(TARGET_W),
                    min(y_crop_start + int(TARGET_H), img.height)))
    img = Image.new("RGB", (int(TARGET_W), int(TARGET_H)), (255, 255, 255))
    img.paste(src, (0, 0))

    # Paint low-poly pattern over the teal border pixels
    if is_lowpoly:
        arr = np.array(img)
        # Teal mask: detect border pixels (strict threshold + slight erosion to trim edges)
        teal_mask = (arr[:,:,0]<50) & (arr[:,:,1]>140) & (arr[:,:,2]>152)
        # Erode 1px using pure numpy (no scipy needed)
        teal_mask = (np.roll(teal_mask,  1, 0) & np.roll(teal_mask, -1, 0) &
                     np.roll(teal_mask,  1, 1) & np.roll(teal_mask, -1, 1) & teal_mask)
        # Generate pattern the size of the card bounding box
        rows = np.where(teal_mask.any(axis=1))[0]
        cols = np.where(teal_mask.any(axis=0))[0]
        if len(rows) and len(cols):
            cx0,cy0,cx1,cy1 = cols.min(),rows.min(),cols.max()+1,rows.max()+1
            pat = _make_lowpoly_border_pattern(cx1-cx0, cy1-cy0,
                      palette_type="silver" if border_colour == "__lowpoly_silver__" else "teal_green")
            pat_arr = np.array(pat)
            # Paint pattern only where teal pixels are (preserving white/black/photo areas)
            region_mask = teal_mask[cy0:cy1, cx0:cx1]
            region = arr[cy0:cy1, cx0:cx1].copy()
            region[region_mask] = pat_arr[region_mask]
            arr[cy0:cy1, cx0:cx1] = region
        img = Image.fromarray(arr)

    # Embed as JPEG (quality 95) rather than PNG — the background has no
    # transparency (alpha=False), and JPEG cuts the per-badge PDF from ~10MB
    # to ~0.1MB, which matters enormously for bulk exports (98 badges: ~11MB
    # vs ~1.1GB). The photo circle is inserted separately as a PNG afterwards.
    buf = io.BytesIO(); img.save(buf, format="JPEG", quality=95)
    doc  = fitz.open(); page = doc.new_page(width=TARGET_W, height=TARGET_H)
    page.insert_image(fitz.Rect(0, 0, TARGET_W, TARGET_H), stream=buf.getvalue())
    return doc


# ── Background removal ────────────────────────────────────────────────────────


def _remove_bg_via_api(photo_bytes: bytes) -> bytes:
    """
    Remove background using the remove.bg API.
    Returns PNG bytes with transparent background.
    Get a free key at https://www.remove.bg/api (50 free calls/month).
    """
    import urllib.request
    import urllib.error

    key = REMOVEBG_API_KEY or _load_removebg_key()
    if not key:
        raise RuntimeError(
            "No remove.bg API key found. "
            "Get a free key at https://www.remove.bg/api then add it to a "
            "file called '.env' next to app.py with the line:\n"
            "REMOVEBG_API_KEY=your_key_here"
        )

    # Build multipart/form-data request (stdlib only, no extra dependencies)
    boundary = "----BadgeGeneratorBoundary"
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="size"\r\n\r\n'
        f"auto\r\n"
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="image_file"; filename="photo.jpg"\r\n'
        f"Content-Type: image/jpeg\r\n\r\n"
    ).encode() + photo_bytes + f"\r\n--{boundary}--\r\n".encode()

    req = urllib.request.Request(
        "https://api.remove.bg/v1.0/removebg",
        data=body,
        headers={
            "X-Api-Key": key,
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
        method="POST"
    )

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.read()  # PNG bytes with transparent background
    except urllib.error.HTTPError as e:
        error_body = e.read().decode("utf-8", errors="replace")
        if e.code == 403:
            raise RuntimeError(
                "remove.bg API key is invalid. "
                "Check the key in your .env file or re-enter it in the app."
            )
        elif e.code == 402:
            raise RuntimeError(
                "remove.bg free credits exhausted (50/month). "
                "Check usage at https://www.remove.bg/api"
            )
        raise RuntimeError(f"remove.bg API error ({e.code}): {error_body[:200]}")
    except Exception as e:
        raise RuntimeError(f"remove.bg request failed: {e}")


def remove_background(photo_bytes: bytes, bg_hex: str) -> bytes:
    """
    Remove photo background and composite onto a solid colour.
    Uses remove.bg API (requires API key in .env file).
    Returns JPEG bytes.
    """
    validate_hex_colour(bg_hex)

    # Remove background via API — returns PNG with alpha channel
    removed_png = _remove_bg_via_api(photo_bytes)

    # Composite transparent subject onto a radial gradient background
    return _composite_with_gradient(removed_png, bg_hex)


# ── Photo / barcode helpers ───────────────────────────────────────────────────

def _apply_exif_orientation(img: Image.Image) -> Image.Image:
    """Rotate/flip an image to match its EXIF orientation tag, then strip the tag.
    Uses PIL's official ImageOps.exif_transpose, which correctly handles all 8
    orientations including the flipped ones. Must be called BEFORE any convert(),
    since convert() strips the EXIF data the correction relies on."""
    try:
        transposed = ImageOps.exif_transpose(img)
        return transposed if transposed is not None else img
    except Exception:
        return img  # no EXIF or not a JPEG — return as-is


def make_circle_photo(photo_bytes: bytes, bg_colour: Optional[str] = None,
                      diameter_px: int = 600,
                      rotate_for_badge: bool = False) -> bytes:
    if bg_colour:
        photo_bytes = remove_background(photo_bytes, bg_colour)
    try:
        img = Image.open(io.BytesIO(photo_bytes))
        fmt = img.format  # e.g. 'JPEG', 'PNG', None for unrecognised
        img.verify()      # raises for corrupt files
        # Re-open (verify() leaves the image unusable) and apply EXIF orientation
        # BEFORE convert() — convert("RGBA") strips EXIF, so correcting afterwards
        # was a no-op and left sideways phone photos (orientation 6/8) uncorrected.
        img = Image.open(io.BytesIO(photo_bytes))
        img = _apply_exif_orientation(img)
        img = img.convert("RGBA")
    except Exception as photo_err:
        # Check if PIL recognised the format at all
        try:
            fmt_check = Image.open(io.BytesIO(photo_bytes)).format
        except Exception:
            fmt_check = None
        if fmt_check is None:
            raise ValueError(
                "Photo format not recognised. Please use a JPG or PNG file. "
                "RAW (.CR2, .NEF, .ARW), HEIC, and other camera formats are not "
                "supported — export the photo as JPG first."
            )
        raise ValueError(
            f"Photo file appears to be corrupted or incomplete ({type(photo_err).__name__}). "
            "Please try a different photo."
        )
    w, h = img.size; side = min(w,h)
    img = img.crop(((w-side)//2,(h-side)//2,(w+side)//2,(h+side)//2))
    img = img.resize((diameter_px,diameter_px),Image.LANCZOS)
    stroke = 14  # fixed stroke thickness matching original design
    out = Image.new("RGBA",(diameter_px,diameter_px),(0,0,0,0))
    pm  = Image.new("L",(diameter_px,diameter_px),0)
    ImageDraw.Draw(pm).ellipse((stroke,stroke,diameter_px-stroke,diameter_px-stroke),fill=255)
    out.paste(img,mask=pm); half=stroke//2
    ImageDraw.Draw(out).ellipse((half,half,diameter_px-half,diameter_px-half),
                                 outline=(0,0,0,255),width=stroke)
    if rotate_for_badge:
        # Pre-rotate 90° CW into the badge PDF's landscape coordinate space so the
        # photo appears upright when the badge is held portrait (same as the barcode).
        out = out.rotate(270, expand=True)
    buf = io.BytesIO(); out.save(buf,format="PNG"); return buf.getvalue()


def make_barcode(employee_id: str) -> bytes:
    buf = io.BytesIO()
    barcode.get_barcode_class("code128")(employee_id,writer=ImageWriter()).write(
        buf,options={"module_height":8.0,"module_width":0.4,"font_size":5,
                     "text_distance":2.5,"quiet_zone":2,"write_text":True})
    buf.seek(0)
    img = Image.open(buf).convert("RGBA")
    img = img.rotate(270,expand=True)
    out = io.BytesIO(); img.save(out,format="PNG"); return out.getvalue()


def fill_card(page: fitz.Page, card_cy: float,
              name: str, emp_id: str,
              circle_png: bytes, barcode_png: bytes) -> None:
    r = PHOTO_R
    page.insert_image(fitz.Rect(PHOTO_CX-r,card_cy-r,PHOTO_CX+r,card_cy+r),
                      stream=circle_png,keep_proportion=True)
    fs = name_font_size(name)
    tl = fitz.get_text_length(name,fontname="hebo",fontsize=fs)
    page.insert_text(fitz.Point(NAME_X,card_cy-tl/2),name,
                     fontname="hebo",fontsize=fs,color=BLACK,rotate=270)
    tll = fitz.get_text_length("ID NO: ",fontname="hebo",fontsize=ID_FS)
    tli = fitz.get_text_length(emp_id,fontname="helv",fontsize=ID_FS)
    ys  = card_cy-(tll+tli)/2
    page.insert_text(fitz.Point(ID_X,ys),"ID NO: ",
                     fontname="hebo",fontsize=ID_FS,color=BLACK,rotate=270)
    page.insert_text(fitz.Point(ID_X,ys+tll),emp_id,
                     fontname="helv",fontsize=ID_FS,color=BLACK,rotate=270)
    page.insert_image(fitz.Rect(BC_X0,card_cy-BC_HALF_LEN,BC_X1,card_cy+BC_HALF_LEN),
                      stream=barcode_png,keep_proportion=False)


def generate_badge_pdf(name: str, emp_id: str, photo_bytes: bytes,
                       company: str = "Northwind", tenure: int = 0,
                       bg_colour: Optional[str] = None,
                       rotate_for_badge: bool = False) -> bytes:
    """
    Generate a two-up badge PDF.
    PyMuPDF (fitz) is not thread-safe for document operations across threads,
    so this runs synchronously in the calling thread. Flask's threaded=True
    means each HTTP request already runs in its own thread — that's fine.
    """
    border_colour = tenure_to_colour(tenure)
    doc           = load_svg_as_pdf(company, border_colour)
    page          = doc[0]
    circle_png    = make_circle_photo(photo_bytes, bg_colour=bg_colour, rotate_for_badge=rotate_for_badge)
    barcode_png   = make_barcode(emp_id)
    fill_card(page, CARD1_WHITE_CY, name, emp_id, circle_png, barcode_png)
    # Single-card layout: only one card per page (CARD2 omitted)
    buf = io.BytesIO(); doc.save(buf); doc.close()
    buf.seek(0); return buf.getvalue()


# ── Routes ────────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/companies")
def companies():
    return jsonify(list(COMPANIES.keys()))


# Endpoint the UI polls to check background removal status
@app.route("/rembg_status")
def rembg_status():
    """Return background removal availability status."""
    key = REMOVEBG_API_KEY or _load_removebg_key()
    if key:
        return jsonify({"status": "ready", "message": ""})
    return jsonify({"status": "no_key", "message": "remove.bg API key not configured"})


@app.route("/generate/single", methods=["POST"])
def generate_single():
    name      = request.form.get("name","").strip()
    emp_id    = _normalise_id(request.form.get("employee_id","").split(".")[0])
    company   = request.form.get("company","Northwind").strip()
    try:
        tenure = int(request.form.get("tenure","0") or "0")
    except ValueError:
        tenure = 0
    bg_colour = request.form.get("bg_colour","").strip() or None
    photo     = request.files.get("photo")
    if not name or not emp_id or not photo:
        return jsonify({"error": "Name, employee ID, and photo are all required."}), 400
    try:
        pdf_bytes = generate_badge_pdf(name,emp_id,photo.read(),company,tenure,bg_colour)
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    return send_file(io.BytesIO(pdf_bytes), mimetype="application/pdf",
                     as_attachment=True,
                     download_name=f"{emp_id}_{name.replace(' ','_')}.pdf")


def _placeholder_photo_bytes(diameter_px: int = 600) -> bytes:
    """A neutral grey circle with a simple person silhouette, used in the live
    preview before the user has uploaded a photo."""
    from PIL import ImageDraw
    img = Image.new("RGB", (diameter_px, diameter_px), (224, 226, 229))
    d   = ImageDraw.Draw(img)
    cx  = diameter_px / 2
    # head
    hr  = diameter_px * 0.16
    hy  = diameter_px * 0.38
    d.ellipse((cx-hr, hy-hr, cx+hr, hy+hr), fill=(176, 180, 186))
    # shoulders
    sw  = diameter_px * 0.30
    sy  = diameter_px * 0.62
    d.ellipse((cx-sw, sy, cx+sw, sy + diameter_px*0.55), fill=(176, 180, 186))
    buf = io.BytesIO(); img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


@app.route("/preview", methods=["POST"])
def preview():
    """Render a single badge to a PNG for the live preview panel. Mirrors
    generate_single but: returns an image, rotates to portrait (upright as worn),
    and tolerates a missing photo (shows a placeholder silhouette)."""
    name      = request.form.get("name","").strip() or "Full Name"
    emp_id    = _normalise_id(request.form.get("employee_id","").split(".")[0]) or "EMP000"
    company   = request.form.get("company","Northwind").strip()
    try:
        tenure = int(request.form.get("tenure","0") or "0")
    except ValueError:
        tenure = 0
    bg_colour = request.form.get("bg_colour","").strip() or None
    photo     = request.files.get("photo")
    try:
        if photo is not None:
            photo_bytes = photo.read()
            # The preview never calls the remove.bg API (slow / may be unconfigured).
            # If the photo has an alpha channel and a bg colour is given, composite
            # the gradient directly (the "already cut out / add background" path).
            # Otherwise use the photo as-is — WASM-removed photos arrive already
            # composited from the client.
            try:
                _chk = Image.open(io.BytesIO(photo_bytes))
                _has_alpha = _chk.mode in ("RGBA", "LA") or (
                    _chk.mode == "P" and "transparency" in _chk.info)
            except Exception:
                _has_alpha = False
            if _has_alpha and bg_colour:
                photo_bytes = _composite_with_gradient(photo_bytes, bg_colour)
        else:
            # No photo yet — use a neutral placeholder
            photo_bytes = _placeholder_photo_bytes()
        pdf_bytes = generate_badge_pdf(name, emp_id, photo_bytes, company, tenure,
                                       None, rotate_for_badge=True)
        # Render the PDF page to a PNG, then rotate 90° CW so it shows upright
        doc = fitz.open("pdf", pdf_bytes)
        pix = doc[0].get_pixmap(matrix=fitz.Matrix(0.9, 0.9), alpha=False)
        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        doc.close()
        img = img.rotate(90, expand=True)  # landscape render -> upright portrait
        # Auto-crop the white page margin so the badge fills the preview frame
        arr = np.asarray(img)
        non_white = np.any(arr < 245, axis=2)
        ys, xs = np.where(non_white)
        if len(xs) and len(ys):
            pad = 12
            x0 = max(0, xs.min()-pad); x1 = min(arr.shape[1], xs.max()+pad)
            y0 = max(0, ys.min()-pad); y1 = min(arr.shape[0], ys.max()+pad)
            img = img.crop((x0, y0, x1, y1))
        buf = io.BytesIO(); img.save(buf, format="PNG"); buf.seek(0)
        return send_file(buf, mimetype="image/png")
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/export/photo", methods=["POST"])
def export_photo():
    """
    Process a photo through background removal (same pipeline as badge generation)
    and return a square 400×400 JPEG suitable for org chart / web display.
    """
    name      = request.form.get("name","").strip()
    emp_id    = _normalise_id(request.form.get("employee_id","").split(".")[0])
    bg_colour = request.form.get("bg_colour","").strip() or None
    photo     = request.files.get("photo")
    if not photo:
        return jsonify({"error": "Photo is required."}), 400
    try:
        photo_bytes = photo.read()
        # Apply background removal if requested (same path as badge generation)
        if bg_colour:
            photo_bytes = remove_background(photo_bytes, bg_colour)
        # Open image — if it still has an alpha channel (e.g. precut PNG with
        # zoomed-out framing leaving transparent edges), composite onto the
        # gradient background rather than flattening to white.
        _img_check = Image.open(io.BytesIO(photo_bytes))
        has_alpha = _img_check.mode in ("RGBA", "LA") or (
            _img_check.mode == "P" and "transparency" in _img_check.info)
        if has_alpha:
            composite_hex = bg_colour or "#7BA1C6"
            photo_bytes   = _composite_with_gradient(photo_bytes, composite_hex)
        # Apply EXIF orientation BEFORE convert() — convert() strips the EXIF tag.
        img = Image.open(io.BytesIO(photo_bytes))
        img = _apply_exif_orientation(img)
        img = img.convert("RGB")
        w, h = img.size
        side = min(w, h)
        img  = img.crop(((w-side)//2, (h-side)//2, (w+side)//2, (h+side)//2))
        img  = img.resize((400, 400), Image.LANCZOS)
        buf  = io.BytesIO()
        img.save(buf, format="JPEG", quality=90)
        buf.seek(0)
        safe_name = (photo.filename.rsplit('.', 1)[0] if photo.filename else 'photo')
        filename  = safe_name + '.jpg'
        return send_file(buf, mimetype="image/jpeg",
                         as_attachment=True, download_name=filename)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# FIX 5: Bulk generation with SSE progress stream
@app.route("/generate/bulk", methods=["POST"])
def generate_bulk():
    csv_file  = request.files.get("csv_file")
    photos    = request.files.getlist("photos")
    company   = request.form.get("company","Northwind").strip()
    bg_colour = request.form.get("bg_colour","").strip() or None
    bg_precut = request.form.get("bg_precut","").strip() == "1"
    if not csv_file or not photos:
        return jsonify({"error": "A CSV file and at least one photo are required."}), 400

    photo_map = {os.path.splitext(f.filename)[0].lower().replace(" ","_"): f.read()
                 for f in photos}
    rows   = list(csv.DictReader(io.StringIO(csv_file.read().decode("utf-8-sig"))))
    errors = []
    count  = 0
    zip_buf = io.BytesIO()

    with zipfile.ZipFile(zip_buf,"w",zipfile.ZIP_DEFLATED) as zf:
        for row in rows:
            preferred = (row.get("Employee Preferred Name") or "").strip()
            first     = preferred if preferred else (row.get("Employee First Name") or row.get("Employee First") or "").strip()
            last      = (row.get("Employee Last Name") or row.get("Employee Last") or "").strip()
            built     = (first + " " + last).strip() if first else ""
            name      = built if built else (row.get("Employee Name") or row.get("name") or "").strip()
            emp_id    = _normalise_id(row.get("Employee Number") or row.get("employee_id") or "")
            raw_t     = (row.get("Years of Service") or row.get("tenure") or "0").strip()
            try:
                tenure = int(float(raw_t)) if raw_t else 0
            except (ValueError, AttributeError):
                tenure = 0
            if not name or not emp_id: continue
            photo_bytes = next(
                (photo_map[k] for k in [emp_id.lower(),
                                        emp_id.lower().lstrip("emp"),
                                        name.lower().replace(" ","_"),
                                        name.lower().replace(" ","")]
                 if k in photo_map), None)
            if not photo_bytes:
                errors.append(f"{name} ({emp_id}): no matching photo found"); continue
            try:
                effective_photo = photo_bytes
                effective_bg    = bg_colour
                if bg_precut and bg_colour:
                    effective_photo = _composite_with_gradient(photo_bytes, bg_colour)
                    effective_bg    = None
                pdf_bytes = generate_badge_pdf(name,emp_id,effective_photo,company,tenure,effective_bg,rotate_for_badge=True)
                zf.writestr(f"{emp_id}_{name.replace(' ','_')}.pdf", pdf_bytes)
                count += 1
            except Exception as e:
                errors.append(f"{name} ({emp_id}): {str(e)}")

    if count == 0:
        return jsonify({"error":"No badges generated. " + "; ".join(errors)}), 400

    zip_buf.seek(0)
    result = send_file(zip_buf,mimetype="application/zip",
                       as_attachment=True,download_name="badges.zip")
    if errors:
        result.headers["X-Badge-Warnings"] = json.dumps(errors)
    return result


# FIX 5: SSE endpoint for bulk progress
@app.route("/generate/bulk_progress", methods=["POST"])
def generate_bulk_progress():
    """
    Server-Sent Events endpoint — streams progress as badges are generated.
    The client receives JSON lines: {done, total, name, errors:[]}
    """
    csv_file  = request.files.get("csv_file")
    photos    = request.files.getlist("photos")
    company   = request.form.get("company","Northwind").strip()
    bg_colour = request.form.get("bg_colour","").strip() or None
    bg_precut = request.form.get("bg_precut","").strip() == "1"
    if not csv_file or not photos:
        return jsonify({"error": "Missing files"}), 400

    photo_map = {os.path.splitext(f.filename)[0].lower().replace(" ","_"): f.read()
                 for f in photos}
    def _row_name(r):
        """Build display name using preferred first name (or legal first) + last.
        Falls back to the pre-built Employee Name field if first name is missing."""
        preferred = (r.get("Employee Preferred Name") or "").strip()
        first     = preferred if preferred else (r.get("Employee First Name") or r.get("Employee First") or "").strip()
        last      = (r.get("Employee Last Name") or r.get("Employee Last") or "").strip()
        built     = (first + " " + last).strip() if first else ""
        return built if built else (r.get("Employee Name") or r.get("name") or "").strip()
    def _row_id(r):
        return _normalise_id(r.get("Employee Number") or r.get("employee_id") or "")
    def _row_tenure(r):
        raw = (r.get("Years of Service") or r.get("tenure") or "0").strip()
        try:
            return int(float(raw)) if raw else 0
        except (ValueError, AttributeError):
            return 0
    rows = [r for r in csv.DictReader(io.StringIO(csv_file.read().decode("utf-8-sig")))
            if _row_name(r) and _row_id(r)]
    total  = len(rows)

    zip_buf = io.BytesIO()
    errors  = []

    def generate():
        nonlocal zip_buf
        with zipfile.ZipFile(zip_buf,"w",zipfile.ZIP_DEFLATED) as zf:
            for i, row in enumerate(rows):
                name   = _row_name(row)
                emp_id = _row_id(row)
                tenure = _row_tenure(row)
                photo_bytes = next(
                    (photo_map[k] for k in [emp_id.lower(),
                                            emp_id.lower().lstrip("emp"),
                                            name.lower().replace(" ","_"),
                                            name.lower().replace(" ","")]
                     if k in photo_map), None)
                try:
                    if not photo_bytes:
                        raise ValueError("No matching photo found")
                    effective_photo = photo_bytes
                    effective_bg    = bg_colour
                    if bg_precut and bg_colour:
                        effective_photo = _composite_with_gradient(photo_bytes, bg_colour)
                        effective_bg    = None
                    pdf = generate_badge_pdf(name,emp_id,effective_photo,company,tenure,effective_bg,rotate_for_badge=True)
                    zf.writestr(f"{emp_id}_{name.replace(' ','_')}.pdf", pdf)
                except Exception as e:
                    errors.append(f"{name} ({emp_id}): {e}")

                yield f"data: {json.dumps({'done':i+1,'total':total,'name':name,'errors':errors})}\n\n"

        # Signal completion — client will then fetch the zip
        zip_buf.seek(0)
        with _bulk_zip_cache_lock:
            global _bulk_zip_cache
            _bulk_zip_cache = zip_buf.getvalue()

        yield f"data: {json.dumps({'done':total,'total':total,'complete':True,'errors':errors})}\n\n"

    return Response(stream_with_context(generate()),
                    mimetype="text/event-stream",
                    headers={"Cache-Control":"no-cache","X-Accel-Buffering":"no"})


@app.route("/generate/bulk_download", methods=["POST"])
def generate_bulk_download():
    """Serve the zip that was already built during bulk_progress — no re-generation."""
    global _bulk_zip_cache
    with _bulk_zip_cache_lock:
        cached = _bulk_zip_cache
        _bulk_zip_cache = None   # clear after serving
    if cached is None:
        return jsonify({
            "error": "Download session expired. Please generate the badges again."
        }), 400
    return send_file(io.BytesIO(cached), mimetype="application/zip",
                     as_attachment=True, download_name="badges.zip")


@app.route("/preview_csv", methods=["POST"])
def preview_csv():
    csv_file = request.files.get("csv_file")
    if not csv_file:
        return jsonify({"error":"No file"}), 400
    rows = list(csv.DictReader(io.StringIO(csv_file.read().decode("utf-8-sig"))))
    return jsonify({"rows":rows[:5],"total":len(rows)})


@app.route("/removebg_key_status")
def removebg_key_status():
    """Check if a remove.bg API key is configured."""
    key = REMOVEBG_API_KEY or _load_removebg_key()
    return jsonify({"configured": bool(key)})


@app.route("/removebg_key_save", methods=["POST"])
def removebg_key_save():
    """Save the remove.bg API key to the .env file."""
    global REMOVEBG_API_KEY
    key = (request.json or {}).get("key", "").strip()
    if not key:
        return jsonify({"error": "No key provided"}), 400

    env_path = os.path.join(os.path.dirname(__file__), ".env")
    # Read existing .env lines (if any) and update/add the key
    lines = []
    found = False
    if os.path.exists(env_path):
        with open(env_path) as f:
            for line in f:
                if line.startswith("REMOVEBG_API_KEY="):
                    lines.append(f"REMOVEBG_API_KEY={key}\n")
                    found = True
                else:
                    lines.append(line)
    if not found:
        lines.append(f"REMOVEBG_API_KEY={key}\n")

    with open(env_path, "w") as f:
        f.writelines(lines)

    REMOVEBG_API_KEY = key
    return jsonify({"ok": True})



@app.route("/wasm_bg_removal", methods=["POST"])
def wasm_bg_removal():
    """
    Accept a transparent PNG (background already removed by browser WASM),
    composite it onto a radial gradient background, and return JPEG bytes.
    Called by the client-side MediaPipe background removal flow.
    """
    bg_colour = request.form.get("bg_colour", "#7BA1C6").strip()
    png_file   = request.files.get("image")
    if not png_file:
        return jsonify({"error": "No image provided"}), 400
    try:
        validate_hex_colour(bg_colour)
        png_bytes  = png_file.read()
        jpeg_bytes = _composite_with_gradient(png_bytes, bg_colour)
        return send_file(io.BytesIO(jpeg_bytes), mimetype="image/jpeg")
    except Exception as e:
        return jsonify({"error": str(e)}), 500


def _composite_with_gradient(transparent_png: bytes, bg_hex: str) -> bytes:
    """
    Composite a transparent PNG onto a radial gradient background.
    Shared by both the remove.bg API path and the WASM client-side path.
    """
    subject  = Image.open(io.BytesIO(transparent_png)).convert("RGBA")
    w, h     = subject.size
    h_hex    = bg_hex.lstrip("#")
    r_val, g_val, b_val = int(h_hex[0:2], 16), int(h_hex[2:4], 16), int(h_hex[4:6], 16)
    cx, cy     = w / 2, h / 2
    y_grid, x_grid = np.mgrid[0:h, 0:w]
    dist       = np.sqrt(((x_grid - cx) / max(cx, 1)) ** 2 +
                         ((y_grid - cy) / max(cy, 1)) ** 2)
    dist       = np.clip(dist, 0, 1)
    lighten    = 0.60
    r_arr = (r_val + (255 - r_val) * lighten * (1 - dist)).astype(np.uint8)
    g_arr = (g_val + (255 - g_val) * lighten * (1 - dist)).astype(np.uint8)
    b_arr = (b_val + (255 - b_val) * lighten * (1 - dist)).astype(np.uint8)
    a_arr = np.full((h, w), 255, dtype=np.uint8)
    bg    = Image.fromarray(np.stack([r_arr, g_arr, b_arr, a_arr], axis=2), "RGBA")
    composited = Image.alpha_composite(bg, subject)
    buf = io.BytesIO()
    composited.convert("RGB").save(buf, format="JPEG", quality=95)
    return buf.getvalue()

@app.route("/download_template")
def download_template():
    csv_content = (
        "Employee Name,Employee Number,Years of Service,Employment Status,"
        "Employee Preferred Name,Employee First Name,Employee Last Name\n"
        "Jane Smith,EMP001,3,,Jane,Jane,Smith\n"
        "John Doe,EMP002,7,,,John,Doe\n"
    )
    return send_file(io.BytesIO(csv_content.encode()), mimetype="text/csv",
                     as_attachment=True, download_name="badge_template.csv")





if __name__ == "__main__":
    # On a host, the platform sets $PORT (and we must bind 0.0.0.0). Locally,
    # default to 127.0.0.1:5050. In production the Procfile/render.yaml run this
    # under gunicorn instead of this block.
    hosted = "PORT" in os.environ
    port   = int(os.environ.get("PORT", os.environ.get("BADGE_PORT", 5050)))
    host   = "0.0.0.0" if hosted else "127.0.0.1"
    if not os.path.isdir(TEMPLATES_DIR):
        print("WARNING: templates_svg/ folder not found next to app.py")
    print(f"Badge Generator running at http://localhost:{port}")

    app.run(host=host, port=port, debug=False, threaded=True)
