#!/usr/bin/env python3
"""Clean India set 2: keep only photos that Commons places in India.

Starts from the original set (india2_original_catalog.json). A photo is dropped
only on positive evidence that it is not in India: a camera location outside
India, or Commons categories/title naming another country or foreign city
(with nothing Indian). Aircraft shots and a few sensitive sites are dropped too.
Photos still in the current release are reused; others are fetched again from
Commons. Survivors are renumbered from 5001 and everything is rebuilt.

Usage: filter_india2.py --src DIR_WITH_CURRENT_RELEASE --orig ORIGINAL_CATALOG --out OUT
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.parse
import zipfile

sys.path.insert(0, os.path.dirname(__file__))
import build_photos as bp  # noqa: E402
from build_india2 import STATE_NAMES, START  # noqa: E402

REJECT = re.compile(r"aircraft|airplane|aeroplane|airbus|boeing|airlines|\bATR\b|jallianwala|skeleton|skull|"
                    r"burial|grave|bones?\b|corpse|mummy|human remains|cemetery|food|cuisine|dish(es)?\b|snack|"
                    r"sweets?\b|chaat|golgappa|pani ?puri|\bmeals?\b|\bthali\b|recipe", re.I)
FOREIGN = re.compile(r"\b(england|scotland|wales|ireland|united kingdom|great britain|london|edinburgh|highland|rome|italy|"
                     r"italian|france|paris|louvre|germany|berlin|spain|madrid|portugal|lisbon|netherlands|belgium|austria|"
                     r"switzerland|poland|czech|hungary|greece|turkey|istanbul|egypt|korea|seoul|japan|tokyo|china|"
                     r"beijing|taiwan|thailand|vietnam|cambodia|indonesia|malaysia|singapore|philippines|sri lanka|"
                     r"pakistan|bangladesh|afghanistan|iran|iraq|israel|united states|usa|new york|california|canada|"
                     r"australia|new zealand|russia|brazil|mexico|argentina|south africa|kenya|denmark|sweden|norway|"
                     r"finland|copenhagen|vienna|prague|amsterdam)\b", re.I)
EXTRA_INDIA = ["India", "Indian", "Andaman", "Nicobar", "Pondicherry", "Orissa", "Bombay", "Madras", "Calcutta", "Bangalore"]


def file_title(url: str) -> str:
    return "File:" + urllib.parse.unquote(url.rsplit("/File:", 1)[-1]).replace("_", " ")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--orig", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    cat = json.load(open(a.orig))
    cur = json.load(open(os.path.join(a.src, "catalog2.json")))
    cur_num = {p["s"]: n for n, p in enumerate(cur["photos"], start=START)}
    photos = cat["photos"]
    titles = [file_title(p["s"]) for p in photos]
    info: dict[str, dict] = {}
    for i in range(0, len(titles), 50):
        chunk = titles[i:i + 50]
        params = {"action": "query", "titles": "|".join(chunk), "prop": "categories|coordinates|imageinfo",
                  "cllimit": "max", "colimit": "max", "coprop": "type", "coprimary": "all", "iiprop": "url|size|mime"}
        cont: dict = {}
        while True:
            d = bp.api({**params, **cont})
            for pg in d.get("query", {}).get("pages", []):
                e = info.setdefault(pg.get("title", ""), {"cats": [], "coords": [], "ii": None})
                e["cats"] += [c["title"] for c in pg.get("categories", [])]
                e["coords"] += [(c["lat"], c["lon"]) for c in pg.get("coordinates", [])]
                if pg.get("imageinfo"):
                    e["ii"] = pg["imageinfo"][0]
            if "continue" in d:
                cont = {k: v for k, v in d["continue"].items()}
            else:
                break
        if i % 500 == 0:
            bp.log(f"  checked {i}/{len(titles)}")
    words = sorted(STATE_NAMES | set(EXTRA_INDIA), key=len, reverse=True)
    keep, dropped = [], []
    for n, (p, t) in enumerate(zip(photos, titles), start=START):
        e = info.get(t, {"cats": [], "coords": [], "ii": None})
        pl = cat["places"].get(p["p"], {})
        text = t + " " + " ".join(e["cats"])
        inside = any(6.0 <= la <= 37.5 and 68.0 <= lo <= 97.8 for la, lo in e["coords"])
        outside = bool(e["coords"]) and not inside
        indian = inside or any(w.lower() in text.lower() for w in words)
        why = ""
        if REJECT.search(text + " " + pl.get("n", "")):
            why = "aircraft/sensitive"
        elif outside:
            why = "located outside India"
        elif not indian and FOREIGN.search(text):
            why = "tagged abroad: " + FOREIGN.search(text).group(0)
        if why:
            dropped.append((n, p["t"], t, why))
        else:
            keep.append((n, p, t))
    bp.log(f"keep {len(keep)}, drop {len(dropped)}")
    for d in dropped:
        bp.log(f"  drop {d[0]} {d[1]} :: {d[2][:70]} [{d[3]}]")
    # Reuse files from the current release; fetch the rest from Commons again.
    raw = os.path.join(a.out, "raw")
    os.makedirs(raw, exist_ok=True)
    for f in os.listdir(a.src):
        if f.startswith("pack_") and f.endswith(".zip"):
            with zipfile.ZipFile(os.path.join(a.src, f)) as z:
                z.extractall(raw)
    ph = os.path.join(a.out, "photos")
    os.makedirs(ph, exist_ok=True)
    import concurrent.futures as cf
    need = [(old, p, t) for old, p, t in keep if p["s"] not in cur_num]
    bp.log(f"refetching {len(need)} photos")
    got: dict[str, bytes] = {}

    def work(item):
        _old, p, t = item
        e = info.get(t, {})
        if not e.get("ii"):
            return
        data = bp.fetch(bp.thumb_url({"ii": e["ii"]}), e["ii"]["url"])
        res = bp.process(data) if data else None
        if res:
            got[p["s"]] = res[0]

    with cf.ThreadPoolExecutor(max_workers=6) as ex:
        list(ex.map(work, need))
    new_photos = []
    for old, p, t in keep:
        n = START + len(new_photos)
        dst = os.path.join(ph, f"{n:04d}.webp")
        if p["s"] in cur_num:
            os.replace(os.path.join(raw, f"{cur_num[p['s']]:04d}.webp"), dst)
        elif p["s"] in got:
            with open(dst, "wb") as f:
                f.write(got[p["s"]])
        else:
            continue
        new_photos.append(p)
    used = {p["p"] for p in new_photos}
    cat["photos"] = new_photos
    cat["count"] = len(new_photos)
    cat["places"] = {k: v for k, v in cat["places"].items() if k in used}
    packs = os.path.join(a.out, "packs")
    os.makedirs(packs, exist_ok=True)
    with open(os.path.join(packs, "catalog2.json"), "w") as f:
        json.dump(cat, f, ensure_ascii=False, separators=(",", ":"))
    last = START + len(new_photos) - 1
    for k in range((START - 1) // bp.PACK, (last - 1) // bp.PACK + 1):
        with zipfile.ZipFile(os.path.join(packs, f"pack_{k:03d}.zip"), "w", zipfile.ZIP_STORED) as z:
            for n in range(max(k * bp.PACK + 1, START), min((k + 1) * bp.PACK, last) + 1):
                z.write(os.path.join(ph, f"{n:04d}.webp"), f"{n:04d}.webp")
    with open(os.path.join(a.out, "CREDITS2.md"), "w") as f:
        f.write("# Photo credits — Jigsaw Sort India set 2\n\n")
        f.write("All photos come from Wikimedia Commons under free licences. Each was cropped to 3:4 and "
                "resized for the game; adaptations of CC BY-SA photos are shared under the same licence. "
                "Place facts are from Wikidata (CC0).\n\n")
        f.write("| Photo | Place | Photographer | Licence | Source |\n|---|---|---|---|---|\n")
        for n, p in enumerate(new_photos, start=START):
            f.write(f"| {n} | {p['t']} | {p['a'].replace('|', '/')} | {p['l']} | [Commons]({p['s']}) |\n")
    bp.log(f"wrote {len(new_photos)} photos, {len(cat['places'])} places")


if __name__ == "__main__":
    main()
