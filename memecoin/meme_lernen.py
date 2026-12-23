# -*- coding: utf-8 -*-
"""
MEMECOIN-LERNEN  (laeuft jede Nacht automatisch, startet meme_bot.py)
=====================================================================
Der Bot speichert jede Minute alle Coins, die er beobachtet, in den Ordner
"daten". Dieses Programm schaut nachts zurueck und probiert Tausende
Regel-Kombinationen aus:

  "Haette ich bei diesen Regeln gekauft und mit diesem Stop-Loss /
   Gewinnziel verkauft - waere ich nach Kosten im Plus gewesen?"

Damit nicht der Zufall gewinnt, gibt es eine strenge Pruefung:
  - Gelernt wird nur mit den ersten 70 % der Zeit (Training).
  - Die besten 20 Kandidaten muessen dann auf den letzten 30 % bestehen
    (Pruefung). Diese Daten hat das Training nie gesehen.
  - Kosten (Gebuehren + Slippage) werden immer abgezogen.

GEDAECHTNIS (lern_gedaechtnis.json): Gute Regeln werden gemerkt und jede Nacht
weiter getestet, aber NUR mit Daten, die NACH dem Fund dazugekommen sind. So
sammelt jede Regel ueber Wochen echte Beweise, statt dass jede Nacht alles
vergessen wird. Wer dabei ins Minus rutscht, fliegt raus.

Besteht eine Regel, schreibt das Programm sie in lern_regeln.json.
Der Bot handelt sie dann mit SPIELGELD (Lern-Spur). Echtes Geld: nie
automatisch.

Von Hand starten:  python meme_lernen.py
"""

import csv
import glob
import itertools
import json
import math
import os
import random
import sys
import time
from array import array
from datetime import datetime

from meme_regeln import (BERICHT_DATEI, DATEN_ORDNER, GEDAECHTNIS_DATEI, KOSTEN_PROZENT, REGEL_DATEI,
                         ausstieg, regel_text)
from meme_regeln import regel_passt

# ---------------------------------------------------------------- Einstellungen
TAGE_ZURUECK = 14          # so viele Tage Daten werden benutzt (vorher 7)
TAGE_AUFHEBEN = 14         # aeltere Daten-Dateien werden geloescht
MIN_STUNDEN_DATEN = 48     # vorher wird nur gesammelt, nicht entschieden
ANZAHL_REGELN = 1500       # Einstiegs-Regeln pro Nacht (x 27 Ausstiege)
TRAINING_ANTEIL = 0.7
MIN_TRADES_TRAINING = 30    # vorher 15
MIN_TRADES_PRUEFUNG = 20    # vorher 8: bei ~40.000 getesteten Strategien besteht mit 8 Trades fast
                            # immer irgendeine aus purem Glueck. Lieber "keine bestanden" als Zufall.
KANDIDATEN_PRUEFEN = 20    # nur so viele duerfen in die Pruefung (gegen Zufall)
PAUSE_PRO_COIN_MIN = 120   # gleicher Coin hoechstens alle 2 Std. kaufen
MAX_GEDAECHTNIS = 40       # so viele Regeln merkt er sich hoechstens
NEU_PRO_NACHT = 5          # so viele neue Regeln kommen pro Nacht hoechstens dazu
MIN_TRADES_MERKEN = 5      # so viele Pruefungs-Trades im Plus, damit eine Regel gemerkt wird
RAUSWURF_AB_TRADES = 20    # ab so vielen neuen Trades fliegt eine Regel im Minus raus
BEWAEHRT_AB_TRADES = 30    # so viele neue Trades braucht eine Regel, um sich zu bewaehren
BEWAEHRT_GUETE = 2.0       # und so deutlich muss das Plus sein (gegen Glueck)
VERGESSEN_TAGE = 28        # Regeln, die bis dahin kaum gehandelt haben, werden vergessen
LUECKE_MIN = 10            # Datenluecke (Bot war aus) = Verlauf endet dort

