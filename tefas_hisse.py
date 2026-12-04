# -*- coding: utf-8 -*-
"""
tefas_hisse.py — Hisse Analizi (tefas_gui.py "📊 Hisse Analizi" sayfası)

1 Teknik analiz & sinyal tarayıcı     2 Temel analiz (Piotroski, Altman Z, DuPont, FCF kalite, PEG, EV/FAVÖK, Graham, DCF, skor kartı)
3 Sektör içi göreli değerleme (KAP sektör sınıflaması)   4 Strateji backtest motoru (hisse ve fonlar)
5 Mevsimsellik & pairs                 6 Temettü kalitesi     7 KAP bildirimleri (geri alım, sermaye artırımı, ortaklık)
Veri: bilanço/gelir/nakit akımı → KAP (tefas_kap) → İş Yatırım → Yahoo Finance. Fiyat/hacim → Yahoo Finance (KAP'ta fiyat yoktur).
Not: Çıktılar bilgi amaçlıdır; yatırım tavsiyesi değildir. TMS 29 enflasyon muhasebesi oranları çarpıtabilir.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

import tefas_akilli as A
import tefas_arac as T
import tefas_kap as K

GUN = 252
_f = A._f


# ═══════════════════════════════════════════════════════════════════════════
# 1) TEKNİK ANALİZ
# ═══════════════════════════════════════════════════════════════════════════
def rsi(c: pd.Series, n: int = 14) -> pd.Series:
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    rs = up / dn.replace(0, np.nan)
    out = 100 - 100 / (1 + rs)
    return out.where(dn != 0, 100.0).where(up.notna())


def macd(c: pd.Series, f: int = 12, s: int = 26, sig: int = 9) -> pd.DataFrame:
    m = c.ewm(span=f, adjust=False).mean() - c.ewm(span=s, adjust=False).mean()
    sg = m.ewm(span=sig, adjust=False).mean()
    return pd.DataFrame({"macd": m, "sinyal": sg, "hist": m - sg})


def bollinger(c: pd.Series, n: int = 20, k: float = 2.0) -> pd.DataFrame:
    ma = c.rolling(n).mean()
    sd = c.rolling(n).std(ddof=0)
    return pd.DataFrame({"orta": ma, "ust": ma + k * sd, "alt": ma - k * sd})


def destek_direnc(h: pd.Series, l: pd.Series, c: pd.Series, w: int = 8, bak: int = 160) -> tuple[float | None, float | None]:
    """Son `bak` günde pivot dip/tepelerden fiyatın altındaki en yakın destek ve üstündeki en yakın direnç."""
    h, l = h.iloc[-bak:], l.iloc[-bak:]
    fiyat = float(c.iloc[-1])
    piv_l = [float(l.iloc[i]) for i in range(w, len(l) - w) if l.iloc[i] == l.iloc[i - w:i + w + 1].min()]
    piv_h = [float(h.iloc[i]) for i in range(w, len(h) - w) if h.iloc[i] == h.iloc[i - w:i + w + 1].max()]
    alt = [x for x in piv_l if x < fiyat]
    ust = [x for x in piv_h if x > fiyat]
    return (max(alt) if alt else None, min(ust) if ust else None)


def teknik_ozet(df: pd.DataFrame) -> dict | None:
    """OHLCV → son gün göstergeleri + sinyal listesi + bileşik skor (-100…+100)."""
    if df is None or len(df) < 60 or "Close" not in df.columns:
        return None
    c = df["Close"].astype(float)
    h = df["High"].astype(float) if "High" in df.columns else c
    l = df["Low"].astype(float) if "Low" in df.columns else c
    fiyat = float(c.iloc[-1])
    r = rsi(c)
    m = macd(c)
    bb = bollinger(c)
    s20, s50 = c.rolling(20).mean(), c.rolling(50).mean()
    s200 = c.rolling(200).mean() if len(c) >= 200 else pd.Series(np.nan, index=c.index)
    out = {"fiyat": fiyat, "rsi": float(r.iloc[-1]) if r.notna().iloc[-1] else None, "macd": float(m["macd"].iloc[-1]),
           "macd_sinyal": float(m["sinyal"].iloc[-1]), "macd_hist": float(m["hist"].iloc[-1]),
           "sma20": float(s20.iloc[-1]), "sma50": float(s50.iloc[-1]), "sma200": float(s200.iloc[-1]) if s200.notna().iloc[-1] else None,
           "bb_alt": float(bb["alt"].iloc[-1]), "bb_ust": float(bb["ust"].iloc[-1]),
           "gunluk_%": float((c.iloc[-1] / c.iloc[-2] - 1) * 100)}
    rng = bb["ust"].iloc[-1] - bb["alt"].iloc[-1]
    out["bb_pozisyon_%"] = float((fiyat - bb["alt"].iloc[-1]) / rng * 100) if rng > 0 else None
    if "Volume" in df.columns:
        v = df["Volume"].astype(float)
        ort = v.iloc[-21:-1].mean()
        sd = v.iloc[-21:-1].std(ddof=0)
        out["hacim_orani"] = float(v.iloc[-1] / ort) if ort and ort > 0 else None
        out["hacim_z"] = float((v.iloc[-1] - ort) / sd) if sd and sd > 0 else None
    out["destek"], out["direnc"] = destek_direnc(h, l, c)
    sig: list[dict] = []

    def ekle(ad, yon, aciklama):
        sig.append({"sinyal": ad, "yön": yon, "açıklama": aciklama})

    if out["rsi"] is not None:
        if out["rsi"] < 30:
            ekle("RSI aşırı satım", +1, f"RSI {out['rsi']:.0f} < 30: dönüş ihtimali")
        elif out["rsi"] > 70:
            ekle("RSI aşırı alım", -1, f"RSI {out['rsi']:.0f} > 70: ısınmış")
        else:
            ekle("RSI nötr", 0, f"RSI {out['rsi']:.0f}")
    cross_up = ((m["macd"] > m["sinyal"]) & (m["macd"].shift(1) <= m["sinyal"].shift(1))).iloc[-3:].any()
    cross_dn = ((m["macd"] < m["sinyal"]) & (m["macd"].shift(1) >= m["sinyal"].shift(1))).iloc[-3:].any()
    if cross_up:
        ekle("MACD al kesişimi", +1, "MACD sinyal çizgisini son 3 günde yukarı kesti")
    elif cross_dn:
        ekle("MACD sat kesişimi", -1, "MACD sinyal çizgisini son 3 günde aşağı kesti")
    else:
        ekle("MACD momentum", +1 if out["macd_hist"] > 0 else -1, "histogram " + ("pozitif" if out["macd_hist"] > 0 else "negatif"))
    if out["sma200"] is not None:
        if fiyat > out["sma50"] > out["sma200"]:
            ekle("Yükseliş trendi", +1, "fiyat > SMA50 > SMA200")
        elif fiyat < out["sma50"] < out["sma200"]:
            ekle("Düşüş trendi", -1, "fiyat < SMA50 < SMA200")
        else:
            ekle("Karışık trend", 0, "ortalamalar hizalı değil")
        gc = ((s50 > s200) & (s50.shift(1) <= s200.shift(1))).iloc[-10:].any()
        dc = ((s50 < s200) & (s50.shift(1) >= s200.shift(1))).iloc[-10:].any()
        if gc:
            ekle("Golden cross", +1, "SMA50, SMA200'ü son 10 günde yukarı kesti")
        if dc:
            ekle("Death cross", -1, "SMA50, SMA200'ü son 10 günde aşağı kesti")
    else:
        ekle("Trend (SMA50)", +1 if fiyat > out["sma50"] else -1, "fiyat SMA50 " + ("üstünde" if fiyat > out["sma50"] else "altında"))
    if fiyat < out["bb_alt"]:
        ekle("Bollinger alt bant altı", +1, "fiyat alt bandın altında (dönüş potansiyeli)")
    elif fiyat > out["bb_ust"]:
        ekle("Bollinger üst bant üstü", -1, "fiyat üst bandın üstünde (aşırı uzama)")
    if out.get("hacim_orani") and out["hacim_orani"] >= 2:
        ekle("Hacim anormalliği", +1 if out["gunluk_%"] > 0 else -1, f"hacim ortalamanın {out['hacim_orani']:.1f} katı; fiyat {'yükselişte' if out['gunluk_%'] > 0 else 'düşüşte'}")
    if out["destek"] and (fiyat - out["destek"]) / fiyat <= 0.02:
        ekle("Desteğe yakın", +1, f"destek {out['destek']:.2f} (%{(fiyat - out['destek']) / fiyat * 100:.1f} altında)")
    if out["direnc"] and (out["direnc"] - fiyat) / fiyat <= 0.02:
        ekle("Dirence yakın", -1, f"direnç {out['direnc']:.2f} (%{(out['direnc'] - fiyat) / fiyat * 100:.1f} üstünde)")
    oy = [s["yön"] for s in sig]
    out["skor"] = float(np.clip(np.mean(oy) * 100, -100, 100)) if oy else 0.0
    out["etiket"] = "Güçlü al" if out["skor"] >= 50 else "Al eğilimi" if out["skor"] >= 20 else "Güçlü sat" if out["skor"] <= -50 else "Sat eğilimi" if out["skor"] <= -20 else "Nötr"
    out["sinyaller"] = sig
    out["golden_cross"] = any(s["sinyal"] == "Golden cross" for s in sig)
    out["death_cross"] = any(s["sinyal"] == "Death cross" for s in sig)
    return out


def teknik_seriler(df: pd.DataFrame) -> dict:
    c = df["Close"].astype(float)
    return {"fiyat": pd.DataFrame({"Fiyat": c, "SMA20": c.rolling(20).mean(), "SMA50": c.rolling(50).mean(),
                                   "SMA200": c.rolling(200).mean(), "BB üst": bollinger(c)["ust"], "BB alt": bollinger(c)["alt"]}),
            "rsi": rsi(c).rename("RSI"), "macd": macd(c)}


# ═══════════════════════════════════════════════════════════════════════════
# 2) TEMEL ANALİZ
# ═══════════════════════════════════════════════════════════════════════════
def _d(a, b):
    return None if (a is None or b is None or b == 0) else a / b


def _kar(c):
    """Net kâr kalemi: KAP'ta 'DÖNEM KARI (ZARARI)' (azınlık dahil)."""
    return c.get("net_kar")


