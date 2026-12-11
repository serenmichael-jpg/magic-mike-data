#!/usr/bin/env python3
"""Costruisce il database carte e prezzi di Magic Mike.

Fonti:
  - Scryfall bulk "all_cards" (filtrato a inglese e italiano) e "rulings"
  - MTGJSON AllPrintings.sqlite (per abbinare uuid MTGJSON -> Scryfall id)
    e AllPricesToday.json (Cardmarket EUR, TCGplayer USD)

Uscita: out/cards.sqlite (+ .gz) e out/version.json
"""
import datetime as dt
import gzip
import json
import lzma
import os
import shutil
import sqlite3
import sys
import unicodedata
import urllib.request

import ijson

UA = {"User-Agent": "MagicMikeDataBuilder/1.0", "Accept": "application/json"}
WORK = os.environ.get("WORK_DIR", "work")
OUT = os.environ.get("OUT_DIR", "out")
LANGS = {"en", "it", "ja", "ru", "pt", "zhs", "zht"}  # codici Scryfall
SCHEMA_VERSION = 1
KEEP = ",".join(f"'{l}'" for l in sorted(LANGS))


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def download(url, dest):
    if os.path.exists(dest):
        log("già presente", dest)
        return dest
    log("scarico", url)
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req) as r, open(dest + ".part", "wb") as f:
        shutil.copyfileobj(r, f, 1 << 20)
    os.replace(dest + ".part", dest)
    return dest


def norm(s):
    if not s:
        return ""
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return s.lower().replace("’", "'")


def bulk_urls():
    req = urllib.request.Request("https://api.scryfall.com/bulk-data", headers=UA)
    data = json.load(urllib.request.urlopen(req))
    out = {}
    for d in data["data"]:
        # Dal 2026 Scryfall pubblica i bulk come JSON Lines compressi (jsonl_download_uri).
        uri = d.get("jsonl_download_uri") or d.get("download_uri")
        if uri:
            out[d["type"]] = (uri, d.get("updated_at", ""))
    missing = {"all_cards", "rulings"} - out.keys()
    if missing:
        raise SystemExit(f"Bulk Scryfall mancanti: {missing}")
    return out


SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE sets (
  code TEXT PRIMARY KEY, name TEXT NOT NULL, set_type TEXT, released_at TEXT,
  card_count INTEGER, parent_code TEXT, icon_svg_uri TEXT, digital INTEGER
);
CREATE TABLE cards (
  id TEXT PRIMARY KEY,          -- scryfall id
  oracle_id TEXT,
  lang TEXT NOT NULL,
  name TEXT NOT NULL,           -- nome inglese
  printed_name TEXT,            -- nome stampato (italiano per lang=it)
  name_norm TEXT NOT NULL,      -- minuscolo senza accenti, per la ricerca
  printed_name_norm TEXT,
  set_code TEXT NOT NULL,
  collector_number TEXT NOT NULL,
  rarity TEXT,
  layout TEXT,
  mana_cost TEXT,
  cmc REAL,
  type_line TEXT,
  printed_type_line TEXT,
  oracle_text TEXT,
  printed_text TEXT,
  power TEXT, toughness TEXT, loyalty TEXT, defense TEXT,
  colors TEXT,                  -- es. "WU"
  color_identity TEXT,
  produced_mana TEXT,
  keywords TEXT,                -- JSON array
  legalities TEXT,              -- JSON object
  faces TEXT,                   -- JSON array (carte a più facce) o NULL
  has_back_image INTEGER NOT NULL DEFAULT 0,
  image_status TEXT,
  artist TEXT,
  released_at TEXT,
  finishes TEXT,                -- "nonfoil,foil,etched"
  promo INTEGER, reprint INTEGER, full_art INTEGER, reserved INTEGER,
  border_color TEXT, frame TEXT, frame_effects TEXT,
  edhrec_rank INTEGER,
  -- prezzi
  eur REAL, eur_foil REAL,               -- Cardmarket TREND (MTGJSON), riserva Scryfall
  usd REAL, usd_foil REAL, usd_etched REAL, -- TCGplayer MARKET (MTGJSON), riserva Scryfall
  tix REAL,
  cardmarket_id INTEGER, tcgplayer_id INTEGER
);
CREATE TABLE rulings (oracle_id TEXT NOT NULL, published_at TEXT, source TEXT, comment TEXT NOT NULL);
"""

INDEXES = """
CREATE INDEX cards_name_norm ON cards(name_norm);
CREATE INDEX cards_printed_name_norm ON cards(printed_name_norm);
CREATE INDEX cards_oracle ON cards(oracle_id);
CREATE INDEX cards_set ON cards(set_code, collector_number);
CREATE INDEX rulings_oracle ON rulings(oracle_id);
"""


def colors(lst):
    return "".join(c for c in "WUBRG" if lst and c in lst) if lst is not None else None


def num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def iter_bulk(path):
    """Legge un bulk Scryfall: JSON Lines (anche .gz) oppure un array JSON."""
    opener = gzip.open if path.endswith(".gz") else open
    if ".jsonl" in path:
        with opener(path, "rt", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    yield json.loads(line)
    else:
        with opener(path, "rb") as f:
            yield from ijson.items(f, "item", use_float=True)


def bulk_file(url, name):
    ext = ".jsonl.gz" if url.endswith(".jsonl.gz") else ".jsonl" if url.endswith(".jsonl") else ".json"
    return os.path.join(WORK, name + ext)


def build_cards(db, path):
    n = 0
    gc = {}
    if True:
        for c in iter_bulk(path):
            if c.get("digital"):
                continue
            if c.get("game_changer") and c.get("oracle_id"):
                gc[c["oracle_id"]] = c["name"]
            # Le stampe in altre lingue servono solo a completare i precon stampati solo in quella lingua
            # (Secret Lair giapponesi, Duel Deck giapponesi, Jumpstart phyrexiano...):
            # le teniamo ora e build_precons toglie quelle che nessun mazzo usa.
            faces = c.get("card_faces")
            first = faces[0] if faces else {}
            image_uris = c.get("image_uris") or {}
            has_back = bool(faces and not image_uris and len(faces) > 1 and faces[1].get("image_uris"))
            prices = c.get("prices") or {}
            face_json = None
            if faces:
                face_json = json.dumps([
                    {k: fc.get(k) for k in ("name", "printed_name", "mana_cost", "type_line", "printed_type_line",
                                            "oracle_text", "printed_text", "power", "toughness", "loyalty",
                                            "defense", "artist", "flavor_text") if fc.get(k) is not None}
                    for fc in faces], ensure_ascii=False)
            name = c["name"]
            printed = (c.get("printed_name") or first.get("printed_name")) if c["lang"] != "en" else None
            if c["lang"] != "en" and faces and not c.get("printed_name"):
                pn = [fc.get("printed_name") for fc in faces if fc.get("printed_name")]
                printed = " // ".join(pn) if pn else None
            db.execute(
                "INSERT OR REPLACE INTO cards VALUES (" + ",".join(["?"] * 48) + ")",
                (
                    c["id"], c.get("oracle_id") or first.get("oracle_id"), c["lang"], name, printed,
                    norm(name), norm(printed) if printed else None,
                    c["set"], c["collector_number"], c.get("rarity"), c.get("layout"),
                    c.get("mana_cost", first.get("mana_cost")), c.get("cmc"),
                    c.get("type_line", first.get("type_line")),
                    c.get("printed_type_line"),
                    c.get("oracle_text"), c.get("printed_text"),
                    c.get("power"), c.get("toughness"), c.get("loyalty"), c.get("defense"),
                    colors(c.get("colors", first.get("colors"))), colors(c.get("color_identity")),
                    colors(c.get("produced_mana")),
                    json.dumps(c.get("keywords") or []), json.dumps(c.get("legalities") or {}),
                    face_json, 1 if has_back else 0, c.get("image_status"),
                    c.get("artist"), c.get("released_at"), ",".join(c.get("finishes") or []),
                    int(bool(c.get("promo"))), int(bool(c.get("reprint"))), int(bool(c.get("full_art"))),
                    int(bool(c.get("reserved"))), c.get("border_color"), c.get("frame"),
                    ",".join(c.get("frame_effects") or []), c.get("edhrec_rank"),
                    num(prices.get("eur")), num(prices.get("eur_foil")),
                    num(prices.get("usd")), num(prices.get("usd_foil")), num(prices.get("usd_etched")),
                    num(prices.get("tix")),
                    c.get("cardmarket_id"), c.get("tcgplayer_id"),
                ),
            )
            n += 1
            if n % 50000 == 0:
                log("carte:", n)
    log("carte totali:", n)
    # Game Changer ufficiali per i bracket Commander (flag di Scryfall, sempre aggiornato).
    db.execute("CREATE TABLE game_changers (oracle_id TEXT PRIMARY KEY, name TEXT NOT NULL)")
    db.executemany("INSERT INTO game_changers VALUES (?,?)", gc.items())
    log("game changer:", len(gc))


def build_sets(db):
    req = urllib.request.Request("https://api.scryfall.com/sets", headers=UA)
    data = json.load(urllib.request.urlopen(req))
    for s in data["data"]:
        db.execute("INSERT OR REPLACE INTO sets VALUES (?,?,?,?,?,?,?,?)",
                   (s["code"], s["name"], s.get("set_type"), s.get("released_at"), s.get("card_count"),
                    s.get("parent_set_code"), s.get("icon_svg_uri"), int(bool(s.get("digital")))))


def build_rulings(db, path):
    if True:
        for r in iter_bulk(path):
            db.execute("INSERT INTO rulings VALUES (?,?,?,?)",
                       (r["oracle_id"], r.get("published_at"), r.get("source"), r["comment"]))


def latest(d):
    """MTGJSON: {"2026-12-08": 1.23} -> 1.23"""
    if not d:
        return None
    return d[max(d)]


def apply_mtgjson_prices(db, printings_sqlite, prices_json):
    log("abbino uuid MTGJSON -> Scryfall")
    src = sqlite3.connect(printings_sqlite)
    uuid2sf = dict(src.execute("SELECT uuid, scryfallId FROM cardIdentifiers WHERE scryfallId IS NOT NULL"))
    src.close()
    log("uuid abbinati:", len(uuid2sf))
    eur, usd = {}, {}
    date = None
    with lzma.open(prices_json) if prices_json.endswith(".xz") else open(prices_json, "rb") as f:
        for k, v in ijson.kvitems(f, "meta"):
            if k == "date":
                date = v
    with lzma.open(prices_json) if prices_json.endswith(".xz") else open(prices_json, "rb") as f:
        for uuid, p in ijson.kvitems(f, "data", use_float=True):
            sf = uuid2sf.get(uuid)
            if not sf:
                continue
            paper = p.get("paper") or {}
            cm = (paper.get("cardmarket") or {}).get("retail") or {}
            tcg = (paper.get("tcgplayer") or {}).get("retail") or {}
            e = (latest(cm.get("normal")), latest(cm.get("foil")))
            u = (latest(tcg.get("normal")), latest(tcg.get("foil")), latest(tcg.get("etched")))
            if any(x is not None for x in e):
                eur[sf] = e
            if any(x is not None for x in u):
                usd[sf] = u
    log("prezzi Cardmarket:", len(eur), "TCGplayer:", len(usd))
    # Le stampe italiane prendono i prezzi della stampa inglese con stesso set e numero.
    en_ids = {}
    for cid, s, cn in db.execute("SELECT id, set_code, collector_number FROM cards WHERE lang='en'"):
        en_ids[(s, cn)] = cid
    rows = db.execute("SELECT id, lang, set_code, collector_number FROM cards").fetchall()
    for cid, lang, s, cn in rows:
        key = cid if lang == "en" else en_ids.get((s, cn), cid)
        e = eur.get(key)
        u = usd.get(key)
        if e:
            db.execute("UPDATE cards SET eur=COALESCE(?,eur), eur_foil=COALESCE(?,eur_foil) WHERE id=?", (*e, cid))
        if u:
            db.execute("UPDATE cards SET usd=COALESCE(?,usd), usd_foil=COALESCE(?,usd_foil), "
                       "usd_etched=COALESCE(?,usd_etched) WHERE id=?", (*u, cid))
    return date


PRECON_SCHEMA = """
CREATE TABLE precons (id TEXT PRIMARY KEY, code TEXT, name TEXT NOT NULL, type TEXT, release_date TEXT, cards INTEGER);
CREATE TABLE precon_cards (deck_id TEXT NOT NULL, scryfall_id TEXT NOT NULL, quantity INTEGER NOT NULL, board TEXT NOT NULL, foil INTEGER NOT NULL);
CREATE INDEX precon_cards_deck ON precon_cards(deck_id);
"""

BOARDS = {"commander": "commander", "mainBoard": "main", "sideBoard": "side"}


def build_precons(db):
    """Mazzi ufficiali (precon) da MTGJSON AllDeckFiles: una riga per mazzo e le sue carte."""
    import tarfile
    db.executescript(PRECON_SCHEMA)
    try:
        path = download("https://mtgjson.com/api/v5/AllDeckFiles.tar.xz", os.path.join(WORK, "AllDeckFiles.tar.xz"))
        n = 0
        with tarfile.open(path, "r:xz") as tar:
            for m in tar:
                if not m.isfile() or not m.name.endswith(".json"):
                    continue
                d = json.load(tar.extractfile(m)).get("data") or {}
                deck_id = os.path.splitext(os.path.basename(m.name))[0]
                rows = []
                for key, board in BOARDS.items():
                    for c in d.get(key) or []:
                        sid = (c.get("identifiers") or {}).get("scryfallId")
                        if sid:
                            rows.append((deck_id, sid, int(c.get("count") or 1), board, 1 if c.get("isFoil") or c.get("isEtched") else 0))
                if not rows:
                    continue
                total = sum(r[2] for r in rows if r[3] != "side")
                db.execute("INSERT OR REPLACE INTO precons VALUES (?,?,?,?,?,?)",
                           (deck_id, (d.get("code") or "").lower(), d.get("name") or deck_id, d.get("type"), d.get("releaseDate"), total))
                db.executemany("INSERT INTO precon_cards VALUES (?,?,?,?,?)", rows)
                n += 1
        log("precon:", n)
        db.execute(f"DELETE FROM cards WHERE lang NOT IN ({KEEP}) "
                   "AND id NOT IN (SELECT scryfall_id FROM precon_cards)")
    except Exception as e:  # il database resta valido anche senza precon
        log("precon non disponibili:", e)
        db.execute(f"DELETE FROM cards WHERE lang NOT IN ({KEEP})")


def main():
    os.makedirs(WORK, exist_ok=True)
    os.makedirs(OUT, exist_ok=True)
    urls = bulk_urls()
    all_cards = download(urls["all_cards"][0], bulk_file(urls["all_cards"][0], "all_cards"))
    rulings = download(urls["rulings"][0], bulk_file(urls["rulings"][0], "rulings"))
    printings = os.path.join(WORK, "AllPrintings.sqlite")
    if not os.path.exists(printings):
        xz = download("https://mtgjson.com/api/v5/AllPrintings.sqlite.xz", printings + ".xz")
        with lzma.open(xz) as src, open(printings, "wb") as dst:
            shutil.copyfileobj(src, dst, 1 << 20)
    prices = download("https://mtgjson.com/api/v5/AllPricesToday.json.xz", os.path.join(WORK, "AllPricesToday.json.xz"))

    dbpath = os.path.join(OUT, "cards.sqlite")
    if os.path.exists(dbpath):
        os.remove(dbpath)
    db = sqlite3.connect(dbpath)
    db.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;")
    db.executescript(SCHEMA)
    build_sets(db)
    build_cards(db, all_cards)
    build_rulings(db, rulings)
    price_date = apply_mtgjson_prices(db, printings, prices)
    build_precons(db)
    db.executescript(INDEXES)
    built_at = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    version = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d%H%M")
    meta = {
        "schema_version": str(SCHEMA_VERSION), "version": version, "built_at": built_at,
        "scryfall_updated_at": urls["all_cards"][1], "prices_date": price_date or "",
    }
    db.executemany("INSERT INTO meta VALUES (?,?)", meta.items())
    count = db.execute("SELECT COUNT(*) FROM cards").fetchone()[0]
    db.commit()
    db.execute("VACUUM")
    db.close()
    with open(dbpath, "rb") as src, gzip.open(dbpath + ".gz", "wb", compresslevel=9) as dst:
        shutil.copyfileobj(src, dst, 1 << 20)
    info = dict(meta, cards=count, size=os.path.getsize(dbpath + ".gz"), raw_size=os.path.getsize(dbpath))
    with open(os.path.join(OUT, "version.json"), "w") as f:
        json.dump(info, f, indent=1)
    log(json.dumps(info))


if __name__ == "__main__":
    main()
