#!/usr/bin/env python3
"""Second India photo set for Jigsaw Sort: about 2,000 more Indian photos.

Finds well-known Indian places on Wikidata (temples, forts, palaces, tombs,
stepwells, monasteries, churches, mosques, waterfalls, lakes, hill stations,
national parks, beaches, cities...), ranked by how many Wikipedias cover them.
Each place gets a name, "City, State" line, quiz group and a short fact built
from Wikidata (CC0). Photos come from the place's Wikidata image and Commons
featured/quality photos that depict it, through the same licence, safety and
quality filters as the first library (build_photos.py).

Photos are numbered from 5001 so the first library never changes; packs are
pack_250.zip onward. Output: catalog2.json, packs, CREDITS2.md.

Usage: build_india2.py --out OUT --stage plan|fetch|assemble [--target 2000] [--test]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import zipfile

sys.path.insert(0, os.path.dirname(__file__))
import build_photos as bp  # noqa: E402
from places import PLACES  # noqa: E402

SPARQL = "https://query.wikidata.org/sparql"
START = 5001
INDIA = "Q668"

STATE_NAMES = {
    "Jammu and Kashmir", "Ladakh", "Chandigarh", "Punjab", "Himachal Pradesh", "Uttarakhand", "Rajasthan",
    "Haryana", "Delhi", "Uttar Pradesh", "Bihar", "Sikkim", "Arunachal Pradesh", "Gujarat", "Madhya Pradesh",
    "Chhattisgarh", "Jharkhand", "West Bengal", "Meghalaya", "Assam", "Nagaland", "Maharashtra", "Telangana",
    "Odisha", "Tripura", "Mizoram", "Manipur", "Goa", "Karnataka", "Andhra Pradesh", "Kerala", "Tamil Nadu",
    "Puducherry", "Andaman and Nicobar", "Lakshadweep", "Dadra and Nagar Haveli and Daman and Diu",
}
STATE_FIX = {"Andaman and Nicobar Islands": "Andaman and Nicobar", "National Capital Territory of Delhi": "Delhi",
             "NCT of Delhi": "Delhi", "Orissa": "Odisha", "Pondicherry": "Puducherry", "Uttaranchal": "Uttarakhand"}

# Class label (English) -> quiz group. First match wins; unmatched classes are skipped.
CLASS_GROUPS = [
    (r"gurdwara|church|cathedral|basilica|mosque|masjid|dargah|synagogue|chapel|monastery|gompa|vihara|stupa|"
     r"pagoda|dharamshala|shrine|ashram|math\b", "shrine"),
    (r"temple|mandir|kovil|devasthan", "temple"),
    (r"fort|fortress|citadel|castle|palace|haveli|mahal|royal residence", "royal"),
    (r"waterfall|lake|reservoir|beach|national park|wildlife sanctuary|tiger reserve|biosphere|hill station|"
     r"mountain|peak|hill\b|valley|glacier|mountain pass|island|river island|backwater|lagoon|wetland|"
     r"botanical garden|garden|forest|desert|cave\b|caves\b|gorge|canyon|bay\b|cape\b|delta", "nature"),
    (r"tomb|mausoleum|cenotaph|chhatri|memorial|monument|stepwell|step well|baori|vav\b|tower|minaret|gate|"
     r"archaeological site|ruins|heritage|rock-cut|rock cut|cave temple|observatory|ghat|bridge|clock tower|"
     r"museum|lighthouse|dam\b|step-well|carving|pillar|obelisk|arch\b|amphitheatre|square|statue", "heritage"),
    (r"^city$|big city|metropolis|million city|largest city|capital city|state capital|megacity|"
     r"^town$|municipal corporation|city in india|hill town|temple town", "city"),
]
SKIP_CLASS = re.compile(r"village|district|tehsil|taluk|mandal|block|constituency|airport|station|university|"
                        r"college|school|hospital|company|business|stadium|cricket|hotel|shopping|mall|"
                        r"road|highway|railway|metro|bus|port|seaport|office|ministry|court|prison|cemetery|"
                        r"embassy|neighbourhood|neighborhood|suburb|locality|ward|census town|human settlement|"
                        r"administrative|country|state of india|union territory|division|region|zone|"
                        r"sports|club|organization|party|power station|plant|factory|mine\b|oil", re.I)
# Places that make poor or unsuitable puzzle photos.
SKIP_NAME = re.compile(r"cremation|burning|ghat of death|slaughter|prison|jail|cellular|massacre|"
                       r"war memorial|battle|bomb|nuclear|atomic|reactor", re.I)

MAX_CITIES = 120


def log(*a):
    print(*a, flush=True)


def sparql(q: str) -> list[dict]:
    for attempt in range(6):
        try:
            r = bp.session.get(SPARQL, params={"query": q, "format": "json"}, timeout=300,
                               headers={"Accept": "application/sparql-results+json"})
            if r.status_code in (429, 500, 502, 503, 504):
                log("  sparql retry", attempt, r.status_code)
                time.sleep(20 * (attempt + 1))
                continue
            r.raise_for_status()
            return r.json()["results"]["bindings"]
        except Exception as e:  # noqa: BLE001
            log("  sparql retry", attempt, str(e)[:200])
            time.sleep(20 * (attempt + 1))
    return []


def v(b: dict, k: str) -> str:
    return b.get(k, {}).get("value", "")


def qid(uri: str) -> str:
    return uri.rsplit("/", 1)[-1]


def discover(min_sl: int) -> list[dict]:
    """Indian items with a photo and coordinates, with their classes."""
    q = f"""
