#!/usr/bin/env python3
"""Build the public showcase data from the private catalog.

The private catalog (the 3times.watches artifact) holds purchase prices,
suppliers, who bought each watch and internal notes. NONE of that may reach
this public site. This script is the privacy filter: it reads a dump of the
catalog's `watches` collection and writes only a whitelist of public fields to
data/watches.json. Nothing else from the dump is ever written into the site.

Usage (run from the site root):
  python3 scripts/export.py --raw /tmp/watches.jsonl --assets /tmp/assets

  --raw     The catalog's `watches` documents, one JSON object per line, as
            db_list prints them: {"id": ..., "data": {...}, ...}. A JSON array
            of the same objects also works. Keep this file OUTSIDE the site.
  --assets  Folder holding downloaded catalog photos named <asset id>.<ext>.
            Photos already in img/ are not needed again.

It prints a JSON report on stdout:
  missing_photos     asset ids a published watch needs and that are not in
                     img/ or --assets yet (download them, then run again)
  needs_translation  watches whose Spanish text is missing or out of date,
                     with the English text to translate into data/translations.json
  changed            whether data/watches.json or img/ changed
"""
import argparse, hashlib, json, os, re, sys
from datetime import datetime, timezone

SITE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IMG_DIR = os.path.join(SITE, "img")
DATA = os.path.join(SITE, "data", "watches.json")
TRANS = os.path.join(SITE, "data", "translations.json")
ASSET_RE = re.compile(r"^[0-9a-f]{32}$")
MAX_SIDE = 1600

COND_ES = {
    "new": "Nuevo", "unworn": "Sin usar", "mint": "Impecable", "like new": "Como nuevo",
    "excellent": "Excelente", "very good": "Muy bueno", "good": "Bueno",
    "fair": "Aceptable", "used": "Usado", "for parts": "Para piezas",
}


def load_raw(path):
    """Accepts a folder of <doc id>.json files (as ArtifactData "list" saves
    them), a JSON array, or JSON lines of {"id": ..., "data": {...}}."""
    docs = []
    if os.path.isdir(path):
        for name in sorted(os.listdir(path)):
            if not name.endswith(".json"):
                continue
            d = json.load(open(os.path.join(path, name), encoding="utf-8"))
            if isinstance(d, dict):
                if not isinstance(d.get("data"), dict):
                    d = {"data": d}
                d.setdefault("id", d["data"].get("id") or name[:-5])
                docs.append(d)
    else:
        text = open(path, encoding="utf-8").read().strip()
        if text.startswith("["):
            docs = json.loads(text)
        else:
            docs = [json.loads(line) for line in text.splitlines() if line.strip().startswith("{")]
    out = []
    for d in docs:
        if isinstance(d, dict) and isinstance(d.get("data"), dict) and d.get("id"):
            out.append(d)
    return out


def clean(s, limit=1200):
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s[:limit]


def display_name(data):
    brand = clean(data.get("brand"), 60)
    name = clean(data.get("name"), 120) or brand
    if brand and name.lower().startswith(brand.lower()):
        model = name[len(brand):].strip(" -·")
    else:
        model = name if name.lower() != brand.lower() else ""
    if brand and brand.isupper() and len(brand) > 3:
        brand = brand.title()
    return brand, model


def text_hash(summary, highlights):
    return hashlib.sha1(json.dumps([summary, highlights], ensure_ascii=False).encode()).hexdigest()[:12]


def process_photo(src, dst):
    """Copy a catalog photo into img/: fix rotation, trim flat screenshot borders,
    shrink to MAX_SIDE and drop all metadata (EXIF can hold GPS location)."""
    from PIL import Image, ImageOps
    im = Image.open(src)
    im = ImageOps.exif_transpose(im).convert("RGB")
    im = trim_flat_border(im)
    im.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
    tmp = dst + ".tmp"
    im.save(tmp, "JPEG", quality=84, optimize=True, progressive=True)
    os.replace(tmp, dst)


