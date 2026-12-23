# -*- coding: utf-8 -*-
"""
Gemeinsame Regeln fuer meme_bot.py (live) und meme_lernen.py (nachts).
Hier steht, welche Daten pro Coin gespeichert werden und wie eine
Regel geprueft wird. Nichts kaufen - nur rechnen.
"""

import os

# In der Cloud (GitHub Actions) liegen Daten und Berichte im Ordner aus MEME_ORDNER.
ORDNER = os.environ.get("MEME_ORDNER") or os.path.dirname(os.path.abspath(__file__))
DATEN_ORDNER = os.path.join(ORDNER, "daten")
REGEL_DATEI = os.path.join(ORDNER, "lern_regeln.json")
BERICHT_DATEI = os.path.join(ORDNER, "lern_bericht.txt")
GEDAECHTNIS_DATEI = os.path.join(ORDNER, "lern_gedaechtnis.json")

# Kosten pro Trade (Kauf + Verkauf zusammen): DEX-Gebuehren, Priority-Fee
# und Slippage. Lieber zu hoch als zu niedrig.
KOSTEN_PROZENT = 4.0

# Spalten der Daten-Dateien daten/snap_JJJJ-MM-TT.csv
SPALTEN = ["ts", "adresse", "symbol", "preis", "m5", "h1", "h6",
           "vol_m5", "vol_h1", "liq", "mcap", "kaeufe_m5", "verkaeufe_m5",
           "alter_min", "socials", "rug"]
# rug: 1 = RugCheck ok, 0 = RugCheck sagt Gefahr, -1 = nicht geprueft


def regel_passt(r, z):
    """r = Regel (dict), z = eine Datenzeile (dict mit Zahlen)."""
    if not (r["min_m5"] <= z["m5"] <= r["max_m5"]):
        return False
    if z["h1"] > r["max_h1"]:
        return False
    if z["liq"] < r["min_liq"]:
        return False
    if not (r["mcap_min"] <= z["mcap"] <= r["mcap_max"]):
        return False
    if z["vol_m5"] < r["min_vol_m5"]:
        return False
    if z["kaeufe_m5"] < r["min_kaeufe"]:
        return False
    if z["kaeufe_m5"] < r["min_verhaeltnis"] * max(z["verkaeufe_m5"], 1):
        return False
    if not (r["min_alter"] <= z["alter_min"] <= r["max_alter"]):
        return False
    if r["socials"] and not z["socials"]:
        return False
    if r["rug_ok"] and z["rug"] != 1:
        return False
    return True


def regel_text(r):
    """Kurze Beschreibung fuer Telegram."""
    teile = [f"5 Min {r['min_m5']:g} bis {r['max_m5']:g} %",
             f"Liq ab {r['min_liq'] / 1000:g}k $",
             f"Marktwert {r['mcap_min'] / 1000:g}k-{r['mcap_max'] / 1e6:g} Mio $",
             f"Kaeufer {r['min_verhaeltnis']:g}x Verkaeufer",
             f"Alter {r['min_alter']:g}-{r['max_alter']:g} Min"]
    if r["max_h1"] < 10000:
        teile.append(f"1 Std max +{r['max_h1']:g} %")
    if r["socials"]:
        teile.append("nur mit Socials")
    if r["rug_ok"]:
        teile.append("RugCheck ok")
    teile.append(f"Stop {r['sl']:g} % / Ziel +{r['tp']:g} % / max {r['halten']:g} Min")
    return ", ".join(teile)


def ausstieg(r_prozent_verlauf, sl, tp, halten_min):
    """r_prozent_verlauf = Liste (minuten_seit_einstieg, prozent_seit_einstieg).
    Gibt (ergebnis_prozent, grund) zurueck, Kosten noch NICHT abgezogen.
    Ausgestiegen wird zum Preis, der wirklich gesehen wurde (oft schlechter
    als der Stop - so ist es auch in echt bei Memecoins)."""
    letzter = 0.0
    for minuten, prozent in r_prozent_verlauf:
        letzter = prozent
        if prozent <= sl:
            return prozent, "STOP"
        if prozent >= tp:
            return prozent, "ZIEL"
        if minuten >= halten_min:
            return prozent, "ZEIT"
    return letzter, "ENDE"