SELECT ?item ?label ?desc ?sl ?img ?clsLabel ?inc WHERE {{
  ?item wdt:P17 wd:{INDIA}; wdt:P18 ?img; wdt:P625 ?c; wikibase:sitelinks ?sl.
  FILTER(?sl >= {min_sl})
  ?item rdfs:label ?label. FILTER(LANG(?label) = "en")
  OPTIONAL {{ ?item schema:description ?desc. FILTER(LANG(?desc) = "en") }}
  OPTIONAL {{ ?item wdt:P571 ?inc. }}
  ?item wdt:P31 ?cls. ?cls rdfs:label ?clsLabel. FILTER(LANG(?clsLabel) = "en")
}}"""
    rows = sparql(q)
    log(f"sparql: {len(rows)} rows")
    items: dict[str, dict] = {}
    for b in rows:
        k = qid(v(b, "item"))
        it = items.setdefault(k, {"qid": k, "label": v(b, "label"), "desc": v(b, "desc"), "sl": int(v(b, "sl") or 0),
                                  "img": urlfile(v(b, "img")), "classes": [], "inc": ""})
        c = v(b, "clsLabel")
        if c and c not in it["classes"]:
            it["classes"].append(c)
        inc = v(b, "inc")
        if inc and not it["inc"]:
            it["inc"] = inc
    return sorted(items.values(), key=lambda x: -x["sl"])


def urlfile(u: str) -> str:
    import urllib.parse
    return urllib.parse.unquote(u.rsplit("/", 1)[-1]).replace("_", " ") if u else ""


HARD_SKIP = re.compile(r"universit|college|school|institute|hospital|company|airport|railway station|"
                       r"metro station|stadium|hotel|mall|office|court|prison|jail|embassy|ministry|power station|"
                       r"factory|cinema|theatre company|business|bank\b", re.I)


def group_of(classes: list[str]) -> str:
    cl = [c.lower() for c in classes]
    if any(HARD_SKIP.search(c) for c in cl):
        return ""
    if any(SKIP_CLASS.search(c) for c in cl) and not any(re.search(p, c) for p, g in CLASS_GROUPS[:5] for c in cl):
        return ""
    for pat, g in CLASS_GROUPS:
        for c in cl:
            if re.search(pat, c):
                return g
    return ""


def entities(ids: list[str], props: str = "claims|labels") -> dict:
    out: dict = {}
    for i in range(0, len(ids), 50):
        d = bp.api({"action": "wbgetentities", "ids": "|".join(ids[i:i + 50]), "props": props, "languages": "en"},
                   bp.WIKIDATA)
        out.update(d.get("entities", {}))
    return out


def p131(e: dict) -> list[str]:
    return [c["mainsnak"]["datavalue"]["value"]["id"] for c in e.get("claims", {}).get("P131", [])
            if c.get("mainsnak", {}).get("datavalue")]


def label(e: dict) -> str:
    return e.get("labels", {}).get("en", {}).get("value", "")


def locate(items: list[dict]) -> None:
    """Fill each item's 'city' (first 'located in' place) and 'state' with SPARQL."""
    states = " ".join('"%s"@en' % n for n in sorted(STATE_NAMES | set(STATE_FIX)))
    parent: dict[str, list[str]] = {}
    state: dict[str, str] = {}
    ids = [it["qid"] for it in items]
    for i in range(0, len(ids), 150):
        vals = " ".join("wd:" + q for q in ids[i:i + 150])
        for b in sparql(f"""SELECT ?item ?pl WHERE {{ VALUES ?item {{ {vals} }}
  ?item wdt:P131 ?p. ?p rdfs:label ?pl. FILTER(LANG(?pl) = "en") }}"""):
            parent.setdefault(qid(v(b, "item")), []).append(v(b, "pl"))
        for b in sparql(f"""SELECT ?item ?al WHERE {{ VALUES ?item {{ {vals} }} VALUES ?al {{ {states} }}
  ?item wdt:P131* ?a. ?a rdfs:label ?al. }}"""):
            state.setdefault(qid(v(b, "item")), fix_state(v(b, "al")))
        log(f"  located {min(i + 150, len(ids))}/{len(ids)}")
    for it in items:
        st = state.get(it["qid"], "")
        city = ""
        for n in parent.get(it["qid"], []):
            if fix_state(n) in STATE_NAMES or re.search(r"ward|zone|division|circle|constituency", n, re.I):
                continue
            city = re.sub(r"\s+(district|tehsil|taluk|taluka|subdivision|block|mandal|city district)$", "", n, flags=re.I)
            break
        if city.lower() == it["label"].lower():
            city = ""
        it["state"], it["city"] = st, city
    for it in items[:8]:
        log(f"  e.g. {it['label']}: {it['city']}, {it['state']}  [{', '.join(it['classes'][:3])}] -> {it.get('group')}")


