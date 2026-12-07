# -*- coding: utf-8 -*-
"""
Memecoin-Datensammler fuer die Cloud (GitHub Actions)
=====================================================
Macht dasselbe wie der Datensammler in meme_bot.py auf Yasins PC,
nur ohne Telegram-Alarme und ohne Kaufen:

  - sucht jede Minute neue Solana-Memecoins auf DexScreener,
  - beobachtet jeden Coin 8 Stunden lang,
  - speichert jede Minute Preis, Anstieg, Volumen, Liquiditaet, Kaeufe,
    Alter und RugCheck in eine CSV-Datei (gleiches Format wie auf dem PC),
  - schreibt am Ende status.json (fuer das Cockpit im Second Brain).

Ein Lauf dauert LAUFZEIT_MIN Minuten, danach speichert der Workflow die
Datei im Branch "meme-daten". meme_lernen.py lernt nachts daraus.
Nichts kaufen, nur Daten sammeln.
"""

import csv
import glob
import json
import os
import time
import urllib.request
from datetime import datetime, timezone

import meme_regeln as regeln_mod

API = "https://api.dexscreener.com"
RUG_API = "https://api.rugcheck.xyz/v1/tokens/{}/report"
CHAIN = "solana"

LAUFZEIT_MIN = float(os.environ.get("LAUFZEIT_MIN", "45"))
SNAPSHOT_SEK = 60
BEOBACHTEN_STUNDEN = 8
MAX_COINS = 300
TAGE_AUFHEBEN = 14
RUG_PRUEFEN_AB_M5 = 3.0
RUG_MAX_PRO_RUNDE = 3
MIN_LP_GESPERRT_PROZENT = 80
MAX_TOP10_PROZENT = 35

ORDNER = regeln_mod.ORDNER
BEOBACHTET_DATEI = os.path.join(ORDNER, "beobachtet.json")
RUG_DATEI = os.path.join(ORDNER, "rug_cache.json")
STATUS_DATEI = os.path.join(ORDNER, "status.json")


def log(text):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {text}", flush=True)


def hole_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "meme-sammler/1.0"})
    with urllib.request.urlopen(req, timeout=20) as antwort:
        return json.loads(antwort.read().decode("utf-8"))