def piotroski(c: dict, p: dict | None) -> dict:
    """Piotroski F-skoru (0-9). p = önceki yıl. Hesaplanamayan testler 'None' olur ve skora katılmaz."""
    t = []

    def test(ad, deger, acik):
        t.append({"test": ad, "sonuç": (None if deger is None else bool(deger)), "açıklama": acik})
    roa = _d(_kar(c), c.get("toplam_varlik"))
    roa_p = _d(_kar(p), p.get("toplam_varlik")) if p else None
    test("1. ROA > 0", None if roa is None else roa > 0, f"ROA {_f(roa * 100 if roa is not None else None, 1)}%")
    ocf = c.get("ocf")
    test("2. Faaliyet nakit akışı > 0", None if ocf is None else ocf > 0, f"OCF {_f(ocf / 1e6 if ocf is not None else None, 0)} mn")
    test("3. ROA artışı", None if (roa is None or roa_p is None) else roa > roa_p, "önceki yıla göre")
    test("4. OCF > Net kâr (kâlite)", None if (ocf is None or _kar(c) is None) else ocf > _kar(c), "tahakkuk kalitesi")
    lev = _d((c.get("uv_borc") or 0) if c.get("uv_borc") is not None or c.get("uv_borc_kv") is not None else None, c.get("toplam_varlik"))
    lev_p = _d((p.get("uv_borc") or 0) if p and (p.get("uv_borc") is not None) else None, p.get("toplam_varlik") if p else None)
    test("5. Uzun vadeli borç/varlık azaldı", None if (lev is None or lev_p is None) else lev < lev_p, "kaldıraç düşüşü")
    cr = _d(c.get("donen_varlik"), c.get("kv_yukumluluk"))
    cr_p = _d(p.get("donen_varlik"), p.get("kv_yukumluluk")) if p else None
    test("6. Cari oran arttı", None if (cr is None or cr_p is None) else cr > cr_p, f"cari oran {_f(cr, 2)}")
    sc, sp_ = c.get("odenmis_sermaye"), (p or {}).get("odenmis_sermaye")
    test("7. Sermaye artırımı yok", None if (sc is None or sp_ is None) else sc <= sp_ * 1.001, "bedelsiz artış da testi düşürebilir")
    gm = _d(c.get("brut_kar"), c.get("hasilat"))
    gm_p = _d(p.get("brut_kar"), p.get("hasilat")) if p else None
    test("8. Brüt marj arttı", None if (gm is None or gm_p is None) else gm > gm_p, f"brüt marj {_f(gm * 100 if gm is not None else None, 1)}%")
    at = _d(c.get("hasilat"), c.get("toplam_varlik"))
    at_p = _d(p.get("hasilat"), p.get("toplam_varlik")) if p else None
    test("9. Varlık devir hızı arttı", None if (at is None or at_p is None) else at > at_p, "ciro/varlık")
    bil = [x for x in t if x["sonuç"] is not None]
    skor = sum(1 for x in bil if x["sonuç"])
    return {"skor": skor, "test_sayisi": len(bil), "testler": t,
            "etiket": ("Güçlü" if skor >= 7 else "Orta" if skor >= 4 else "Zayıf") if len(bil) >= 6 else "Yetersiz veri"}


def altman(c: dict) -> dict | None:
    """Altman Z'' (gelişen piyasa/üretim dışı): 6.56·X1+3.26·X2+6.72·X3+1.05·X4. >2.6 güvenli, 1.1–2.6 gri, <1.1 sıkıntı."""
    ta, tl = c.get("toplam_varlik"), c.get("toplam_yukumluluk")
    wc = (c["donen_varlik"] - c["kv_yukumluluk"]) if c.get("donen_varlik") is not None and c.get("kv_yukumluluk") is not None else None
    x1, x2, x3, x4 = _d(wc, ta), _d(c.get("birikmis_kar"), ta), _d(c.get("esas_kar"), ta), _d(c.get("ozkaynak"), tl)
    if None in (x1, x2, x3, x4):
        return None
    z = 6.56 * x1 + 3.26 * x2 + 6.72 * x3 + 1.05 * x4
    return {"z": z, "bolge": "Güvenli" if z > 2.6 else "Gri bölge" if z >= 1.1 else "Sıkıntı", "x": {"X1 işletme sermayesi/varlık": x1, "X2 birikmiş kâr/varlık": x2,
            "X3 FVÖK/varlık": x3, "X4 özkaynak/borç": x4}}


def net_borc(c: dict) -> float | None:
    if c.get("nakit") is None and c.get("kv_borc") is None and c.get("uv_borc") is None:
        return None
    return (c.get("kv_borc") or 0) + (c.get("uv_borc_kv") or 0) + (c.get("uv_borc") or 0) - (c.get("nakit") or 0)


def fcf(c: dict) -> float | None:
    if c.get("ocf") is None:
        return None
    return c["ocf"] - abs(c.get("capex") or 0)


def dupont(c: dict) -> dict | None:
    """3 aşamalı DuPont: ROE = Net Marj × Varlık Devir × Özkaynak Çarpanı."""
    nk, has, ta, oz = _kar(c), c.get("hasilat"), c.get("toplam_varlik"), c.get("ozkaynak")
    if not all(v is not None and v != 0 for v in (nk, has, ta, oz)):
        return None
    nm = nk / has
    at = has / ta
    em = ta / oz
    roe = nm * at * em
    return {
        "net_marj": nm, "varlik_devir": at, "ozkaynak_carpan": em, "roe": roe,
        "net_marj_%": nm * 100, "varlik_devir_x": at, "ozkaynak_carpan_x": em, "roe_%": roe * 100,
    }


def fcf_kalite(c: dict) -> dict:
    """FCF dönüşüm ve tahakkuk kalitesi."""
    nk, ocf_ = _kar(c), c.get("ocf")
    f_ = fcf(c)
    out = {
        "ocf_net_kar": _d(ocf_, nk) if (ocf_ is not None and nk and nk != 0) else None,
        "fcf_net_kar": _d(f_, nk) if (f_ is not None and nk and nk != 0) else None,
        "fcf_ocf": _d(f_, ocf_) if (f_ is not None and ocf_ and ocf_ != 0) else None,
    }
    # Basit quality: OCF > Net Kâr ve FCF > 0
    q = 0
    n = 0
    if out["ocf_net_kar"] is not None:
        n += 1
        if out["ocf_net_kar"] > 1:
            q += 1
    if f_ is not None:
        n += 1
        if f_ > 0:
            q += 1
    if out["fcf_net_kar"] is not None:
        n += 1
        if out["fcf_net_kar"] > 0.5:
            q += 1
    out["kalite_skor"] = q
    out["kalite_max"] = n
    out["etiket"] = ("Yüksek" if n and q / n >= 0.67 else "Orta" if n and q / n >= 0.34 else "Düşük") if n else "—"
    return out


def ic_buyume(c: dict, payout: float | None = None) -> float | None:
    """Sürdürülebilir büyüme ≈ ROE × (1 − payout). payout yoksa 0 varsayılır."""
    oz = c.get("ozkaynak")
    nk = _kar(c)
    if not oz or oz <= 0 or nk is None:
        return None
    roe = nk / oz
    p = 0.0 if payout is None else max(0.0, min(1.0, payout))
    return roe * (1 - p) * 100


def earnings_yield(o: dict) -> float | None:
    """Earnings Yield % = EBIT / EV (yoksa 1/F/K). Yüksek = ucuz."""
    ebit = o.get("ebitda")  # esas_kar + amort; yoksa net kâr yaklaşımı
    if ebit is None:
        ebit = o.get("eps") and o.get("pay") and (o["eps"] * o["pay"])
    ev = o.get("ev")
    if ebit is not None and ev and ev > 0:
        return (ebit / ev) * 100
    fk = o.get("fk")
    if fk and fk > 0:
        return (1 / fk) * 100
    return None


def magic_formula(o: dict) -> dict:
    """
    Greenblatt Magic Formula bileşenleri:
      - Earnings Yield = EBIT/EV
      - ROIC proxy = EBIT / (Özkaynak + Net Borç)  ≈  EBIT / EV'nin defter tarafı
    Tek hisse için ham değerler; sektör sıralaması _tab_sektor'da yapılır.
    """
    ey = earnings_yield(o)
    ebit = o.get("ebitda")
    invested = None
    if o.get("ozkaynak") is not None or o.get("net_borc") is not None:
        invested = (o.get("ozkaynak") or 0) + max(o.get("net_borc") or 0, 0)
    roic = (ebit / invested * 100) if (ebit is not None and invested and invested > 0) else o.get("roe_%")
    return {"earnings_yield_%": ey, "roic_%": roic}


def hisse_skor_karti(o: dict, pio: dict, alt: dict | None, bg: dict, fcf_k: dict, dup: dict | None) -> dict:
    """0-100 kalite + ucuzluk + momentum özet skoru (kural tabanlı)."""
    puan, max_p = 0.0, 0.0

    def ekle(val, iyi_yon, agirlik=10):
        nonlocal puan, max_p
        max_p += agirlik
        if val is None:
            return
        if iyi_yon == "yuksek":
            puan += agirlik * (1 if val > 0 else 0.3)
        elif iyi_yon == "dusuk":
            puan += agirlik * (1 if val < 15 else 0.5 if val < 25 else 0.2)
        elif iyi_yon == "skor":
            puan += agirlik * min(max(val / 9, 0), 1)

    ekle(pio.get("skor"), "skor", 15)
    if alt:
        z = alt.get("z")
        max_p += 10
        if z is not None:
            puan += 10 if z > 2.6 else 6 if z >= 1.1 else 2
    ekle(o.get("roe_%"), "yuksek", 10)
    ekle(o.get("fcf_verimi_%"), "yuksek", 10)
    ekle(o.get("fk"), "dusuk", 12)
    ekle(o.get("pd_dd"), "dusuk", 10)
    ekle(o.get("ev_favok"), "dusuk", 8)
    if fcf_k.get("kalite_max"):
        max_p += 10
        puan += 10 * (fcf_k["kalite_skor"] / max(fcf_k["kalite_max"], 1))
    if bg.get("eps_cagr_%") is not None:
        max_p += 8
        puan += 8 if bg["eps_cagr_%"] > 10 else 4 if bg["eps_cagr_%"] > 0 else 1
    if dup:
        max_p += 7
        puan += 7 if dup.get("roe_%", 0) > 12 else 3

    skor = round(100 * puan / max_p) if max_p else None
    etiket = "Güçlü" if skor and skor >= 70 else "Orta" if skor and skor >= 45 else "Zayıf" if skor is not None else "—"
    return {"skor": skor, "etiket": etiket, "detay_puan": round(puan, 1), "detay_max": round(max_p, 1)}


def oranlar(c: dict, fiyat: float | None, pay: float | None = None) -> dict:
    """Değerleme + kârlılık + finansal güç oranları. pay: pay adedi (yoksa ödenmiş sermaye/1 TL varsayımı)."""
    pay = pay or c.get("pay_sayisi")
    o: dict = {"pay": pay}
    mcap = fiyat * pay if (fiyat and pay) else None
    eps = _d(_kar(c), pay)
    bvps = _d(c.get("ozkaynak"), pay)
    nb = net_borc(c)
    ebitda = (c.get("esas_kar") + (c.get("amortisman") or 0)) if c.get("esas_kar") is not None else None
    ev = (mcap + nb) if (mcap is not None and nb is not None) else None
    o.update({"fiyat": fiyat, "piyasa_degeri": mcap, "eps": eps, "bvps": bvps, "net_borc": nb, "ev": ev, "ebitda": ebitda, "fcf": fcf(c),
              "fk": _d(fiyat, eps) if (eps and eps > 0) else None,
              "pd_dd": _d(mcap, c.get("ozkaynak")) if (c.get("ozkaynak") or 0) > 0 else None,
              "ev_favok": _d(ev, ebitda) if (ebitda and ebitda > 0) else None,
              "fcf_verimi_%": (_d(fcf(c), mcap) or 0) * 100 if (fcf(c) is not None and mcap) else None,
              "roe_%": (_d(_kar(c), c.get("ozkaynak")) or 0) * 100 if (c.get("ozkaynak") or 0) > 0 and _kar(c) is not None else None,
              "roa_%": (_d(_kar(c), c.get("toplam_varlik")) or 0) * 100 if _kar(c) is not None and c.get("toplam_varlik") else None,
              "brut_marj_%": (_d(c.get("brut_kar"), c.get("hasilat")) or 0) * 100 if c.get("brut_kar") is not None and c.get("hasilat") else None,
              "favok_marji_%": (_d(ebitda, c.get("hasilat")) or 0) * 100 if ebitda is not None and c.get("hasilat") else None,
              "net_marj_%": (_d(_kar(c), c.get("hasilat")) or 0) * 100 if _kar(c) is not None and c.get("hasilat") else None,
              "cari_oran": _d(c.get("donen_varlik"), c.get("kv_yukumluluk")),
              "borc_ozkaynak": _d(c.get("toplam_yukumluluk"), c.get("ozkaynak")) if (c.get("ozkaynak") or 0) > 0 else None,
              "net_borc_favok": _d(nb, ebitda) if (ebitda and ebitda > 0 and nb is not None) else None})
    return o


def cagr(yeni: float | None, eski: float | None, yil: int) -> float | None:
    if yeni is None or eski is None or eski <= 0 or yeni <= 0 or yil <= 0:
        return None
    return ((yeni / eski) ** (1.0 / yil) - 1) * 100