def fix_state(s: str) -> str:
    return STATE_FIX.get(s, s)


def make_fact(it: dict) -> str:
    d = (it.get("desc") or "").strip()
    d = re.sub(r",\s*India$", "", d).strip()
    if d:
        d = d[0].upper() + d[1:]
        if not d.endswith("."):
            d += "."
    m = re.match(r"^[+-]?(\d{3,4})-", it.get("inc", "") or "")
    if m and 300 <= int(m.group(1)) <= 2015 and it.get("group") != "city":
        y = int(m.group(1))
        d += f" It dates from {y}." if y >= 1500 else f" It dates from around {y}."
    if not d:
        d = f"A well-known place in {it['state']}." if it.get("state") else "A well-known place in India."
    return d


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:48]


def existing_qids(test: bool) -> set[str]:
    """Wikidata items of the 174 places already in the game (same lookup as set 1)."""
    out: set[str] = set()
    for pid, name, loc, _typ, _alts in PLACES[: 20 if test else len(PLACES)]:
        city = loc.split(",")[0]
        q = bp.WIKI_OVERRIDE.get(pid, name if city.lower() in name.lower() else f"{name} {city}")
        if not q:
            continue
        d = bp.api({"action": "query", "generator": "search", "gsrsearch": q, "gsrlimit": "2",
                    "prop": "pageprops", "ppprop": "wikibase_item"}, bp.WIKI)
        for pg in d.get("query", {}).get("pages", []):
            k = pg.get("pageprops", {}).get("wikibase_item", "")
            if k:
                out.add(k)
    return out


