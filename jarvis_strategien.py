"""
Jarvis Strategie-Bibliothek
===========================
Nicht nur TJR: Hier stehen viele bekannte Methoden, mit denen Trader jeden Tag
handeln. Jede Methode gibt es in vielen Einstellungen. Das grosse Labor
(jarvis_labor_gross.py) probiert sie alle aus, die Lern-Spuren
(jarvis_lernspuren.py) handeln die besten mit Spielgeld.

Schulen:
  - Trendfolge:     EMA-Kreuz, MACD-Kreuz, Donchian-Ausbruch, Supertrend-artig (Keltner)
  - Gegenbewegung:  RSI-Umkehr, Bollinger-Umkehr
  - Momentum:       Rate of Change, Bollinger-Ausbruch
  - Price Action:   TJR (Sweep -> Break of Structure -> Fair Value Gap)
  - Ideen:          Korridor-Umkehr (aus ideen.json, von Yasin geschickt)

Ausstieg fuer alle (ausser TJR): Stop = Einstieg -/+ ATR x Faktor,
Ziel = Risiko x R. Einstieg zum Schlusskurs der Signal-Kerze.
"""

import itertools
import math

GEBUEHR = 0.001        # 0,1 % pro Seite
MAX_WARTEN = 300       # Kerzen, danach wird der Trade zum Schlusskurs beendet


# ---------------------------------------------------------------- Indikatoren

def ema(werte, n):
    a, out = 2 / (n + 1), []
    e = werte[0] if werte else 0
    for w in werte:
        e = a * w + (1 - a) * e
        out.append(e)
    return out


def sma(werte, n):
    out, summe = [], 0.0
    for i, w in enumerate(werte):
        summe += w
        if i >= n:
            summe -= werte[i - n]
        out.append(summe / min(i + 1, n))
    return out


def stdabw(werte, n, mittel):
    out = []
    for i in range(len(werte)):
        a = max(0, i - n + 1)
        fenster = werte[a:i + 1]
        m = mittel[i]
        out.append(math.sqrt(sum((x - m) ** 2 for x in fenster) / len(fenster)))
    return out


def atr(k, n=14):
    tr = []
    for i, x in enumerate(k):
        vorher = k[i - 1]["close"] if i else x["close"]
        tr.append(max(x["high"] - x["low"], abs(x["high"] - vorher), abs(x["low"] - vorher)))
    # Wilder-Glaettung
    out, a = [], None
    for i, t in enumerate(tr):
        a = t if a is None else (a * (n - 1) + t) / n
        out.append(a)
    return out


def rsi(schluss, n=14):
    out, gew, verl = [50.0], 0.0, 0.0
    for i in range(1, len(schluss)):
        d = schluss[i] - schluss[i - 1]
        g, v = max(d, 0), max(-d, 0)
        if i <= n:
            gew += g / n
            verl += v / n
        else:
            gew = (gew * (n - 1) + g) / n
            verl = (verl * (n - 1) + v) / n
        out.append(100.0 if verl == 0 else 100 - 100 / (1 + gew / verl))
    return out


def hoch_tief(k, n):
    """Hoechstes Hoch / tiefstes Tief der LETZTEN n Kerzen (ohne die aktuelle)."""
    hoch, tief = [None] * len(k), [None] * len(k)
    for i in range(n, len(k)):
        fenster = k[i - n:i]
        hoch[i] = max(x["high"] for x in fenster)
        tief[i] = min(x["low"] for x in fenster)
    return hoch, tief


# ---------------------------------------------------------------- Signale
# Jede Funktion gibt eine Liste zurueck: pro Kerze +1 (Kauf), -1 (Verkauf) oder 0.

def kreuz(a, b):
    s = [0] * len(a)
    for i in range(1, len(a)):
        if a[i - 1] <= b[i - 1] and a[i] > b[i]:
            s[i] = 1
        elif a[i - 1] >= b[i - 1] and a[i] < b[i]:
            s[i] = -1
    return s


def sig_ema_kreuz(k, c, p):
    return kreuz(ema(c, p["schnell"]), ema(c, p["langsam"]))


def sig_macd(k, c, p):
    macd = [x - y for x, y in zip(ema(c, p["schnell"]), ema(c, p["langsam"]))]
    return kreuz(macd, ema(macd, p["signal"]))


def sig_donchian(k, c, p):
    hoch, tief = hoch_tief(k, p["n"])
    s = [0] * len(k)
    for i in range(p["n"] + 1, len(k)):
        if c[i] > hoch[i] and c[i - 1] <= hoch[i - 1]:
            s[i] = 1
        elif c[i] < tief[i] and c[i - 1] >= tief[i - 1]:
            s[i] = -1
    return s