def zahl(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def liste_aus(antwort):
    if isinstance(antwort, list):
        return antwort
    if isinstance(antwort, dict):
        return antwort.get("data") or []
    return []


def json_laden(pfad, standard):
    try:
        with open(pfad, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return standard


def json_speichern(pfad, daten):
    with open(pfad, "w", encoding="utf-8") as f:
        json.dump(daten, f, ensure_ascii=False, separators=(",", ":"))


# ---------------------------------------------------------------- Coins finden

def neue_coins_holen(beobachtet):
    neu = 0
    for pfad in ["/token-profiles/latest/v1", "/token-boosts/latest/v1"]:
        try:
            eintraege = liste_aus(hole_json(API + pfad))
        except Exception as fehler:
            log(f"Konnte {pfad} nicht laden: {fehler}")
            continue
        for e in eintraege:
            adresse = e.get("tokenAddress")
            if e.get("chainId") == CHAIN and adresse and adresse not in beobachtet:
                beobachtet[adresse] = time.time()
                neu += 1
    grenze = time.time() - BEOBACHTEN_STUNDEN * 3600
    for a in [a for a, t in beobachtet.items() if t < grenze]:
        del beobachtet[a]
    if len(beobachtet) > MAX_COINS:
        for a in sorted(beobachtet, key=beobachtet.get)[: len(beobachtet) - MAX_COINS]:
            del beobachtet[a]
    return neu


def marktdaten_holen(adressen):
    """Pro Coin das Handelspaar mit der hoechsten Liquiditaet."""
    beste = {}
    for i in range(0, len(adressen), 30):
        url = f"{API}/tokens/v1/{CHAIN}/{','.join(adressen[i:i + 30])}"
        try:
            paare = liste_aus(hole_json(url))
        except Exception as fehler:
            log(f"Marktdaten-Fehler: {fehler}")
            continue
        for p in paare:
            a = (p.get("baseToken") or {}).get("address")
            if not a:
                continue
            liq = zahl((p.get("liquidity") or {}).get("usd"))
            if a not in beste or liq > zahl((beste[a].get("liquidity") or {}).get("usd")):
                beste[a] = p
        time.sleep(0.3)
    return beste


# ---------------------------------------------------------------- RugCheck (wie auf dem PC)

def rug_ok(adresse):
    """1 = RugCheck ok, 0 = Gefahr oder keine Antwort."""
    try:
        return _rug_ok(adresse)
    except Exception as e:  # ein komischer Coin darf nicht den ganzen Lauf abschiessen
        print(f"RugCheck-Fehler bei {adresse}: {e}", flush=True)
        return 0


def _rug_ok(adresse):
    try:
        r = hole_json(RUG_API.format(adresse))
    except Exception:
        return 0
    if not isinstance(r, dict):
        return 0
    lp_gesperrt = None
    for m in r.get("markets") or []:
        wert = (m.get("lp") or {}).get("lpLockedPct")
        if wert is not None:
            lp_gesperrt = max(lp_gesperrt or 0, zahl(wert))
    if lp_gesperrt is None and r.get("lpLockedPct") is not None:
        lp_gesperrt = zahl(r.get("lpLockedPct"))
    if lp_gesperrt is not None and lp_gesperrt < MIN_LP_GESPERRT_PROZENT:
        return 0
    pool = set()
    for m in r.get("markets") or []:
        for feld in ("pubkey", "liquidityA", "liquidityB", "liquidityAAccount", "liquidityBAccount"):
            wert = m.get(feld)
            if isinstance(wert, dict):  # RugCheck liefert hier manchmal ein Objekt statt einer Adresse
                wert = wert.get("pubkey") or wert.get("address") or wert.get("mint")
            if isinstance(wert, str) and wert:
                pool.add(wert)
    halter = [h for h in (r.get("topHolders") or [])
              if h.get("address") not in pool and h.get("owner") not in pool]
    if halter and sum(zahl(h.get("pct")) for h in halter[:10]) > MAX_TOP10_PROZENT:
        return 0
    for risiko in r.get("risks") or []:
        name = str(risiko.get("name", "")).lower()
        if str(risiko.get("level", "")).lower() == "danger" or "freeze" in name or "mint authority" in name:
            return 0
    return 1


# ---------------------------------------------------------------- Speichern

def zeile_aus_paar(adresse, p, jetzt, rug_cache):
    pc = p.get("priceChange") or {}
    vol = p.get("volume") or {}
    tx = (p.get("txns") or {}).get("m5") or {}
    erstellt = zahl(p.get("pairCreatedAt"))
    return {
        "ts": int(jetzt), "adresse": adresse,
        "symbol": ((p.get("baseToken") or {}).get("symbol") or "")[:20].replace(";", ""),
        "preis": zahl(p.get("priceUsd")), "m5": zahl(pc.get("m5")), "h1": zahl(pc.get("h1")),
        "h6": zahl(pc.get("h6")), "vol_m5": round(zahl(vol.get("m5"))), "vol_h1": round(zahl(vol.get("h1"))),
        "liq": round(zahl((p.get("liquidity") or {}).get("usd"))),
        "mcap": round(zahl(p.get("marketCap") or p.get("fdv"))),
        "kaeufe_m5": int(zahl(tx.get("buys"))), "verkaeufe_m5": int(zahl(tx.get("sells"))),
        "alter_min": round((jetzt - erstellt / 1000) / 60) if erstellt else 99999,
        "socials": 1 if ((p.get("info") or {}).get("socials") or []) else 0,
        "rug": rug_cache.get(adresse, -1),
    }


def alte_dateien_loeschen():
    grenze = time.time() - TAGE_AUFHEBEN * 86400
    for datei in glob.glob(os.path.join(regeln_mod.DATEN_ORDNER, "snap_*.csv")):
        name = os.path.basename(datei)[5:15]   # JJJJ-MM-TT
        try:
            tag = datetime.strptime(name, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
        if tag < grenze:
            os.remove(datei)


def status_schreiben(lauf_zeilen, lauf_coins, start):
    stunden, coins, zeilen, letzte = set(), set(), 0, 0
    for datei in glob.glob(os.path.join(regeln_mod.DATEN_ORDNER, "snap_*.csv")):
        with open(datei, encoding="utf-8", newline="") as f:
            leser = csv.reader(f, delimiter=";")
            kopf = next(leser, None)
            if not kopf:
                continue
            i_ts, i_a = kopf.index("ts"), kopf.index("adresse")
            for t in leser:
                try:
                    ts = int(float(t[i_ts]))
                except (ValueError, IndexError):
                    continue
                if ts >= time.time() - 7 * 86400:   # wie meme_lernen.py: die letzten 7 Tage
                    stunden.add(ts // 3600)
                coins.add(t[i_a])
                zeilen += 1
                letzte = max(letzte, ts)
    bericht = json_laden(os.path.join(ORDNER, "lern_regeln.json"), {})
    json_speichern(STATUS_DATEI, {
        "letzter_lauf": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "letzter_datenpunkt": letzte,
        "lauf": {"start": int(start), "zeilen": lauf_zeilen, "coins": lauf_coins},
        "gesamt": {"stunden": len(stunden), "coins": len(coins), "zeilen": zeilen,
                   "tage_aufheben": TAGE_AUFHEBEN},
        "lernen": {"datum": bericht.get("datum"), "aktiv": bool(bericht.get("aktiv"))},
    })


def main():
    start = time.time()
    os.makedirs(regeln_mod.DATEN_ORDNER, exist_ok=True)
    alte_dateien_loeschen()
    beobachtet = json_laden(BEOBACHTET_DATEI, {})
    rug_cache = json_laden(RUG_DATEI, {})
    datei = os.path.join(regeln_mod.DATEN_ORDNER,
                         f"snap_{datetime.now(timezone.utc).strftime('%Y-%m-%d_%H%M')}.csv")
    log(f"Sammler startet fuer {LAUFZEIT_MIN:g} Minuten, {len(beobachtet)} Coins aus dem letzten Lauf.")
    lauf_zeilen, lauf_coins, letzte_suche = 0, set(), 0
    with open(datei, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=regeln_mod.SPALTEN, delimiter=";")
        w.writeheader()
        while time.time() - start < LAUFZEIT_MIN * 60:
            runde = time.time()
            if runde - letzte_suche >= 60:
                neu = neue_coins_holen(beobachtet)
                letzte_suche = runde
                if neu:
                    log(f"{neu} neue Coins, beobachte {len(beobachtet)}.")
            alle = marktdaten_holen(list(beobachtet))
            fragen = 0
            for a, p in alle.items():
                if fragen >= RUG_MAX_PRO_RUNDE:
                    break
                if a in rug_cache:
                    continue
                if zahl((p.get("priceChange") or {}).get("m5")) >= RUG_PRUEFEN_AB_M5 and \
                        zahl((p.get("liquidity") or {}).get("usd")) >= 10_000:
                    rug_cache[a] = rug_ok(a)
                    fragen += 1
            jetzt = time.time()
            for a, p in alle.items():
                if zahl(p.get("priceUsd")) <= 0:
                    continue
                z = zeile_aus_paar(a, p, jetzt, rug_cache)
                w.writerow({k: (f"{v:.4g}" if isinstance(v, float) and k != "preis" else v) for k, v in z.items()})
                lauf_zeilen += 1
                lauf_coins.add(a)
            f.flush()
            time.sleep(max(1.0, SNAPSHOT_SEK - (time.time() - runde)))
    if lauf_zeilen == 0:
        os.remove(datei)
        log("Keine Daten bekommen (DexScreener nicht erreichbar?).")
    if len(rug_cache) > 5000:
        rug_cache = dict(list(rug_cache.items())[-4000:])
    json_speichern(BEOBACHTET_DATEI, beobachtet)
    json_speichern(RUG_DATEI, rug_cache)
    status_schreiben(lauf_zeilen, len(lauf_coins), start)
    log(f"Fertig: {lauf_zeilen} Zeilen, {len(lauf_coins)} Coins.")


if __name__ == "__main__":
    main()
