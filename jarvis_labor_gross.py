"""
Jarvis GROSSES Labor (laeuft jede Nacht auf GitHub)
===================================================
Probiert ueber 1.600 Strategien aus (9 Methoden x viele Einstellungen x
Stop/Ziel x Trendfilter x Kauf/Verkauf x 1h/4h) an 10 Coins.

Damit nicht der Zufall gewinnt (bei so vielen Tests sieht immer irgendwas
gut aus), gibt es drei Huerden:
  1. Training (erste 60 % der Zeit): nur die 30 besten duerfen weiter.
  2. Pruefung A (60-80 %) UND Pruefung B (80-100 %): in BEIDEN Zeitraeumen
     im Plus, jeweils mit genug Trades. Diese Daten hat das Training nie gesehen.
  3. Auf mindestens der Haelfte der Coins im Plus (nicht nur Glueck bei einem Coin).
Gebuehren sind immer abgezogen.

Wer besteht, kommt in lernspuren.json. jarvis_lernspuren.py handelt diese
Strategien stuendlich mit Spielgeld. Es wird KEIN echtes Geld bewegt.
"""

import json
import math
import os
import sys
import time

import jarvis_strategien as st
from jarvis_daten import COINS, ema, kerzen_laden

ORDNER = os.path.dirname(os.path.abspath(__file__))
SPUREN_DATEI = os.path.join(ORDNER, "lernspuren.json")
BERICHT = os.path.join(ORDNER, "lernen", "labor_gross.txt")

ZEITRAHMEN = [("1h", 730), ("4h", 1460)]
GRENZE_A, GRENZE_B = 0.6, 0.8
MIN_TRADES_TRAINING = 40
MIN_TRADES_PRUEFUNG = 10
NACH_TRAINING_WEITER = 30
MAX_SPUREN = 4


def kennzahlen(rs):
    n = len(rs)
    if not n:
        return {"n": 0, "quote": 0, "summe": 0.0, "pro_trade": 0.0, "guete": -1e9}
    summe = sum(rs)
    m = summe / n
    sd = math.sqrt(sum((r - m) ** 2 for r in rs) / max(n - 1, 1)) or 1.0
    return {"n": n, "quote": round(100 * sum(1 for r in rs if r > 0) / n),
            "summe": round(summe, 1), "pro_trade": round(m, 3), "guete": m / sd * math.sqrt(n)}


def labor(laden=kerzen_laden, zeitrahmen=ZEITRAHMEN, coins=COINS):
    varianten = st.alle_varianten()
    # ergebnis[(intervall, vi)] = {"train": [], "a": [], "b": [], "coins": {coin: [r...]}}
    ergebnis = {}
    for intervall, tage in zeitrahmen:
        for coin in coins:
            try:
                k, _ = laden(coin, intervall, tage)
            except Exception as fehler:
                print(f"{coin} {intervall}: keine Daten ({fehler})", flush=True)
                continue
            if len(k) < 800:
                continue
            t0 = time.time()
            a = st.atr(k)
            trend = ema([x["close"] for x in k], 200)
            n = len(k)
            roh_cache = {}
            for vi, v in enumerate(varianten):
                schluessel = (v["familie"], json.dumps(v["p"], sort_keys=True))
                if schluessel not in roh_cache:
                    s, tjr_stops = st.roh_signale(k, v["familie"], v["p"])
                    roh_cache[schluessel] = (s, tjr_stops, [i for i in range(201, n) if s[i]])
                s, tjr_stops, stellen = roh_cache[schluessel]
                e = ergebnis.setdefault((intervall, vi), {"train": [], "a": [], "b": [], "coins": {}})
                frei_ab = 0
                for i in stellen:
                    if i < frei_ab:
                        continue
                    t = st.einstieg_bei(k, i, s, v, a, trend, tjr_stops)
                    if not t:
                        continue
                    r, ende = st.trade_ergebnis(k, i, *t)
                    frei_ab = ende + 1
                    if r is None:
                        continue
                    anteil = i / n
                    if anteil < GRENZE_A:
                        e["train"].append(r)
                    else:
                        (e["a"] if anteil < GRENZE_B else e["b"]).append(r)
                        e["coins"].setdefault(coin, []).append(r)
            print(f"{coin} {intervall}: {n} Kerzen, {len(varianten)} Varianten, "
                  f"{time.time() - t0:.0f} Sek.", flush=True)
    return varianten, ergebnis


