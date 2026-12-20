#!/usr/bin/env python3
"""Build the Jigsaw Sort photo library from Wikimedia Commons.

Runs on a GitHub Actions runner (it needs the open internet). It:
  1. searches Commons for featured and quality photos of Indian places
     (tools/photos/places.py) and of nature, wildlife and architecture,
  2. keeps only freely licensed, high-resolution JPEGs (CC0, public domain,
     CC BY, CC BY-SA) and drops people/violence/nudity by title and category,
  3. downloads each at a size big enough for a sharp 1200x1600 crop,
     crops it to 3:4, rejects flat or near-duplicate pictures,
  4. orders them into levels (iconic India first, India every third level
     early on) and writes WebP files, 20-photo packs, a catalog and credits.

Usage: build_photos.py --out OUT [--total 5000] [--test]
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import hashlib
import html
import io
import json
import os
import random
import re
import sys
import threading
import time
import urllib.parse
import zipfile

import requests
from PIL import Image, ImageFilter, ImageOps, ImageStat

sys.path.insert(0, os.path.dirname(__file__))
from places import GROUPS, PLACES  # noqa: E402

API = "https://commons.wikimedia.org/w/api.php"
UA = "PlayVerseJigsawSort/0.2 (https://github.com/GamingZone18/playverse-photos; photo library build) python-requests"
OUT_W, OUT_H = 1200, 1600
PACK = 20
STARTER = 30
FP = "Featured_pictures_on_Wikimedia_Commons"
QI = "Quality_images"
THUMB_STEPS = [1280, 1920, 2560, 3840]

WORLD = [
    "mountain", "lake", "waterfall", "beach", "coast", "valley", "glacier", "canyon", "desert dunes",
    "forest", "autumn", "snow", "sunset", "sunrise", "aurora", "island", "river", "meadow", "volcano",
    "cliff", "cave", "rainbow", "milky way", "lightning",
    "flower", "orchid", "lotus", "tulip", "rose", "sunflower", "cherry blossom", "lavender field",
    "butterfly", "dragonfly", "beetle", "bee",
    "bird", "parrot", "peacock", "kingfisher", "owl", "eagle", "flamingo", "hummingbird", "heron",
    "tiger", "lion", "leopard", "elephant", "giraffe", "zebra", "deer", "fox", "red panda", "bear",
    "horse", "squirrel", "monkey", "frog", "chameleon", "fish", "coral reef", "jellyfish", "sea turtle",
    "castle", "palace", "cathedral", "mosque", "temple", "pagoda", "bridge", "lighthouse", "windmill",
    "skyline", "city night", "old town", "harbour", "canal", "market", "street",
    "train", "sailing ship", "hot air balloon", "fireworks", "stained glass", "dome interior",
    "library interior", "staircase", "tea plantation", "rice terraces", "vineyard", "fruit", "spices",
    "mushroom", "seashell",
]

BLOCK = re.compile(
    r"\b(people|person|portrait|portraits|nude|nudity|naked|erotic|erotica|mithuna|sexual|sex|bikini|"
    r"lingerie|women|woman|men|man|girl|girls|boy|boys|child|children|kids|baby|actor|actress|model|"
    r"models|politician|politicians|celebrit\w*|war|military|soldier\w*|weapon\w*|gun\w*|rifle\w*|"
    r"corpse\w*|dead|death|cadaver|blood|killed|kill|execution|hunting|slaughter\w*|butcher\w*|"
    r"carcass\w*|skull\w*|skeleton\w*|prey|predation|parasite\w*|spider\w*|snake\w*|wound\w*|injur\w*|"
    r"disaster\w*|accident\w*|funeral\w*|cremation\w*|burning ghat|protest\w*|riot\w*|flag\w*|"
    r"logo\w*|poster\w*|map\w*|diagram\w*|text|signage|sign|coat of arms|flag of|currency|banknote\w*|"
    r"coin\w*|stamp\w*|painting\w*|paintings|fresco\w*|mural\w*|manuscript\w*|drawing\w*|"
    r"khajuraho|gommateshwara|bahubali|digambara|sculptures of couples|kama|nuclear|atomic|bomb\w*|explosion\w*|"
    r"missile\w*|tanks?|operation|plaque\w*|inscription\w*|signboard\w*|information board\w*|board|"
    r"food|foods|dish|dishes|cuisine|sweets?|meal|langar|prasad\w*|menu|hand|hands|finger\w*|selfie\w*|"
    r"crowd\w*|devotees?|pilgrims?|tourists?|visitors?|interior of [a-z]+ (toilet|shop)|toilet\w*)\b",
    re.I,
)
HARD = re.compile(r"\b(nude|nudity|naked|erotic\w*|sexual|nuclear|bomb\w*|corpse\w*|dead|blood|war|weapon\w*|execution)\b", re.I)
LICENSE_OK = re.compile(r"^(cc0|public domain|pd\b.*|cc[ -]by(-sa)?[ -]?\d(\.\d)?.*)$", re.I)

session = requests.Session()
session.headers["User-Agent"] = UA
_lock = threading.Lock()
_pause_until = [0.0]


def log(*a):
    print(*a, flush=True)


def api(params: dict, endpoint: str = API) -> dict:
    params = {"format": "json", "formatversion": "2", "maxlag": "5", **params}
    for attempt in range(8):
        try:
            r = session.get(endpoint, params=params, timeout=60)
            if r.status_code == 429 or "maxlag" in r.text[:300]:
                time.sleep(5 * (attempt + 1))
                continue
            r.raise_for_status()
            d = r.json()
            if "error" in d:
                log("  api error", attempt, str(d["error"])[:160])
                time.sleep(4 * (attempt + 1))
                continue
            return d
        except (requests.RequestException, ValueError) as e:
            log("  api retry", attempt, e)
            time.sleep(3 * (attempt + 1))
    return {}


def search(q: str, limit: int) -> list[int]:
    ids: list[int] = []
    offset = 0
    while len(ids) < limit:
        d = api({"action": "query", "list": "search", "srnamespace": "6", "srsearch": q,
                 "srlimit": str(min(500, limit - len(ids))), "sroffset": str(offset), "srinfo": "", "srprop": ""})
        hits = d.get("query", {}).get("search", [])
        ids += [h["pageid"] for h in hits]
        if "continue" not in d or not hits:
            break
        offset = d["continue"]["sroffset"]
    return ids


def info(pageids: list[int]) -> dict[int, dict]:
    out: dict[int, dict] = {}
    for i in range(0, len(pageids), 50):
        chunk = pageids[i:i + 50]
        params = {"action": "query", "pageids": "|".join(map(str, chunk)), "prop": "imageinfo|categories",
                  "iiprop": "url|size|mime|extmetadata",
                  "iiextmetadatafilter": "LicenseShortName|Artist|ObjectName|Credit",
                  "cllimit": "max", "clshow": "!hidden"}
        cont: dict = {}
        while True:
            d = api({**params, **cont})
            for p in d.get("query", {}).get("pages", []):
                e = out.setdefault(p["pageid"], {"title": p.get("title", ""), "cats": []})
                if p.get("imageinfo"):
                    e["ii"] = p["imageinfo"][0]
                e["cats"] += [c["title"] for c in p.get("categories", [])]
            if "continue" in d:
                cont = {k: v for k, v in d["continue"].items()}
            else:
                break
    return out


def strip_html(s: str) -> str:
    s = re.sub(r"<[^>]+>", " ", html.unescape(s or ""))
    return re.sub(r"\s+", " ", s).strip()


def meta(e: dict, key: str) -> str:
    return strip_html(e["ii"].get("extmetadata", {}).get(key, {}).get("value", ""))


def acceptable(e: dict, iconic: bool = False) -> bool:
    ii = e.get("ii")
    if not ii or ii.get("mime") != "image/jpeg":
        return False
    w, h = ii.get("width", 0), ii.get("height", 0)
    if iconic:
        if w * h < 3_500_000 or min(w, h) < 1600:
            return False
    elif w * h < 8_000_000 or min(w, h) < 1800:
        return False
    if max(w, h) / min(w, h) > 2.2:  # panoramas crop badly
        return False
    lic = meta(e, "LicenseShortName")
    if not LICENSE_OK.match(lic) or re.search(r"\b(nc|nd)\b", lic, re.I):
        return False
    text = e["title"] + " " + " ".join(e["cats"]) + " " + meta(e, "ObjectName")
    if (HARD if iconic else BLOCK).search(text.replace("_", " ")):
        return False
    return True


def thumb_url(e: dict) -> str:
    ii = e["ii"]
    w, h = ii["width"], ii["height"]
    # Width needed so a 3:4 crop is at least 1200x1600.
    need = max(OUT_W, int(OUT_H * w / h) + 1) if w / h > 0.75 else OUT_W
    if need >= w:
        return ii["url"]
    step = next((s for s in THUMB_STEPS if s >= need), None)
    if step is None or step >= w:
        return ii["url"]
    url = ii["url"]
    name = url.rsplit("/", 1)[1]
    return url.replace("/wikipedia/commons/", "/wikipedia/commons/thumb/") + f"/{step}px-{name}"


def fetch(url: str, orig: str) -> bytes | None:
    for attempt in range(7):
        wait = _pause_until[0] - time.time()
        if wait > 0:
            time.sleep(wait)
        try:
            r = session.get(url, timeout=120)
            if r.status_code == 429:
                ra = float(r.headers.get("Retry-After", "0") or 0)
                with _lock:
                    _pause_until[0] = max(_pause_until[0], time.time() + max(ra, 10 * (attempt + 1)))
                continue
            if r.status_code in (400, 403, 404) and url != orig:
                url = orig
                continue
            if r.status_code == 404:
                return None
            r.raise_for_status()
            return r.content
        except requests.RequestException as ex:
            log("  dl retry", attempt, url[-60:], ex)
            time.sleep(4 * (attempt + 1))
    return None


def dhash(img: Image.Image) -> int:
    g = img.convert("L").resize((9, 8), Image.BILINEAR)
    px = list(g.getdata())
    bits = 0
    for y in range(8):
        for x in range(8):
            bits = (bits << 1) | (px[y * 9 + x] > px[y * 9 + x + 1])
    return bits


def painted(img: Image.Image) -> Image.Image:
    """Oil-paint look: brush strokes, softened detail, richer colour, inked edges."""
    import cv2
    import numpy as np
    bgr = cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR)
    small = cv2.resize(bgr, (OUT_W // 2, OUT_H // 2), interpolation=cv2.INTER_AREA)
    oil = cv2.resize(cv2.xphoto.oilPainting(small, 5, 1), (OUT_W, OUT_H), interpolation=cv2.INTER_CUBIC)
    out = cv2.edgePreservingFilter(oil, flags=1, sigma_s=40, sigma_r=0.35)
    hsv = cv2.cvtColor(out, cv2.COLOR_BGR2HSV).astype(np.float32)
    hsv[..., 1] = np.clip(hsv[..., 1] * 1.18, 0, 255)
    out = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)
    edges = cv2.dilate(cv2.Canny(cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY), 80, 180), np.ones((2, 2), np.uint8))
    out[edges > 0] = (out[edges > 0] * 0.72).astype(np.uint8)
    return Image.fromarray(cv2.cvtColor(out, cv2.COLOR_BGR2RGB))


STYLE = ["photo"]


def process(data: bytes) -> tuple[bytes, int] | None:
    try:
        img = Image.open(io.BytesIO(data))
        img = ImageOps.exif_transpose(img).convert("RGB")
    except Exception:
        return None
    w, h = img.size
    if w / h > 0.75:
        cw, ch = int(h * 0.75), h
    else:
        cw, ch = w, int(w / 0.75)
    if cw < OUT_W * 0.95 or ch < OUT_H * 0.95:
        return None
    x = (w - cw) // 2
    y = max(0, int((h - ch) * 0.45))
    img = img.crop((x, y, x + cw, y + ch)).resize((OUT_W, OUT_H), Image.LANCZOS)
    img = img.filter(ImageFilter.UnsharpMask(radius=1.2, percent=40, threshold=2))
    if STYLE[0] == "painted":
        img = painted(img)
    # Jigsaw cards need detail: reject pictures where too many cells are flat.
    g = img.convert("L").resize((60, 80))
    flat = 0
    for cy in range(8):
        for cx in range(6):
            st = ImageStat.Stat(g.crop((cx * 10, cy * 10, cx * 10 + 10, cy * 10 + 10)))
            if st.stddev[0] < 7:
                flat += 1
    if flat > 14:
        return None
    mean = ImageStat.Stat(g).mean[0]
    if mean < 35 or mean > 235:
        return None
    buf = io.BytesIO()
    img.save(buf, "WEBP", quality=78, method=6)
    return buf.getvalue(), dhash(img)


def nice_title(e: dict, kw: str = "") -> str:
    t = meta(e, "ObjectName") or e["title"]
    t = re.sub(r"^File:", "", t)
    t = re.sub(r"\.(jpe?g|png|tiff?)$", "", t, flags=re.I)
    t = t.replace("_", " ").split(" -- ")[0]
    t = re.sub(r"\(.*?\)|\[.*?\]", "", t)
    t = re.sub(r"\b(IMG|DSC|DSCN|DD|P\d+|_MG)[_ -]?\d*\b", "", t)
    t = re.sub(r"\b\d{4}[-.]\d{2}[-.]\d{2}\b|\b\d{4,}\b|-\d+\b|\b[A-Z][a-z]{2}\d{2}\b", "", t)
    t = re.sub(r"\b(19|20)\d{2}\b", "", t)
    parts = [x.strip(" -–,.") for x in re.split(r",", t)]
    parts = [x for x in parts if x and not re.fullmatch(r"[\d\s]+", x)]
    t = ", ".join(parts[:2])
    t = re.sub(r"\s+", " ", t).strip(" -–,.")
    latin = sum(c.isascii() or c in "àáâäãåçèéêëìíîïñòóôöõøùúûüýÿæœßðþ" for c in t.lower())
    if not t or latin < len(t) * 0.8:
        t = kw.title() if kw else "Photo"
    if len(t) > 30:
        t = t[:30].rsplit(" ", 1)[0].rstrip(",")
        t = re.sub(r"(\s+(from|of|the|in|at|on|and|with|near|view|to))+$", "", t, flags=re.I)
    return t or "Photo"


WIKI = "https://en.wikipedia.org/w/api.php"
WIKIDATA = "https://www.wikidata.org/w/api.php"


def file_ids(names: list[str]) -> list[int]:
    ids: list[int] = []
    for i in range(0, len(names), 50):
        d = api({"action": "query", "titles": "|".join("File:" + n for n in names[i:i + 50])})
        by_title = {p.get("title"): p.get("pageid") for p in d.get("query", {}).get("pages", []) if not p.get("missing")}
        for n in names[i:i + 50]:
            pid = by_title.get("File:" + n.replace("_", " "))
            if pid:
                ids.append(pid)
    return ids


ICONIC: set[int] = set()
WIKI_OVERRIDE = {"brihadeeswarar": "Brihadisvara Temple, Thanjavur", "mumbai-skyline": "",
                 "diskit": "Diskit Monastery", "birla-kolkata": "Belur Math", "hampi": "Hampi",
                 "leh": "Leh", "kolkata": "Kolkata", "jaisalmer": "Jaisalmer", "udaipur": "Udaipur"}


def gather_india(per_place: int, limit_places: int) -> dict[str, list[int]]:
    out: dict[str, list[int]] = {}
    for pid, name, loc, _typ, alts in PLACES[:limit_places]:
        city = loc.split(",")[0]
        q = name if city.lower() in name.lower() else f"{name} {city}"
        q = WIKI_OVERRIDE.get(pid, q)
        d = {} if q == "" else api({"action": "query", "generator": "search", "gsrsearch": q, "gsrlimit": "1",
                 "prop": "pageprops|pageimages", "piprop": "name", "ppprop": "wikibase_item"}, WIKI)
        pages = d.get("query", {}).get("pages", [])
        lead, qid, wtitle = "", "", ""
        if pages:
            wtitle = pages[0].get("title", "")
            lead = pages[0].get("pageimage", "")
            qid = pages[0].get("pageprops", {}).get("wikibase_item", "")
        names = [lead] if lead else []
        if qid:
            c = api({"action": "wbgetclaims", "entity": qid, "property": "P18"}, WIKIDATA)
            for cl in c.get("claims", {}).get("P18", []):
                v = cl.get("mainsnak", {}).get("datavalue", {}).get("value", "")
                if v and v.replace(" ", "_") not in [x.replace(" ", "_") for x in names]:
                    names.append(v)
        ids = file_ids(names)
        ICONIC.update(ids)
        if qid:
            for flt in (f"incategory:{FP}", f"incategory:{QI}", "filew:>2999"):
                for i in search(f"haswbstatement:P180={qid} {flt} filetype:bitmap", per_place * 4):
                    if i not in ids:
                        ids.append(i)
                if len(ids) >= per_place * 4:
                    break
        if len(ids) < per_place * 2:
            for flt in (f"incategory:{FP}", f"incategory:{QI}"):
                for words in alts:
                    qq = " ".join(f'intitle:"{w}"' for w in words) + f" {flt} filetype:bitmap"
                    for i in search(qq, per_place * 3):
                        if i not in ids:
                            ids.append(i)
        out[pid] = ids
        log(f"india {pid}: wiki='{wtitle}' qid={qid} lead={lead[:40]} iconic={len(names)} candidates={len(ids)}")
    return out


def gather_world(per_kw: int, kws: list[str]) -> dict[str, list[int]]:
    out: dict[str, list[int]] = {}
    for kw in kws:
        ids = search(f'"{kw}" incategory:{FP} filetype:bitmap', per_kw)
        if len(ids) < per_kw:
            ids += [i for i in search(f'"{kw}" incategory:{QI} filetype:bitmap', per_kw * 2) if i not in ids]
        out[kw] = ids[: per_kw * 2]
        log(f"world {kw}: {len(out[kw])} candidates")
    return out


def plan(args) -> dict:
    limit_places = 8 if args.test else len(PLACES)
    kws = WORLD[:6] if args.test else WORLD
    per_place = 3 if args.test else args.per_place
    india_need = per_place * limit_places
    world_need = max(40, args.total - india_need) if not args.test else 36
    per_kw = max(10, int(world_need * 1.9 / len(kws)) + 1)

    india_ids = gather_india(per_place, limit_places)
    world_ids = gather_world(per_kw, kws)

    seen: set[int] = set()
    india_cands: dict[str, list[int]] = {}
    for pid, ids in india_ids.items():
        india_cands[pid] = [i for i in ids if not (i in seen or seen.add(i))]
    world_cands: dict[str, list[int]] = {}
    for kw, ids in world_ids.items():
        world_cands[kw] = [i for i in ids if not (i in seen or seen.add(i))]

    meta_all = info(sorted(seen))
    log(f"metadata for {len(meta_all)} files")

    def ranked(ids: list[int]) -> list[int]:
        good = [i for i in ids if i in meta_all and acceptable(meta_all[i], i in ICONIC)]
        def score(i: int) -> float:
            e = meta_all[i]
            cats = " ".join(e["cats"])
            s = 10.0 if i in ICONIC else 0.0
            s += 3.0 if "Featured pictures" in cats else (1.5 if "Quality images" in cats else 0.0)
            ii = e["ii"]
            s += min(ii["width"] * ii["height"], 40e6) / 20e6
            s += 0.6 if ii["height"] >= ii["width"] * 0.9 else 0.0
            return s
        return sorted(good, key=score, reverse=True)

    india_ranked = {pid: ranked(ids) for pid, ids in india_cands.items()}
    world_ranked = {kw: ranked(ids) for kw, ids in world_cands.items()}
    log("acceptable: india", sum(map(len, india_ranked.values())), "world", sum(map(len, world_ranked.values())))

    jobs: list[list] = []
    for pid, ids in india_ranked.items():
        jobs += [["india", pid, i] for i in ids[: per_place * 2]]
    world_queue: list[list] = []
    depth = max(map(len, world_ranked.values()), default=0)
    for d in range(depth):
        for kw in kws:
            ids = world_ranked.get(kw, [])
            if d < len(ids):
                world_queue.append([kw, ids[d]])
    world_queue = world_queue[: int(world_need * 1.4) + 20]
    jobs += [["world", kw, i] for kw, i in world_queue]
    used = {j[2] for j in jobs}
    log(f"plan: {len(jobs)} files to download")
    return {"total": args.total, "per_place": per_place, "limit_places": limit_places, "base_url": args.base_url,
            "jobs": jobs, "world_queue": world_queue, "india_keys": list(india_ranked.keys()),
            "meta": {str(i): {"title": meta_all[i]["title"], "cats": meta_all[i]["cats"], "ii": meta_all[i]["ii"]} for i in used}}


def fetch_shard(pl: dict, shard: int, shards: int, out: str) -> None:
    meta_all = pl["meta"]
    mine = [j for n, j in enumerate(pl["jobs"]) if n % shards == shard]
    d = os.path.join(out, f"shard_{shard}")
    os.makedirs(d, exist_ok=True)
    hashes: dict[str, int] = {}
    done = [0]
    t0 = time.time()

    def work(job):
        i = str(job[2])
        e = meta_all[i]
        data = fetch(thumb_url(e), e["ii"]["url"])
        res = process(data) if data else None
        with _lock:
            done[0] += 1
            if done[0] % 50 == 0:
                log(f"  shard {shard}: {done[0]}/{len(mine)} in {time.time() - t0:.0f}s, {len(hashes)} kept")
            if res:
                with open(os.path.join(d, f"{i}.webp"), "wb") as f:
                    f.write(res[0])
                hashes[i] = res[1]

    with cf.ThreadPoolExecutor(max_workers=6) as ex:
        list(ex.map(work, mine))
    with open(os.path.join(d, "hashes.json"), "w") as f:
        json.dump(hashes, f)
    log(f"shard {shard}: kept {len(hashes)} of {len(mine)} in {time.time() - t0:.0f}s")


def assemble(pl: dict, out: str) -> None:
    random.seed(7)
    meta_all = {int(k): v for k, v in pl["meta"].items()}
    per_place, limit_places = pl["per_place"], pl["limit_places"]
    jobs = [tuple(j) for j in pl["jobs"]]
    world_queue = [tuple(w) for w in pl["world_queue"]]
    results: dict[int, tuple[str, int]] = {}
    for name in sorted(os.listdir(out)):
        hp = os.path.join(out, name, "hashes.json")
        if name.startswith("shard_") and os.path.exists(hp):
            for k, h in json.load(open(hp)).items():
                results[int(k)] = (os.path.join(out, name, f"{k}.webp"), h)
    log(f"assemble: {len(results)} processed photos")
    os.makedirs(os.path.join(out, "photos"), exist_ok=True)

    hashes: set[int] = set()

    def keep(i: int) -> bool:
        if i not in results:
            return False
        h = results[i][1]
        if h in hashes:
            return False
        hashes.add(h)
        return True

    india_final = {pid: [i for _p, k, i in jobs if _p == "india" and k == pid and keep(i)][:per_place] for pid in pl["india_keys"]}
    india_rr: list[tuple[str, int]] = []
    for d in range(per_place):
        for pid, *_ in PLACES[:limit_places]:
            ids = india_final.get(pid, [])
            if d < len(ids):
                india_rr.append((pid, ids[d]))
    world_final = [(kw, i) for kw, i in world_queue if keep(i)]
    kw_of = {i: kw for kw, i in world_final}
    log(f"final: india {len(india_rr)} world {len(world_final)}")

    total = min(pl["total"], len(india_rr) + len(world_final))
    seq: list[tuple[str, int]] = []
    ii, wi = 0, 0
    early = min(len(india_rr), 200)
    for lv in range(1, total + 1):
        want_india = lv <= 3 or (lv <= 600 and lv % 3 == 0 and ii < early)
        if not want_india and ii < len(india_rr) and lv > 600:
            rest_levels = total - lv + 1
            rest_india = len(india_rr) - ii
            want_india = rest_india > 0 and random.random() < rest_india / rest_levels
        if want_india and ii < len(india_rr):
            seq.append(india_rr[ii]); ii += 1
        elif wi < len(world_final):
            seq.append(("", world_final[wi][1])); wi += 1
        elif ii < len(india_rr):
            seq.append(india_rr[ii]); ii += 1

    photos = []
    for n, (pid, i) in enumerate(seq, start=1):
        e = meta_all[i]
        with open(results[i][0], "rb") as src, open(os.path.join(out, "photos", f"{n:04d}.webp"), "wb") as f:
            f.write(src.read())
        place = next((p for p in PLACES if p[0] == pid), None)
        artist = meta(e, "Artist") or "Unknown"
        if len(artist) > 60:
            artist = artist[:58].rsplit(" ", 1)[0] + "…"
        photos.append({
            "t": place[1] if place else nice_title(e, kw_of.get(i, "")),
            "a": artist,
            "l": meta(e, "LicenseShortName"),
            "s": e["ii"].get("descriptionurl", ""),
            "p": pid,
        })
    places = {p[0]: {"n": p[1], "loc": p[2], "g": GROUPS[p[3]]} for p in PLACES[:limit_places]}
    catalog = {"version": 1, "count": len(photos), "pack": PACK, "starter": min(STARTER, len(photos)),
               "base_url": pl["base_url"], "photos": photos, "places": places}
    with open(os.path.join(out, "catalog.json"), "w") as f:
        json.dump(catalog, f, ensure_ascii=False, separators=(",", ":"))

    packs = os.path.join(out, "packs")
    os.makedirs(packs, exist_ok=True)
    for k in range(0, len(photos), PACK):
        with zipfile.ZipFile(os.path.join(packs, f"pack_{k // PACK:03d}.zip"), "w", zipfile.ZIP_STORED) as z:
            for n in range(k + 1, min(k + PACK, len(photos)) + 1):
                z.write(os.path.join(out, "photos", f"{n:04d}.webp"), f"{n:04d}.webp")
    with zipfile.ZipFile(os.path.join(packs, "starter.zip"), "w", zipfile.ZIP_STORED) as z:
        for n in range(1, catalog["starter"] + 1):
            z.write(os.path.join(out, "photos", f"{n:04d}.webp"), f"{n:04d}.webp")
        z.write(os.path.join(out, "catalog.json"), "catalog.json")
    os.replace(os.path.join(out, "catalog.json"), os.path.join(packs, "catalog.json"))

    with open(os.path.join(out, "CREDITS.md"), "w") as f:
        f.write("# Photo credits — Jigsaw Sort: Puzzle Solitaire Fun\n\n")
        f.write("All photos come from Wikimedia Commons under free licences. Each was cropped to 3:4 and "
                "resized for the game; adaptations of CC BY-SA photos are shared under the same licence.\n\n")
        f.write("| Level | Picture | Photographer | Licence | Source |\n|---|---|---|---|---|\n")
        for n, p in enumerate(photos, start=1):
            f.write(f"| {n} | {p['t']} | {p['a'].replace('|', '/')} | {p['l']} | [Commons]({p['s']}) |\n")
    log(f"wrote {len(photos)} photos, {len(os.listdir(packs))} pack files")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--stage", choices=["all", "plan", "fetch", "assemble"], default="all")
    ap.add_argument("--shard", type=int, default=0)
    ap.add_argument("--shards", type=int, default=1)
    ap.add_argument("--total", type=int, default=5000)
    ap.add_argument("--per-place", type=int, default=5)
    ap.add_argument("--base-url", default="https://github.com/GamingZone18/playverse-photos/releases/download/v1/")
    ap.add_argument("--test", action="store_true")
    args = ap.parse_args()
    out = args.out
    os.makedirs(out, exist_ok=True)
    plan_path = os.path.join(out, "plan.json")
    if args.stage in ("all", "plan"):
        pl = plan(args)
        with open(plan_path, "w") as f:
            json.dump(pl, f)
    if args.stage in ("all", "fetch"):
        pl = json.load(open(plan_path))
        sp = os.path.join(out, "style.txt")
        STYLE[0] = (open(sp).read().strip() if os.path.exists(sp) else "photo") or "photo"
        log(f"style: {STYLE[0]}")
        fetch_shard(pl, args.shard, args.shards, out)
    if args.stage in ("all", "assemble"):
        pl = json.load(open(plan_path))
        assemble(pl, out)


if __name__ == "__main__":
    main()