def sig_keltner(k, c, p):
    mitte = ema(c, p["n"])
    a = atr(k, p["n"])
    oben = [m + p["mult"] * x for m, x in zip(mitte, a)]
    unten = [m - p["mult"] * x for m, x in zip(mitte, a)]
    s = [0] * len(k)
    for i in range(1, len(k)):
        if c[i] > oben[i] and c[i - 1] <= oben[i - 1]:
            s[i] = 1
        elif c[i] < unten[i] and c[i - 1] >= unten[i - 1]:
            s[i] = -1
    return s


def sig_rsi_umkehr(k, c, p):
    r = rsi(c, p["n"])
    s = [0] * len(k)
    for i in range(1, len(k)):
        if r[i - 1] < p["unten"] <= r[i]:
            s[i] = 1
        elif r[i - 1] > p["oben"] >= r[i]:
            s[i] = -1
    return s


def _bollinger(c, n, mult):
    m = sma(c, n)
    sd = stdabw(c, n, m)
    return [x + mult * d for x, d in zip(m, sd)], [x - mult * d for x, d in zip(m, sd)]


def sig_bollinger_umkehr(k, c, p):
    oben, unten = _bollinger(c, p["n"], p["mult"])
    s = [0] * len(k)
    for i in range(1, len(k)):
        if c[i - 1] < unten[i - 1] and c[i] >= unten[i]:
            s[i] = 1
        elif c[i - 1] > oben[i - 1] and c[i] <= oben[i]:
            s[i] = -1
    return s


def sig_bollinger_ausbruch(k, c, p):
    oben, unten = _bollinger(c, p["n"], p["mult"])
    s = [0] * len(k)
    for i in range(1, len(k)):
        if c[i] > oben[i] and c[i - 1] <= oben[i - 1]:
            s[i] = 1
        elif c[i] < unten[i] and c[i - 1] >= unten[i - 1]:
            s[i] = -1
    return s


def sig_momentum(k, c, p):
    n, sch = p["n"], p["schwelle"]
    roc = [0.0] * len(c)
    for i in range(n, len(c)):
        roc[i] = (c[i] / c[i - n] - 1) * 100
    s = [0] * len(k)
    for i in range(n + 1, len(k)):
        if roc[i - 1] < sch <= roc[i]:
            s[i] = 1
        elif roc[i - 1] > -sch >= roc[i]:
            s[i] = -1
    return s


def sig_korridor_umkehr(k, c, p):
    """Idee I-001 (TikTok @stakeof): Volatilitaets-Korridor wie GARCH/ATR-Huelle.
    Laeuft der Preis ueber den oberen Rand (EMA + mult x ATR) und schliesst wieder
    darin, gilt die Bewegung als erschoepft -> Verkauf. Unten spiegelbildlich -> Kauf."""
    mitte = ema(c, p["n"])
    a = atr(k, 14)
    oben = [m + p["mult"] * x for m, x in zip(mitte, a)]
    unten = [m - p["mult"] * x for m, x in zip(mitte, a)]
    s = [0] * len(k)
    for i in range(1, len(k)):
        if c[i - 1] > oben[i - 1] and c[i] <= oben[i]:
            s[i] = -1
        elif c[i - 1] < unten[i - 1] and c[i] >= unten[i]:
            s[i] = 1
    return s


def sig_tjr(k, c, p):
    """TJR-Muster aus jarvis_stufe1. Gibt zusaetzlich Stop-Preise zurueck."""
    import jarvis_stufe1 as jarvis
    s, stops, gesehen = [0] * len(k), [None] * len(k), set()
    for i in range(198, len(k)):
        sig = jarvis.suche_signal(k[i - 198:i + 1])
        if sig and sig["id"] not in gesehen:
            gesehen.add(sig["id"])
            s[i] = 1 if sig["richtung"] == "KAUF" else -1
            stops[i] = (sig["einstieg"], sig["stop"])
    return s, stops


FAMILIEN = {
    "EMA-Kreuz": (sig_ema_kreuz, {"schnell": [9, 20], "langsam": [50, 100, 200]}),
    "MACD": (sig_macd, {"schnell": [12, 8], "langsam": [26, 21], "signal": [9]}),
    "Donchian": (sig_donchian, {"n": [20, 55, 100]}),
    "Keltner": (sig_keltner, {"n": [20, 50], "mult": [1.5, 2.5]}),
    "RSI-Umkehr": (sig_rsi_umkehr, {"n": [14, 7], "unten": [30, 20], "oben": [70, 80]}),
    "Bollinger-Umkehr": (sig_bollinger_umkehr, {"n": [20], "mult": [2.0, 2.5]}),
    "Bollinger-Ausbruch": (sig_bollinger_ausbruch, {"n": [20, 50], "mult": [2.0]}),
    "Momentum": (sig_momentum, {"n": [12, 48], "schwelle": [3, 8]}),
    "TJR": (sig_tjr, {}),
    # Ideen aus dem Ideen-Gedaechtnis (ideen.json)
    "Korridor-Umkehr": (sig_korridor_umkehr, {"n": [20, 50], "mult": [2.0, 3.0]}),
}