def buyume(yillar: list[dict]) -> dict:
    """yillar: yeni→eski. En eski ile en yeni arasındaki bileşik büyüme (%). Hisse başı kâr: pay değişimini hesaba katar."""
    if len(yillar) < 2:
        return {}
    y0, y1 = yillar[0], yillar[-1]
    n = max(int(y0.get("yil", 0)) - int(y1.get("yil", 0)), len(yillar) - 1)
    e0 = _d(_kar(y0), y0.get("pay_sayisi"))
    e1 = _d(_kar(y1), y1.get("pay_sayisi"))
    return {"ciro_cagr_%": cagr(y0.get("hasilat"), y1.get("hasilat"), n), "kar_cagr_%": cagr(_kar(y0), _kar(y1), n),
            "eps_cagr_%": cagr(e0, e1, n), "ozkaynak_cagr_%": cagr(y0.get("ozkaynak"), y1.get("ozkaynak"), n), "yil_sayisi": n}


def peg(fk: float | None, eps_buyume: float | None) -> float | None:
    return fk / eps_buyume if (fk and eps_buyume and eps_buyume > 0) else None


def graham_sayisi(eps: float | None, bvps: float | None) -> float | None:
    return math.sqrt(22.5 * eps * bvps) if (eps and bvps and eps > 0 and bvps > 0) else None


def dcf(fcf0: float | None, g: float, r: float, gt: float, net_borc_: float | None, pay: float | None, n: int = 5) -> float | None:
    """Hisse başı özkaynak değeri. g: n yıl büyüme, r: iskonto, gt: sonsuz büyüme. Nominal TL varsayımları."""
    if not fcf0 or fcf0 <= 0 or not pay or r <= gt:
        return None
    pv, f = 0.0, fcf0
    for t in range(1, n + 1):
        f *= (1 + g)
        pv += f / (1 + r) ** t
    tv = f * (1 + gt) / (r - gt)
    ev = pv + tv / (1 + r) ** n
    eq = ev - (net_borc_ or 0)
    return eq / pay if eq > 0 else None


def dcf_duyarlilik(fcf0, g, net_borc_, pay, iskontolar, sonsuzlar, n=5) -> pd.DataFrame:
    return pd.DataFrame({f"gt %{gt * 100:.0f}": [dcf(fcf0, g, r, gt, net_borc_, pay, n) for r in iskontolar] for gt in sonsuzlar},
                        index=[f"iskonto %{r * 100:.0f}" for r in iskontolar])


def fcf_tabani(yillar: list[dict], n: int = 3) -> float | None:
    v = [fcf(y) for y in yillar[:n]]
    v = [x for x in v if x is not None]
    return float(np.mean(v)) if v else None


def adil_deger(fiyat: float | None, *, graham: float | None, dcf_orta: float | None, dcf_dusuk: float | None, dcf_yuksek: float | None,
               sektor_fk: float | None, eps: float | None, hedef_fkpd: float | None = None) -> dict:
    """Yöntem tahminlerini toplar; medyan ve aralık verir. Heuristiktir."""
    tahmin = {}
    if graham:
        tahmin["Graham sayısı"] = graham
    if dcf_orta:
        tahmin["DCF (orta)"] = dcf_orta
    if sektor_fk and eps and eps > 0:
        tahmin["Sektör medyan F/K × EPS"] = sektor_fk * eps
    v = [x for x in tahmin.values() if x and x > 0]
    out = {"tahminler": tahmin, "n": len(v)}
    if not v:
        return out
    out["medyan"] = float(np.median(v))
    lo = [x for x in (dcf_dusuk, *v) if x]
    hi = [x for x in (dcf_yuksek, *v) if x]
    out["alt"], out["ust"] = float(min(lo)), float(max(hi))
    if fiyat:
        out["prim_iskonto_%"] = (fiyat / out["medyan"] - 1) * 100   # + pahalı, − ucuz
        out["durum"] = "Ucuz" if out["prim_iskonto_%"] < -20 else "Makul" if out["prim_iskonto_%"] <= 20 else "Pahalı"
    return out


# ═══════════════════════════════════════════════════════════════════════════
# 3) SEKTÖR İÇİ GÖRELİ DEĞERLEME
# ═══════════════════════════════════════════════════════════════════════════
def goreceli_deger(df: pd.DataFrame, hedef_ters: tuple[str, ...] = ("fk", "pd_dd", "ev_favok"), hedef_duz: tuple[str, ...] = ("roe_%", "favok_marji_%")) -> pd.DataFrame:
    """Sektör (grup) medyanına göre prim/iskonto ve ucuzluk skoru. df: kod + oran kolonları."""
    d = df.copy().reset_index(drop=True)
    for k in hedef_ters + hedef_duz:
        if k in d.columns:
            med = pd.to_numeric(d[k], errors="coerce").median()
            d[f"{k}_sektör_medyan"] = med
            d[f"{k}_prim_%"] = (pd.to_numeric(d[k], errors="coerce") / med - 1) * 100 if med and med > 0 else np.nan
    parcalar = [A._pct_rank(A._num(d, k), False) for k in hedef_ters if k in d.columns] + [A._pct_rank(A._num(d, k), True) for k in hedef_duz if k in d.columns]
    d["ucuzluk_skoru"] = pd.concat(parcalar, axis=1).mean(axis=1).round(0) if parcalar else np.nan
    return d.sort_values("ucuzluk_skoru", ascending=False).reset_index(drop=True)


# ═══════════════════════════════════════════════════════════════════════════
# 4) STRATEJİ BACKTEST MOTORU
# ═══════════════════════════════════════════════════════════════════════════
def _nav_from_ret(r: pd.Series) -> pd.Series:
    nav = 100 * (1 + r.fillna(0)).cumprod()
    return pd.concat([pd.Series([100.0], index=[r.index[0] - pd.Timedelta(days=1)]), nav])


def bt_alin_tut(px: pd.Series) -> pd.Series:
    return _nav_from_ret(px.pct_change().dropna())


def bt_sma(px: pd.Series, hizli: int = 50, yavas: int = 200, maliyet_bps: float = 20.0) -> dict:
    """Hızlı SMA > yavaş SMA iken pozisyonda, aksi halde nakitte. Sinyal ertesi gün uygulanır (ileriye bakış yok)."""
    r = px.pct_change().fillna(0)
    poz = (px.rolling(hizli).mean() > px.rolling(yavas).mean()).astype(float).shift(1).fillna(0)
    maliyet = poz.diff().abs().fillna(0) * maliyet_bps / 1e4
    sr = (poz * r - maliyet).iloc[yavas:]
    return {"nav": _nav_from_ret(sr), "islem": int(poz.diff().abs().sum()), "pozisyonda_%": float(poz.iloc[yavas:].mean() * 100)}


def bt_rsi(px: pd.Series, alt: float = 30, ust: float = 55, n: int = 14, maliyet_bps: float = 20.0) -> dict:
    """RSI < alt iken al, RSI > ust iken sat (ortalamaya dönüş)."""
    rr = rsi(px, n)
    poz, cur = [], 0.0
    for v in rr.shift(1):
        if v == v:
            if v < alt:
                cur = 1.0
            elif v > ust:
                cur = 0.0
        poz.append(cur)
    poz = pd.Series(poz, index=px.index)
    r = px.pct_change().fillna(0)
    sr = (poz * r - poz.diff().abs().fillna(0) * maliyet_bps / 1e4).iloc[n + 1:]
    return {"nav": _nav_from_ret(sr), "islem": int(poz.diff().abs().sum()), "pozisyonda_%": float(poz.iloc[n + 1:].mean() * 100)}


def bt_rotasyon(px: pd.DataFrame, lookback: int = 126, atla: int = 5, top_n: int = 5, rebalans: int = 21,
                maliyet_bps: float = 20.0, mutlak: bool = False) -> dict:
    """Momentum rotasyonu: her `rebalans` günde son `lookback` günlük (son `atla` gün hariç) getiriye göre en iyi N varlık, eşit ağırlık.
    mutlak=True → getirisi ≤0 olanlar yerine nakit. Ağırlıklar günlük sabit varsayılır; maliyet rebalans devrine uygulanır."""
    px = px.dropna(how="all").ffill()
    r = px.pct_change().fillna(0)
    mom = px.shift(atla) / px.shift(lookback) - 1
    w = pd.DataFrame(0.0, index=px.index, columns=px.columns)
    son = pd.Series(0.0, index=px.columns)
    devir = pd.Series(0.0, index=px.index)
    log = []
    for i in range(lookback, len(px), rebalans):
        m = mom.iloc[i].dropna()
        if mutlak:
            m = m[m > 0]
        sec = list(m.nlargest(top_n).index)
        yeni = pd.Series(0.0, index=px.columns)
        if sec:
            yeni[sec] = 1.0 / top_n if mutlak else 1.0 / len(sec)
        devir.iloc[i] = float((yeni - son).abs().sum())
        w.iloc[i:i + rebalans] = yeni.values
        son = yeni
        log.append({"tarih": px.index[i].date(), "seçilen": ", ".join(sec)})
    sr = ((w.shift(1) * r).sum(axis=1) - devir.shift(1).fillna(0) * maliyet_bps / 1e4).iloc[lookback + 1:]
    if sr.empty:
        return {"error": "Veri backtest için kısa."}
    return {"nav": _nav_from_ret(sr), "devir_toplam": float(devir.sum()), "rebalans_sayisi": len(log), "log": pd.DataFrame(log),
            "ortalama_pozisyon_sayisi": float((w > 0).sum(axis=1).iloc[lookback:].mean())}


def bt_metrik(navs: dict, rf: float = 0.40) -> pd.DataFrame:
    rows = []
    bench = navs.get("BIST100")
    for ad, nav in navs.items():
        m = A.seri_metrik(nav, rf, bench=None if ad == "BIST100" else bench)
        if m:
            rows.append({"seri": ad, **m})
    return pd.DataFrame(rows).set_index("seri") if rows else pd.DataFrame()


# ═══════════════════════════════════════════════════════════════════════════
# 5) MEVSİMSELLİK & PAIRS
# ═══════════════════════════════════════════════════════════════════════════
AY_ADLARI = {1: "Oca", 2: "Şub", 3: "Mar", 4: "Nis", 5: "May", 6: "Haz", 7: "Tem", 8: "Ağu", 9: "Eyl", 10: "Eki", 11: "Kas", 12: "Ara"}


def mevsimsellik(px: pd.Series) -> dict | None:
    """Takvim ayı bazında geçmiş getiri dağılımı. En az ~3 yıllık veri önerilir."""
    px = px.dropna()
    if len(px) < 300:
        return None
    ay_son = px.groupby([px.index.year, px.index.month]).last()
    ret = ay_son.pct_change().dropna() * 100
    tab = ret.unstack(level=1).reindex(columns=range(1, 13))
    tab.columns = [AY_ADLARI[c] for c in tab.columns]
    ozet = pd.DataFrame({"ortalama_%": tab.mean(), "medyan_%": tab.median(), "pozitif_oran_%": (tab > 0).mean() * 100, "gözlem": tab.count()})
    return {"tablo": tab, "ozet": ozet, "yil_sayisi": int(tab.shape[0])}