STOPS = [-10, -20, -35]
ZIELE = [20, 50, 100]
HALTEN = [30, 90, 240]

GITTER = {
    "min_m5": [3, 5, 8, 12, 20],
    "max_m5": [30, 60, 1000],
    "max_h1": [100, 300, 100000],
    "min_liq": [10_000, 30_000, 75_000],
    "mcap": [(0, 1_000_000), (100_000, 20_000_000), (1_000_000, 1e12), (0, 1e12)],
    "min_vol_m5": [0, 10_000],
    "min_kaeufe": [10, 30],
    "min_verhaeltnis": [1.0, 1.5, 2.5],
    "alter": [(0, 100000), (30, 100000), (120, 100000), (0, 360)],
    "socials": [False, True],
    "rug_ok": [False, True],
}

# Die Regel, die meme_bot.py v4 benutzt (zum Vergleich immer dabei)
V4_REGEL = {"min_m5": 8, "max_m5": 40, "max_h1": 150, "min_liq": 30_000,
            "mcap_min": 100_000, "mcap_max": 20_000_000, "min_vol_m5": 10_000,
            "min_kaeufe": 30, "min_verhaeltnis": 1.5, "min_alter": 30,
            "max_alter": 100000, "socials": True, "rug_ok": True}


def log(text):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {text}", flush=True)