def plan(args) -> dict:
    target = 60 if args.test else args.target
    per_place = 3
    existing_names = {p[1].lower() for p in PLACES}
    old_files: set[str] = set()
    if os.path.exists(args.catalog1):
        c1 = json.load(open(args.catalog1))
        for p in c1.get("photos", []):
            old_files.add(urlfile(p.get("s", "")).replace("File:", ""))
        existing_names |= {pl["n"].lower() for pl in c1.get("places", {}).values()}
    log(f"existing: {len(existing_names)} places, {len(old_files)} files")

    old_qids = existing_qids(args.test)
    log(f"existing place items: {len(old_qids)}")
    items = [it for it in discover(args.min_sitelinks) if it["qid"] not in old_qids]
    log(f"discovered {len(items)} Indian items with photos")
    want = 25 if args.test else int(target * 0.95)
    pools: dict[str, list[dict]] = {}
    seen_labels = set(existing_names)
    for it in items:
        g = group_of(it["classes"])
        lab = it["label"].strip()
        if not g or not lab or SKIP_NAME.search(lab + " " + it["desc"]) or lab.lower() in seen_labels:
            continue
        if re.search(r"[^\x00-\x7f\u2013\u2019]", lab) or len(lab) > 40 or re.match(r"^Q\d+$", lab):
            continue
        seen_labels.add(lab.lower())
        it["group"] = g
        pools.setdefault(g, []).append(it)
    log("pools: " + ", ".join(f"{g} {len(p)}" for g, p in pools.items()))
    pools["city"] = pools.get("city", [])[:MAX_CITIES]
    # Share of each kind of place, so cities don't crowd out temples, forts and nature.
    weight = {"temple": 5, "royal": 3, "heritage": 4, "shrine": 3, "nature": 4, "city": 2}
    chosen: list[dict] = []
    idx = {g: 0 for g in pools}
    while len(chosen) < want and any(idx[g] < len(pools[g]) for g in pools):
        for g in sorted(pools, key=lambda x: -weight.get(x, 1)):
            for _ in range(weight.get(g, 1)):
                if idx[g] < len(pools[g]) and len(chosen) < want:
                    chosen.append(pools[g][idx[g]])
                    idx[g] += 1
    cities = sum(1 for it in chosen if it["group"] == "city")
    log(f"chosen {len(chosen)} places ({cities} cities)")
    locate(chosen)
    chosen = [it for it in chosen if it["state"]]
    log(f"with a state: {len(chosen)}")

    cands: dict[str, list[int]] = {}
    for n, it in enumerate(chosen):
        names = [it["img"]] if it["img"] else []
        ids = bp.file_ids(names)
        bp.ICONIC.update(ids)
        it["lead_ids"] = ids[:]
        # Only curated photos: the place's own Wikidata image, then Commons featured
        # and quality-rated photos that depict it or carry its name.
        core = re.split(r",|\(", it["label"])[0].strip()
        queries = [f"haswbstatement:P180={it['qid']} incategory:{bp.FP} filetype:bitmap",
                   f"haswbstatement:P180={it['qid']} incategory:{bp.QI} filetype:bitmap"]
        if len(core) >= 6:
            queries += [f'intitle:"{core}" incategory:{bp.FP} filetype:bitmap',
                        f'intitle:"{core}" incategory:{bp.QI} filetype:bitmap']
        for qq in queries:
            for i in bp.search(qq, per_place * 2):
                if i not in ids:
                    ids.append(i)
            if len(ids) >= per_place * 3:
                break
        cands[it["qid"]] = ids
        if n % 50 == 0:
            log(f"  candidates {n}/{len(chosen)}: {it['label']} -> {len(ids)}")

    allids = sorted({i for ids in cands.values() for i in ids})
    meta_all = bp.info(allids)
    log(f"metadata for {len(meta_all)} files")

    def ok(i: int) -> bool:
        e = meta_all.get(i)
        if not e or e["title"].replace("File:", "") in old_files:
            return False
        return bp.acceptable(e, i in bp.ICONIC)

    def score(i: int) -> float:
        e = meta_all[i]
        cats = " ".join(e["cats"])
        s = 10.0 if i in bp.ICONIC else 0.0
        s += 3.0 if "Featured pictures" in cats else (1.5 if "Quality images" in cats else 0.0)
        s += min(e["ii"]["width"] * e["ii"]["height"], 40e6) / 20e6
        s += 0.6 if e["ii"]["height"] >= e["ii"]["width"] * 0.9 else 0.0
        return s

    jobs, seen = [], set()
    for it in chosen:
        good = sorted([i for i in cands[it["qid"]] if ok(i) and i not in seen], key=score, reverse=True)[: per_place + 2]
        seen.update(good)
        jobs += [["india2", it["qid"], i] for i in good]
    log(f"plan: {len(jobs)} files to download")
    used = {j[2] for j in jobs}
    places = {it["qid"]: {"name": it["label"], "city": it["city"], "state": it["state"], "group": it["group"],
                          "fact": make_fact(it), "sl": it["sl"], "lead": it["lead_ids"], "classes": it["classes"][:4]}
              for it in chosen}
    return {"target": target, "per_place": per_place, "base_url": args.base_url, "jobs": jobs,
            "order": [it["qid"] for it in chosen], "places": places,
            "meta": {str(i): {"title": meta_all[i]["title"], "cats": meta_all[i]["cats"], "ii": meta_all[i]["ii"]}
                     for i in used}}


