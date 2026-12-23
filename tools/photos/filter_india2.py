#!/usr/bin/env python3
"""Clean India set 2: keep only photos that Commons places in India.

A photo stays if its Commons categories (hidden ones included) or title mention
India, an Indian state or the place's city, or its camera location is inside
India. Aircraft shots and a few sensitive sites are dropped. Survivors are
renumbered from 5001 and the packs, catalog, credits and contact sheet rebuilt.

Usage: filter_india2.py --src DIR_WITH_RELEASE_FILES --out OUT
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

REJECT = re.compile(r"aircraft|airplane|aeroplane|airbus|boeing|airlines|\bATR\b|jallianwala", re.I)
EXTRA_INDIA = ["India", "Indian", "Andaman", "Nicobar", "Pondicherry", "Orissa", "Bombay", "Madras", "Calcutta", "Bangalore"]


def file_title(url: str) -> str:
    return "File:" + urllib.parse.unquote(url.rsplit("/File:", 1)[-1]).replace("_", " ")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    cat = json.load(open(os.path.join(a.src, "catalog2.json")))
    photos = cat["photos"]
    titles = [file_title(p["s"]) for p in photos]
    info: dict[str, dict] = {}
    for i in range(0, len(titles), 50):
        chunk = titles[i:i + 50]
        params = {"action": "query", "titles": "|".join(chunk), "prop": "categories|coordinates",
                  "cllimit": "max", "colimit": "max", "coprop": "type", "coprimary": "all"}
        cont: dict = {}
        while True:
            d = bp.api({**params, **cont})
            for pg in d.get("query", {}).get("pages", []):
                e = info.setdefault(pg.get("title", ""), {"cats": [], "coords": []})
                e["cats"] += [c["title"] for c in pg.get("categories", [])]
                e["coords"] += [(c["lat"], c["lon"]) for c in pg.get("coordinates", [])]
            if "continue" in d:
                cont = {k: v for k, v in d["continue"].items()}
            else:
                break
        if i % 500 == 0:
            bp.log(f"  checked {i}/{len(titles)}")
    words = sorted(STATE_NAMES | set(EXTRA_INDIA), key=len, reverse=True)
    keep, dropped = [], []
    for n, (p, t) in enumerate(zip(photos, titles), start=START):
        e = info.get(t, {"cats": [], "coords": []})
        pl = cat["places"].get(p["p"], {})
        city = pl.get("loc", "").split(",")[0].strip()
        text = t + " " + " ".join(e["cats"]) + " " + pl.get("n", "")
        geo = any(6.0 <= la <= 37.5 and 68.0 <= lo <= 97.8 for la, lo in e["coords"])
        india = any(w.lower() in text.lower() for w in words) or (len(city) > 3 and city.lower() in (t + " ".join(e["cats"])).lower())
        if REJECT.search(text) or not (geo or india):
            dropped.append((n, p["t"], t))
        else:
            keep.append((n, p))
    bp.log(f"keep {len(keep)}, drop {len(dropped)}")
    for d in dropped[:80]:
        bp.log(f"  drop {d[0]} {d[1]} :: {d[2][:80]}")
    # Unpack the old packs, renumber, rebuild.
    raw = os.path.join(a.out, "raw")
    os.makedirs(raw, exist_ok=True)
    for f in os.listdir(a.src):
        if f.startswith("pack_") and f.endswith(".zip"):
            with zipfile.ZipFile(os.path.join(a.src, f)) as z:
                z.extractall(raw)
    ph = os.path.join(a.out, "photos")
    os.makedirs(ph, exist_ok=True)
    new_photos = []
    for k, (old, p) in enumerate(keep):
        n = START + k
        os.replace(os.path.join(raw, f"{old:04d}.webp"), os.path.join(ph, f"{n:04d}.webp"))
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