def pairs_tara(px: pd.DataFrame, kor_esik: float = 0.80, pencere: int = 252, top: int = 15, max_yari_omur: float = 60.0) -> pd.DataFrame:
    """Log fiyat farkı (hedge oranlı) z-skoru ve yarı ömür: |z| büyükse ayrışma, yarı ömür kısaysa ortalamaya dönüş umudu."""
    px = px.dropna(how="all").ffill().dropna(axis=1, thresh=pencere // 2).tail(pencere + 1).dropna()
    if px.shape[1] < 2 or len(px) < 60:
        return pd.DataFrame()
    lg = np.log(px)
    cr = px.pct_change().dropna().corr()
    rows = []
    kol = list(px.columns)
    for i, a in enumerate(kol):
        for b in kol[i + 1:]:
            if cr.loc[a, b] < kor_esik:
                continue
            x, y = lg[b].to_numpy(), lg[a].to_numpy()
            beta = float(np.cov(x, y, ddof=0)[0, 1] / np.var(x)) if np.var(x) > 0 else np.nan
            if not np.isfinite(beta):
                continue
            s = y - beta * x
            z = float((s[-1] - s.mean()) / s.std()) if s.std() > 0 else np.nan
            ds, lag = np.diff(s), s[:-1] - s[:-1].mean()
            bb = float(np.sum(lag * ds) / np.sum(lag ** 2)) if np.sum(lag ** 2) > 0 else np.nan
            ke = float(np.sqrt(np.sum((ds - bb * lag) ** 2) / max(len(ds) - 2, 1) / np.sum(lag ** 2))) if np.sum(lag ** 2) > 0 else np.nan
            hl = float(-math.log(2) / math.log(1 + bb)) if (np.isfinite(bb) and -1 < bb < 0) else float("inf")
            rows.append({"çift": f"{a}/{b}", "korelasyon": float(cr.loc[a, b]), "hedge_beta": beta, "z": z, "yarı_ömür_gün": hl,
                         "durağanlık_t": bb / ke if (ke and np.isfinite(ke) and ke > 0) else np.nan})
    out = pd.DataFrame(rows)
    if out.empty:
        return out
    out = out[(out["yarı_ömür_gün"] <= max_yari_omur) & out["z"].notna()]
    out["sinyal"] = np.where(out["z"] >= 2, "A pahalı / B ucuz", np.where(out["z"] <= -2, "A ucuz / B pahalı", ""))
    return out.reindex(out["z"].abs().sort_values(ascending=False).index).head(top).reset_index(drop=True)


# ═══════════════════════════════════════════════════════════════════════════
# 6) TEMETTÜ KALİTESİ
# ═══════════════════════════════════════════════════════════════════════════
def temettu_kalitesi(div: pd.Series | None, yillar: list[dict], fiyat: float | None, bugun: date | None = None) -> dict:
    """Yıllık DPS serisi, artış serisi, DPS CAGR, payout (T yılı temettüsü / T-1 yılı EPS) ve FCF karşılama."""
    bugun = bugun or date.today()
    if div is None or len(div) == 0:
        return {"var": False}
    yillik = div.groupby(div.index.year).sum()
    tam = yillik[yillik.index < bugun.year]
    if tam.empty:
        return {"var": True, "yillik": yillik, "tam_yil": 0}
    odeyen = 0
    for y in sorted(tam.index, reverse=True):
        if tam[y] > 0 and (y == tam.index.max() or (y + 1) in tam.index):
            if y == tam.index.max() or tam.get(y + 1, 0) > 0:
                odeyen += 1
                continue
        break
    seri = tam[tam > 0]
    artis = 0
    ys = sorted(seri.index, reverse=True)
    for i in range(len(ys) - 1):
        if seri[ys[i]] > seri[ys[i + 1]] * 1.0001 and ys[i] - ys[i + 1] == 1:
            artis += 1
        else:
            break
    ilk, son = (seri.index.min(), seri.index.max()) if len(seri) else (None, None)
    dps_cagr = cagr(float(seri[son]), float(seri[ilk]), int(son - ilk)) if (len(seri) >= 3 and son > ilk) else None
    ttm = float(div[(div.index > pd.Timestamp(bugun) - pd.Timedelta(days=365))].sum())
    out = {"var": True, "yillik": yillik, "tam_yil": int(len(tam)), "ardisik_odeme_yil": odeyen, "ardisik_artis_yil": artis,
           "dps_cagr_%": dps_cagr, "dps_ttm": ttm, "verim_%": ttm / fiyat * 100 if fiyat else None}
    pay_rows = []
    for fy in yillar:
        y = fy.get("yil")
        eps = _d(_kar(fy), fy.get("pay_sayisi"))
        dps_next = float(yillik.get(y + 1, 0.0)) if y is not None else 0.0
        if eps and eps > 0 and y is not None and (y + 1) in yillik.index:
            f_ = fcf(fy)
            pay_rows.append({"fy": y, "dps_ertesi_yil": dps_next, "eps": eps, "payout_%": dps_next / eps * 100,
                             "fcf_karsilama": (f_ / (dps_next * fy["pay_sayisi"])) if (f_ is not None and fy.get("pay_sayisi") and dps_next > 0) else None})
    out["payout"] = pd.DataFrame(pay_rows)
    if not out["payout"].empty:
        po = float(out["payout"]["payout_%"].iloc[0])
        fk = out["payout"]["fcf_karsilama"].iloc[0]
        out["sinif"] = ("⚠️ Riskli (payout>100% veya nakit akışı karşılamıyor)" if po > 100 or (fk is not None and fk == fk and fk < 1)
                        else "🏆 Düzenli artıran" if artis >= 3 and po <= 80 else "✅ Sürdürülebilir" if po <= 80 else "🟡 Yüksek payout")
    else:
        out["sinif"] = "ℹ️ Payout hesaplanamadı (EPS/nakit akışı verisi yok)"
    return out


# ═══════════════════════════════════════════════════════════════════════════
# Streamlit arayüzü
# ═══════════════════════════════════════════════════════════════════════════
def _fiyat(kod: str) -> float | None:
    s = T.yf_seri(f"{kod}.IS", 2)
    return float(s.iloc[-1]) if s is not None and len(s) else None


def _liste(c, key: str, varsayilan=None, etiket="Hisse kodları (boşluk/virgül ile)") -> list[str]:
    st = c.st
    txt = st.text_area(etiket, " ".join(varsayilan or T.VARSAYILAN_HISSELER), height=80, key=f"hs_{key}_liste",
                       help="Liste örnektir; güncel endeks bileşenleri için kendi listenizi girin.")
    kodlar = [x.strip().upper().replace(".IS", "") for x in txt.replace(",", " ").split() if x.strip()]
    sp = A._sanal_portfoy(c)
    mevcut = [str(k).upper() for k, v in (sp.get("pozisyonlar") or {}).items() if str(v.get("tur", "")).upper() == "HISSE"]
    if mevcut and st.checkbox(f"Portföyümdeki hisseleri de ekle ({len(mevcut)})", False, key=f"hs_{key}_ekle"):
        kodlar += [k for k in mevcut if k not in kodlar]
    return list(dict.fromkeys(kodlar))


def _kaynak_rozeti(tv: dict) -> str:
    return {"KAP": "🟢 KAP (resmî finansal rapor)",
            "İş Yatırım": "🟢 İş Yatırım (MaliTablo API)",
            "Yahoo Finance": "🟡 Yahoo Finance (yedek)"}.get(tv.get("kaynak"), "🔴 veri yok")


# ── 1) Teknik ───────────────────────────────────────────────────────────────
def _sinyal_tablosu(o: dict) -> pd.DataFrame:
    return pd.DataFrame([{"sinyal": s["sinyal"], "yön": {1: "🟢 al", -1: "🔴 sat", 0: "⚪ nötr"}[s["yön"]], "açıklama": s["açıklama"]} for s in o["sinyaller"]])


def _tab_teknik(c):
    st = c.st
    mod = st.radio("Mod", ["Tek hisse", "Sinyal tarayıcı"], horizontal=True, key="hs_t_mod")
    if mod == "Tek hisse":
        a1, a2 = st.columns([2, 1])
        kod = a1.text_input("Hisse kodu", "THYAO", key="hs_t_kod").strip().upper().replace(".IS", "")
        ay = a2.selectbox("Süre (ay)", [12, 24, 36], key="hs_t_ay")
        if st.button("📉 Analiz et", type="primary", key="hs_t_btn", use_container_width=True):
            df = T.yf_ohlcv(f"{kod}.IS", ay + 2)
            o = teknik_ozet(df) if df is not None else None
            st.session_state.hs_teknik = {"kod": kod, "df": df, "o": o}
        r = st.session_state.get("hs_teknik")
        if not r:
            return
        if not r["o"]:
            st.warning(f"{r['kod']} için yeterli fiyat verisi alınamadı (en az ~60 gün gerekir).")
            return
        o = r["o"]
        m1, m2, m3, m4, m5 = st.columns(5)
        m1.metric(r["kod"], _f(o["fiyat"], 2), f"{o['gunluk_%']:+.1f}%")
        m2.metric("Teknik skor", f"{o['skor']:+.0f}", o["etiket"])
        m3.metric("RSI(14)", _f(o["rsi"], 0))
        m4.metric("Destek", _f(o["destek"], 2))
        m5.metric("Direnç", _f(o["direnc"], 2))
        st.dataframe(_sinyal_tablosu(o), use_container_width=True, hide_index=True)
        ser = teknik_seriler(r["df"])
        st.caption("Fiyat, hareketli ortalamalar ve Bollinger bantları")
        st.line_chart(ser["fiyat"].tail(260))
        g1, g2 = st.columns(2)
        g1.caption("RSI")
        g1.line_chart(ser["rsi"].tail(260))
        g2.caption("MACD / sinyal")
        g2.line_chart(ser["macd"][["macd", "sinyal"]].tail(260))
        st.caption("⚠ Teknik göstergeler geçmiş fiyat/hacim davranışını özetler; tek başına al-sat kararı için yetersizdir.")
        return
    kodlar = _liste(c, "t")
    f1, f2 = st.columns(2)
    filtre = f1.selectbox("Filtre", ["Hepsi", "Al eğilimi (skor ≥ 20)", "Sat eğilimi (skor ≤ −20)", "Golden cross (son 10 gün)", "Death cross (son 10 gün)",
                                      "RSI aşırı satım (<30)", "RSI aşırı alım (>70)", "Hacim anormalliği (≥2x)"], key="hs_t_filtre")
    ay = f2.selectbox("Veri (ay)", [12, 24], key="hs_t_ay2")
    if st.button("🔍 Tara", type="primary", key="hs_t_tara", use_container_width=True) and kodlar:
        bar = st.progress(0.0, text="Hisse verileri alınıyor…")
        rows = []
        for i, k in enumerate(kodlar):
            o = teknik_ozet(T.yf_ohlcv(f"{k}.IS", ay + 2))
            bar.progress((i + 1) / len(kodlar), text=f"Hisse verileri alınıyor… {i + 1}/{len(kodlar)}")
            if o:
                rows.append({"kod": k, "fiyat": o["fiyat"], "günlük_%": o["gunluk_%"], "skor": o["skor"], "etiket": o["etiket"], "rsi": o["rsi"],
                             "macd_hist": o["macd_hist"], "hacim_oranı": o.get("hacim_orani"), "golden": o["golden_cross"], "death": o["death_cross"],
                             "sinyaller": ", ".join(s["sinyal"] for s in o["sinyaller"] if s["yön"] != 0)})
        bar.empty()
        st.session_state.hs_tarama = pd.DataFrame(rows)
    d = st.session_state.get("hs_tarama")
    if d is None:
        return
    if d.empty:
        st.warning("Hiçbir hisse için veri alınamadı (yfinance erişimi gerekir).")
        return
    maske = {"Hepsi": pd.Series(True, index=d.index), "Al eğilimi (skor ≥ 20)": d["skor"] >= 20, "Sat eğilimi (skor ≤ −20)": d["skor"] <= -20,
             "Golden cross (son 10 gün)": d["golden"], "Death cross (son 10 gün)": d["death"], "RSI aşırı satım (<30)": d["rsi"] < 30,
             "RSI aşırı alım (>70)": d["rsi"] > 70, "Hacim anormalliği (≥2x)": d["hacim_oranı"].fillna(0) >= 2}[filtre]
    st.caption(f"{int(maske.sum())} / {len(d)} hisse")
    st.dataframe(d[maske].sort_values("skor", ascending=False).drop(columns=["golden", "death"]).round(2), use_container_width=True, height=420)


# ── 2) Temel ────────────────────────────────────────────────────────────────
def _mn(v):
    return None if v is None else v / 1e6


def _tab_temel(c):
    st = c.st
    a1, a2, a3, a4 = st.columns([1.2, 1.4, 1, 1])
    kod = a1.text_input("Hisse kodu", "THYAO", key="hs_f_kod").strip().upper().replace(".IS", "")
    kaynak = a2.radio("Bilanço kaynağı", ["otomatik", "kap", "isyatirim", "yahoo"], horizontal=True, key="hs_f_kaynak",
                      format_func=lambda k: {"otomatik": "KAP → İşY → Yahoo", "kap": "Yalnız KAP",
                                             "isyatirim": "İş Yatırım", "yahoo": "Yalnız Yahoo"}[k])
    yil = a3.slider("Yıl sayısı", 2, 6, 4, key="hs_f_yil")
    pay_mn = a4.number_input("Pay adedi (mn, 0=otomatik)", 0.0, 1e6, 0.0, 10.0, key="hs_f_pay",
                             help="Otomatik: KAP ödenmiş sermayesi ÷ 1 TL nominal. Nominali farklı şirketlerde burada düzeltin.")
    if st.button("🧮 Temel analizi çalıştır", type="primary", key="hs_f_btn", use_container_width=True):
        with st.spinner("Finansal tablolar alınıyor…"):
            tv = K.temel_veri(kod, yillar=int(yil), kaynak=kaynak)
        st.session_state.hs_temel = {"kod": kod, "tv": tv, "fiyat": _fiyat(kod)}
    r = st.session_state.get("hs_temel")
    if not r:
        return
    tv, fiyat, kod = r["tv"], r["fiyat"], r["kod"]
    st.markdown(f"**{kod}** · veri kaynağı: {_kaynak_rozeti(tv)}" + (f" · {tv['sirket']['unvan']} · {tv['sirket'].get('alt_sektor', '')}" if tv.get("sirket") else ""))
    for u in tv.get("uyari", []):
        st.caption("ℹ " + u)
    yillar = tv.get("yillar") or []
    if not yillar:
        st.warning("Finansal tablo alınamadı.")
        return
    cur, prev = yillar[0], (yillar[1] if len(yillar) > 1 else None)
    pay = pay_mn * 1e6 if pay_mn else None
    o = oranlar(cur, fiyat, pay)
    st.caption(f"Son yıllık dönem: {cur.get('yil')} · fiyat: {_f(fiyat, 2)} ₺ · pay adedi: {_f((o['pay'] or 0) / 1e6, 1)} mn")
    m = st.columns(6)
    for col, (et, v, d_) in zip(m, [("F/K", o["fk"], 1), ("PD/DD", o["pd_dd"], 2), ("EV/FAVÖK", o["ev_favok"], 1), ("ROE %", o["roe_%"], 1),
                                    ("FCF verimi %", o["fcf_verimi_%"], 1), ("Piyasa değeri (mn ₺)", _mn(o["piyasa_degeri"]), 0)]):
        col.metric(et, _f(v, d_))
    if tv.get("finansal"):
        st.info("Finansal kuruluşlar (banka/sigorta) için F-skoru, Altman Z ve EV/FAVÖK uygulanmaz; yukarıdaki oranlar yaklaşıktır.")
    else:
        pio, alt = piotroski(cur, prev), altman(cur)
        bg = buyume(yillar)
        dup = dupont(cur)
        fk_ = fcf_kalite(cur)
        ib = ic_buyume(cur)
        skor = hisse_skor_karti(o, pio, alt, bg, fk_, dup)
        # Özet skor kartı
        s1, s2, s3, s4 = st.columns(4)
        s1.metric("Özet skor", f"{skor['skor']}/100" if skor["skor"] is not None else "—", skor["etiket"])
        s2.metric("Piotroski F", f"{pio['skor']}/{pio['test_sayisi']}", pio["etiket"])
        s3.metric("Altman Z''", _f(alt["z"], 2) if alt else "—", alt["bolge"] if alt else None)
        s4.metric("FCF kalite", f"{fk_['kalite_skor']}/{fk_['kalite_max']}", fk_["etiket"])
        n = st.columns(6)
        pg = peg(o["fk"], bg.get("eps_cagr_%"))
        n[0].metric("PEG", _f(pg, 2), help="F/K ÷ yıllık EPS büyümesi (%). Nominal TL büyüme enflasyonla şişkin olabilir.")
        n[1].metric("Borç/Özkaynak", _f(o["borc_ozkaynak"], 2))
        n[2].metric("Cari oran", _f(o["cari_oran"], 2))
        n[3].metric("Net borç/FAVÖK", _f(o["net_borc_favok"], 1))
        n[4].metric("İç büyüme %", _f(ib, 1), help="ROE × (1−payout). Sürdürülebilir büyüme tahmini.")
        n[5].metric("OCF/Net kâr", _f(fk_.get("ocf_net_kar"), 2), help=">1 nakit kalitesi iyi.")
        e1, e2, e3 = st.columns(3)
        with e1.expander("Piotroski testleri"):
            st.dataframe(pd.DataFrame(pio["testler"]).assign(sonuç=lambda x: x["sonuç"].map({True: "✅", False: "❌", None: "—"})), use_container_width=True, hide_index=True)
            st.caption("7. test: bedelsiz sermaye artırımı da 'artırım' sayılır — Türkiye'de sık görüldüğü için bu testi yorumlarken dikkatli olun.")
        with e2.expander("Altman Z'' bileşenleri"):
            if alt:
                st.dataframe(pd.DataFrame({"oran": alt["x"]}).round(3), use_container_width=True)
                st.caption("Eşikler: >2.6 güvenli · 1.1–2.6 gri bölge · <1.1 sıkıntı. Gelişen piyasa/üretim dışı sürümü; TMS 29 etkisiyle sapabilir.")
            else:
                st.caption("Hesaplanamadı (eksik kalem).")
        with e3.expander("DuPont (ROE kırılımı)"):
            if dup:
                st.dataframe(pd.DataFrame([{
                    "Net marj %": round(dup["net_marj_%"], 2),
                    "Varlık devir": round(dup["varlik_devir_x"], 2),
                    "Özkaynak çarpanı": round(dup["ozkaynak_carpan_x"], 2),
                    "ROE %": round(dup["roe_%"], 2),
                }]), use_container_width=True, hide_index=True)
                st.caption("ROE = Net marj × Varlık devir hızı × Özkaynak çarpanı (finansal kaldıraç).")
            else:
                st.caption("Hesaplanamadı (eksik kalem).")
        # Magic Formula + Earnings Yield vs faiz
        mf = magic_formula(o)
        ey = mf.get("earnings_yield_%")
        faiz = float(c.rf) * 100  # nominal risksiz (mevduat/politika)
        mf1, mf2, mf3, mf4 = st.columns(4)
        mf1.metric("Earnings Yield %", _f(ey, 1), help="EBIT/EV (yoksa 1/F/K). Yüksek = ucuz.")
        mf2.metric("ROIC proxy %", _f(mf.get("roic_%"), 1), help="EBIT / (Özkaynak + Net Borç). Magic Formula kalite ayağı.")
        fark_ey = (ey - faiz) if ey is not None else None
        mf3.metric("EY − Faiz (pp)", _f(fark_ey, 1),
                   help=f"Risksiz faiz ≈ %{faiz:.0f}. Pozitif → hisse getirisi faizden yüksek bekleniyor.")
        # Basit Magic yorum
        if ey is not None and mf.get("roic_%") is not None:
            if ey > faiz and mf["roic_%"] > 12:
                yorum = "Magic: ucuz + kaliteli"
            elif ey > faiz:
                yorum = "Ucuz ama ROIC sınırlı"
            elif mf["roic_%"] > 12:
                yorum = "Kaliteli ama pahalı"
            else:
                yorum = "Hem pahalı hem düşük ROIC"
        else:
            yorum = "—"
        mf4.metric("Magic yorum", yorum)
        st.caption(f"Greenblatt Magic Formula: yüksek Earnings Yield + yüksek ROIC. Faiz karşılaştırması mevcut risksiz oran ≈ **%{faiz:.0f}** ile yapıldı.")
        st.markdown("**Büyüme (bileşik, yıllık %)**")
        st.dataframe(pd.DataFrame([bg]).drop(columns=["yil_sayisi"]).round(1), use_container_width=True, hide_index=True)
        tabl = pd.DataFrame([{"yıl": y.get("yil"), "hasılat": _mn(y.get("hasilat")), "FAVÖK": _mn((y.get("esas_kar") or 0) + (y.get("amortisman") or 0)) if y.get("esas_kar") is not None else None,
                              "net kâr": _mn(y.get("net_kar")), "OCF": _mn(y.get("ocf")), "FCF": _mn(fcf(y)), "özkaynak": _mn(y.get("ozkaynak")),
                              "net borç": _mn(net_borc(y))} for y in yillar]).set_index("yıl")
        st.markdown("**Yıllık özet (mn ₺)**")
        st.dataframe(tabl.round(0), use_container_width=True)
        # ── adil değer ──
        st.markdown("### 🎯 Adil değer aralığı")
        rf = c.rf
        d1, d2, d3, d4 = st.columns(4)
        g0 = bg.get("ciro_cagr_%")
        g = d1.number_input("5 yıl FCF büyümesi %", -20.0, 150.0, float(np.clip(g0, 5, 60)) if g0 is not None else 25.0, 1.0, key="hs_f_g")
        r_ = d2.number_input("İskonto oranı %", 5.0, 120.0, float(round(rf * 100 + 5)), 1.0, key="hs_f_r",
                             help="Nominal TL için risksiz faiz + risk primi. Düşük/yüksek seçim sonucu çok değiştirir.")
        gt = d3.number_input("Sonsuz büyüme %", 0.0, 80.0, 25.0, 1.0, key="hs_f_gt")
        sek_fk = d4.number_input("Sektör F/K (0=yok)", 0.0, 500.0, float((st.session_state.get("hs_sektor") or {}).get("medyan_fk") or 0.0), 0.5, key="hs_f_sfk")
        fb = fcf_tabani(yillar)
        pay_ = o["pay"]
        orta = dcf(fb, g / 100, r_ / 100, gt / 100, o["net_borc"], pay_)
        dus = dcf(fb, g / 100 * 0.6, (r_ + 5) / 100, gt / 100 * 0.8, o["net_borc"], pay_)
        yuk = dcf(fb, g / 100 * 1.4, max(r_ - 5, gt + 1) / 100, gt / 100, o["net_borc"], pay_)
        gr = graham_sayisi(o["eps"], o["bvps"])
        av = adil_deger(fiyat, graham=gr, dcf_orta=orta, dcf_dusuk=dus, dcf_yuksek=yuk, sektor_fk=(sek_fk or None), eps=o["eps"])
        if av["n"]:
            k1, k2, k3, k4 = st.columns(4)
            k1.metric("Fiyat", _f(fiyat, 2))
            k2.metric("Adil değer (medyan)", _f(av["medyan"], 2))
            k3.metric("Aralık", f"{_f(av['alt'], 1)} – {_f(av['ust'], 1)}")
            k4.metric("Fiyat/adil değer", f"%{av['prim_iskonto_%']:+.0f}" if "prim_iskonto_%" in av else "—", av.get("durum"))
            st.dataframe(pd.DataFrame({"tahmin (₺/hisse)": av["tahminler"]}).round(2), use_container_width=True)
        else:
            st.warning("Adil değer için yeterli veri yok (EPS/özkaynak/FCF eksik veya negatif).")
        with st.expander("DCF duyarlılık tablosu (₺/hisse)"):
            if fb and pay_:
                st.dataframe(dcf_duyarlilik(fb, g / 100, o["net_borc"], pay_, [max(r_ - 10, 8) / 100, (r_ - 5) / 100, r_ / 100, (r_ + 5) / 100, (r_ + 10) / 100],
                                            [gt / 100 * 0.6, gt / 100 * 0.8, gt / 100, min(gt / 100 * 1.1, r_ / 100 - 0.01)]).round(1), use_container_width=True)
            st.caption("Küçük varsayım değişiklikleri sonucu çok değiştirir; DCF bir 'tahmin' değil, varsayımların aritmetik sonucudur.")
    st.caption("⚠ Yüksek enflasyon ve TMS 29 düzeltmeleri oranları/büyümeyi çarpıtabilir. Çıktılar bilgi amaçlıdır; yatırım tavsiyesi değildir.")


def _peer_radar(st, d: pd.DataFrame, hedef: str):
    """Hedef hisse vs sektör medyanı — Plotly radar (yüzdelik dilim, 0-100)."""
    try:
        import plotly.graph_objects as go
    except ImportError:
        st.caption("Radar için plotly gerekli (pip install plotly).")
        return
    # Düşük iyidir / yüksek iyidir
    metrikler = [
        ("fk", False, "F/K"),
        ("pd_dd", False, "PD/DD"),
        ("ev_favok", False, "EV/FAVÖK"),
        ("roe_%", True, "ROE %"),
        ("favok_marji_%", True, "FAVÖK marjı %"),
        ("borc_ozkaynak", False, "Borç/Özkaynak"),
    ]
    row = d[d["kod"] == hedef]
    if row.empty:
        return
    row = row.iloc[0]
    labels, hedef_vals, med_vals = [], [], []
    for col, higher_better, lab in metrikler:
        if col not in d.columns:
            continue
        s = pd.to_numeric(d[col], errors="coerce").dropna()
        if s.empty or pd.isna(row.get(col)):
            continue
        # Yüzdelik dilim (0-100); düşük-iyi metriklerde ters çevir
        pct = float((s < row[col]).mean() * 100)
        if not higher_better:
            pct = 100 - pct
        labels.append(lab)
        hedef_vals.append(round(pct, 1))
        med_vals.append(50.0)  # medyan = 50. yüzdelik
    if len(labels) < 3:
        return
    # Kapatmak için ilk noktayı tekrarla
    labels_c = labels + [labels[0]]
    hedef_c = hedef_vals + [hedef_vals[0]]
    med_c = med_vals + [med_vals[0]]
    fig = go.Figure()
    fig.add_trace(go.Scatterpolar(r=hedef_c, theta=labels_c, fill="toself", name=str(hedef),
                                  line_color="#3b82f6"))
    fig.add_trace(go.Scatterpolar(r=med_c, theta=labels_c, fill="toself", name="Sektör medyanı",
                                  line_color="#94a3b8", opacity=0.5))
    fig.update_layout(
        polar=dict(radialaxis=dict(visible=True, range=[0, 100])),
        showlegend=True, template="plotly_dark", height=380,
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        title=f"{hedef} vs sektör (yüzdelik dilim, 100=en iyi)",
        margin=dict(t=50, b=30, l=40, r=40),
    )
    st.plotly_chart(fig, use_container_width=True)
    st.caption("Radar eksenleri yüzdelik dilimdir (0–100). Dışa doğru = sektöre göre daha iyi. "
               "F/K, PD/DD, EV/FAVÖK ve borç için düşük değer = yüksek dilim.")


# ── 3) Sektör kıyası ────────────────────────────────────────────────────────
def _tab_sektor(c):
    st = c.st
    kap_ok = K.kap_hazir()
    secenek = ["KAP sektörü", "Kendi listem"] if kap_ok else ["Kendi listem"]
    mod = st.radio("Karşılaştırma grubu", secenek, horizontal=True, key="hs_s_mod")
    hedef = st.text_input("Vurgulanacak hisse (opsiyonel)", "", key="hs_s_hedef").strip().upper()
    if mod == "KAP sektörü":
        sek = K.sektorler()
        ana = st.selectbox("Ana sektör", sorted(sek["ana_sektor"].unique()), key="hs_s_ana")
        alt = st.selectbox("Alt sektör", sorted(sek.loc[sek["ana_sektor"] == ana, "alt_sektor"].unique()), key="hs_s_alt")
        peers = [e["ticker"] for e in K.sektor_hisseleri(alt_sektor=alt)]
        st.caption(f"{len(peers)} şirket (IFRS standart): " + ", ".join(peers[:40]))
        grup_adi = alt
        kodlar = peers
    else:
        kodlar = _liste(c, "s")
        grup_adi = "Özel liste"
    nmax = st.slider("En fazla şirket (süre için)", 3, 40, 15, key="hs_s_n")
    if hedef and hedef not in kodlar:
        kodlar = [hedef] + kodlar
    if st.button("🏭 Sektör kıyasını hesapla", type="primary", key="hs_s_btn", use_container_width=True) and kodlar:
        kodlar = list(dict.fromkeys(([hedef] if hedef else []) + kodlar))[:nmax]
        bar = st.progress(0.0, text="Şirketler analiz ediliyor…")
        rows = []
        for i, k in enumerate(kodlar):
            tv = K.temel_veri(k, yillar=2)
            fy = _fiyat(k)
            if tv["yillar"]:
                o = oranlar(tv["yillar"][0], fy)
                mf = magic_formula(o)
                rows.append({
                    "kod": k, "kaynak": tv["kaynak"], "fiyat": fy,
                    **{x: o[x] for x in ("fk", "pd_dd", "ev_favok", "roe_%", "favok_marji_%", "net_marj_%", "borc_ozkaynak", "piyasa_degeri")},
                    "earnings_yield_%": mf.get("earnings_yield_%"), "roic_%": mf.get("roic_%"),
                })
            bar.progress((i + 1) / len(kodlar), text=f"Şirketler analiz ediliyor… {i + 1}/{len(kodlar)}")
        bar.empty()
        if rows:
            d = goreceli_deger(pd.DataFrame(rows))
            # Magic Formula sıralaması: EY + ROIC yüzdelik ortalaması
            for col, yi in (("earnings_yield_%", True), ("roic_%", True)):
                if col in d.columns:
                    s = pd.to_numeric(d[col], errors="coerce")
                    d[f"{col}_rank"] = s.rank(ascending=yi, pct=True) * 100
            if "earnings_yield_%_rank" in d.columns and "roic_%_rank" in d.columns:
                d["magic_skor"] = (d["earnings_yield_%_rank"] + d["roic_%_rank"]) / 2
            fk = pd.to_numeric(d["fk"], errors="coerce")
            st.session_state.hs_sektor = {"df": d, "ad": grup_adi, "hedef": hedef, "medyan_fk": float(fk[fk > 0].median()) if (fk > 0).any() else None}
        else:
            st.session_state.hs_sektor = {"df": pd.DataFrame(), "ad": grup_adi, "hedef": hedef, "medyan_fk": None}
    r = st.session_state.get("hs_sektor")
    if not r:
        return
    d = r["df"]
    if d.empty:
        st.warning("Hiçbir şirket için finansal veri alınamadı.")
        return
    st.markdown(f"**{r['ad']}** · {len(d)} şirket · medyan F/K: {_f(r['medyan_fk'], 1)}")
    cols = [x for x in ("kod", "kaynak", "ucuzluk_skoru", "magic_skor", "earnings_yield_%", "roic_%",
                        "fk", "fk_prim_%", "pd_dd", "pd_dd_prim_%", "ev_favok", "roe_%", "favok_marji_%", "borc_ozkaynak") if x in d.columns]
    st.dataframe(d[cols].sort_values("magic_skor" if "magic_skor" in d.columns else "ucuzluk_skoru", ascending=False).round(2),
                 use_container_width=True, height=420)
    if r["hedef"] and r["hedef"] in set(d["kod"]):
        h = d[d["kod"] == r["hedef"]].iloc[0]
        st.info(f"**{r['hedef']}**: ucuzluk skoru {_f(h['ucuzluk_skoru'], 0)}/100 · F/K sektör medyanına göre {_f(h.get('fk_prim_%'), 0)}% · "
                f"PD/DD {_f(h.get('pd_dd_prim_%'), 0)}% · ROE {_f(h.get('roe_%'), 1)}% (negatif prim = sektöre göre ucuz).")
        _peer_radar(st, d, r["hedef"])
    elif len(d) >= 2:
        # Hedef yoksa en ucuz skoru olanı vurgula
        if "ucuzluk_skoru" in d.columns and d["ucuzluk_skoru"].notna().any():
            top = d.loc[d["ucuzluk_skoru"].idxmax(), "kod"]
            st.caption(f"Radar için en yüksek ucuzluk skorlu hisse seçildi: **{top}**")
            _peer_radar(st, d, top)
    st.caption("Ucuzluk skoru: düşük F/K, PD/DD, EV/FAVÖK ve yüksek ROE/FAVÖK marjı yüzdeliklerinin ortalaması. Sektör içi küçük örneklemlerde sonuçlar oynak olabilir.")


# ── 4) Backtest ─────────────────────────────────────────────────────────────
def _tab_backtest(c):
    st = c.st
    a1, a2, a3 = st.columns(3)
    evren = a1.radio("Evren", ["Hisse listesi", "Akıllı portföy fonları"], key="hs_b_evren")
    strateji = a2.selectbox("Strateji", ["Momentum rotasyonu", "SMA kesişimi (her varlıkta)", "RSI ortalamaya dönüş (her varlıkta)"], key="hs_b_str")
    ay = a3.selectbox("Test süresi (ay)", [12, 24, 36, 60], index=1, key="hs_b_ay")
    b1, b2, b3, b4 = st.columns(4)
    maliyet = b1.number_input("İşlem maliyeti (baz puan)", 0.0, 300.0, 20.0 if evren == "Hisse listesi" else 5.0, 5.0, key="hs_b_mal",
                              help="Her alım/satım için komisyon + kayma. 20 bps = %0,20")
    if strateji.startswith("Momentum"):
        lb = b2.slider("Geriye bakış (gün)", 20, 252, 126, key="hs_b_lb")
        topn = b3.slider("Seçilen varlık sayısı", 1, 15, 5, key="hs_b_top")
        reb = b4.slider("Yenileme (gün)", 5, 63, 21, key="hs_b_reb")
        mutlak = st.checkbox("Mutlak momentum filtresi (getirisi ≤0 olanlar yerine nakit)", False, key="hs_b_mut")
    elif strateji.startswith("SMA"):
        hz = b2.slider("Hızlı SMA", 5, 100, 50, key="hs_b_hz")
        yv = b3.slider("Yavaş SMA", 20, 300, 200, key="hs_b_yv")
    else:
        alt_ = b2.slider("Alım eşiği (RSI <)", 10, 45, 30, key="hs_b_alt")
        ust_ = b3.slider("Satım eşiği (RSI >)", 45, 90, 55, key="hs_b_ust")
    kodlar = _liste(c, "b") if evren == "Hisse listesi" else list((st.session_state.get("ak_sonuc") or {}).get("port", {}).get("weights", {}))
    if evren != "Hisse listesi" and not kodlar:
        st.info("Önce 🧠 Akıllı Portföy sayfasında bir portföy oluşturun.")
    if st.button("🧪 Backtest'i çalıştır", type="primary", key="hs_b_btn", use_container_width=True) and kodlar:
        bar = st.progress(0.0, text="Fiyatlar alınıyor…")
        seri = {}
        if evren == "Hisse listesi":
            for i, k in enumerate(kodlar):
                s = T.yf_seri(f"{k}.IS", ay + 14)
                if s is not None:
                    seri[k] = s
                bar.progress((i + 1) / len(kodlar))
        else:
            seri = A.serileri_getir(st, c.get_analiz, kodlar, periyod=ay + 14, ilerleme="Fon fiyatları alınıyor…")
        bar.empty()
        if len(seri) < 2 and not strateji.startswith(("SMA", "RSI")):
            st.warning("En az 2 varlık için fiyat gerekir.")
            return
        px = pd.DataFrame(seri).sort_index().ffill()
        gerek = (yv if strateji.startswith("SMA") else 60 if strateji.startswith("RSI") else lb) + 5
        px = px.iloc[-(int(ay * 21) + gerek):].dropna(axis=1, thresh=int(len(px.iloc[-(int(ay * 21) + gerek):]) * 0.8))
        navs, ek = {}, {}
        if strateji.startswith("Momentum"):
            res = bt_rotasyon(px, lb, 5, topn, reb, maliyet, mutlak)
            if res.get("error"):
                st.warning(res["error"])
                return
            navs["Momentum rotasyonu"] = res["nav"]
            ek = {"log": res["log"], "devir": res["devir_toplam"], "reb": res["rebalans_sayisi"]}
        else:
            per = {}
            for k in px.columns:
                rr = bt_sma(px[k].dropna(), hz, yv, maliyet) if strateji.startswith("SMA") else bt_rsi(px[k].dropna(), alt_, ust_, 14, maliyet)
                per[k] = rr
            navs["Strateji (eşit ağırlık)"] = _nav_from_ret(pd.DataFrame({k: v["nav"].pct_change() for k, v in per.items()}).mean(axis=1).dropna())
            ek = {"per": pd.DataFrame([{"kod": k, "işlem": v["islem"], "pozisyonda_%": v["pozisyonda_%"],
                                        "strateji_getiri_%": v["nav"].iloc[-1] - 100,
                                        "al_tut_getiri_%": (px[k].dropna().iloc[-1] / px[k].dropna().iloc[-len(v["nav"]) + 1] - 1) * 100} for k, v in per.items()])}
        bas = list(navs.values())[0].index[0]
        ortak = px[px.index >= bas].dropna(axis=1)
        if not ortak.empty:
            navs["Eşit ağırlık al-tut"] = _nav_from_ret(ortak.pct_change().dropna().mean(axis=1))
        if evren == "Hisse listesi":
            b = T.yf_seri("XU100.IS", ay + 14)
            if b is not None:
                b = b[b.index >= bas]
                if len(b) > 5:
                    navs["BIST100"] = _nav_from_ret(b.pct_change().dropna())
        st.session_state.hs_bt = {"navs": navs, "ek": ek, "strateji": strateji, "n": px.shape[1]}
    r = st.session_state.get("hs_bt")
    if not r:
        return
    st.markdown(f"**{r['strateji']}** · {r['n']} varlık")
    _btm = bt_metrik(r["navs"], c.rf)
    _btm = _btm.rename(columns={
        "getiri_%": "Getiri %", "yillik_%": "Yıllık %", "vol_%": "Vol %", "sharpe": "Sharpe", "sortino": "Sortino",
        "max_dd_%": "Maks DD %", "gun": "Gün", "beta": "Beta", "alpha_%": "Alpha %",
        "upside_capture_%": "Upside Cap %", "downside_capture_%": "Downside Cap %",
        "corr_bench": "Korelasyon", "tracking_error_%": "TE %",
    })
    _cols = [c for c in ["Getiri %", "Yıllık %", "Vol %", "Sharpe", "Sortino", "Maks DD %",
                         "Beta", "Alpha %", "Upside Cap %", "Downside Cap %", "Korelasyon", "TE %", "Gün"] if c in _btm.columns]
    st.dataframe(_btm[_cols].round(2), use_container_width=True)
    nav = pd.DataFrame({k: v.reindex(sorted(set().union(*[x.index for x in r["navs"].values()]))).ffill() for k, v in r["navs"].items()}).dropna()
    st.line_chart(nav.div(nav.iloc[0]).mul(100))
    ek = r["ek"]
    if "log" in ek:
        st.caption(f"{ek['reb']} yenileme · toplam devir {ek['devir']:.1f} (1.0 = tüm portföyün bir kez değişmesi)")
        with st.expander("Seçim geçmişi"):
            st.dataframe(ek["log"].tail(24), use_container_width=True)
    if "per" in ek:
        st.dataframe(ek["per"].round(1), use_container_width=True)
    st.warning("⚠ Evren **bugünkü** listeden seçildi (hayatta kalma yanlılığı): geçmişte listeden çıkan/batan hisseler yok, sonuçlar iyimser olabilir. "
               "Maliyet ve kayma gerçekte daha yüksek olabilir; geçmiş performans geleceği garanti etmez.")


# ── 5) Mevsimsellik & pairs ─────────────────────────────────────────────────
def _tab_mevsim(c):
    st = c.st
    mod = st.radio("Araç", ["Mevsimsellik", "Pairs (eşleştirme)"], horizontal=True, key="hs_m_mod")
    if mod == "Mevsimsellik":
        a1, a2 = st.columns([2, 1])
        kod = a1.text_input("Hisse kodu (endeks için XU100)", "THYAO", key="hs_m_kod").strip().upper()
        sembol = "XU100.IS" if kod == "XU100" else f"{kod.replace('.IS', '')}.IS"
        if st.button("📆 Mevsimselliği hesapla", type="primary", key="hs_m_btn", use_container_width=True):
            px_ = T.yf_seri(sembol, 62)
            st.session_state.hs_mevsim = {"kod": kod, "r": mevsimsellik(px_) if px_ is not None else None}
        m = st.session_state.get("hs_mevsim")
        if not m:
            return
        if not m["r"]:
            st.warning("En az ~300 işlem günü (≈1,5 yıl) veri gerekir; veri alınamadı.")
            return
        st.markdown(f"**{m['kod']}** · {m['r']['yil_sayisi']} yıl")
        T._renkli(st, m["r"]["tablo"].round(1), vmin=-15, vmax=15)
        oz = m["r"]["ozet"]
        st.dataframe(oz.round(1).T, use_container_width=True)
        iyi, kotu = oz["ortalama_%"].idxmax(), oz["ortalama_%"].idxmin()
        st.caption(f"En güçlü ay: **{iyi}** (ort. %{oz.loc[iyi, 'ortalama_%']:.1f}, pozitif oran %{oz.loc[iyi, 'pozitif_oran_%']:.0f}) · en zayıf: **{kotu}** (%{oz.loc[kotu, 'ortalama_%']:.1f}). "
                   "Az sayıda yıl olduğu için bu bir eğilim göstergesidir, kural değil.")
        return
    kodlar = _liste(c, "m")
    f1, f2 = st.columns(2)
    esik = f1.slider("Min. korelasyon", 0.5, 0.95, 0.80, 0.01, key="hs_m_kor")
    pen = f2.selectbox("Pencere (gün)", [126, 252, 504], index=1, key="hs_m_pen")
    if st.button("🔗 Pair'leri tara", type="primary", key="hs_m_pair", use_container_width=True) and kodlar:
        bar = st.progress(0.0, text="Fiyatlar alınıyor…")
        seri = {}
        for i, k in enumerate(kodlar):
            s = T.yf_seri(f"{k}.IS", 26)
            if s is not None:
                seri[k] = s
            bar.progress((i + 1) / len(kodlar))
        bar.empty()
        st.session_state.hs_pairs = pairs_tara(pd.DataFrame(seri), esik, int(pen)) if len(seri) >= 2 else pd.DataFrame()
    p = st.session_state.get("hs_pairs")
    if p is None:
        return
    if p.empty:
        st.info("Koşulları sağlayan çift bulunamadı (korelasyon eşiğini düşürmeyi deneyin).")
        return
    st.dataframe(p.round(2), use_container_width=True)
    st.caption("z: log fiyat farkının ortalamadan sapması (|z|>2 belirgin ayrışma). Yarı ömür: sapmanın yarısının kapanması için beklenen gün. "
               "Durağanlık t < −3 civarı ortalamaya dönüşü destekler. Pairs işlemi açığa satış/kaldıraç gerektirir; yapısal kopuşlarda ayrışma kapanmayabilir.")


# ── 6) Temettü kalitesi ─────────────────────────────────────────────────────
def _tab_temettu(c):
    st = c.st
    kodlar = _liste(c, "d", varsayilan=["THYAO", "TUPRS", "FROTO", "BIMAS", "ASELS", "EREGL", "SISE", "KCHOL"])
    if st.button("💵 Temettü kalitesini hesapla", type="primary", key="hs_d_btn", use_container_width=True) and kodlar:
        bar = st.progress(0.0, text="Temettü ve finansal veriler alınıyor…")
        sonuc = {}
        for i, k in enumerate(kodlar[:20]):
            tv = K.temel_veri(k, yillar=5)
            sonuc[k] = {"tq": temettu_kalitesi(T.yf_temettu(f"{k}.IS"), tv.get("yillar") or [], _fiyat(k)), "kaynak": tv.get("kaynak")}
            bar.progress((i + 1) / min(len(kodlar), 20))
        bar.empty()
        st.session_state.hs_div = sonuc
    r = st.session_state.get("hs_div")
    if not r:
        return
    rows = []
    for k, v in r.items():
        q = v["tq"]
        rows.append({"kod": k, "sınıf": q.get("sinif", "—") if q.get("var") else "temettü yok", "ardışık ödeme (yıl)": q.get("ardisik_odeme_yil"),
                     "ardışık artış (yıl)": q.get("ardisik_artis_yil"), "DPS CAGR %": q.get("dps_cagr_%"), "verim %": q.get("verim_%"),
                     "son payout %": (q["payout"]["payout_%"].iloc[0] if q.get("payout") is not None and not q["payout"].empty else None),
                     "bilanço": v["kaynak"]})
    st.dataframe(pd.DataFrame(rows).round(1), use_container_width=True)
    sec = st.selectbox("Ayrıntı", list(r), key="hs_d_sec")
    q = r[sec]["tq"]
    if q.get("var") and q.get("yillik") is not None:
        st.caption("Yıllık DPS (₺)")
        st.bar_chart(q["yillik"])
        if q.get("payout") is not None and not q["payout"].empty:
            st.dataframe(q["payout"].round(2), use_container_width=True)
    if K.kap_hazir() and st.button("🏛️ KAP temettü bildirimlerini göster", key="hs_d_kap"):
        df = K.bildirimler(sec, (date.today() - timedelta(days=1100)).isoformat(), date.today().isoformat(), ("Temettü",))
        st.dataframe(df, use_container_width=True) if not df.empty else st.info("KAP'ta bu dönemde temettü bildirimi bulunamadı ya da KAP'a erişilemedi.")
    st.caption("Payout = (T+1 yılında ödenen DPS) ÷ (T yılı EPS). EPS hesabında pay adedi KAP ödenmiş sermayesinden (1 TL nominal varsayımı) türetilir; "
               "bedelsiz artışlar geçmiş DPS karşılaştırmalarını bozabilir. Temettü tutarları Yahoo'dan, KAP bildirimleri doğrulama içindir.")


# ── 7) KAP bildirimleri ─────────────────────────────────────────────────────
def _tab_bildirim(c):
    st = c.st
    kodlar = _liste(c, "k", varsayilan=["THYAO", "ASELS", "SASA", "KCHOL"])
    a1, a2 = st.columns(2)
    gun = a1.selectbox("Dönem", [90, 180, 365, 730], index=2, format_func=lambda g: f"son {g} gün", key="hs_k_gun")
    konu = a2.multiselect("Konu", list(K.KONU_ANAHTAR), default=list(K.KONU_ANAHTAR), key="hs_k_konu")
    if st.button("🏛️ KAP bildirimlerini getir", type="primary", key="hs_k_btn", use_container_width=True) and kodlar:
        if not K.kap_hazir():
            st.session_state.hs_kap = {"hata": "KAP katmanı hazır değil (kap-mcp şirket listesi/ayrıştırıcı bulunamadı)."}
        else:
            bar = st.progress(0.0, text="KAP sorgulanıyor…")
            parca = []
            for i, k in enumerate(kodlar[:25]):
                d = K.bildirimler(k, (date.today() - timedelta(days=int(gun))).isoformat(), date.today().isoformat(), tuple(konu))
                if not d.empty:
                    parca.append(d)
                bar.progress((i + 1) / min(len(kodlar), 25))
            bar.empty()
            st.session_state.hs_kap = {"df": pd.concat(parca, ignore_index=True) if parca else pd.DataFrame(), "kodlar": kodlar[:25]}
    r = st.session_state.get("hs_kap")
    if not r:
        return
    if r.get("hata"):
        st.warning(r["hata"])
    else:
        d = r["df"]
        if d.empty:
            st.info("Seçilen dönem/konularda bildirim bulunamadı ya da KAP'a erişilemedi (Veri kaynağı sekmesinden test edin).")
        else:
            pv = d.pivot_table(index="hisse", columns="konu_grubu", values="konu", aggfunc="count", fill_value=0)
            st.markdown("**Özet (bildirim sayısı)**")
            st.dataframe(pv, use_container_width=True)
            try:
                st.dataframe(d, use_container_width=True, height=420, column_config={"link": st.column_config.LinkColumn("KAP")})
            except Exception:
                st.dataframe(d, use_container_width=True, height=420)
            bedel = d[(d["konu_grubu"] == "Sermaye artırımı") & (d["tür"] != "")]
            if not bedel.empty:
                st.caption("Sermaye artırımı türleri: " + ", ".join(f"{h} ({t})" for h, t in zip(bedel["hisse"], bedel["tür"]))[:300])
    with st.expander("Yahoo yedeği: bölünme/bedelsiz ve temettü geçmişi"):
        sec = st.text_input("Hisse", kodlar[0] if kodlar else "THYAO", key="hs_k_yf").strip().upper()
        if st.button("Yahoo'dan getir", key="hs_k_yfb"):
            sp, dv = T.yf_splits(f"{sec}.IS"), T.yf_temettu(f"{sec}.IS")
            st.write("Bölünme/bedelsiz (oran):")
            st.dataframe(sp.rename("oran").to_frame() if sp is not None else pd.DataFrame({"bilgi": ["veri yok"]}), use_container_width=True)
            st.write("Temettü (DPS):")
            st.dataframe(dv.tail(12).rename("DPS").to_frame() if dv is not None else pd.DataFrame({"bilgi": ["veri yok"]}), use_container_width=True)
    st.caption("KAP uç noktaları resmî API değildir; değişirse/erişilemezse bu sekme boş döner. Bildirimler bilgi amaçlıdır; kararlar için KAP'taki asıl metni okuyun.")


# ── Veri kaynağı ────────────────────────────────────────────────────────────
def _tab_kaynak(c):
    st = c.st
    d = K.durum()
    a, b, c3 = st.columns(3)
    a.metric("KAP ayrıştırıcı", "hazır ✅" if d["parser"] else "yok ❌")
    b.metric("KAP şirket listesi", d["sirket_sayisi"])
    c3.metric("Bilanço cache", f"{d['cache_dosya']} dosya")
    st.caption(f"kap-mcp klasörü: {d['paket'] or 'bulunamadı'}")
    if not d["parser"]:
        st.warning("KAP verisi için bir kez kurun: `pip install kap-mcp --no-deps` (Python < 3.12 ise `--ignore-requires-python` ekleyin). "
                   "Ayrıca `pandas`, `requests`, `lxml`, `openpyxl`/`xlrd` gerekir. Kurulmazsa bilanço verisi Yahoo Finance'ten alınır.")
    if st.button("🔬 KAP ve Yahoo erişimini test et", key="hs_v_test", use_container_width=True):
        ok, msg = K.erisim_testi()
        yf_ok = T.yf_seri("XU100.IS", 1, ttl_saat=0) is not None
        (st.success if ok else st.error)(f"KAP: {'erişilebiliyor' if ok else 'erişilemedi'} ({msg})")
        (st.success if yf_ok else st.error)("Yahoo Finance: " + ("erişilebiliyor" if yf_ok else "erişilemedi"))
    st.json({"KAP": d["log"], "Yahoo": T.YF_LOG})
    if st.button("🗑 KAP bilanço cache'ini sil", key="hs_v_sil"):
        n = 0
        for f in K.KLASOR.glob("*.json") if K.KLASOR.exists() else []:
            f.unlink()
            n += 1
        st.success(f"{n} dosya silindi")
    st.caption("Veri öncelik sırası: bilanço/gelir/nakit akımı → KAP, olmazsa Yahoo Finance. Fiyat ve hacim → Yahoo Finance (KAP'ta fiyat verisi yoktur). "
               "Bildirimler (temettü, geri alım, sermaye artırımı) → KAP.")


def _tab_sektor_tarama(c):
    """Çok sektörlü hisse taraması (İş Yatırım bilanço + Yahoo fiyat)."""
    st = c.st
    st.caption("Likit BIST örneklemi · İş Yatırım mali tablo · skor = ucuzluk %45 + kalite %35 + Magic %20. Banka (BDDK) formatı sınırlı.")
    SEKTOR = {
        "Bankacılık": ["AKBNK", "GARAN", "ISCTR", "YKBNK", "HALKB", "VAKBN"],
        "Holding": ["KCHOL", "SAHOL", "DOHOL", "AGHOL", "SISE"],
        "Ulaştırma": ["THYAO", "PGSUS", "CLEBI"],
        "Otomotiv": ["FROTO", "TOASO", "ASUZU", "OTKAR"],
        "Perakende/Gıda": ["BIMAS", "MGROS", "SOKM", "ULKER", "CCOLA", "AEFES"],
        "Enerji": ["TUPRS", "PETKM", "AYEN", "AKSEN", "ENJSA"],
        "Demir-Çelik": ["EREGL", "KRDMD", "IZMDC"],
        "Teknoloji/Telekom": ["ASELS", "TCELL", "TTKOM", "LOGO"],
        "Gayrimenkul": ["EKGYO", "ISGYO", "HLGYO"],
        "Sanayi": ["ARCLK", "VESTL", "TKFEN", "ENKAI"],
    }
    sec = st.multiselect("Sektörler", list(SEKTOR), default=list(SEKTOR), key="hs_st_sek")
    if st.button("🔎 Sektör taramasını çalıştır", type="primary", key="hs_st_btn", use_container_width=True) and sec:
        import urllib.request, json as _json
        def _px(kod):
            try:
                url = f"https://query1.finance.yahoo.com/v8/finance/chart/{kod}.IS?range=5d&interval=1d"
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                raw = _json.loads(urllib.request.urlopen(req, timeout=10).read())
                closes = raw["chart"]["result"][0]["indicators"]["quote"][0]["close"]
                vals = [x for x in closes if x is not None]
                return float(vals[-1]) if vals else None
            except Exception:
                return None
        rows, bar, total = [], st.progress(0.0), sum(len(SEKTOR[s]) for s in sec)
        i = 0
        for sek in sec:
            for kod in SEKTOR[sek]:
                i += 1
                bar.progress(i / max(total, 1), text=f"{kod}…")
                try:
                    tv = K.temel_veri(kod, yillar=2, kaynak="isyatirim")
                    if not tv.get("yillar"):
                        continue
                    cur = tv["yillar"][0]
                    fy = _px(kod)
                    o = oranlar(cur, fy)
                    mf = magic_formula(o)
                    prev = tv["yillar"][1] if len(tv["yillar"]) > 1 else None
                    pio = piotroski(cur, prev)
                    rows.append({
                        "sektör": sek, "kod": kod, "fiyat": fy,
                        "F/K": o.get("fk"), "PD/DD": o.get("pd_dd"), "EV/FAVÖK": o.get("ev_favok"),
                        "ROE_%": o.get("roe_%"), "EY_%": mf.get("earnings_yield_%"), "ROIC_%": mf.get("roic_%"),
                        "Piotroski": pio.get("skor"), "net_marj_%": o.get("net_marj_%"),
                        "borc_oz": o.get("borc_ozkaynak"),
                    })
                except Exception:
                    pass
        bar.empty()
        if not rows:
            st.warning("Veri alınamadı.")
            return
        d = pd.DataFrame(rows)

        def pr(s, yi=True):
            s = pd.to_numeric(s, errors="coerce")
            return s.rank(ascending=yi, pct=True) * 100

        d["ucuzluk"] = pr(d["F/K"], False).fillna(50) * 0.25 + pr(d["PD/DD"], False).fillna(50) * 0.20 + pr(d["EV/FAVÖK"], False).fillna(50) * 0.15 + pr(d["EY_%"], True).fillna(50) * 0.20 + pr(d["ROE_%"], True).fillna(50) * 0.20
        d["kalite"] = pr(d["ROE_%"], True).fillna(50) * 0.30 + pr(d["ROIC_%"], True).fillna(50) * 0.25 + pr(d["Piotroski"], True).fillna(50) * 0.25 + pr(d["net_marj_%"], True).fillna(50) * 0.20
        d["magic"] = pr(d["EY_%"], True).fillna(50) * 0.5 + pr(d["ROIC_%"], True).fillna(50) * 0.5
        d["toplam"] = d["ucuzluk"] * 0.45 + d["kalite"] * 0.35 + d["magic"] * 0.20
        d["sek_sira"] = d.groupby("sektör")["toplam"].rank(ascending=False, method="min").astype(int)
        d = d.sort_values(["sektör", "toplam"], ascending=[True, False])
        st.session_state.hs_sektor_tarama = d
    d = st.session_state.get("hs_sektor_tarama")
    if d is None or d.empty:
        return
    st.markdown("**Sektör liderleri**")
    lider = d[d["sek_sira"] <= 2][["sektör", "kod", "toplam", "F/K", "PD/DD", "ROE_%", "EY_%", "Piotroski"]].round(1)
    st.dataframe(lider, use_container_width=True, hide_index=True)
    st.markdown("**Genel Top 10**")
    st.dataframe(d.nlargest(10, "toplam")[["kod", "sektör", "toplam", "fiyat", "F/K", "PD/DD", "ROE_%", "EY_%", "ROIC_%", "Piotroski"]].round(1),
                 use_container_width=True, hide_index=True)
    with st.expander("Tüm sonuçlar"):
        st.dataframe(d.round(1), use_container_width=True, height=420)
    st.caption("Uç değerler (çok düşük F/K / çok yüksek EY) TMS 29 veya tek seferlik kâr olabilir — doğrulamadan işlem yapmayın.")


def render(st, core, get_analiz, sepet_ekle=None, download_excel_button=None, show_df=None, sanal_portfoy_getir=None, **_):
    st.header("📊 Hisse Analizi")
    c = A._Ctx(st, core, get_analiz, sepet_ekle, download_excel_button, show_df, sanal_portfoy_getir)
    kap = "🟢 KAP hazır" if K.kap_hazir() else "🟡 KAP kurulu değil → bilanço İşY/Yahoo"
    st.caption(f"Bilanço kaynağı: {kap} · fiyatlar: Yahoo · teknik · temel · sektör · tarama · backtest · mevsim · temettü · KAP")
    adlar = ["📉 Teknik", "🧮 Temel analiz", "🏭 Sektör kıyası", "🔎 Sektör tarama", "🧪 Backtest",
             "📆 Mevsimsellik & Pairs", "💵 Temettü kalitesi", "🏛️ KAP bildirimleri", "🔌 Veri kaynağı"]
    fns = [_tab_teknik, _tab_temel, _tab_sektor, _tab_sektor_tarama, _tab_backtest,
           _tab_mevsim, _tab_temettu, _tab_bildirim, _tab_kaynak]
    for tab, fn in zip(st.tabs(adlar), fns):
        with tab:
            try:
                fn(c)
            except Exception as e:
                st.error(f"Bu sekmede beklenmeyen hata: {e}")
    st.caption("⚠ Çıktılar bilgi amaçlıdır; yatırım tavsiyesi değildir. Geçmiş performans geleceği garanti etmez.")