def trim_flat_border(im):
    """Remove a solid-colour frame (e.g. a screenshot's dark margins) when all
    four corners share the same colour. Ordinary photos are left alone."""
    w, h = im.size
    px = im.load()
    corners = [px[2, 2], px[w - 3, 2], px[2, h - 3], px[w - 3, h - 3]]
    ref = corners[0]
    near = lambda c, tol=28: all(abs(a - b) <= tol for a, b in zip(c, ref))
    if not all(near(c) for c in corners):
        return im
    small = im.resize((max(1, w // 4), max(1, h // 4)))
    sw, sh = small.size
    sp = small.load()

    def col_flat(x):
        return sum(near(sp[x, y]) for y in range(sh)) / sh > 0.9

    def row_flat(y):
        return sum(near(sp[x, y]) for x in range(sw)) / sw > 0.9

    l, r, t, b = 0, sw - 1, 0, sh - 1
    while l < r and col_flat(l): l += 1
    while r > l and col_flat(r): r -= 1
    while t < b and row_flat(t): t += 1
    while b > t and row_flat(b): b -= 1
    box = (l * 4 + 2, t * 4 + 2, (r + 1) * 4 - 2, (b + 1) * 4 - 2)
    if box[2] - box[0] < w * 0.4 or box[3] - box[1] < h * 0.4:
        return im
    if box == (2, 2, w - 2, h - 2):
        return im
    return im.crop(box)


def find_asset(folder, aid):
    if not folder or not os.path.isdir(folder):
        return None
    for name in os.listdir(folder):
        if name.split(".")[0] == aid:
            return os.path.join(folder, name)
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", required=True)
    ap.add_argument("--assets", default="")
    args = ap.parse_args()

    raw_abs = os.path.abspath(args.raw)
    if raw_abs.startswith(SITE + os.sep):
        sys.exit("Refusing: the raw catalog dump must live outside the site folder (it holds private data).")

    docs = load_raw(args.raw)
    if not docs:
        sys.exit("No catalog documents found in --raw; nothing written.")

    trans = json.load(open(TRANS, encoding="utf-8")) if os.path.exists(TRANS) else {}
    os.makedirs(IMG_DIR, exist_ok=True)

    watches, missing, needs_tr, used_imgs, img_changed = [], [], [], set(), False
    for d in docs:
        wid, data = str(d["id"]), d["data"]
        status = data.get("status")
        if status in ("in_stock", "listed"):
            state = "available"
        elif status == "sold":
            state = "sold"
        else:
            continue

        photos = []
        for aid in data.get("photos") or []:
            if not isinstance(aid, str) or not ASSET_RE.match(aid):
                continue
            dst = os.path.join(IMG_DIR, aid + ".jpg")
            if not os.path.exists(dst):
                src = find_asset(args.assets, aid)
                if not src:
                    missing.append(aid)
                    continue
                process_photo(src, dst)
                img_changed = True
            used_imgs.add(aid + ".jpg")
            photos.append("img/" + aid + ".jpg")
        if not photos:
            continue  # never show a watch without a photo

        ai = data.get("ai") if isinstance(data.get("ai"), dict) else {}
        summary_en = clean(ai.get("summary"))
        highlights_en = [clean(h, 160) for h in (ai.get("highlights") or []) if clean(h, 160)][:6]
        h = text_hash(summary_en, highlights_en)
        tr = trans.get(wid) or {}
        if tr.get("hash") == h:
            summary_es, highlights_es = clean(tr.get("summary")), [clean(x, 160) for x in tr.get("highlights") or []][:6]
        else:
            summary_es, highlights_es = summary_en, highlights_en
            if summary_en or highlights_en:
                needs_tr.append({"id": wid, "hash": h, "summary": summary_en, "highlights": highlights_en})

        cond_en = clean(data.get("cond"), 40)
        brand, model = display_name(data)
        when = data.get("soldAt") if state == "sold" else data.get("createdAt")
        watches.append({
            "id": wid,
            "state": state,
            "brand": brand,
            "model": model,
            "ref": clean(data.get("ref"), 40),
            "year": clean(data.get("year"), 12),
            "cond": {"en": cond_en, "es": COND_ES.get(cond_en.lower(), cond_en)},
            "summary": {"en": summary_en, "es": summary_es},
            "highlights": {"en": highlights_en, "es": highlights_es},
            "photos": photos,
            "t": when if isinstance(when, (int, float)) else 0,
        })

    watches.sort(key=lambda w: (w["state"] != "available", -w["t"]))

    # drop photos nobody uses any more (watch sold+deleted, or photo removed)
    for name in os.listdir(IMG_DIR):
        if name.endswith(".jpg") and name not in used_imgs and ASSET_RE.match(name[:-4]):
            os.remove(os.path.join(IMG_DIR, name))
            img_changed = True

    old = json.load(open(DATA, encoding="utf-8")) if os.path.exists(DATA) else {}
    data_changed = old.get("watches") != watches
    if data_changed:
        out = {"updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "watches": watches}
        os.makedirs(os.path.dirname(DATA), exist_ok=True)
        with open(DATA + ".tmp", "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        os.replace(DATA + ".tmp", DATA)

    print(json.dumps({
        "published": sum(w["state"] == "available" for w in watches),
        "archived": sum(w["state"] == "sold" for w in watches),
        "missing_photos": sorted(set(missing)),
        "needs_translation": needs_tr,
        "changed": data_changed or img_changed,
    }, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