def assemble(pl: dict, out: str) -> None:
    results: dict[int, tuple[str, int]] = {}
    for name in sorted(os.listdir(out)):
        hp = os.path.join(out, name, "hashes.json")
        if name.startswith("shard_") and os.path.exists(hp):
            for k, h in json.load(open(hp)).items():
                results[int(k)] = (os.path.join(out, name, f"{k}.webp"), h)
    log(f"assemble: {len(results)} processed photos")
    hashes: set[int] = set()
    by_place: dict[str, list[int]] = {}
    for _t, q, i in pl["jobs"]:
        if i in results and results[i][1] not in hashes and len(by_place.get(q, [])) < pl["per_place"]:
            hashes.add(results[i][1])
            by_place.setdefault(q, []).append(i)
    # Round-robin: every place's best photo first (most famous places first), then second photos...
    seq: list[tuple[str, int]] = []
    for d in range(pl["per_place"]):
        for q in pl["order"]:
            ids = by_place.get(q, [])
            if d < len(ids):
                seq.append((q, ids[d]))
    seq = seq[: pl["target"]]
    log(f"final: {len(seq)} photos from {len(by_place)} places")
    os.makedirs(os.path.join(out, "photos"), exist_ok=True)
    meta_all = {int(k): e for k, e in pl["meta"].items()}
    photos, used_places = [], {}
    for n, (q, i) in enumerate(seq, start=START):
        e = meta_all[i]
        with open(results[i][0], "rb") as src, open(os.path.join(out, "photos", f"{n:04d}.webp"), "wb") as f:
            f.write(src.read())
        p = pl["places"][q]
        pid = "w-" + q.lower()
        used_places[pid] = p
        artist = bp.meta(e, "Artist") or "Unknown"
        if len(artist) > 60:
            artist = artist[:58].rsplit(" ", 1)[0] + "…"
        row = {"t": p["name"], "a": artist, "l": bp.meta(e, "LicenseShortName"),
               "s": e["ii"].get("descriptionurl", ""), "p": pid}
        if i in p["lead"] and p["sl"] >= 20:
            row["q"] = 1  # the place's own Wikidata photo of a famous place: fair for the quiz
        photos.append(row)
    places = {}
    for pid, p in used_places.items():
        loc = f"{p['city']}, {p['state']}" if p["city"] and p["city"] != p["state"] else p["state"]
        places[pid] = {"n": p["name"], "loc": loc, "g": p["group"], "f": p["fact"]}
    catalog = {"version": 2, "first": START, "count": len(photos), "pack": bp.PACK, "base_url": pl["base_url"],
               "photos": photos, "places": places}
    packs = os.path.join(out, "packs")
    os.makedirs(packs, exist_ok=True)
    with open(os.path.join(packs, "catalog2.json"), "w") as f:
        json.dump(catalog, f, ensure_ascii=False, separators=(",", ":"))
    last = START + len(photos) - 1
    first_pack = (START - 1) // bp.PACK
    for k in range(first_pack, (last - 1) // bp.PACK + 1):
        with zipfile.ZipFile(os.path.join(packs, f"pack_{k:03d}.zip"), "w", zipfile.ZIP_STORED) as z:
            for n in range(max(k * bp.PACK + 1, START), min((k + 1) * bp.PACK, last) + 1):
                z.write(os.path.join(out, "photos", f"{n:04d}.webp"), f"{n:04d}.webp")
    with open(os.path.join(out, "CREDITS2.md"), "w") as f:
        f.write("# Photo credits — Jigsaw Sort India set 2\n\n")
        f.write("All photos come from Wikimedia Commons under free licences. Each was cropped to 3:4 and "
                "resized for the game; adaptations of CC BY-SA photos are shared under the same licence. "
                "Place facts are from Wikidata (CC0).\n\n")
        f.write("| Photo | Place | Photographer | Licence | Source |\n|---|---|---|---|---|\n")
        for n, p in enumerate(photos, start=START):
            f.write(f"| {n} | {p['t']} | {p['a'].replace('|', '/')} | {p['l']} | [Commons]({p['s']}) |\n")
    groups = {}
    for p in places.values():
        groups[p["g"]] = groups.get(p["g"], 0) + 1
    log(f"wrote {len(photos)} photos, {len(places)} places {groups}, quiz {sum(1 for p in photos if p.get('q'))}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--stage", choices=["plan", "fetch", "assemble"], required=True)
    ap.add_argument("--shard", type=int, default=0)
    ap.add_argument("--shards", type=int, default=1)
    ap.add_argument("--target", type=int, default=2000)
    ap.add_argument("--min-sitelinks", type=int, default=4)
    ap.add_argument("--catalog1", default="catalog.json")
    ap.add_argument("--base-url", default="https://github.com/GamingZone18/playverse-photos/releases/download/india2/")
    ap.add_argument("--test", action="store_true")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    plan_path = os.path.join(args.out, "plan.json")
    if args.stage == "plan":
        with open(plan_path, "w") as f:
            json.dump(plan(args), f)
    elif args.stage == "fetch":
        pl = json.load(open(plan_path))
        bp.fetch_shard(pl, args.shard, args.shards, args.out)
    else:
        assemble(json.load(open(plan_path)), args.out)


if __name__ == "__main__":
    main()