AUSSTIEGE = {"atr_mult": [1.5, 2.5], "ziel_r": [1.5, 2.0, 3.0]}
FILTER = [None, 200]                 # ohne Trendfilter / nur mit dem Trend (EMA 200)
RICHTUNGEN = ["beide", "nur_kauf"]   # nur_kauf = geht auf jedem normalen Konto


def einstellungen(familie):
    """Alle Parameter-Kombinationen einer Familie."""
    _, gitter = FAMILIEN[familie]
    if not gitter:
        return [{}]
    namen = list(gitter)
    out = []
    for werte in itertools.product(*(gitter[n] for n in namen)):
        p = dict(zip(namen, werte))
        if "schnell" in p and "langsam" in p and p["schnell"] >= p["langsam"]:
            continue
        out.append(p)
    return out


def alle_varianten():
    """Jede Variante = Familie + Einstellung + Ausstieg + Filter + Richtung."""
    out = []
    for familie in FAMILIEN:
        for p in einstellungen(familie):
            mults = [None] if familie == "TJR" else AUSSTIEGE["atr_mult"]
            for m, z, f, r in itertools.product(mults, AUSSTIEGE["ziel_r"], FILTER, RICHTUNGEN):
                out.append({"familie": familie, "p": p, "atr_mult": m, "ziel_r": z,
                            "trend_ema": f, "richtung": r})
    return out


def name(v, intervall):
    teile = [v["familie"]]
    if v["p"]:
        teile.append("(" + ", ".join(f"{a}={b}" for a, b in v["p"].items()) + ")")
    teile.append(intervall)
    if v["atr_mult"]:
        teile.append(f"Stop {v['atr_mult']}xATR")
    teile.append(f"Ziel {v['ziel_r']}R")
    if v["trend_ema"]:
        teile.append(f"+Trend EMA{v['trend_ema']}")
    if v["richtung"] == "nur_kauf":
        teile.append("NUR KAUF")
    return " ".join(teile)


def roh_signale(k, familie, p):
    """Gibt (richtungen, tjr_stops) zurueck."""
    c = [x["close"] for x in k]
    f, _ = FAMILIEN[familie]
    if familie == "TJR":
        return f(k, c, p)
    return f(k, c, p), None


def einstieg_bei(k, i, s, v, a, trend, tjr_stops):
    """Prueft, ob Variante v an Kerze i einsteigt. Gibt (kauf, einstieg, stop, ziel) oder None."""
    if not s[i]:
        return None
    kauf = s[i] > 0
    if v["richtung"] == "nur_kauf" and not kauf:
        return None
    if v["trend_ema"] and kauf != (k[i]["close"] > trend[i]):
        return None
    if tjr_stops is not None:
        if not tjr_stops[i]:
            return None
        einstieg, stop = tjr_stops[i]
    else:
        einstieg = k[i]["close"]
        stop = einstieg - v["atr_mult"] * a[i] * (1 if kauf else -1)
    risiko = abs(einstieg - stop)
    if risiko <= 0 or risiko / einstieg < 0.002:
        return None   # Stop zu eng, Gebuehren wuerden alles fressen
    ziel = einstieg + v["ziel_r"] * risiko * (1 if kauf else -1)
    return kauf, einstieg, stop, ziel


def trade_ergebnis(k, i, kauf, einstieg, stop, ziel):
    """Spielt den Trade ab Kerze i+1 durch. Gibt (R nach Gebuehren, Ende-Index)."""
    risiko = abs(einstieg - stop)
    gebuehr_r = 2 * GEBUEHR * einstieg / risiko
    ende = min(i + 1 + MAX_WARTEN, len(k))
    for j in range(i + 1, ende):
        x = k[j]
        if (kauf and x["low"] <= stop) or (not kauf and x["high"] >= stop):
            return -1 - gebuehr_r, j
        if (kauf and x["high"] >= ziel) or (not kauf and x["low"] <= ziel):
            return abs(ziel - einstieg) / risiko - gebuehr_r, j
    if ende >= len(k):
        return None, len(k) - 1      # noch offen, zaehlt nicht
    schluss = k[ende - 1]["close"]
    return (schluss - einstieg) / risiko * (1 if kauf else -1) - gebuehr_r, ende - 1