def zahl(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


# ---------------------------------------------------------------- Daten laden

def alte_dateien_loeschen():
    grenze = time.time() - TAGE_AUFHEBEN * 86400
    for datei in glob.glob(os.path.join(DATEN_ORDNER, "snap_*.csv")):
        if os.path.getmtime(datei) < grenze:
            try:
                os.remove(datei)
            except OSError:
                pass


def daten_laden():
    """Speicherschonend: pro Coin nur Zeit + Preis als Zahlenreihe,
    volle Zeilen nur fuer moegliche Kaufmomente.
    Gibt (verlaeufe, momente, anzahl_zeilen, t_min, t_max) zurueck."""
    grenze = time.time() - TAGE_ZURUECK * 86400
    min_m5 = min(GITTER["min_m5"])
    min_liq = min(GITTER["min_liq"])
    verlaeufe = {}   # adresse -> (array zeit, array preis)
    momente = []     # (zeile, index im verlauf)
    anzahl, t_min, t_max = 0, None, None
    for datei in sorted(glob.glob(os.path.join(DATEN_ORDNER, "snap_*.csv"))):
        if os.path.getmtime(datei) < grenze:
            continue
        with open(datei, encoding="utf-8", newline="") as f:
            leser = csv.reader(f, delimiter=";")
            kopf = next(leser, None)
            if not kopf:
                continue
            pos = {k: i for i, k in enumerate(kopf)}
            for teile in leser:
                try:
                    ts, preis = zahl(teile[pos["ts"]]), zahl(teile[pos["preis"]])
                except (IndexError, KeyError):
                    continue
                if ts < grenze or preis <= 0:
                    continue
                a = teile[pos["adresse"]]
                if a not in verlaeufe:
                    verlaeufe[a] = (array("d"), array("d"))
                zeiten, preise = verlaeufe[a]
                zeiten.append(ts)
                preise.append(preis)
                anzahl += 1
                t_min = ts if t_min is None else min(t_min, ts)
                t_max = ts if t_max is None else max(t_max, ts)
                if zahl(teile[pos["m5"]]) >= min_m5 and zahl(teile[pos["liq"]]) >= min_liq:
                    z = {k: (teile[i] if k in ("adresse", "symbol") else zahl(teile[i]))
                         for k, i in pos.items() if i < len(teile)}
                    momente.append((z, len(zeiten) - 1))
    return verlaeufe, momente, anzahl, t_min, t_max


def kandidaten_bauen(verlaeufe, momente):
    """Alle Momente, in denen eine Regel ueberhaupt kaufen koennte,
    mit dem Ergebnis fuer jeden der 27 Ausstiege (Kosten schon abgezogen)."""
    max_halten = max(HALTEN)
    ausstiege = list(itertools.product(STOPS, ZIELE, HALTEN))
    kandidaten = []
    for z, i in momente:
        zeiten, preise = verlaeufe[z["adresse"]]
        verlauf, vorher = [], zeiten[i]
        for j in range(i + 1, len(zeiten)):
            if zeiten[j] - vorher > LUECKE_MIN * 60:
                break
            vorher = zeiten[j]
            minuten = (zeiten[j] - zeiten[i]) / 60
            verlauf.append((minuten, (preise[j] / preise[i] - 1) * 100))
            if minuten >= max_halten:
                break
        if not verlauf:
            continue
        ergebnisse = [ausstieg(verlauf, sl, tp, h)[0] - KOSTEN_PROZENT for sl, tp, h in ausstiege]
        kandidaten.append((z, ergebnisse))
    kandidaten.sort(key=lambda k: k[0]["ts"])
    return kandidaten, ausstiege


# ---------------------------------------------------------------- Regeln testen

def regeln_erzeugen():
    alle = list(itertools.product(*GITTER.values()))
    random.seed(int(time.time() // 86400))   # jede Nacht andere Auswahl
    auswahl = random.sample(alle, min(ANZAHL_REGELN, len(alle)))
    regeln = [V4_REGEL]
    for werte in auswahl:
        g = dict(zip(GITTER.keys(), werte))
        if g["max_m5"] <= g["min_m5"]:
            continue
        regeln.append({"min_m5": g["min_m5"], "max_m5": g["max_m5"], "max_h1": g["max_h1"],
                       "min_liq": g["min_liq"], "mcap_min": g["mcap"][0], "mcap_max": g["mcap"][1],
                       "min_vol_m5": g["min_vol_m5"], "min_kaeufe": g["min_kaeufe"],
                       "min_verhaeltnis": g["min_verhaeltnis"], "min_alter": g["alter"][0],
                       "max_alter": g["alter"][1], "socials": g["socials"], "rug_ok": g["rug_ok"]})
    return regeln


def treffer(regel, kandidaten, letzter=None):
    """Welche Kandidaten wuerde die Regel kaufen (mit Pause pro Coin)?
    letzter = {coin: Zeit vom letzten Kauf}, falls die Regel schon frueher lief."""
    letzter = dict(letzter or {})
    out = []
    for z, ergebnisse in kandidaten:
        if not regel_passt(regel, z):
            continue
        a = z["adresse"]
        if z["ts"] - letzter.get(a, -1e18) < PAUSE_PRO_COIN_MIN * 60:
            continue
        letzter[a] = z["ts"]
        out.append((z, ergebnisse))
    return out


def werten(liste, j):
    return kennzahlen([e[j] for _, e in liste])


def kennzahlen(werte):
    n = len(werte)
    if not n:
        return {"trades": 0, "schnitt": 0.0, "summe": 0.0, "treffer": 0.0, "guete": -1e9}
    schnitt = sum(werte) / n
    streu = math.sqrt(sum((w - schnitt) ** 2 for w in werte) / max(n - 1, 1)) or 1.0
    return {"trades": n, "schnitt": round(schnitt, 2), "summe": round(sum(werte), 1),
            "treffer": round(100 * sum(1 for w in werte if w > 0) / n),
            "guete": schnitt / streu * math.sqrt(n)}   # wie sicher ist das Plus?


# ---------------------------------------------------------------- Gedaechtnis

def gedaechtnis_laden():
    try:
        with open(GEDAECHTNIS_DATEI, encoding="utf-8") as f:
            return json.load(f)["regeln"]
    except (OSError, ValueError, KeyError):
        return []


def gedaechtnis_nachtesten(gemerkt, kandidaten, ausstiege, t_max):
    """Testet gemerkte Regeln nur mit Kaufmomenten, die neuer sind als alles, was sie
    schon gesehen haben. Gibt (bleiben, rausgeflogen) zurueck."""
    bleiben, raus = [], []
    for g in gemerkt:
        r = g["regel"]
        ausstieg_id = (r["sl"], r["tp"], r["halten"])
        if ausstieg_id not in ausstiege:
            continue
        j = ausstiege.index(ausstieg_id)
        # Die letzten Minuten auslassen: diese Trades koennen noch gar nicht fertig sein
        fertig_bis = t_max - r["halten"] * 60
        neu = [k for k in kandidaten if g["bis"] < k[0]["ts"] <= fertig_bis]
        letzter = {}
        for ts, a, _ in g["trades"]:
            letzter[a] = max(ts, letzter.get(a, 0))
        g["trades"] += [[z["ts"], z["adresse"], round(e[j], 2)] for z, e in treffer(r, neu, letzter)]
        g["bis"] = max(g["bis"], fertig_bis)
        g["neu"] = kennzahlen([t[2] for t in g["trades"]])
        n, alter = g["neu"]["trades"], (t_max - g["gefunden_ts"]) / 86400
        if (n >= RAUSWURF_AB_TRADES and g["neu"]["schnitt"] <= 0) or \
                (n < MIN_TRADES_MERKEN and alter > VERGESSEN_TAGE):
            raus.append(g)
        else:
            bleiben.append(g)
    return bleiben, raus


def gedaechtnis_ergaenzen(gemerkt, geprueft, regeln, ausstiege, t_max):
    """Merkt sich die besten Regeln dieser Nacht. Gibt die Anzahl neuer Regeln zurueck."""
    neu, gesehen = 0, {tuple(g["fingerabdruck"]) for g in gemerkt}
    for ri, j, w_tr, w_pr in geprueft:
        if neu >= NEU_PRO_NACHT or len(gemerkt) >= MAX_GEDAECHTNIS:
            break
        sl, tp, h = ausstiege[j]
        regel = dict(regeln[ri], sl=sl, tp=tp, halten=h)
        abdruck = (w_tr["trades"], w_tr["schnitt"], w_pr["trades"], w_pr["schnitt"])
        if w_pr["trades"] < MIN_TRADES_MERKEN or w_pr["schnitt"] <= 0 or abdruck in gesehen \
                or any(g["regel"] == regel for g in gemerkt):
            continue
        gesehen.add(abdruck)
        gemerkt.append({"regel": regel, "gefunden": datetime.now().strftime("%Y-%m-%d"), "gefunden_ts": t_max,
                        "bis": t_max, "fingerabdruck": list(abdruck), "training": w_tr, "pruefung": w_pr,
                        "trades": [], "neu": kennzahlen([])})
        neu += 1
    return neu


def bewaehrte_regel(gemerkt):
    gut = [g for g in gemerkt if g["neu"]["trades"] >= BEWAEHRT_AB_TRADES
           and g["neu"]["schnitt"] > 0 and g["neu"]["guete"] >= BEWAEHRT_GUETE]
    return max(gut, key=lambda g: g["neu"]["guete"]) if gut else None


def telegram(text):
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    try:
        if token and chat:   # Cloud: Zugangsdaten aus den GitHub-Secrets
            import urllib.parse
            import urllib.request
            daten = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
            urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data=daten, timeout=20)
        else:                # PC: wie bisher ueber meme_bot.py
            import meme_bot
            meme_bot.telegram_senden(text)
    except Exception as fehler:
        log(f"Telegram ging nicht: {fehler}")


def main():
    start = time.time()
    os.makedirs(DATEN_ORDNER, exist_ok=True)
    alte_dateien_loeschen()
    verlaeufe, momente, zeilen, t_min, t_max = daten_laden()
    if not zeilen:
        log("Noch keine Daten. Der Bot muss erst sammeln.")
        return
    # Echte Stunden mit Daten zaehlen (Luecken, in denen der Bot aus war, zaehlen nicht mit)
    stunden = len({int(t // 3600) for zeiten, _ in verlaeufe.values() for t in zeiten})
    log(f"{len(verlaeufe)} Coins, {zeilen} Datenpunkte, {stunden:.0f} Stunden.")

    kandidaten, ausstiege = kandidaten_bauen(verlaeufe, momente)
    del momente
    grenze = t_min + TRAINING_ANTEIL * (t_max - t_min)
    training = [k for k in kandidaten if k[0]["ts"] < grenze]
    pruefung = [k for k in kandidaten if k[0]["ts"] >= grenze]
    regeln = regeln_erzeugen()
    log(f"{len(kandidaten)} Kaufmomente. Teste {len(regeln)} Regeln x {len(ausstiege)} Ausstiege "
        f"= {len(regeln) * len(ausstiege)} Strategien ...")

    ergebnisse = []   # (guete, regel_index, ausstieg_index, werte_training)
    v4 = None
    for ri, regel in enumerate(regeln):
        tr = treffer(regel, training)
        if ri == 0:
            v4 = (tr, treffer(regel, pruefung))
        if len(tr) < MIN_TRADES_TRAINING:
            continue
        for j in range(len(ausstiege)):
            w = werten(tr, j)
            if w["schnitt"] > 0:
                ergebnisse.append((w["guete"], ri, j, w))
    ergebnisse.sort(key=lambda e: -e[0])
    anzahl = len(regeln) * len(ausstiege)
    log(f"{len(ergebnisse)} von {anzahl} Strategien waren im Training im Plus.")

    gewinner = None
    geprueft = []
    for guete, ri, j, w_tr in ergebnisse[:KANDIDATEN_PRUEFEN]:
        w_pr = werten(treffer(regeln[ri], pruefung), j)
        geprueft.append((ri, j, w_tr, w_pr))
        if (gewinner is None and w_pr["trades"] >= MIN_TRADES_PRUEFUNG
                and w_pr["schnitt"] > 0 and w_pr["summe"] > 0):
            gewinner = (ri, j, w_tr, w_pr)

    genug_daten = stunden >= MIN_STUNDEN_DATEN
    gemerkt, raus = gedaechtnis_nachtesten(gedaechtnis_laden(), kandidaten, ausstiege, t_max)
    dazu = gedaechtnis_ergaenzen(gemerkt, geprueft, regeln, ausstiege, t_max) if genug_daten else 0
    bewaehrt = bewaehrte_regel(gemerkt)
    zeilen_bericht = [
        f"🧠 Memecoin-Lernen {datetime.now().strftime('%d.%m. %H:%M')}",
        f"Daten: {len(verlaeufe)} Coins, {stunden:.0f} Std., {len(kandidaten)} Kaufmomente",
        f"Getestet: {anzahl} Strategien, {len(ergebnisse)} im Training im Plus",
        f"Kosten pro Trade: {KOSTEN_PROZENT:g} % schon abgezogen",
    ]
    if v4:
        w1, w2 = werten(v4[0], 0), werten(v4[1], 0)
        zeilen_bericht.append(f"Alte v4-Regel (Stop -10/Ziel +20/30 Min): Training {w1['trades']} Trades "
                              f"{w1['schnitt']:+.1f} %/Trade, Pruefung {w2['trades']} Trades {w2['schnitt']:+.1f} %/Trade")
    if not genug_daten:
        zeilen_bericht.append(f"⏳ Erst {stunden:.0f} von {MIN_STUNDEN_DATEN} Std. Daten. "
                              "Noch keine Entscheidung, Bot sammelt weiter.")
    elif bewaehrt:
        w = bewaehrt["neu"]
        zeilen_bericht += [
            "🏆 BEWAEHRT - Regel aus dem Gedaechtnis, wird mit Spielgeld getestet (Lern-Spur):",
            regel_text(bewaehrt["regel"]),
            f"Seit dem Fund am {bewaehrt['gefunden']}: {w['trades']} neue Trades, "
            f"{w['treffer']} % Treffer, {w['schnitt']:+.1f} %/Trade",
        ]
    elif gewinner:
        ri, j, w_tr, w_pr = gewinner
        sl, tp, h = ausstiege[j]
        regel = dict(regeln[ri], sl=sl, tp=tp, halten=h)
        zeilen_bericht += [
            "✅ BESTANDEN - wird ab jetzt mit Spielgeld getestet (Lern-Spur):",
            regel_text(regel),
            f"Training: {w_tr['trades']} Trades, {w_tr['treffer']} % Treffer, {w_tr['schnitt']:+.1f} %/Trade",
            f"Pruefung: {w_pr['trades']} Trades, {w_pr['treffer']} % Treffer, {w_pr['schnitt']:+.1f} %/Trade",
        ]
    else:
        zeilen_bericht.append("❌ Keine Strategie hat die Pruefung bestanden. Lern-Spur pausiert. "
                              "Das ist ehrlich: lieber kein Trade als ein schlechter.")
    zeilen_bericht.append(f"\n📒 Gedaechtnis: {len(gemerkt)} Regeln unter Beobachtung "
                          f"({dazu} neu, {len(raus)} rausgeflogen)")
    for g in sorted((g for g in gemerkt if g["neu"]["trades"]), key=lambda g: -g["neu"]["guete"])[:3]:
        r, w = g["regel"], g["neu"]
        zeilen_bericht.append(f"- vom {g['gefunden']}, ab +{r['min_m5']:g} %, Stop {r['sl']}/Ziel +{r['tp']}/"
                              f"{r['halten']} Min: {w['trades']} neue Trades, {w['schnitt']:+.1f} %/Trade")
    if geprueft:
        zeilen_bericht.append("\nTop 5 aus dem Training und wie sie in der Pruefung waren:")
        gezeigt = set()
        for ri, j, w_tr, w_pr in geprueft:
            schluessel = (w_tr["trades"], w_tr["schnitt"], w_pr["trades"], w_pr["schnitt"])
            if schluessel in gezeigt or len(gezeigt) >= 5:
                continue   # gleiche Trades = gleiche Strategie, nur einmal zeigen
            gezeigt.add(schluessel)
            sl, tp, h = ausstiege[j]
            zeilen_bericht.append(f"- ab +{regeln[ri]['min_m5']:g} %, Liq {regeln[ri]['min_liq'] / 1000:g}k, "
                                  f"Stop {sl}/Ziel +{tp}/{h} Min: Training {w_tr['schnitt']:+.1f} % "
                                  f"({w_tr['trades']}), Pruefung {w_pr['schnitt']:+.1f} % ({w_pr['trades']})")
    zeilen_bericht.append(f"Dauer: {time.time() - start:.0f} Sek.")
    bericht = "\n".join(zeilen_bericht)

    daten = {"datum": datetime.now().isoformat(timespec="minutes"), "aktiv": False}
    if genug_daten and bewaehrt:
        daten.update({"aktiv": True, "regel": bewaehrt["regel"],
                      "training": bewaehrt["training"], "pruefung": bewaehrt["neu"]})
    elif genug_daten and gewinner:
        ri, j, w_tr, w_pr = gewinner
        sl, tp, h = ausstiege[j]
        daten.update({"aktiv": True, "regel": dict(regeln[ri], sl=sl, tp=tp, halten=h),
                      "training": w_tr, "pruefung": w_pr})
    with open(REGEL_DATEI, "w", encoding="utf-8") as f:
        json.dump(daten, f, indent=1, ensure_ascii=False)
    with open(GEDAECHTNIS_DATEI, "w", encoding="utf-8") as f:
        json.dump({"stand": daten["datum"], "regeln": gemerkt}, f, ensure_ascii=False)
    with open(BERICHT_DATEI, "w", encoding="utf-8") as f:
        f.write(bericht + "\n")
    print(bericht)
    if "--kein-telegram" not in sys.argv:
        telegram(bericht)


if __name__ == "__main__":
    main()