def auswerten(varianten, ergebnis):
    zeilen = []
    for (intervall, vi), e in ergebnis.items():
        tr = kennzahlen(e["train"])
        zeilen.append({"intervall": intervall, "vi": vi, "train": tr, "e": e})
    getestet = len(zeilen)
    im_plus = [z for z in zeilen if z["train"]["n"] >= MIN_TRADES_TRAINING and z["train"]["pro_trade"] > 0.05]
    im_plus.sort(key=lambda z: -z["train"]["guete"])
    finalisten = im_plus[:NACH_TRAINING_WEITER]
    bestanden = []
    for z in finalisten:
        e = z["e"]
        pa, pb = kennzahlen(e["a"]), kennzahlen(e["b"])
        mit_trades = [c for c, rs in e["coins"].items() if rs]
        plus_coins = [c for c in mit_trades if sum(e["coins"][c]) > 0]
        z.update({"a": pa, "b": pb, "plus_coins": len(plus_coins), "coins_mit_trades": len(mit_trades)})
        z["bestanden"] = (pa["n"] >= MIN_TRADES_PRUEFUNG and pb["n"] >= MIN_TRADES_PRUEFUNG
                          and pa["summe"] > 0 and pb["summe"] > 0
                          and len(plus_coins) >= max(1, math.ceil(len(mit_trades) / 2)))
        if z["bestanden"]:
            bestanden.append(z)
    return getestet, im_plus, finalisten, bestanden


def spuren_waehlen(varianten, bestanden):
    """Bis zu 4 Spuren: die besten aus verschiedenen Methoden + die beste NUR-KAUF."""
    gewaehlt, familien = [], set()
    for z in bestanden:
        v = varianten[z["vi"]]
        if v["familie"] in familien:
            continue
        gewaehlt.append(z)
        familien.add(v["familie"])
        if len(gewaehlt) >= MAX_SPUREN - 1:
            break
    if not any(varianten[z["vi"]]["richtung"] == "nur_kauf" for z in gewaehlt):
        kauf = [z for z in bestanden if varianten[z["vi"]]["richtung"] == "nur_kauf"]
        if kauf:
            gewaehlt.append(kauf[0])
    spuren = []
    for z in gewaehlt[:MAX_SPUREN]:
        v = varianten[z["vi"]]
        spuren.append({"id": st.name(v, z["intervall"]), "intervall": z["intervall"], "variante": v,
                       "training": z["train"], "pruefung_a": z["a"], "pruefung_b": z["b"]})
    return spuren


def zeile(z, varianten):
    t = z["train"]
    text = f"{st.name(varianten[z['vi']], z['intervall'])}\n   Training {t['n']} Trades {t['quote']}% {t['summe']:+.1f}R"
    if "a" in z:
        text += (f" | Pruefung A {z['a']['n']} {z['a']['summe']:+.1f}R | B {z['b']['n']} {z['b']['summe']:+.1f}R"
                 f" | {z['plus_coins']}/{z['coins_mit_trades']} Coins im Plus"
                 f" | {'BESTANDEN' if z['bestanden'] else 'durchgefallen'}")
    return text


def main():
    start = time.time()
    varianten, ergebnis = labor()
    getestet, im_plus, finalisten, bestanden = auswerten(varianten, ergebnis)
    spuren = spuren_waehlen(varianten, bestanden)

    alt = []
    if os.path.exists(SPUREN_DATEI):
        with open(SPUREN_DATEI, encoding="utf-8") as f:
            alt = json.load(f).get("spuren", [])
    with open(SPUREN_DATEI, "w", encoding="utf-8") as f:
        json.dump({"getestet": time.strftime("%Y-%m-%d"), "spuren": spuren}, f, indent=1, ensure_ascii=False)

    text = [f"Jarvis GROSSES Labor {time.strftime('%Y-%m-%d')} ({len(COINS)} Coins, 1h + 4h, inkl. Gebuehren)",
            f"Getestet: {getestet} Strategien",
            f"Im Training brauchbar: {len(im_plus)}  ->  Top {len(finalisten)} in die Pruefung  ->  "
            f"bestanden: {len(bestanden)}",
            f"Dauer: {(time.time() - start) / 60:.0f} Min.", "", "FINALISTEN:"]
    text += [zeile(z, varianten) for z in finalisten]
    os.makedirs(os.path.dirname(BERICHT), exist_ok=True)
    with open(BERICHT, "w", encoding="utf-8") as f:
        f.write("\n".join(text) + "\n")
    print("\n".join(text))

    if "--kein-telegram" in sys.argv:
        return
    from jarvis_paper import senden
    alt_ids = {s["id"] for s in alt}
    neu_ids = {s["id"] for s in spuren}
    sonntag = time.gmtime().tm_wday == 6
    if neu_ids != alt_ids or sonntag or os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        nachricht = [f"🧪 Jarvis grosses Labor: {getestet} Strategien getestet, {len(bestanden)} bestanden."]
        if spuren:
            nachricht.append("Lern-Spuren (Spielgeld):")
            for s in spuren:
                nachricht.append(f"• {s['id']}\n  Pruefung: {s['pruefung_a']['summe'] + s['pruefung_b']['summe']:+.1f}R "
                                 f"in {s['pruefung_a']['n'] + s['pruefung_b']['n']} Trades")
        else:
            nachricht.append("Heute hat keine Strategie alle Huerden geschafft. Lern-Spuren machen Pause "
                             "(offene Trades laufen weiter). Lieber kein Trade als ein schlechter.")
        if sonntag:
            try:
                from jarvis_lernspuren import zusammenfassung
                nachricht.append("\n" + zusammenfassung())
            except Exception as fehler:
                print(f"Zusammenfassung ging nicht: {fehler}")
        senden("\n".join(nachricht))


if __name__ == "__main__":
    main()
