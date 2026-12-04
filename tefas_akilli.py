# -*- coding: utf-8 -*-
"""
tefas_akilli.py — Akıllı Portföy v2 (tefas_gui.py "🧠 Akıllı Portföy" sayfası)

Sekmeler
  🎯 Portföy & 20 Tavsiye : profil skoru, gerçek korelasyonlu çeşitlendirme, kovaryans ağırlıkları,
                            valör/komisyon/vergi görünümü, risk notları, serbest fon hariç tutma
  🧪 Geriye dönük test    : portföyün son 3-36 ayı; BIST100 / mevduat / TÜFE / eşit ağırlık kıyası
  🔁 Yeniden dengeleme    : "💼 Portföyüm" ile hedef portföyü karşılaştırıp AL/SAT/TUT listesi
  🎚️ Hedef bazlı kurulum  : "yıllık %X getiri, en fazla %Y düşüş" → uygun portföy araması
  💾 Kayıtlı & izleme     : portföyü kaydet, güncel getiri/katkı/kayma, yeni taramaya göre değişim

Mantık saf pandas/numpy (scipy varsa min-varyans / max-Sharpe için kullanılır, yoksa risk paritesine düşer).
Not: Geçmiş performans geleceği garanti etmez; çıktılar yatırım tavsiyesi değildir.
"""
from __future__ import annotations

import json
import math
import time
import uuid
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

try:  # diske kalıcı fiyat cache'i (yoksa yalnızca oturum cache'i kullanılır)
    import tefas_cache as _tc
except Exception:  # pragma: no cover
    _tc = None

GUN = 252
DEPO = Path(__file__).resolve().parent / "panel_data" / "akilli_portfoyler.json"
SANAL_PORTFOY = Path(__file__).resolve().parent / "panel_data" / "sanal_portfoy.json"

# ── Profiller ───────────────────────────────────────────────────────────────
# Ölçüt kataloğu: kolon → (etiket, yüksek_iyi_mi). "Özel" profilde kullanıcı bunlara kendi ağırlığını verir.
OZEL_METRIKLER: dict[str, tuple[str, bool]] = {
    "getiri_1a": ("1 aylık getiri", True), "getiri_3a": ("3 aylık getiri", True), "getiri_6a": ("6 aylık getiri", True),
    "getiri_1y": ("1 yıllık getiri", True), "getiri_3y": ("3 yıllık getiri", True),
    "reel_1y": ("Reel getiri (enflasyon sonrası)", True), "vs_mevduat": ("Mevduata göre fark", True),
    "sharpe": ("Sharpe (risk-ayarlı getiri)", True), "sortino": ("Sortino (aşağı yön)", True), "calmar": ("Calmar (getiri/düşüş)", True),
    "max_drawdown": ("Düşüş sığlığı (maks. düşüş)", True), "volatilite": ("Düşük oynaklık", False),
    "en_kotu_gun": ("Şok dayanıklılığı (en kötü gün)", True), "kazanma_orani": ("Pozitif gün oranı", True),
    "tutarlilik_skor": ("Tutarlılık", True), "likidite_skor": ("Likidite", True),
    "risk_skor": ("Temiz profil (düşük anomali)", False), "bist_korelasyon": ("BIST'ten bağımsızlık", False),
}


def _w(**kw) -> dict:
    return {k: (float(v), OZEL_METRIKLER[k][1]) for k, v in kw.items()}


def _prof(ikon, grup, risk, aciklama, w, *, n_fon=10, max_w=20, max_tur=3, yontem="skor_ters_vol", min_liq=20.0,
          max_rs=35.0, max_valor=0, max_bist=0.0) -> dict:
    return {"ikon": ikon, "grup": grup, "risk": risk, "aciklama": aciklama, "w": w, "max_tur": max_tur,
            "oneri": {"n_fon": n_fon, "max_w": max_w, "max_tur": max_tur, "yontem": yontem, "min_liq": min_liq,
                      "max_rs": max_rs, "max_valor": max_valor, "max_bist": max_bist}}


OZEL_ADI = "✍️ Özel (kendi ağırlıklarım)"

PROFILLER: dict[str, dict] = {
    # ── Risk iştahına göre ──
    "Sermaye Koruma": _prof("🛡️", "Risk iştahı", "Çok düşük",
        "Anaparayı korumak: en düşük oynaklık ve düşüş, yüksek likidite, kısa valör",
        _w(volatilite=.22, max_drawdown=.22, en_kotu_gun=.12, likidite_skor=.10, kazanma_orani=.10, risk_skor=.08,
           sortino=.06, vs_mevduat=.06, sharpe=.04),
        n_fon=12, max_w=15, max_tur=3, yontem="ters_vol", min_liq=40.0, max_rs=25.0, max_valor=2),
    "Muhafazakâr": _prof("🌱", "Risk iştahı", "Düşük",
        "Sermaye koruma: düşük düşüş, düşük oynaklık, yüksek likidite",
        _w(sharpe=.14, sortino=.12, max_drawdown=.18, volatilite=.14, en_kotu_gun=.08, kazanma_orani=.08,
           likidite_skor=.07, risk_skor=.07, getiri_1y=.05, reel_1y=.05, vs_mevduat=.02),
        n_fon=10, max_w=18, max_tur=3, min_liq=30.0, max_rs=30.0),
    "Temkinli": _prof("🌿", "Risk iştahı", "Düşük-orta",
        "Muhafazakârdan biraz daha getiri arayan: dengeli risk, istikrarlı kazanç",
        _w(sharpe=.14, sortino=.10, max_drawdown=.14, volatilite=.10, kazanma_orani=.08, getiri_1y=.08, reel_1y=.08,
           en_kotu_gun=.05, likidite_skor=.06, risk_skor=.06, vs_mevduat=.05, tutarlilik_skor=.06),
        n_fon=10, max_w=18, max_tur=3, min_liq=30.0, max_rs=30.0),
    "Dengeli": _prof("⚖️", "Risk iştahı", "Orta",
        "Getiri ile riskin dengesi: Sharpe, reel getiri ve düşüş birlikte",
        _w(sharpe=.15, sortino=.08, calmar=.07, getiri_1y=.11, reel_1y=.08, getiri_6a=.05, getiri_3a=.04,
           max_drawdown=.10, volatilite=.06, kazanma_orani=.06, en_kotu_gun=.04, likidite_skor=.05, risk_skor=.05,
           vs_mevduat=.03, tutarlilik_skor=.03)),
    "Büyüme": _prof("🌳", "Risk iştahı", "Orta-yüksek",
        "Orta-uzun vadeli büyüme: güçlü 1Y/3Y getiri, makul risk-ayarlı performans",
        _w(getiri_1y=.14, getiri_3y=.10, getiri_6a=.08, sharpe=.14, sortino=.08, calmar=.08, reel_1y=.08, max_drawdown=.06,
           tutarlilik_skor=.06, kazanma_orani=.05, likidite_skor=.05, risk_skor=.04, vs_mevduat=.04),
        n_fon=10, max_w=20, max_tur=4, min_liq=20.0, max_rs=40.0),
    "Agresif": _prof("🔥", "Risk iştahı", "Yüksek",
        "Getiri odaklı: momentum, yüksek 1Y/3A/6A getiri, kabul edilebilir risk",
        _w(getiri_1y=.18, getiri_6a=.10, getiri_3a=.10, getiri_1a=.05, getiri_3y=.07, reel_1y=.08, sharpe=.12, sortino=.06,
           calmar=.05, max_drawdown=.04, likidite_skor=.05, risk_skor=.05, kazanma_orani=.05),
        n_fon=10, max_w=22, max_tur=4, min_liq=15.0, max_rs=45.0),
    "Çok Agresif (Momentum)": _prof("🚀", "Risk iştahı", "Çok yüksek",
        "Kısa-orta vade momentumu kovalar: son 1/3/6 ay getirisi öne çıkar; düşüş kabul edilir",
        _w(getiri_1a=.14, getiri_3a=.22, getiri_6a=.22, getiri_1y=.14, reel_1y=.06, sharpe=.08, calmar=.04, likidite_skor=.05,
           risk_skor=.05),
        n_fon=8, max_w=25, max_tur=5, yontem="skor", min_liq=10.0, max_rs=50.0),
    # ── Hedefe / amaca göre ──
    "Enflasyon Koruma": _prof("💰", "Amaç", "Orta",
        "Alım gücünü korumak: enflasyon sonrası (reel) getiri ve mevduatı geçme öncelikli",
        _w(reel_1y=.28, vs_mevduat=.15, getiri_1y=.14, getiri_3y=.08, sharpe=.10, tutarlilik_skor=.08, max_drawdown=.07,
           likidite_skor=.05, risk_skor=.05)),
    "Mevduat Alternatifi (Kısa vade)": _prof("🏦", "Amaç", "Düşük",
        "Kısa vadeli nakit park etme: düşük oynaklık, yüksek likidite, mevduattan fazla ve istikrarlı getiri",
        _w(volatilite=.22, likidite_skor=.16, kazanma_orani=.14, vs_mevduat=.14, en_kotu_gun=.10, risk_skor=.08,
           max_drawdown=.08, sharpe=.08),
        n_fon=8, max_w=25, max_tur=2, yontem="ters_vol", min_liq=60.0, max_rs=20.0, max_valor=1),
    "Düşüş Korumalı": _prof("🧱", "Amaç", "Düşük-orta",
        "Kötü dönemlerde az kaybettiren: sığ düşüş, aşağı yön koruması, şok dayanıklılığı",
        _w(max_drawdown=.25, sortino=.18, en_kotu_gun=.14, calmar=.12, volatilite=.10, kazanma_orani=.06, sharpe=.08,
           likidite_skor=.04, risk_skor=.03),
        max_tur=3, min_liq=25.0, max_rs=30.0),
    "BIST'ten Bağımsız (Çeşitlendirici)": _prof("🧩", "Amaç", "Orta",
        "Borsa düşerken tampon olacak: BIST ile düşük korelasyonlu, yine de verimli fonlar",
        _w(bist_korelasyon=.35, sharpe=.15, max_drawdown=.12, sortino=.08, volatilite=.08, getiri_1y=.08, reel_1y=.06,
           likidite_skor=.04, risk_skor=.04),
        max_tur=4, max_bist=0.6),
    # ── Strateji / zaman ufku ──
    "Uzun Vade (3 Yıl+)": _prof("🏔️", "Strateji", "Orta",
        "Kalıcı performans: 3 yıllık getiri, tutarlılık ve getiri/düşüş dengesi",
        _w(getiri_3y=.25, tutarlilik_skor=.14, calmar=.12, sharpe=.12, max_drawdown=.10, getiri_1y=.08, reel_1y=.08,
           sortino=.06, risk_skor=.05)),
    "Kalite & Tutarlılık": _prof("📏", "Strateji", "Düşük-orta",
        "Düzenli kazandıran fonlar: yüksek pozitif gün oranı, istikrar, temiz risk profili",
        _w(tutarlilik_skor=.22, kazanma_orani=.16, sharpe=.16, sortino=.12, risk_skor=.10, max_drawdown=.08,
           volatilite=.08, likidite_skor=.08)),
    "Maks. Verimlilik (Sharpe)": _prof("🎯", "Strateji", "Orta",
        "Alınan riske göre en yüksek getiri: Sharpe/Sortino/Calmar ağırlıklı; ağırlıklar risk paritesiyle",
        _w(sharpe=.40, sortino=.20, calmar=.15, getiri_1y=.10, max_drawdown=.08, likidite_skor=.04, risk_skor=.03),
        yontem="erc", max_tur=3),
    OZEL_ADI: _prof("✍️", "Özel", "Sizin seçiminiz",
        "Ölçütlerin ağırlığını siz belirleyin (aşağıdaki kaydırıcılar)",
        _w(sharpe=.15, getiri_1y=.15, max_drawdown=.10, volatilite=.10, likidite_skor=.05)),
}


def profil_etiket(ad: str) -> str:
    p = PROFILLER.get(ad, {})
    return f"{p.get('ikon', '')} {ad} · risk: {p.get('risk', '—')}".strip()


def profil_ozet(ad: str, ozel: dict | None = None, n: int = 4) -> list[str]:
    """Profilde en yüksek ağırlıklı ölçütlerin etiketleri."""
    w = _ozel_w(ozel) if (ad == OZEL_ADI and ozel) else PROFILLER[ad]["w"]
    top = sorted(w.items(), key=lambda x: -x[1][0])[:n]
    return [OZEL_METRIKLER.get(k, (k, True))[0] for k, _ in top]


def _ozel_w(ozel: dict | None) -> dict:
    """{kolon: ağırlık(0-10)} → {kolon: (ağırlık, yüksek_iyi)}; sıfırlar atılır."""
    return {k: (float(v), OZEL_METRIKLER[k][1]) for k, v in (ozel or {}).items() if k in OZEL_METRIKLER and float(v) > 0}


AGIRLIK_YONTEMLERI = {
    "skor_ters_vol": "Skor × 1/Volatilite (önerilen, hızlı)",
    "skor": "Skor orantılı",
    "ters_vol": "Risk paritesi (1/Volatilite)",
    "esit": "Eşit ağırlık",
    "erc": "Risk paritesi — kovaryans (fiyat serisi)",
    "min_var": "Minimum varyans — kovaryans (fiyat serisi)",
    "max_sharpe": "Maks. Sharpe — kovaryans (fiyat serisi, aşırı uyum riski)",
}
COV_YONTEMLERI = ("erc", "min_var", "max_sharpe")

UYGUN = {"Düşük": "Muhafazakâr · Dengeli · Agresif", "Orta": "Dengeli · Agresif", "Yüksek": "Agresif"}

_TR = str.maketrans({"İ": "i", "I": "i", "ı": "i", "Ş": "s", "ş": "s", "Ğ": "g", "ğ": "g",
                     "Ü": "u", "ü": "u", "Ö": "o", "ö": "o", "Ç": "c", "ç": "c"})


# ═══════════════════════════════════════════════════════════════════════════
# Yardımcılar
# ═══════════════════════════════════════════════════════════════════════════
def _num(df: pd.DataFrame, col: str) -> pd.Series:
    if col not in df.columns:
        return pd.Series(np.nan, index=df.index)
    s = df[col]
    if isinstance(s, pd.DataFrame):
        s = s.iloc[:, 0]
    return pd.to_numeric(s, errors="coerce")


def _g(r, col):
    """Satırdan float (yoksa None)."""
    try:
        v = float(r.get(col))
        return None if v != v else v
    except (TypeError, ValueError):
        return None


def _pct_rank(s: pd.Series, yuksek_iyi: bool = True) -> pd.Series:
    s = pd.to_numeric(s, errors="coerce").replace([np.inf, -np.inf], np.nan)
    n = int(s.notna().sum())
    if n < 2:
        return pd.Series(np.nan, index=s.index)
    r = s.rank(pct=True, method="average")
    if not yuksek_iyi:
        r = 1.0 - r + 1.0 / n
    return (r * 100.0).clip(0, 100)


def _ascii_kucuk(x) -> str:
    return (str(x) if x is not None else "").translate(_TR).lower()


def _tur_kolonu(df: pd.DataFrame) -> str | None:
    for c in ("baskin_tur", "kategori", "tur"):
        if c in df.columns:
            return c
    return None


def _tur_degeri(r: pd.Series, col: str | None) -> str:
    if not col:
        return "genel"
    v = r.get(col)
    return str(v).strip().lower()[:40] if v is not None and str(v) not in ("", "nan", "None") else "diger"


def _ad(r) -> str:
    for c in ("ad", "fon_adi", "unvan"):
        v = r.get(c)
        if v is not None and str(v) not in ("", "nan"):
            return str(v)
    return str(r.get("kod", ""))


def _f(v, d: int = 1, suf: str = "") -> str:
    try:
        x = float(v)
        if x != x or x in (float("inf"), float("-inf")):
            return "—"
        return f"{x:,.{d}f}".replace(",", "X").replace(".", ",").replace("X", ".") + suf
    except (TypeError, ValueError):
        return "—"


def serbest_maske(df: pd.DataFrame) -> pd.Series:
    """Serbest fonları işaretler (kategori / tür / ad kolonlarında 'serbest' geçenler)."""
    m = pd.Series(False, index=df.index)
    for c in ("kategori", "baskin_tur", "tur", "ad", "fon_adi", "unvan"):
        if c in df.columns:
            col = df[c]
            if isinstance(col, pd.DataFrame):
                col = col.iloc[:, 0]
            m |= col.map(_ascii_kucuk).str.contains("serbest", regex=False)
    return m


# ═══════════════════════════════════════════════════════════════════════════
# 1) Bileşik akıllı skor + risk seviyesi
# ═══════════════════════════════════════════════════════════════════════════
def akilli_skor_hesapla(df: pd.DataFrame, profil: str = "Dengeli", ozel: dict | None = None) -> pd.DataFrame:
    """df'e akilli_skor_v2 (0-100), skor_kapsam (%), risk_pct, risk_seviye ekler.
    profil = OZEL_ADI ise `ozel` ({kolon: ağırlık 0-10}) kullanılır."""
    cfg = PROFILLER.get(profil) or PROFILLER["Dengeli"]
    w = _ozel_w(ozel) if (profil == OZEL_ADI and ozel) else cfg["w"]
    if not w:
        w = PROFILLER["Dengeli"]["w"]
    out = df.loc[:, ~df.columns.duplicated()].copy().reset_index(drop=True)
    toplam_w = sum(v[0] for v in w.values())
    num = pd.Series(0.0, index=out.index)
    den = pd.Series(0.0, index=out.index)
    for col, (wt, yi) in w.items():
        if col not in out.columns:
            continue
        p = _pct_rank(_num(out, col), yi)
        m = p.notna()
        num[m] += p[m] * wt
        den[m] += wt
    kapsam = den / toplam_w if toplam_w else den
    mevcut_w = sum(v[0] for c, v in w.items() if c in out.columns)
    esik = min(0.45, 0.6 * mevcut_w / toplam_w) if toplam_w else 0.0
    skor = (num / den.replace(0, np.nan)).where(kapsam >= max(esik, 0.05))
    out["akilli_skor_v2"] = skor.round(2)
    out["skor_kapsam"] = (kapsam * 100).round(0)

    vol_p = _pct_rank(_num(out, "volatilite"), True)
    dd_p = _pct_rank(_num(out, "max_drawdown"), False)
    rp = pd.concat([vol_p, dd_p], axis=1).mean(axis=1)
    out["risk_pct"] = rp.round(0)
    out["risk_seviye"] = pd.cut(rp, [-1, 33.34, 66.67, 101], labels=["Düşük", "Orta", "Yüksek"]).astype(object)
    return out


def profil_karsilastirma(df: pd.DataFrame, n: int = 3, min_likidite: float = 20.0) -> pd.DataFrame:
    """Her hazır profil için en iyi n fon (hızlı; fiyat serisi çekmez). Özel profil hariç."""
    rows = []
    for ad, p in PROFILLER.items():
        if ad == OZEL_ADI:
            continue
        sk = akilli_skor_hesapla(df, ad)
        h = havuz_sec(sk, min_likidite=min(min_likidite, p["oneri"]["min_liq"]), max_risk_skor=p["oneri"]["max_rs"])
        top = h.head(n)
        row = {"profil": f"{p['ikon']} {ad}", "risk": p["risk"], "grup": p["grup"]}
        for i in range(n):
            row[f"{i + 1}. fon"] = (f"{top.iloc[i]['kod']} ({top.iloc[i]['akilli_skor_v2']:.0f})" if i < len(top) else "—")
        row["havuz"] = len(h)
        row["ort_1y_%"] = float(_num(top, "getiri_1y").mean()) if len(top) else float("nan")
        row["ort_vol_%"] = float(_num(top, "volatilite").mean()) if len(top) else float("nan")
        row["ort_maksDD_%"] = float(_num(top, "max_drawdown").mean()) if len(top) else float("nan")
        rows.append(row)
    return pd.DataFrame(rows)


def havuz_sec(
    df: pd.DataFrame, *, min_likidite: float = 20.0, max_risk_skor: float | None = 35.0,
    max_bist_korr: float | None = None, max_valor: float | None = None,
) -> pd.DataFrame:
    """Kalite kapıları (kolon yoksa kapı atlanır). Çok az fon kalırsa gevşetilir."""
    w = df[df["akilli_skor_v2"].notna()].copy()
    if "kod" in w.columns:
        w = w.drop_duplicates(subset="kod")
    full = w.copy()
    if min_likidite and "likidite_skor" in w.columns:
        w = w[_num(w, "likidite_skor").fillna(0) >= min_likidite]
    if max_risk_skor is not None and "risk_skor" in w.columns:
        w = w[_num(w, "risk_skor").fillna(999) <= max_risk_skor]
    if max_bist_korr is not None and "bist_korelasyon" in w.columns:
        w = w[_num(w, "bist_korelasyon").abs().fillna(0) <= max_bist_korr]
    if max_valor is not None and "valor_geri_alis" in w.columns:
        w = w[_num(w, "valor_geri_alis").fillna(0) <= max_valor]
    if len(w) < 5:
        w = full[full["akilli_skor_v2"] >= full["akilli_skor_v2"].median()]
    return w.sort_values("akilli_skor_v2", ascending=False).reset_index(drop=True)


# ═══════════════════════════════════════════════════════════════════════════
# 2) Fiyat serileri, metrikler, kovaryans ağırlıkları
# ═══════════════════════════════════════════════════════════════════════════
def seri_hazirla(fd) -> pd.Series | None:
    """api.fiyat DataFrame'i (tarih, fiyat) → tarih indeksli fiyat serisi."""
    try:
        if fd is None or getattr(fd, "empty", True) or "fiyat" not in fd.columns:
            return None
        t = pd.to_datetime(fd["tarih"] if "tarih" in fd.columns else fd.index, errors="coerce")
        s = pd.Series(pd.to_numeric(fd["fiyat"], errors="coerce").to_numpy(), index=t).dropna()
        s = s[s.index.notna() & (s > 0)]
        if getattr(s.index, "tz", None) is not None:
            s.index = s.index.tz_localize(None)
        s.index = s.index.normalize()
        s = s.sort_index()
        s = s[~s.index.duplicated(keep="last")]
        return s if len(s) >= 5 else None
    except Exception:
        return None


def serileri_getir(st, get_analiz, kodlar, periyod: int = 13, ilerleme: str | None = "Fiyat serileri alınıyor…") -> dict:
    """Fon fiyat serilerini (cache'li) döndürür: {kod: Series}. periyod = ay."""
    cache = st.session_state.setdefault("ak_seri", {})
    kodlar = [str(k) for k in dict.fromkeys(kodlar)]
    todo = [k for k in kodlar if k not in cache or cache[k].get("periyod", 0) < periyod]
    if todo:
        bar = st.progress(0.0, text=ilerleme) if ilerleme else None
        analiz = None
        for i, k in enumerate(todo):
            s_disk = _tc.oku(f"fon_{k}", periyod, ttl_saat=12.0) if _tc else None
            if s_disk is not None:
                cache[k] = {"s": s_disk, "periyod": periyod, "t": time.time()}
            else:
                try:
                    analiz = analiz or get_analiz()
                    fd = analiz.api.fiyat(k, periyod=periyod)
                    s_new = seri_hazirla(fd)
                    if s_new is not None and _tc:
                        _tc.yaz(f"fon_{k}", s_new, periyod)
                    cache[k] = {"s": s_new, "periyod": periyod, "t": time.time()}
                except Exception:
                    s_old = _tc.oku(f"fon_{k}", periyod, bayat_ok=True) if _tc else None  # API yoksa bayat veri
                    cache[k] = {"s": s_old, "periyod": periyod, "t": time.time()}
            if bar is not None:
                bar.progress((i + 1) / len(todo), text=f"{ilerleme} {i + 1}/{len(todo)}")
        if bar is not None:
            bar.empty()
    return {k: cache[k]["s"] for k in kodlar if k in cache and cache[k].get("s") is not None}


def pencere_kes(px: pd.DataFrame, ay: int | None) -> pd.DataFrame:
    if not ay or px.empty:
        return px
    bas = px.index[-1] - pd.DateOffset(months=int(ay))
    return px[px.index >= bas]


def ortak_pencere(series: dict, ay: int | None = 12, min_gun: int = 60):
    """Serileri ortak tarih aralığına hizalar. İstenen pencerenin ~%75'ine ulaşmak için en genç fonları
    (fonların en az yarısını koruyarak) düşürür; hâlâ kısaysa min_gun'e kadar düşürmeye devam eder.
    → (fiyat DataFrame | None, düşen kodlar)"""
    if not series:
        return None, []
    px = pd.DataFrame({k: v for k, v in series.items() if v is not None}).sort_index()
    px = pencere_kes(px.dropna(how="all").ffill(), ay)
    ilk_n = px.shape[1]
    hedef_gun = int((ay or 12) * 21 * 0.75) if ay else min_gun
    hedef_gun = max(hedef_gun, min_gun)
    taban_n = max(2, int(math.ceil(0.5 * ilk_n)))
    dusen: list[str] = []

    def en_genc(frame):
        return str(frame.apply(lambda c: c.first_valid_index()).sort_values().index[-1])

    dna = px.dropna()
    while len(dna) < hedef_gun and px.shape[1] > taban_n:
        g = en_genc(px)
        dusen.append(g)
        px = px.drop(columns=g)
        dna = px.dropna()
    while len(dna) < min_gun and px.shape[1] > 2:
        g = en_genc(px)
        dusen.append(g)
        px = px.drop(columns=g)
        dna = px.dropna()
    if len(dna) < min_gun or dna.shape[1] < 1:
        return None, dusen
    return dna, dusen


def seri_metrik(nav: pd.Series, rf: float = 0.40, bench: pd.Series | None = None) -> dict:
    nav = pd.Series(nav).dropna()
    if len(nav) < 3:
        return {}
    r = nav.pct_change().dropna()
    toplam = float(nav.iloc[-1] / nav.iloc[0] - 1)
    yil = max((nav.index[-1] - nav.index[0]).days / 365.25, 1e-9)
    yillik = (1 + toplam) ** (1 / yil) - 1 if yil >= 0.25 and (1 + toplam) > 0 else toplam
    vol = float(r.std() * math.sqrt(GUN))
    dn = r[r < 0]
    dvol = float(dn.std() * math.sqrt(GUN)) if len(dn) > 2 else float("nan")
    dd = float((nav / nav.cummax() - 1).min())
    out = {
        "getiri_%": toplam * 100, "yillik_%": yillik * 100, "vol_%": vol * 100,
        "sharpe": (yillik - rf) / vol if vol > 0 else float("nan"),
        "sortino": (yillik - rf) / dvol if dvol and dvol == dvol and dvol > 0 else float("nan"),
        "max_dd_%": dd * 100, "gun": int(len(r)),
    }
    # Alpha / Beta / Capture (benchmark varsa)
    if bench is not None:
        bm = _alpha_beta_capture(nav, bench, rf)
        out.update(bm)
    return out


def _alpha_beta_capture(nav: pd.Series, bench: pd.Series, rf: float = 0.40) -> dict:
    """Günlük getirilerden beta, alpha (yıllık %), upside/downside capture."""
    a = pd.Series(nav).dropna().pct_change().dropna()
    b = pd.Series(bench).dropna().pct_change().dropna()
    d = pd.concat([a.rename("a"), b.rename("b")], axis=1).dropna()
    if len(d) < 40:
        return {}
    var_b = float(d["b"].var())
    if var_b <= 0:
        return {}
    cov = float(d["a"].cov(d["b"]))
    beta = cov / var_b
    # Jensen alpha (günlük → yıllık)
    rf_d = (1 + rf) ** (1 / GUN) - 1
    alpha_d = float(d["a"].mean() - (rf_d + beta * (d["b"].mean() - rf_d)))
    alpha_y = ((1 + alpha_d) ** GUN - 1) * 100
    # Capture ratios
    up = d[d["b"] > 0]
    dn = d[d["b"] < 0]
    up_cap = float(up["a"].mean() / up["b"].mean()) * 100 if len(up) > 5 and up["b"].mean() != 0 else float("nan")
    dn_cap = float(dn["a"].mean() / dn["b"].mean()) * 100 if len(dn) > 5 and dn["b"].mean() != 0 else float("nan")
    # Correlation & tracking error
    corr = float(d["a"].corr(d["b"]))
    te = float((d["a"] - d["b"]).std() * math.sqrt(GUN) * 100)
    return {
        "beta": beta, "alpha_%": alpha_y,
        "upside_capture_%": up_cap, "downside_capture_%": dn_cap,
        "corr_bench": corr, "tracking_error_%": te,
    }


def port_nav(rets: pd.DataFrame, w, rebalance: str = "gunluk") -> pd.Series:
    """Başlangıç=1 portföy değeri. rebalance: gunluk (sabit ağırlık) | aylik | yok (al-tut)."""
    w = np.asarray(w, dtype=float)
    w = w / w.sum()
    if rebalance == "gunluk":
        pr = pd.Series(rets.to_numpy() @ w, index=rets.index)
        nav = (1 + pr).cumprod()
    elif rebalance == "yok":
        nav = ((1 + rets).cumprod().to_numpy() @ w)
        nav = pd.Series(nav, index=rets.index)
    else:
        parcalar, taban = [], 1.0
        for _, g in rets.groupby([rets.index.year, rets.index.month]):
            seg = ((1 + g).cumprod().to_numpy() @ w) * taban
            parcalar.append(pd.Series(seg, index=g.index))
            taban = float(seg[-1])
        nav = pd.concat(parcalar)
    ilk = pd.Series([1.0], index=[rets.index[0] - pd.Timedelta(days=1)])
    return pd.concat([ilk, nav])


def _erc(cov: np.ndarray, iters: int = 800) -> np.ndarray:
    n = len(cov)
    w = np.ones(n) / n
    for _ in range(iters):
        rc = w * (cov @ w)
        hedef = rc.mean()
        yeni = w * np.sqrt(hedef / np.maximum(rc, 1e-18))
        yeni /= yeni.sum()
        if np.abs(yeni - w).max() < 1e-9:
            w = yeni
            break
        w = yeni
    return w


def _agirlik_sinirla(w: np.ndarray, max_w: float, n_iter: int = 60) -> np.ndarray:
    n = len(w)
    max_w = max(max_w, 1.0 / n + 1e-9)
    w = np.asarray(w, dtype=float)
    w = w / w.sum()
    for _ in range(n_iter):
        ustte = w > max_w
        if not ustte.any():
            break
        fazla = (w[ustte] - max_w).sum()
        w[ustte] = max_w
        alt = ~ustte
        if not alt.any() or w[alt].sum() <= 0:
            break
        w[alt] += fazla * w[alt] / w[alt].sum()
    return w / w.sum()


def kovaryans_agirlik(rets: pd.DataFrame, yontem: str, max_w: float, rf: float = 0.40) -> np.ndarray:
    """erc | min_var | max_sharpe. scipy yoksa ERC'ye düşer."""
    n = rets.shape[1]
    cov = rets.cov().to_numpy() * GUN
    cov = cov + np.eye(n) * 1e-8
    w = _erc(cov)
    if yontem in ("min_var", "max_sharpe") and n >= 2:
        try:
            from scipy.optimize import minimize
            cap = max(max_w, 1.0 / n + 1e-6)
            if yontem == "min_var":
                f = lambda x: float(x @ cov @ x)
            else:
                mu = ((1 + rets).prod().to_numpy()) ** (GUN / max(len(rets), 1)) - 1
                mu = 0.5 * mu + 0.5 * mu.mean()  # büzülme: aşırı uyumu azalt
                f = lambda x: -float((x @ mu - rf) / math.sqrt(max(x @ cov @ x, 1e-12)))
            res = minimize(f, w, method="SLSQP", bounds=[(0.0, cap)] * n,
                           constraints=[{"type": "eq", "fun": lambda x: x.sum() - 1.0}],
                           options={"maxiter": 300, "ftol": 1e-10})
            if res.success and np.isfinite(res.x).all():
                w = np.clip(res.x, 0, None)
        except Exception:
            pass
    return _agirlik_sinirla(np.clip(w, 1e-6, None), max_w)


def gercek_metrik(series: dict, weights: dict, *, ay: int = 12, rf: float = 0.40, rebalance: str = "gunluk") -> dict | None:
    """Gerçek fiyat serileriyle portföy metrikleri + korelasyon + çeşitlendirme."""
    kodlar = [k for k in weights if k in series]
    if len(kodlar) < 2:
        return None
    px, dusen = ortak_pencere({k: series[k] for k in kodlar}, ay, min_gun=60)
    if px is None or px.shape[1] < 2:
        return None
    rets = px.pct_change().dropna()
    kk = list(px.columns)
    w = np.array([weights[k] for k in kk], dtype=float)
    w = w / w.sum()
    nav = port_nav(rets, w, rebalance)
    m = seri_metrik(nav, rf)
    corr = rets.corr()
    iu = np.triu_indices(len(kk), k=1)
    ort_kor = float(np.nanmean(np.abs(corr.to_numpy()[iu]))) if len(kk) > 1 else float("nan")
    vol_i = rets.std().to_numpy() * math.sqrt(GUN)
    vol_p = rets.to_numpy() @ w
    vol_p = float(np.std(vol_p, ddof=1) * math.sqrt(GUN))
    m.update({
        "ort_korelasyon": ort_kor,
        "cesit_skor": float(max(0.0, min(100.0, (1 - ort_kor) * 100))),
        "efektif_n": float(1.0 / np.sum(w ** 2)),
        "cesit_orani": float((w * vol_i).sum() / vol_p) if vol_p > 0 else float("nan"),
        "kapsanan": len(kk), "toplam": len(weights), "dusen": dusen,
    })
    return {"metrik": m, "corr": corr, "nav": nav * 100.0, "kodlar": kk}


# ═══════════════════════════════════════════════════════════════════════════
# 3) Portföy oluşturma
# ═══════════════════════════════════════════════════════════════════════════
def _sec_korelasyonlu(havuz: pd.DataFrame, n_fon: int, max_tur: int, corr: pd.DataFrame | None,
                      max_korr: float | None) -> list:
    tcol = _tur_kolonu(havuz)
    esikler = [max_korr] if (corr is not None and max_korr) else [None]
    if esikler[0] is not None:
        esikler += [min(1.0, max_korr + 0.03 * i) for i in range(1, 12)]
    secilen: list = []
    for thr in esikler:
        secilen, sayac, kod_sec = [], {}, []
        for i, r in havuz.iterrows():
            kod = str(r["kod"])
            t = _tur_degeri(r, tcol)
            if sayac.get(t, 0) >= max_tur:
                continue
            if thr is not None and corr is not None and kod in corr.index:
                diger = [k for k in kod_sec if k in corr.columns]
                if diger and float(corr.loc[kod, diger].max()) > thr:
                    continue
            secilen.append(i)
            kod_sec.append(kod)
            sayac[t] = sayac.get(t, 0) + 1
            if len(secilen) >= n_fon:
                break
        if len(secilen) >= n_fon or thr is None:
            break
    return secilen


def portfoy_olustur(
    havuz: pd.DataFrame, *, n_fon: int = 10, max_w: float = 0.20, max_ayni_tur: int = 3,
    yontem: str = "skor_ters_vol", seri: dict | None = None, max_korr: float | None = 0.90,
    aday_n: int = 30, ay: int = 12, rf: float = 0.40,
) -> dict:
    if havuz is None or havuz.empty:
        return {"error": "Kalite kapılarından geçen fon yok — eşikleri gevşetin."}
    seri = seri or {}
    notlar_ek: list[str] = []

    corr_aday = None
    if len(seri) >= 5:
        pxa, _ = ortak_pencere(seri, ay, min_gun=60)
        if pxa is not None and pxa.shape[1] >= 3:
            corr_aday = pxa.pct_change().dropna().corr()
    aday = havuz.head(aday_n) if corr_aday is not None else havuz
    secilen = _sec_korelasyonlu(aday, n_fon, max_ayni_tur, corr_aday, max_korr)
    if len(secilen) < n_fon and corr_aday is not None:  # aday havuzu yetmedi → havuzun geri kalanı (tür sınırı korunur)
        tcol0 = _tur_kolonu(havuz)
        sayac0: dict = {}
        for i in secilen:
            t0 = _tur_degeri(havuz.loc[i], tcol0)
            sayac0[t0] = sayac0.get(t0, 0) + 1
        for i, r in havuz.iterrows():
            if i in secilen:
                continue
            t0 = _tur_degeri(r, tcol0)
            if sayac0.get(t0, 0) >= max_ayni_tur:
                continue
            secilen.append(i)
            sayac0[t0] = sayac0.get(t0, 0) + 1
            if len(secilen) >= n_fon:
                break
    sec = havuz.loc[secilen].copy().reset_index(drop=True)
    if sec.empty:
        return {"error": "Fon seçilemedi."}

    # ── Taban ağırlıklar (skor/volatilite) ──
    skor = _num(sec, "akilli_skor_v2").fillna(0).clip(lower=1).to_numpy(dtype=float)
    vol = _num(sec, "volatilite").abs().replace(0, np.nan)
    ters_vol = (1.0 / vol).fillna((1.0 / vol).median() if vol.notna().any() else 1.0).to_numpy(dtype=float)
    kullanilan = yontem
    if yontem == "esit":
        raw = np.ones(len(sec))
    elif yontem == "skor":
        raw = skor ** 2
    elif yontem == "ters_vol":
        raw = ters_vol
    else:
        raw = (skor ** 2) * ters_vol
    wts = _agirlik_sinirla(raw.astype(float), max_w)

    # ── Kovaryans tabanlı yöntemler ──
    if yontem in COV_YONTEMLERI:
        kodlar_s = sec["kod"].astype(str).tolist()
        px, dusen = ortak_pencere({k: seri[k] for k in kodlar_s if k in seri}, ay, min_gun=60)
        if px is not None and px.shape[1] >= 3:
            rets = px.pct_change().dropna()
            kc = list(px.columns)
            w_cov = kovaryans_agirlik(rets, yontem, max_w, rf)
            idx = [kodlar_s.index(k) for k in kc]
            pay = float(wts[idx].sum())
            yeni = wts.copy()
            yeni[idx] = w_cov * pay
            wts = _agirlik_sinirla(yeni, max_w)
            if len(kc) < len(kodlar_s):
                notlar_ek.append(f"ℹ {len(kodlar_s) - len(kc)} fonun fiyat geçmişi kısa/eksik olduğu için kovaryansa dahil edilmedi "
                                 "(skor/volatilite ağırlığı korundu).")
        else:
            kullanilan = "skor_ters_vol"
            notlar_ek.append("⚠ Kovaryans için yeterli fiyat serisi alınamadı; ağırlıklar skor×1/vol ile hesaplandı.")
    sec["agirlik_%"] = np.round(wts * 100, 2)
    wmap = dict(zip(sec["kod"].astype(str), wts))

    # ── Metrikler ──
    def wavg(col):
        s = _num(sec, col)
        m = s.notna()
        return float((s[m] * wts[m.to_numpy()]).sum() / wts[m.to_numpy()].sum()) if m.any() else None

    ozet = {
        "getiri_1y": wavg("getiri_1y"), "volatilite": wavg("volatilite"),
        "max_drawdown": wavg("max_drawdown"), "sharpe": wavg("sharpe"),
        "likidite": wavg("likidite_skor"), "bist_korr": wavg("bist_korelasyon"),
        "skor": wavg("akilli_skor_v2"), "valor": wavg("valor_geri_alis"),
        "giris_kom": wavg("giris_kom"), "cikis_kom": wavg("cikis_kom"),
    }
    ozet["max_valor"] = float(_num(sec, "valor_geri_alis").max()) if "valor_geri_alis" in sec.columns else None
    gercek = gercek_metrik(seri, wmap, ay=ay, rf=rf) if seri else None

    tcol = _tur_kolonu(sec)
    tur_dag: dict = {}
    for k, w_ in zip(sec.apply(lambda r: _tur_degeri(r, tcol), axis=1), wts):
        tur_dag[k] = tur_dag.get(k, 0.0) + float(w_) * 100
    tur_dag = {k: round(v, 1) for k, v in sorted(tur_dag.items(), key=lambda x: -x[1])}
    notlar = portfoy_notlari(sec, ozet, tur_dag, gercek) + notlar_ek
    return {"secili": sec, "weights": wmap, "ozet": ozet, "gercek": gercek, "tur_dagilim": tur_dag,
            "n": len(sec), "yontem": kullanilan, "notlar": notlar, "ay": ay}


def portfoy_notlari(sec: pd.DataFrame, ozet: dict, tur_dag: dict, gercek: dict | None = None) -> list[str]:
    n = []
    if tur_dag:
        k, v = next(iter(tur_dag.items()))
        if v > 60:
            n.append(f"⚠ Portföyün %{v:.0f}'i tek türde (**{k}**) — çeşitlendirmeyi artırın.")
    if ozet.get("likidite") is not None and ozet["likidite"] < 40:
        n.append("⚠ Ortalama likidite düşük — çıkış/valör süresine dikkat.")
    if ozet.get("bist_korr") is not None and abs(ozet["bist_korr"]) > 0.7:
        n.append(f"⚠ Portföy BIST ile yüksek korelasyonlu (ρ≈{ozet['bist_korr']:.2f}) — BIST düşüşünde birlikte düşebilir.")
    if ozet.get("max_drawdown") is not None and ozet["max_drawdown"] < -25:
        n.append(f"⚠ Ortalama maksimum düşüş {ozet['max_drawdown']:.1f}% — yüksek risk.")
    if ozet.get("max_valor") is not None and ozet["max_valor"] >= 3:
        n.append(f"ℹ En uzun geri alım valörü {ozet['max_valor']:.0f} gün — tüm portföyden çıkış bu kadar sürebilir.")
    if len(sec) < 6:
        n.append("ℹ Fon sayısı az; 8–12 fon daha dengeli dağılım sağlar.")
    if gercek:
        m = gercek["metrik"]
        if m.get("ort_korelasyon") is not None and m["ort_korelasyon"] > 0.6:
            n.append(f"⚠ Fonlar arası ortalama |korelasyon| {m['ort_korelasyon']:.2f} — aslında benzer riskleri taşıyor olabilirler.")
        if m.get("efektif_n") and m["efektif_n"] < 0.5 * len(sec):
            n.append(f"ℹ Ağırlıklar yoğun: efektif fon sayısı {m['efektif_n']:.1f} / {len(sec)}.")
        if m.get("kapsanan", 0) < m.get("toplam", 0):
            n.append(f"ℹ Gerçek metrikler {m['kapsanan']}/{m['toplam']} fon üzerinden (geçmişi kısa olanlar hariç).")
    else:
        n.append("ℹ Portföy metrikleri ağırlıklı ortalamadır (korelasyon etkisi yok); gerçek oynaklık genelde daha düşüktür. "
                 "Fiyat serisi ile hesaplamak için 'gerçek korelasyon' seçeneğini açın.")
    return n


def ekstra_kolonlar(df: pd.DataFrame) -> list[str]:
    """Valör / komisyon / maliyet / stopaj-vergi kolonlarını bulur."""
    cands = ["valor_geri_alis", "valor_alis", "giris_kom", "cikis_kom"]
    for c in df.columns:
        cl = _ascii_kucuk(c)
        if any(x in cl for x in ("stopaj", "vergi", "ter", "gider", "ucret", "maliyet")) and c not in cands:
            if cl in ("ter",) or "stopaj" in cl or "vergi" in cl or "gider" in cl or "ucret" in cl or "maliyet" in cl:
                cands.append(c)
    return [c for c in cands if c in df.columns]


# ═══════════════════════════════════════════════════════════════════════════
# 4) Risk notları + 20 tavsiye
# ═══════════════════════════════════════════════════════════════════════════
def risk_notlari(r, maks: int = 3) -> list[str]:
    """Bir fonun satırından öncelik sırasına göre kısa risk uyarıları."""
    n: list[tuple[int, str]] = []
    v = _g(r, "volatilite")
    if v is not None and v > 30:
        n.append((3, f"yüksek oynaklık (yıllık %{_f(v, 0)})"))
    d = _g(r, "max_drawdown")
    if d is not None and d < -20:
        n.append((5, f"geçmişte {_f(d, 0)}% düşüş görmüş"))
    ek = _g(r, "en_kotu_gun")
    if ek is not None and ek < -5:
        n.append((4, f"tek günde {_f(ek, 1)}% kayıp görmüş"))
    lk = _g(r, "likidite_skor")
    if lk is not None and lk < 30:
        n.append((6, "düşük likidite"))
    bk = _g(r, "bist_korelasyon")
    if bk is not None and bk > 0.7:
        n.append((2, f"BIST ile yüksek korelasyon (ρ={_f(bk, 2)})"))
    rs = _g(r, "risk_skor")
    if rs is not None and rs > 25:
        n.append((6, "anomali/ani hareket skoru yüksek"))
    va = _g(r, "valor_geri_alis")
    if va is not None and va >= 3:
        n.append((2, f"geri alım valörü {_f(va, 0)} gün"))
    for c in ("ter", "toplam_gider_orani", "yillik_maliyet"):
        t = _g(r, c)
        if t is not None and t > 2.5:
            n.append((2, f"yüksek maliyet (%{_f(t, 2)})"))
            break
    g1, g3 = _g(r, "getiri_1a"), _g(r, "getiri_3a")
    if (g1 is not None and g1 > 15) or (g3 is not None and g3 > 40):
        n.append((3, "kısa vadede sert yükseliş — geri çekilme riski"))
    kz = _g(r, "kazanma_orani")
    if kz is not None and kz < 50:
        n.append((1, f"günlerin yalnızca %{_f(kz, 0)}'i pozitif"))
    sh = _g(r, "sharpe")
    if sh is not None and sh < 0.5:
        n.append((1, "risk ayarlı getiri zayıf"))
    kp = _g(r, "skor_kapsam")
    if kp is not None and kp < 70:
        n.append((1, "bazı metrikler eksik, skor daha az güvenilir"))
    n.sort(key=lambda x: -x[0])
    return [t for _, t in n[:maks]]


def gelismis_filtre(
    df: pd.DataFrame,
    *,
    min_sharpe: float | None = None,
    max_dd: float | None = None,
    max_vol: float | None = None,
    min_kazanma: float | None = None,
    min_en_kotu: float | None = None,
    max_negatif_gun: float | None = None,
    min_sortino: float | None = None,
    kategori: list[str] | None = None,
    baskin_tur: list[str] | None = None,
    min_getiri_1y: float | None = None,
    serbest_haric: bool = True,
) -> pd.DataFrame:
    """Fon tarama için genişletilmiş filtre seti.
    max_negatif_gun: negatif gün oranı üst sınırı % (örn 55 → günlerin en fazla %55'i eksi).
    kazanma_orani yoksa 100 - negatif_gun türetilir.
    """
    out = df.copy()
    if serbest_haric and len(out):
        out = out.loc[~serbest_maske(out)].copy()
    if kategori:
        kol = next((c for c in ("kategori", "fon_kategori", "tur") if c in out.columns), None)
        if kol:
            want = {_ascii_kucuk(x) for x in kategori}
            out = out[out[kol].map(_ascii_kucuk).isin(want) | out[kol].map(_ascii_kucuk).apply(
                lambda s: any(w in s for w in want))]
    if baskin_tur:
        kol = _tur_kolonu(out)
        if kol:
            want = {_ascii_kucuk(x) for x in baskin_tur}
            out = out[out[kol].map(_ascii_kucuk).apply(lambda s: any(w in s for w in want))]
    rules = [
        ("sharpe", min_sharpe, True),
        ("max_drawdown", max_dd, True),   # max_dd genelde negatif; eşik -20 → daha az negatif olanlar
        ("volatilite", max_vol, False),
        ("sortino", min_sortino, True),
        ("getiri_1y", min_getiri_1y, True),
        ("en_kotu_gun", min_en_kotu, True),
    ]
    for col, esik, yuksek_iyi in rules:
        if esik is None or col not in out.columns:
            continue
        s = _num(out, col)
        out = out.loc[s >= float(esik) if yuksek_iyi else s <= float(esik)]
    # Kazanma / negatif gün
    if "kazanma_orani" in out.columns and min_kazanma is not None:
        out = out.loc[_num(out, "kazanma_orani") >= float(min_kazanma)]
    if max_negatif_gun is not None:
        if "negatif_gun_orani" in out.columns:
            out = out.loc[_num(out, "negatif_gun_orani") <= float(max_negatif_gun)]
        elif "kazanma_orani" in out.columns:
            out = out.loc[(100 - _num(out, "kazanma_orani")) <= float(max_negatif_gun)]
    return out.reset_index(drop=True)


def gundem_fon_yorumu(cfg: dict | None = None) -> dict:
    """Güncel piyasa rejimine göre kural tabanlı fon kategorisi önerisi (haber özetleriyle).
    Canlı haber çekmez; sabit gündem şablonları + cfg (TÜFE/faiz) ile çalışır.
    UI tarafında web araması sonucuyla zenginleştirilebilir.
    """
    tufe = float((cfg or {}).get("tufe_yillik") or 30)
    mevduat = float((cfg or {}).get("mevduat_yillik") or 40)
    # Rejim: yüksek reel faiz → para piyasası / kısa vadeli borçlanma; düşük reel → hisse/altın
    reel = mevduat - tufe
    if reel >= 8:
        rejim = "yuksek_reel_faiz"
        oneriler = [
            ("Para piyasası / likit fonlar", "Yüksek nominal faiz + sığ düşüş; nakit parkı için uygun"),
            ("Kısa vadeli borçlanma", "Faiz indirimi gecikirse de carry taşıyabilir"),
            ("Serbest / esnek (düşük vol)", "Yalnızca düşük MaxDD ve yüksek Sharpe ile"),
        ]
        kacin = ["Agresif hisse senedi fonları (yüksek beta)", "Kaldıraçlı / serbest spekülatif"]
        ozet = (f"Reel faiz yaklaşık %{reel:.0f} (mevduat {mevduat:.0f} − TÜFE {tufe:.0f}). "
                "Sıkı para politikası ve fon piyasası güven hassasiyeti döneminde likidite ve sığ düşüş öncelikli.")
    elif reel >= 0:
        rejim = "notr_reel"
        oneriler = [
            ("Değişken / dengeli fonlar", "Hisse + faiz karışımı ile orta yol"),
            ("Temettü / düşük beta hisse fonları", "Yükselişte katıl, düşüşte daha az kaybet"),
            ("Altın / kıymetli maden (küçük pay)", "Kur ve jeopolitik hedge"),
        ]
        kacin = ["Tek tema / tek sektör yoğun fonlar"]
        ozet = (f"Reel faiz sınırlı (%{reel:.0f}). Enflasyon ve TCMB adımları netleşene kadar çeşitlendirilmiş "
                "değişken/dengeli fonlar daha makul.")
    else:
        rejim = "negatif_reel"
        oneriler = [
            ("Hisse senedi fonları (kalite filtresiyle)", "Negatif reel faiz ortamında uzun vadeli hisse taşıma gerekçesi güçlenir"),
            ("Değişken fonlar", "Zamanlama riskini yumuşatır"),
            ("Altın fonları", "Enflasyon hedge"),
        ]
        kacin = ["Sadece para piyasası (satın alma gücü erir)"]
        ozet = (f"Reel faiz negatif (%{reel:.0f}). Uzun vadede hisse/altın ağırlığı artabilir; "
                "kısa vadede oynaklık yüksek kalabilir.")
    return {
        "rejim": rejim, "reel_faiz_%": reel, "tufe": tufe, "mevduat": mevduat,
        "ozet": ozet, "oneriler": oneriler, "kacin": kacin,
        "filtre_ipucu": {
            "yuksek_reel_faiz": dict(min_sharpe=0.3, max_dd=-12.0, max_vol=15.0, min_kazanma=48.0, max_negatif_gun=52.0),
            "notr_reel": dict(min_sharpe=0.2, max_dd=-25.0, max_vol=30.0, min_kazanma=42.0, max_negatif_gun=58.0),
            "negatif_reel": dict(min_sharpe=0.0, max_dd=-40.0, max_vol=50.0, min_kazanma=40.0, max_negatif_gun=60.0),
        }.get(rejim, {}),
    }


def _tavsiye_tanimlari(df: pd.DataFrame) -> list[dict]:
    ter_kol = next((c for c in ("ter", "toplam_gider_orani", "yonetim_ucreti", "yillik_maliyet") if c in df.columns), None)
    return [
        dict(k="genel", ikon="🏆", baslik="Genel şampiyon", col="akilli_skor_v2", yi=True,
             yorum=lambda r: f"Bileşik skor {_f(r.get('akilli_skor_v2'))}/100 — tüm kriterlerde dengeli"),
        dict(k="sharpe", ikon="⚖️", baslik="Risk-ayarlı getiri lideri", col="sharpe", yi=True,
             yorum=lambda r: f"Sharpe {_f(r.get('sharpe'), 2)}: alınan riske göre en verimli getiri"),
        dict(k="sortino", ikon="🛡️", baslik="Aşağı yön koruması", col="sortino", yi=True,
             yorum=lambda r: f"Sortino {_f(r.get('sortino'), 2)}: yalnızca kötü dalgalanmaya göre güçlü getiri"),
        dict(k="dd", ikon="🧱", baslik="En sığ düşüş (savunmacı)", col="max_drawdown", yi=True,
             yorum=lambda r: f"Maks. düşüş {_f(r.get('max_drawdown'))}%: dip noktalarda en az kayıp"),
        dict(k="kazanma", ikon="📈", baslik="En tutarlı (kazanma oranı)", col="kazanma_orani", yi=True,
             yorum=lambda r: f"Günlerin %{_f(r.get('kazanma_orani'), 0)}'i pozitif — istikrarlı seyir"),
        dict(k="en_kotu", ikon="🧊", baslik="En yumuşak kötü gün", col="en_kotu_gun", yi=True,
             yorum=lambda r: f"En kötü gün {_f(r.get('en_kotu_gun'), 1)}% — kuyruk riski sınırlı"),
        dict(k="calmar", ikon="🎯", baslik="Getiri/düşüş (Calmar)", col="calmar", yi=True,
             yorum=lambda r: f"Calmar {_f(r.get('calmar'), 2)}: düşüşe göre en verimli getiri"),
        dict(k="vol", ikon="🌊", baslik="En düşük oynaklık", col="volatilite", yi=False,
             yorum=lambda r: f"Volatilite %{_f(r.get('volatilite'))} — sakin seyir"),
        dict(k="reel", ikon="💰", baslik="Reel getiri lideri", col="reel_1y", yi=True,
             yorum=lambda r: f"Enflasyon sonrası 1Y reel %{_f(r.get('reel_1y'))}"),
        dict(k="mevduat", ikon="🏦", baslik="Mevduatı en çok geçen", col="vs_mevduat", yi=True,
             yorum=lambda r: f"Mevduata göre +{_f(r.get('vs_mevduat'))} puan fark"),
        dict(k="kazanma", ikon="🎯", baslik="En istikrarlı kazanan", col="kazanma_orani", yi=True,
             yorum=lambda r: f"Günlerin %{_f(r.get('kazanma_orani'), 0)}'i pozitif kapanıyor"),
        dict(k="sok", ikon="🪨", baslik="Şok dayanıklılığı", col="en_kotu_gun", yi=True,
             yorum=lambda r: f"En kötü gün {_f(r.get('en_kotu_gun'), 2)}%: ani sert düşüş yaşamamış"),
        dict(k="vol", ikon="🌊", baslik="En düşük dalgalanma", col="volatilite", yi=False,
             yorum=lambda r: f"Yıllık volatilite %{_f(r.get('volatilite'))}: sakin seyir"),
        dict(k="likit", ikon="💧", baslik="Likit liman", col="likidite_skor", yi=True,
             yorum=lambda r: f"Likidite skoru {_f(r.get('likidite_skor'), 0)}: kolay alınır/satılır"),
        dict(k="bist", ikon="🧩", baslik="BIST çeşitlendiricisi", col="bist_korelasyon", yi=False,
             yorum=lambda r: f"BIST korelasyonu ρ={_f(r.get('bist_korelasyon'), 2)}: borsa düşerken tampon olabilir"),
        dict(k="m1a", ikon="⚡", baslik="1 aylık momentum", col="getiri_1a", yi=True,
             yorum=lambda r: f"Son 1 ay %{_f(r.get('getiri_1a'))}"),
        dict(k="m3a", ikon="🚀", baslik="3 aylık momentum", col="getiri_3a", yi=True,
             yorum=lambda r: f"Son 3 ay %{_f(r.get('getiri_3a'))}"),
        dict(k="m6a", ikon="📈", baslik="6 aylık trend", col="getiri_6a", yi=True,
             yorum=lambda r: f"Son 6 ay %{_f(r.get('getiri_6a'))}"),
        dict(k="g3y", ikon="🏔️", baslik="Uzun vade (3Y)", col="getiri_3y", yi=True,
             yorum=lambda r: f"3 yıllık getiri %{_f(r.get('getiri_3y'))}: kalıcı performans"),
        dict(k="calmar", ikon="🧮", baslik="Getiri/düşüş oranı (Calmar)", col="calmar", yi=True,
             yorum=lambda r: f"Calmar {_f(r.get('calmar'), 2)}: katlanılan düşüşe göre getiri"),
        dict(k="tutarlilik", ikon="📏", baslik="En tutarlı fon", col="tutarlilik_skor", yi=True,
             yorum=lambda r: f"Tutarlılık skoru {_f(r.get('tutarlilik_skor'), 0)}: dönemler arası dengeli"),
        dict(k="temiz", ikon="🧼", baslik="Temiz profil (az anomali)", col="risk_skor", yi=False,
             yorum=lambda r: f"Risk/anomali skoru {_f(r.get('risk_skor'), 0)}: ani sıçrama/şüpheli hareket yok"),
        dict(k="maliyet", ikon="🏷️", baslik="Düşük maliyet", col=ter_kol or "akilli_skor_v2", yi=False if ter_kol else True,
             yorum=(lambda r: f"Yıllık maliyet %{_f(r.get(ter_kol), 2)}") if ter_kol
             else (lambda r: "Maliyet verisi yok — kalite sırasında bir sonraki en iyi fon")),
        dict(k="yildiz", ikon="🌟", baslik="Yükselen yıldız (ivme)", col="_ivme", yi=True,
             yorum=lambda r: f"3A getiri, 1Y hızının üzerinde (ivme {_f(r.get('_ivme'))}): trend hızlanıyor"),
    ]


def tavsiyeler_olustur(df: pd.DataFrame, havuz: pd.DataFrame, port: dict | None = None, *, adet: int = 20,
                       benzersiz: bool = True) -> list[dict]:
    if havuz is None or havuz.empty:
        return []
    h = havuz.copy()
    h["_ivme"] = _num(h, "getiri_3a") - _num(h, "getiri_1y") / 4.0
    portkod = set((port or {}).get("weights", {}).keys())
    tcol = _tur_kolonu(h)
    kullanilan: set[str] = set()
    sonuc: list[dict] = []

    def kayit(r, ikon, baslik, gerekce):
        kod = str(r["kod"])
        seviye = r.get("risk_seviye")
        seviye = seviye if isinstance(seviye, str) else None
        return {
            "sira": len(sonuc) + 1, "ikon": ikon, "baslik": baslik, "kod": kod, "ad": _ad(r),
            "gerekce": gerekce, "skor": r.get("akilli_skor_v2"), "getiri_1y": r.get("getiri_1y"),
            "sharpe": r.get("sharpe"), "max_drawdown": r.get("max_drawdown"),
            "portfoyde": kod in portkod, "kategori": r.get(tcol or "", ""),
            "risk_seviye": seviye, "uygun": UYGUN.get(seviye or "", ""),
            "risk_notlari": risk_notlari(r),
        }

    for tn in _tavsiye_tanimlari(h):
        s = _num(h, tn["col"])
        if s.notna().sum() == 0:
            continue
        sirali = h.assign(_k=s).dropna(subset=["_k"]).sort_values("_k", ascending=not tn["yi"])
        secim = None
        for _, r in sirali.iterrows():
            if benzersiz and str(r["kod"]) in kullanilan:
                continue
            secim = r
            break
        if secim is None:
            continue
        kullanilan.add(str(secim["kod"]))
        sonuc.append(kayit(secim, tn["ikon"], tn["baslik"], tn["yorum"](secim)))
        if len(sonuc) >= adet:
            break
    if len(sonuc) < adet:
        for _, r in h.sort_values("akilli_skor_v2", ascending=False).iterrows():
            if str(r["kod"]) in kullanilan:
                continue
            kullanilan.add(str(r["kod"]))
            sonuc.append(kayit(r, "➕", "Kalite sırası tamamlayıcı", f"Bileşik skor {_f(r.get('akilli_skor_v2'))}/100"))
            if len(sonuc) >= adet:
                break
    return sonuc


def tavsiye_df(tav: list[dict]) -> pd.DataFrame:
    return pd.DataFrame([{
        "#": t["sira"], "Tavsiye": f"{t['ikon']} {t['baslik']}", "Kod": t["kod"], "Fon": t["ad"],
        "Gerekçe": t["gerekce"], "Risk": t.get("risk_seviye") or "", "Uygun profil": t.get("uygun") or "",
        "Risk notu": "; ".join(t.get("risk_notlari") or []),
        "Skor": t["skor"], "1Y %": t["getiri_1y"], "Sharpe": t["sharpe"], "Max DD %": t["max_drawdown"],
        "Portföyde": "✓" if t["portfoyde"] else "",
    } for t in tav])


# ═══════════════════════════════════════════════════════════════════════════
# 5) Geriye dönük test
# ═══════════════════════════════════════════════════════════════════════════
def benchmark_serileri(idx: pd.DatetimeIndex, cfg: dict | None, bist: bool = True) -> dict:
    """100 tabanlı BIST100 (varsa), mevduat ve TÜFE eğrileri."""
    out: dict = {}
    cfg = cfg or {}
    t0 = idx[0]
    gun = pd.Series((idx - t0).days.to_numpy(), index=idx, dtype=float)
    for ad, key in (("Mevduat", "mevduat_yillik"), ("TÜFE", "tufe_yillik")):
        try:
            r = float(cfg.get(key))
            out[ad] = 100.0 * (1 + r / 100.0) ** (gun / 365.0)
        except (TypeError, ValueError):
            pass
    if bist:
        try:
            import yfinance as yf
            h = yf.Ticker("XU100.IS").history(start=(t0 - pd.Timedelta(days=7)).strftime("%Y-%m-%d"),
                                               end=(idx[-1] + pd.Timedelta(days=2)).strftime("%Y-%m-%d"),
                                               auto_adjust=True)
            if h is not None and not h.empty:
                b = h["Close"].dropna()
                b.index = pd.to_datetime(b.index).tz_localize(None).normalize() if getattr(b.index, "tz", None) is not None \
                    else pd.to_datetime(b.index).normalize()
                b = b[~b.index.duplicated(keep="last")].reindex(idx, method="ffill").dropna()
                if len(b) > 5:
                    out["BIST100"] = b / float(b.iloc[0]) * 100.0
        except Exception:
            pass
    return out


def backtest_hesapla(series: dict, weights: dict, *, ay: int = 12, rebalance: str = "gunluk", rf: float = 0.40,
                     cfg: dict | None = None, bist: bool = True, ekstra: dict | None = None) -> dict:
    kodlar = [k for k, w in weights.items() if k in series and w > 0]
    if len(kodlar) < 1:
        return {"error": "Fiyat serisi alınamadı."}
    px, dusen = ortak_pencere({k: series[k] for k in kodlar}, ay, min_gun=40)
    if px is None:
        return {"error": "Ortak tarih aralığı çok kısa — daha kısa bir pencere seçin."}
    rets = px.pct_change().dropna()
    kk = list(px.columns)
    w = np.array([weights[k] for k in kk], dtype=float)
    w = w / w.sum()
    navs = {"Portföy": port_nav(rets, w, rebalance) * 100.0}
    navs["Eşit ağırlık (aynı fonlar)"] = port_nav(rets, np.ones(len(kk)), rebalance) * 100.0
    for ad, wm in (ekstra or {}).items():
        kx = [k for k in wm if k in series]
        if len(kx) >= 2:
            pxe, _ = ortak_pencere({k: series[k] for k in kx}, ay, min_gun=40)
            if pxe is not None and pxe.shape[1] >= 2:
                re = pxe.pct_change().dropna()
                navs[ad] = port_nav(re, np.ones(re.shape[1]), rebalance) * 100.0
    idx = navs["Portföy"].index
    navs.update(benchmark_serileri(idx, cfg, bist))
    nav_df = pd.DataFrame({k: v.reindex(idx).ffill() for k, v in navs.items()})
    nav_df = nav_df.div(nav_df.iloc[0]).mul(100.0)
    bench = nav_df["BIST100"] if "BIST100" in nav_df.columns else None
    rows = []
    for k in nav_df.columns:
        m = seri_metrik(nav_df[k], rf, bench=None if k == "BIST100" else bench)
        if m:
            rows.append({"Seri": k, **m})
    met = pd.DataFrame(rows).set_index("Seri")
    # aylık getiri (portföy)
    nav = nav_df["Portföy"]
    ay_son = nav.groupby([nav.index.year, nav.index.month]).last()
    onceki = ay_son.shift(1)
    onceki.iloc[0] = nav.iloc[0]
    aylik = ((ay_son / onceki - 1) * 100.0)
    aylik.index = [f"{y}-{m:02d}" for y, m in aylik.index]
    # fon katkısı (al-tut)
    fon_getiri = (px.iloc[-1] / px.iloc[0] - 1) * 100.0
    katki = pd.DataFrame({"kod": kk, "ağırlık_%": w * 100.0, "getiri_%": fon_getiri.to_numpy()})
    katki["katkı_puan"] = katki["ağırlık_%"] * katki["getiri_%"] / 100.0
    return {"nav": nav_df, "metrik": met, "aylik": aylik, "katki": katki.sort_values("katkı_puan", ascending=False),
            "dusen": dusen, "kodlar": kk, "bas": px.index[0], "son": px.index[-1]}


# ═══════════════════════════════════════════════════════════════════════════
# 6) Hedef bazlı kurulum
# ═══════════════════════════════════════════════════════════════════════════
def hedef_bazli_ara(series: dict, skorlar: dict, *, hedef_getiri: float, max_dd: float, max_vol: float | None,
                    n_fon: int, max_w: float, ay: int = 12, rf: float = 0.40, n_ornek: int = 4000, seed: int = 7) -> dict:
    """Aday fonlardan rastgele alt-küme + ağırlık araması; hedef getiri/düşüş kısıtlarına uyan en iyi Sharpe'ı seçer."""
    px, dusen = ortak_pencere(series, ay, min_gun=60)
    if px is None or px.shape[1] < 3:
        return {"error": "Yeterli ortak fiyat geçmişi yok (en az 3 fon, ~3 ay)."}
    rets = px.pct_change().dropna()
    kodlar = list(px.columns)
    m = len(kodlar)
    k = int(min(n_fon, m))
    R = rets.to_numpy()
    T = R.shape[0]
    sk = np.array([max(float(skorlar.get(c, 1.0)), 1.0) for c in kodlar]) ** 2
    p = sk / sk.sum()
    rng = np.random.default_rng(seed)
    W = np.zeros((m, n_ornek))
    for j in range(n_ornek):
        idx = rng.choice(m, size=k, replace=False, p=p)
        d = rng.dirichlet(np.full(k, 1.5))
        W[idx, j] = _agirlik_sinirla(d, max_w)
    PR = R @ W
    NAV = np.cumprod(1 + PR, axis=0)
    yil = max(T / GUN, 0.25)
    yillik = NAV[-1] ** (1 / yil) - 1
    vol = PR.std(axis=0, ddof=1) * math.sqrt(GUN)
    dd = (NAV / np.maximum.accumulate(NAV, axis=0) - 1).min(axis=0)
    sharpe = (yillik - rf) / np.where(vol > 0, vol, np.nan)
    hg, md = hedef_getiri / 100.0, -abs(max_dd) / 100.0
    uygun = (yillik >= hg) & (dd >= md)
    if max_vol:
        uygun &= vol <= max_vol / 100.0
    sh = np.where(np.isfinite(sharpe), sharpe, -9)
    if uygun.any():
        sira = np.argsort(-np.where(uygun, sh, -99))[:5]
        j = int(sira[0])
        durum = True
    else:
        ihlal = np.maximum(0, hg - yillik) / max(abs(hg), 0.05) + np.maximum(0, md - dd) / max(abs(md), 0.05)
        if max_vol:
            ihlal = ihlal + np.maximum(0, vol - max_vol / 100.0) / max(max_vol / 100.0, 0.05)
        sira = np.argsort(ihlal)[:5]
        j = int(sira[0])
        durum = False

    def ozet_j(jj):
        w = W[:, jj]
        return {"agirlik": {kodlar[i]: float(w[i]) for i in np.nonzero(w > 1e-9)[0]},
                "yillik_%": float(yillik[jj] * 100), "vol_%": float(vol[jj] * 100),
                "max_dd_%": float(dd[jj] * 100), "sharpe": float(sharpe[jj]) if np.isfinite(sharpe[jj]) else None}

    return {"uygun": durum, "en_iyi": ozet_j(j), "alternatifler": [ozet_j(int(x)) for x in sira[1:]],
            "n_uygun": int(uygun.sum()), "n_ornek": n_ornek, "pencere_gun": T, "dusen": dusen,
            "ulasilabilir": {"yillik_max_%": float(yillik.max() * 100), "dd_en_iyi_%": float(dd.max() * 100)}}


# ═══════════════════════════════════════════════════════════════════════════
# 7) Yeniden dengeleme
# ═══════════════════════════════════════════════════════════════════════════
def yeniden_dengele(pozisyonlar: dict, hedef_w: dict, fiyat: dict, *, ek_nakit: float = 0.0,
                    tolerans: float = 2.0, min_islem: float = 500.0, ad_map: dict | None = None) -> dict:
    """Mevcut fon pozisyonları → hedef ağırlıklar için AL/SAT/TUT planı (TL)."""
    ad_map = ad_map or {}
    mevcut, atlanan = {}, []
    for k, p in (pozisyonlar or {}).items():
        k = str(k).upper()
        if str(p.get("tur", "FON")).upper() == "HISSE":
            atlanan.append(k)
            continue
        adet = float(p.get("adet") or 0)
        if adet <= 0:
            continue
        px = fiyat.get(k)
        eksik_fiyat = px is None or not np.isfinite(px) or px <= 0
        if eksik_fiyat:
            px = float(p.get("maliyet") or 0)
        mevcut[k] = {"adet": adet, "fiyat": float(px), "maliyet": float(p.get("maliyet") or 0),
                     "deger": adet * float(px), "ad": p.get("ad") or ad_map.get(k, k), "eksik_fiyat": eksik_fiyat}
    toplam_mevcut = sum(v["deger"] for v in mevcut.values())
    toplam = toplam_mevcut + float(ek_nakit or 0)
    if toplam <= 0:
        return {"error": "Mevcut fon değeri sıfır; 'Eklenecek nakit' girin."}
    rows = []
    for k in sorted(set(mevcut) | set(hedef_w)):
        v = mevcut.get(k)
        px = v["fiyat"] if v else fiyat.get(k)
        mevcut_tl = v["deger"] if v else 0.0
        hedef_pct = float(hedef_w.get(k, 0.0)) * 100.0
        mevcut_pct = mevcut_tl / toplam * 100.0
        hedef_tl = hedef_pct / 100.0 * toplam
        fark = hedef_tl - mevcut_tl
        if k not in hedef_w:
            eylem = "SAT (çık)"
        elif abs(hedef_pct - mevcut_pct) < tolerans or abs(fark) < min_islem:
            eylem = "TUT"
        else:
            eylem = "AL" if fark > 0 else "SAT"
        if eylem == "TUT":
            islem_tl = 0.0
        elif eylem == "AL":
            islem_tl = fark
        elif eylem == "SAT (çık)":
            islem_tl = -mevcut_tl
        else:
            islem_tl = -min(abs(fark), mevcut_tl)
        adet_isl = (islem_tl / px) if px and px > 0 else float("nan")
        kz = None
        if v and islem_tl < 0 and v["maliyet"] > 0 and px:
            kz = (px - v["maliyet"]) * abs(adet_isl)
        rows.append({
            "kod": k, "ad": str((v or {}).get("ad") or ad_map.get(k, k))[:50],
            "mevcut_TL": mevcut_tl, "mevcut_%": mevcut_pct, "hedef_%": hedef_pct,
            "fark_puan": hedef_pct - mevcut_pct, "eylem": eylem, "işlem_TL": islem_tl,
            "yaklaşık_adet": adet_isl, "fiyat": px, "tahmini_K/Z_TL": kz,
            "not": "fiyat alınamadı, maliyet kullanıldı" if v and v["eksik_fiyat"] else "",
        })
    df = pd.DataFrame(rows).sort_values("işlem_TL")
    alis = float(df.loc[df["işlem_TL"] > 0, "işlem_TL"].sum())
    satis = float(-df.loc[df["işlem_TL"] < 0, "işlem_TL"].sum())
    return {"df": df, "toplam": toplam, "mevcut": toplam_mevcut, "alis": alis, "satis": satis,
            "devir_%": max(alis, satis) / toplam * 100.0, "nakit_fark": satis - alis + float(ek_nakit or 0),
            "atlanan": atlanan}


# ═══════════════════════════════════════════════════════════════════════════
# 8) Kayıt / izleme
# ═══════════════════════════════════════════════════════════════════════════
def kayit_yukle() -> list[dict]:
    try:
        if DEPO.exists():
            d = json.loads(DEPO.read_text(encoding="utf-8"))
            if isinstance(d, list):
                return d
            if isinstance(d, dict) and isinstance(d.get("portfoyler"), list):
                return d["portfoyler"]
    except Exception:
        pass
    return []


def kayit_yaz(liste: list[dict]) -> bool:
    try:
        DEPO.parent.mkdir(parents=True, exist_ok=True)
        DEPO.write_text(json.dumps({"portfoyler": liste}, ensure_ascii=False, indent=2), encoding="utf-8")
        return True
    except Exception:
        return False


def kayit_olustur(ad: str, port: dict, profil: str, fiyatlar: dict, skorlar: dict, ayarlar: dict) -> dict:
    sec = port["secili"]
    return {
        "id": uuid.uuid4().hex[:10], "ad": ad, "tarih": datetime.now().isoformat(timespec="seconds"),
        "profil": profil, "yontem": port.get("yontem"), "ayarlar": ayarlar,
        "agirliklar": {k: float(v) for k, v in port["weights"].items()},
        "baslangic_fiyat": {k: float(fiyatlar[k]) for k in port["weights"] if fiyatlar.get(k)},
        "ad_map": {str(r["kod"]): _ad(r) for _, r in sec.iterrows()},
        "skorlar": {k: float(v) for k, v in skorlar.items() if v == v},
    }


def izleme_hesapla(kayit: dict, series: dict, *, rf: float = 0.40) -> dict:
    """Kayıt tarihinden bugüne al-tut getirisi, fon katkıları ve ağırlık kayması."""
    w0 = kayit.get("agirliklar") or {}
    p0 = kayit.get("baslangic_fiyat") or {}
    bas = pd.Timestamp(kayit["tarih"]).normalize()
    kodlar = [k for k in w0 if k in series and k in p0]
    if not kodlar:
        return {"error": "Fiyat serisi alınamadı."}
    px = pd.DataFrame({k: series[k] for k in kodlar}).sort_index().ffill()
    px = px[px.index >= bas - pd.Timedelta(days=5)]
    if px.empty:
        return {"error": "Kayıt tarihinden sonra fiyat verisi yok."}
    oran = px.div(pd.Series({k: p0[k] for k in kodlar}))
    ww = pd.Series({k: w0[k] for k in kodlar})
    ww = ww / ww.sum()
    nav = (oran * ww).sum(axis=1) * 100.0
    nav = nav.dropna()
    son = oran.iloc[-1]
    getiri = (son - 1) * 100.0
    guncel_w = (ww * son) / (ww * son).sum() * 100.0
    df = pd.DataFrame({
        "kod": kodlar, "ad": [kayit.get("ad_map", {}).get(k, k) for k in kodlar],
        "hedef_%": (ww * 100).round(2).values, "güncel_%": guncel_w.round(2).values,
        "kayma_puan": (guncel_w.values - ww.values * 100).round(2),
        "getiri_%": getiri.round(2).values, "katkı_puan": (ww.values * getiri.values).round(2),
    }).sort_values("katkı_puan", ascending=False)
    return {"nav": nav, "df": df, "toplam_%": float(nav.iloc[-1] / 100.0 * 100 - 100),
            "gun": (nav.index[-1] - bas).days, "metrik": seri_metrik(nav, rf), "eksik": [k for k in w0 if k not in kodlar]}


def degisim_kontrolu(kayit: dict, yeni_port: dict | None, skorlu: pd.DataFrame | None, havuz: pd.DataFrame | None) -> dict:
    """Kayıtlı portföy ile son hesaplanan portföy / güncel skorlar arasındaki fark."""
    eski = kayit.get("agirliklar") or {}
    out: dict = {"yeni": None, "cikan": None, "skor_df": None}
    if yeni_port and not yeni_port.get("error"):
        yw = yeni_port["weights"]
        out["yeni"] = sorted(set(yw) - set(eski))
        out["cikan"] = sorted(set(eski) - set(yw))
        fark = pd.DataFrame({"kod": sorted(set(eski) | set(yw))})
        fark["kayıtlı_%"] = fark["kod"].map(lambda k: round(eski.get(k, 0) * 100, 2))
        fark["yeni_%"] = fark["kod"].map(lambda k: round(yw.get(k, 0) * 100, 2))
        fark["fark_puan"] = (fark["yeni_%"] - fark["kayıtlı_%"]).round(2)
        out["agirlik_df"] = fark.sort_values("fark_puan")
    if skorlu is not None and not skorlu.empty and "kod" in skorlu.columns:
        sk = skorlu.drop_duplicates("kod").set_index(skorlu.drop_duplicates("kod")["kod"].astype(str))
        s_all = pd.to_numeric(sk["akilli_skor_v2"], errors="coerce")
        sira = s_all.rank(ascending=False, method="min")
        hav = set(havuz["kod"].astype(str)) if havuz is not None and "kod" in havuz.columns else set()
        rows = []
        for k in eski:
            if k in sk.index:
                rows.append({"kod": k, "kayıttaki_skor": (kayit.get("skorlar") or {}).get(k),
                             "güncel_skor": s_all.get(k), "güncel_sıra": int(sira.get(k)) if sira.get(k) == sira.get(k) else None,
                             "kalite_havuzunda": "✓" if k in hav else "✗"})
            else:
                rows.append({"kod": k, "kayıttaki_skor": (kayit.get("skorlar") or {}).get(k), "güncel_skor": None,
                             "güncel_sıra": None, "kalite_havuzunda": "veri yok"})
        out["skor_df"] = pd.DataFrame(rows)
    return out


# ═══════════════════════════════════════════════════════════════════════════
# Streamlit arayüzü
# ═══════════════════════════════════════════════════════════════════════════
class _Ctx:
    def __init__(self, st, core, get_analiz, sepet_ekle, excel_btn, show_df, sp_getir):
        self.st, self.core, self.get_analiz = st, core, get_analiz
        self.sepet_ekle, self.excel_btn, self.show_df, self.sp_getir = sepet_ekle, excel_btn, show_df, sp_getir

    @property
    def cfg(self) -> dict:
        return self.st.session_state.get("cfg") or {}

    @property
    def rf(self) -> float:
        try:
            return float(getattr(self.get_analiz(), "rf", 0.40))
        except Exception:
            try:
                return float(self.cfg.get("risk_free", 0.40))
            except Exception:
                return 0.40

    def tablo(self, df: pd.DataFrame, cols: list | None = None, height: int = 380):
        if self.show_df and cols:
            self.show_df(df, cols, height=height)
        else:
            self.st.dataframe(df if not cols else df[[c for c in cols if c in df.columns]],
                              use_container_width=True, height=height)


def _sanal_portfoy(c: _Ctx) -> dict:
    for kaynak in (c.sp_getir, lambda: c.st.session_state.get("sanal_portfoy")):
        try:
            d = kaynak() if kaynak else None
            if d and d.get("pozisyonlar"):
                return d
        except Exception:
            pass
    try:
        if SANAL_PORTFOY.exists():
            d = json.loads(SANAL_PORTFOY.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
    except Exception:
        pass
    return {}


def _son_fiyatlar(c: _Ctx, kodlar) -> dict:
    ser = serileri_getir(c.st, c.get_analiz, kodlar, periyod=1, ilerleme="Güncel fiyatlar alınıyor…")
    return {k: float(v.iloc[-1]) for k, v in ser.items() if len(v)}


def _veri_kaynagi(c: _Ctx):
    st = c.st
    adaylar = []
    for key, etiket in (("son_siralama", "Tüm Fon Sıralaması"), ("son_tarama", "Fon Tarama")):
        d = st.session_state.get(key)
        if d is not None and hasattr(d, "empty") and not d.empty:
            adaylar.append((f"{etiket} ({len(d)} fon)", d))
    df_src = None
    with st.expander("📥 Veri kaynağı", expanded=not adaylar):
        if adaylar:
            etiket = st.selectbox("Kullanılacak veri", [a[0] for a in adaylar], key="ak_kaynak")
            df_src = dict(adaylar)[etiket]
        else:
            st.info("Henüz tarama verisi yok. Aşağıdan hızlı bir tarama başlatın "
                    "(veya önce **Fon Tarama / Tüm Fon Sıralaması** sayfasında tarayın).")
        k1, k2 = st.columns([2, 1])
        lim = k1.number_input("Taranacak en fazla fon (0 = hepsi)", 0, 5000, 150, 10, key="ak_lim",
                              help="İlk denemede 100–200 önerilir; cache sonraki koşuları hızlandırır.")
        if k2.button("🔄 Verileri tara", key="ak_tara", use_container_width=True):
            analiz = c.get_analiz()
            with st.spinner("Açık fonlar taranıyor…"):
                try:
                    agirlik = None
                    try:
                        agirlik = c.core.GELISMIS_PROFILLER["2"][1]
                    except Exception:
                        pass
                    d = analiz.tum_fon_siralama(
                        sadece_pozitif_1y=False, pozitif_3y=False, max_liste=400,
                        max_tara=int(lim) if lim else None, tur_filtre=None,
                        skor_sistemi="gelismis", skor_agirlik=agirlik)
                    st.session_state.son_siralama = d
                    st.rerun()
                except Exception as e:
                    st.error(f"Tarama hatası: {e}")
    return df_src


# ── Sekme 1: Portföy & 20 tavsiye ───────────────────────────────────────────
def _tab_gundem(c: _Ctx, df_src):
    """Gündem + rejim bazlı fon önerisi + gelişmiş filtre önizlemesi."""
    st = c.st
    g = gundem_fon_yorumu(c.cfg)
    st.subheader("📰 Gündem & fon rejimi")
    st.info(g["ozet"])
    c1, c2, c3 = st.columns(3)
    c1.metric("Rejim", g["rejim"].replace("_", " "))
    c2.metric("Reel faiz (yaklaşık) %", f"{g['reel_faiz_%']:.1f}")
    c3.metric("TÜFE / Mevduat", f"{g['tufe']:.0f} / {g['mevduat']:.0f}")
    st.markdown("**Bu rejime uygun kategoriler**")
    for ad, acik in g["oneriler"]:
        st.markdown(f"- **{ad}** — {acik}")
    st.markdown("**Dikkat / kaçın**")
    for x in g["kacin"]:
        st.markdown(f"- {x}")
    # Güncel haber özeti (statik şablon — kullanıcıya bağlam)
    with st.expander("📌 Piyasa notları (örnek gündem maddeleri)"):
        st.markdown(
            """
- TCMB fonlama maliyeti politika faizinin üzerinde seyrediyor; faiz indirimi beklentileri ertelenmiş durumda.
- Fon piyasasında güven hassasiyeti ve likidite temaları öne çıkıyor; MaxDD ve kazanma oranı filtreleri önem kazandı.
- Hisse senedi fonları kategori ortalamasında zayıf; para piyasası ve borçlanma araçları görece daha istikrarlı.
- Enflasyon verisi ve PPK toplantısı kısa vadeli yönü belirleyebilir.
            """
        )
        st.caption("Haber özeti bilgilendirme amaçlıdır; yatırım tavsiyesi değildir. Kaynak: kamuoyu piyasa bültenleri.")
    ip = g.get("filtre_ipucu") or {}
    st.markdown("**Rejime uygun filtre önerisi** (Fon Tarama / kalite kapılarına uygulanabilir)")
    st.json(ip)
    if df_src is not None and not df_src.empty and ip:
        st.subheader("🔍 Hızlı akıllı önizleme (mevcut tarama verisi)")
        f = gelismis_filtre(
            df_src,
            min_sharpe=ip.get("min_sharpe"),
            max_dd=ip.get("max_dd"),
            max_vol=ip.get("max_vol"),
            min_kazanma=ip.get("min_kazanma"),
            max_negatif_gun=ip.get("max_negatif_gun"),
            serbest_haric=True,
        )
        if f.empty:
            st.warning("Filtre sonrası fon kalmadı — eşikleri gevşetin veya tarama verisini yenileyin.")
        else:
            skorlu = akilli_skor_hesapla(f, "Dengeli")
            cols = [x for x in ("kod", "ad", "kategori", "baskin_tur", "akilli_skor_v2", "getiri_1y",
                                "sharpe", "sortino", "max_drawdown", "volatilite", "kazanma_orani", "en_kotu_gun") if x in skorlu.columns]
            st.dataframe(skorlu.sort_values("akilli_skor_v2", ascending=False)[cols].head(15).round(2),
                         use_container_width=True, hide_index=True)
            st.caption(f"{len(f)} fon filtreden geçti · üst 15 akıllı skora göre.")


def _tab_portfoy(c: _Ctx, df_src):
    st = c.st
    if df_src is None or df_src.empty:
        st.info("Önce veri kaynağını (tarama) hazırlayın.")
        return
    # Mini gündem şeridi
    g = gundem_fon_yorumu(c.cfg)
    st.caption(f"📡 Rejim: **{g['rejim'].replace('_', ' ')}** · reel faiz ~%{g['reel_faiz_%']:.0f} · {g['oneriler'][0][0]}")
    isimler = list(PROFILLER)
    profil = st.selectbox("Yatırımcı profili", isimler, index=isimler.index("Dengeli"), key="ak_profil",
                          format_func=lambda k: f"{profil_etiket(k)}  —  {PROFILLER[k]['grup']}")
    P = PROFILLER[profil]
    ozel = None
    if profil == OZEL_ADI:
        with st.expander("✍️ Ölçüt ağırlıkları (0 = kullanma, 10 = çok önemli)", expanded=True):
            varsayilan = {k: v[0] for k, v in P["w"].items()}
            kolonlar = st.columns(3)
            ozel = {}
            for i, (kol, (etiket, yi)) in enumerate(OZEL_METRIKLER.items()):
                ozel[kol] = kolonlar[i % 3].slider(etiket, 0, 10, int(round(varsayilan.get(kol, 0) * 20)), key=f"ak_ozel_{kol}")
            if sum(ozel.values()) == 0:
                st.warning("En az bir ölçüte ağırlık verin; aksi halde 'Dengeli' profil kullanılır.")
    st.caption(f"{P['ikon']} {P['aciklama']}")
    st.caption("🔑 En etkili ölçütler: " + " · ".join(profil_ozet(profil, ozel)) + f" · Risk seviyesi: **{P['risk']}**")
    with st.expander("🔎 Profilleri karşılaştır (her profilin en iyi fonları)"):
        if st.button("Karşılaştırmayı hesapla", key="ak_prof_kars"):
            src_k = df_src[~serbest_maske(df_src)] if st.session_state.get("ak_serbest", True) else df_src
            st.session_state.ak_prof_tab = profil_karsilastirma(src_k)
        pt_ = st.session_state.get("ak_prof_tab")
        if pt_ is not None and not pt_.empty:
            st.dataframe(pt_.round(1), use_container_width=True)
            st.caption("Parantez içindeki sayı o profildeki akıllı skordur. Farklı profillerde aynı fon öne çıkıyorsa güçlü ve çok yönlü demektir.")
    serbest_haric = st.checkbox(
        "🚫 Serbest fonları hariç tut", value=True, key="ak_serbest",
        help="Serbest fonlar çoğunlukla nitelikli yatırımcıya yöneliktir; portföy ve tavsiyelerden çıkarılır.")

    O = P["oneri"]
    with st.expander("⚙️ Portföy ayarları (profile göre önerilenle başlar)", expanded=False):
        a1, a2, a3, a4 = st.columns(4)
        n_fon = a1.slider("Portföydeki fon sayısı", 5, 20, int(O["n_fon"]), key=f"ak_n_{profil}")
        max_w = a2.slider("Tek fon max %", 8, 40, int(O["max_w"]), key=f"ak_maxw_{profil}") / 100.0
        max_tur = a3.slider("Aynı türden max fon", 1, 6, int(O["max_tur"]), key=f"ak_tur_{profil}")
        yontem = a4.selectbox("Ağırlık yöntemi", list(AGIRLIK_YONTEMLERI), index=list(AGIRLIK_YONTEMLERI).index(O["yontem"]),
                              format_func=lambda k: AGIRLIK_YONTEMLERI[k], key=f"ak_yontem_{profil}")
        b1, b2, b3, b4 = st.columns(4)
        min_liq = b1.number_input("Min likidite", 0.0, 100.0, float(O["min_liq"]), 5.0, key=f"ak_liq_{profil}")
        max_rs = b2.number_input("Max risk_skor", 0.0, 100.0, float(O["max_rs"]), 1.0, key=f"ak_rs_{profil}")
        bk = b3.number_input("Max |BIST korelasyonu| (0 = kapalı)", 0.0, 1.0, float(O["max_bist"]), 0.05, key=f"ak_bk_{profil}")
        max_val = None
        if "valor_geri_alis" in df_src.columns:
            mv = b4.number_input("Max geri alım valörü (gün, 0 = kapalı)", 0, 30, int(O["max_valor"]), 1, key=f"ak_valor_{profil}")
            max_val = float(mv) if mv else None
        st.markdown("**Gerçek korelasyon & fiyat serisi**")
        d1, d2, d3, d4 = st.columns(4)
        kor_ac = d1.checkbox("Fiyat serisiyle çeşitlendir", value=True, key="ak_kor",
                             help="Aday fonların günlük fiyatları çekilir; birbirine çok benzeyen fonlar elenir, "
                                  "portföy metrikleri gerçek korelasyonla hesaplanır (ilk çalıştırma yavaş olabilir).")
        aday_n = d2.slider("Aday fon sayısı", 15, 60, 30, key="ak_aday")
        max_korr = d3.slider("Max çift korelasyonu", 0.50, 0.99, 0.90, 0.01, key="ak_maxkorr")
        ay = d4.selectbox("Metrik penceresi (ay)", [6, 12, 24, 36], index=1, key="ak_ay")

    if st.button("🧠 Akıllı portföyü ve 20 tavsiyeyi oluştur", type="primary", key="ak_btn", use_container_width=True):
        try:
            src, n_serbest = df_src, 0
            if serbest_haric:
                sm = serbest_maske(src)
                n_serbest = int(sm.sum())
                src = src[~sm]
            if src.empty:
                st.warning("Serbest fonlar çıkarılınca fon kalmadı.")
                return
            skorlu = akilli_skor_hesapla(src, profil, ozel)
            havuz = havuz_sec(skorlu, min_likidite=min_liq, max_risk_skor=max_rs,
                              max_bist_korr=(bk or None), max_valor=max_val)
            if yontem in COV_YONTEMLERI and not kor_ac:
                kor_ac = True
                st.info("Kovaryans tabanlı yöntem seçildiği için fiyat serileri çekiliyor.")
            seri, not_s = {}, ""
            if kor_ac:
                seri = serileri_getir(st, c.get_analiz, havuz.head(aday_n)["kod"].astype(str).tolist(), periyod=int(ay) + 1)
                if len(seri) < 5:
                    not_s = "⚠ Yeterli fiyat serisi alınamadı; korelasyon adımı atlandı."
                    seri = {}
            port = portfoy_olustur(havuz, n_fon=n_fon, max_w=max_w, max_ayni_tur=max_tur, yontem=yontem,
                                   seri=seri, max_korr=max_korr, aday_n=aday_n, ay=int(ay), rf=c.rf)
            tav = tavsiyeler_olustur(skorlu, havuz, port if not port.get("error") else None)
            st.session_state.ak_sonuc = {
                "profil": profil, "havuz_n": len(havuz), "toplam_n": len(skorlu), "n_serbest": n_serbest,
                "port": port, "tav": tav, "skorlu": skorlu, "havuz": havuz, "not": not_s,
                "ayarlar": {"n_fon": n_fon, "max_w": max_w, "max_tur": max_tur, "yontem": yontem,
                            "min_liq": min_liq, "max_rs": max_rs, "kor": bool(seri), "max_korr": max_korr, "ay": int(ay),
                            "serbest_haric": bool(serbest_haric)},
                "zaman": datetime.now().strftime("%d.%m.%Y %H:%M"),
            }
        except Exception as e:
            st.error(f"Hesaplama hatası: {e}")
            return

    res = st.session_state.get("ak_sonuc")
    if not res:
        st.info("Profil ve ayarları seçip düğmeye basın.")
        return
    port, tav = res["port"], res["tav"]
    st.success(f"Profil: **{res['profil']}** · Kalite havuzu: **{res['havuz_n']}** / {res['toplam_n']} fon · {res['zaman']}"
               + (f" · Serbest hariç: {res['n_serbest']} fon çıkarıldı" if res.get("n_serbest") else ""))
    if res.get("not"):
        st.warning(res["not"])
    if len(tav) < 20 or (not port.get("error") and port["n"] < res.get("ayarlar", {}).get("n_fon", 0)):
        st.info(f"ℹ Bu profilin filtreleri sıkı olduğu için kalite havuzu küçük kaldı ({res['havuz_n']} fon): "
                f"{len(tav)} tavsiye ve {port.get('n', 0)} fonluk portföy üretilebildi. "
                "Min likidite / Max risk_skor / valör eşiklerini '⚙️ Portföy ayarları'ndan gevşetip yeniden deneyin.")

    # ── Portföy ─────────────────────────────────────────────────────────────
    st.subheader("🎯 Akıllı portföy")
    if port.get("error"):
        st.warning(port["error"])
    else:
        o, g = port["ozet"], port.get("gercek")
        if g:
            m = g["metrik"]
            st.caption(f"📐 Gerçek fiyat serisiyle (son {port.get('ay', 12)} ay, sabit ağırlık): "
                       f"{m['kapsanan']}/{m['toplam']} fon kapsandı · yöntem: {AGIRLIK_YONTEMLERI.get(port['yontem'], port['yontem'])}")
            m1, m2, m3, m4, m5, m6 = st.columns(6)
            m1.metric("Yıllık getiri %", _f(m.get("yillik_%")))
            m2.metric("Volatilite %", _f(m.get("vol_%")))
            m3.metric("Sharpe", _f(m.get("sharpe"), 2))
            m4.metric("Maks. düşüş %", _f(m.get("max_dd_%")))
            m5.metric("Çeşitlendirme", _f(m.get("cesit_skor"), 0), help="100 − ortalama |korelasyon|×100")
            m6.metric("Efektif fon", _f(m.get("efektif_n"), 1), help="1/Σw²: ağırlıkların gerçek dağılımı")
        else:
            m1, m2, m3, m4, m5 = st.columns(5)
            m1.metric("Fon sayısı", port["n"])
            m2.metric("Ağırlıklı 1Y %", _f(o.get("getiri_1y")))
            m3.metric("Ağırlıklı vol %", _f(o.get("volatilite")))
            m4.metric("Ağırlıklı Sharpe", _f(o.get("sharpe"), 2))
            m5.metric("Ağırlıklı maks. DD %", _f(o.get("max_drawdown")))
        sec = port["secili"]
        ek = ekstra_kolonlar(sec)
        cols = [x for x in ("kod", "ad", "kategori", "baskin_tur", "agirlik_%", "risk_seviye", "akilli_skor_v2", "getiri_1y",
                            "sharpe", "sortino", "max_drawdown", "volatilite", "likidite_skor", "risk_skor") + tuple(ek)
                if x in sec.columns]
        c.tablo(sec, cols, height=380)
        if o.get("valor") is not None or o.get("giris_kom") is not None:
            parca = []
            if o.get("valor") is not None:
                parca.append(f"ağırlıklı geri alım valörü **{o['valor']:.1f} gün** (en uzun {o.get('max_valor') or 0:.0f})")
            if o.get("giris_kom") is not None:
                parca.append(f"giriş komisyonu ≈ %{o['giris_kom']:.2f}")
            if o.get("cikis_kom") is not None:
                parca.append(f"çıkış komisyonu ≈ %{o['cikis_kom']:.2f}")
            st.caption("🧾 " + " · ".join(parca) + ". Stopaj/vergi grubu fon türüne ve elde tutma süresine göre değişir; "
                       "kesin oranlar için güncel mevzuata bakın.")
        g1, g2 = st.columns(2)
        with g1:
            st.caption("Fon ağırlıkları (%)")
            st.bar_chart(sec.set_index("kod")["agirlik_%"])
        with g2:
            st.caption("Tür dağılımı (%)")
            st.bar_chart(pd.Series(port["tur_dagilim"], name="%"))
        if g:
            with st.expander("🔗 Fonlar arası korelasyon matrisi"):
                corr = g["corr"].round(2)
                try:
                    st.dataframe(corr.style.background_gradient(cmap="RdYlGn_r", vmin=-0.2, vmax=1.0), use_container_width=True)
                except Exception:
                    st.dataframe(corr, use_container_width=True)
        for nt in port["notlar"]:
            st.markdown(f"- {nt}")

        # kaydet
        k1, k2 = st.columns([3, 1])
        kad = k1.text_input("Kayıt adı", value=f"{res['profil']} {datetime.now():%d.%m.%Y}", key="ak_kayit_ad")
        if k2.button("💾 Portföyü kaydet", key="ak_kaydet", use_container_width=True):
            try:
                fy = _son_fiyatlar(c, list(port["weights"]))
                sk = {str(r["kod"]): float(r["akilli_skor_v2"]) for _, r in port["secili"].iterrows()}
                kyt = kayit_olustur(kad, port, res["profil"], fy, sk, res.get("ayarlar", {}))
                if len(kyt["baslangic_fiyat"]) < max(2, len(port["weights"]) // 2):
                    st.error("Fiyatlar alınamadığı için kaydedilemedi (izleme için başlangıç fiyatı gerekli).")
                else:
                    lst = kayit_yukle()
                    lst.append(kyt)
                    ok = kayit_yaz(lst)
                    st.success(f"Kaydedildi: {kad} — '💾 Kayıtlı & izleme' sekmesinden takip edebilirsiniz."
                               + ("" if ok else " (⚠ dosyaya yazılamadı; oturum boyunca geçerli değil)"))
            except Exception as e:
                st.error(f"Kayıt hatası: {e}")

    # ── 20 tavsiye ──────────────────────────────────────────────────────────
    st.subheader(f"💡 {len(tav)} akıllı tavsiye")
    st.caption("Her kart farklı bir kritere göre kalite havuzunun en iyi fonudur (aynı fon tekrar edilmez). "
               "✓ = akıllı portföyünüzde de var. Risk notu: kartın altındaki ⚠ satırı.")
    for i in range(0, len(tav), 2):
        cols2 = st.columns(2)
        for cc, t in zip(cols2, tav[i:i + 2]):
            with cc:
                try:
                    box = st.container(border=True)
                except TypeError:
                    box = st.container()
                with box:
                    st.markdown(f"**{t['sira']}. {t['ikon']} {t['baslik']}**{' ✓' if t['portfoyde'] else ''}")
                    st.markdown(f"`{t['kod']}` — {str(t['ad'])[:60]}")
                    st.caption(t["gerekce"])
                    st.caption(f"1Y %{_f(t['getiri_1y'])} · Sharpe {_f(t['sharpe'], 2)} · "
                               f"DD {_f(t['max_drawdown'])}% · Skor {_f(t['skor'])}")
                    if t.get("risk_seviye"):
                        st.caption(f"🎚️ Risk: **{t['risk_seviye']}** · Uygun profil: {t['uygun']}")
                    if t.get("risk_notlari"):
                        st.caption("⚠ " + "; ".join(t["risk_notlari"]))

    tdf = tavsiye_df(tav)
    if not tdf.empty:
        with st.expander("📋 Tavsiye tablosu"):
            st.dataframe(tdf, use_container_width=True, height=520)
        stamp = datetime.now().strftime("%Y%m%d_%H%M")
        if c.excel_btn:
            c.excel_btn(tdf, f"tefas_akilli_20_tavsiye_{stamp}.xlsx",
                        meta={"mod": "akilli_20_tavsiye", "profil": res["profil"]}, key="xl_ak20")
            if not port.get("error"):
                c.excel_btn(port["secili"], f"tefas_akilli_portfoy_{stamp}.xlsx",
                            meta={"mod": "akilli_portfoy", "profil": res["profil"], "yontem": port.get("yontem"),
                                  "agirliklar": port["weights"]}, key="xl_akp")
        x1, x2, x3 = st.columns(3)
        kodlar_t = [t["kod"] for t in tav]
        if x1.button("⭐ 20 tavsiyeyi favorilere ekle", key="ak_fav"):
            try:
                c.core.save_favs(list(set(c.core.load_favs()) | set(kodlar_t)))
                st.success(f"{len(kodlar_t)} fon favorilere eklendi")
            except Exception as e:
                st.error(f"Favori hatası: {e}")
        if c.sepet_ekle and not port.get("error"):
            if x2.button("🛒 Akıllı portföyü sepete ekle", key="ak_sepet"):
                sec = port["secili"]
                n = c.sepet_ekle(sec["kod"].astype(str).tolist(), ad_map={str(r["kod"]): _ad(r) for _, r in sec.iterrows()},
                                 kaynak="akilli_portfoy")
                st.success(f"{n} fon sepete eklendi")
        if c.sepet_ekle:
            if x3.button("🛒 20 tavsiyeyi sepete ekle", key="ak_sepet20"):
                n = c.sepet_ekle(kodlar_t, ad_map={t["kod"]: str(t["ad"]) for t in tav}, kaynak="akilli_tavsiye")
                st.success(f"{n} fon sepete eklendi")


# ── Sekme 2: Geriye dönük test ──────────────────────────────────────────────
def _tab_backtest(c: _Ctx):
    st = c.st
    res = st.session_state.get("ak_sonuc")
    if not res or res["port"].get("error"):
        st.info("Önce '🎯 Portföy & 20 Tavsiye' sekmesinde portföyü oluşturun.")
        return
    port, tav = res["port"], res["tav"]
    st.caption("Mevcut akıllı portföyün ağırlıklarının geçmiş dönemde nasıl davranacağını BIST100, mevduat, TÜFE ve eşit "
               "ağırlıklı sepetle karşılaştırır.")
    b1, b2, b3, b4 = st.columns(4)
    ay = b1.selectbox("Test süresi (ay)", [3, 6, 12, 24, 36], index=2, key="ak_bt_ay")
    reb = b2.radio("Dengeleme", ["gunluk", "aylik", "yok"], horizontal=False, key="ak_bt_reb",
                   format_func=lambda k: {"gunluk": "Günlük sabit ağırlık", "aylik": "Aylık dengeleme", "yok": "Al-tut"}[k])
    bist = b3.checkbox("BIST100 (yfinance)", value=True, key="ak_bt_bist")
    tavs = b4.checkbox("20 tavsiyeyi de karşılaştır (yavaş)", value=False, key="ak_bt_tav")
    if st.button("🧪 Testi çalıştır", type="primary", key="ak_bt_btn", use_container_width=True):
        try:
            kodlar = list(port["weights"])
            tk = [t["kod"] for t in tav] if tavs else []
            seri = serileri_getir(st, c.get_analiz, kodlar + tk, periyod=int(ay) + 2, ilerleme="Test için fiyatlar alınıyor…")
            ekstra = {"20 tavsiye (eşit ağırlık)": {k: 1.0 for k in tk}} if tk else None
            st.session_state.ak_bt = backtest_hesapla(seri, port["weights"], ay=int(ay), rebalance=reb, rf=c.rf,
                                                      cfg=c.cfg, bist=bist, ekstra=ekstra)
            st.session_state.ak_bt["ay"] = int(ay)
        except Exception as e:
            st.error(f"Test hatası: {e}")
    bt = st.session_state.get("ak_bt")
    if not bt:
        return
    if bt.get("error"):
        st.warning(bt["error"])
        return
    st.warning("⚠ Portföy **bugünkü** verilerle seçildi; geçmişe uygulanması geriye bakış yanlılığı içerir — getiri iyimser "
               "görünebilir. Testin asıl değeri risk davranışını (düşüş, oynaklık, kötü aylar) ve kıyas serilerine göre "
               "konumu görmektir.")
    st.caption(f"Dönem: {bt['bas']:%d.%m.%Y} → {bt['son']:%d.%m.%Y} · {len(bt['kodlar'])} fon"
               + (f" · geçmişi kısa olduğu için hariç: {', '.join(bt['dusen'])}" if bt.get("dusen") else ""))
    met = bt["metrik"].copy()
    met = met.rename(columns={
        "getiri_%": "Getiri %", "yillik_%": "Yıllık %", "vol_%": "Vol %", "sharpe": "Sharpe",
        "sortino": "Sortino", "max_dd_%": "Maks DD %", "gun": "Gün",
        "beta": "Beta", "alpha_%": "Alpha %", "upside_capture_%": "Upside Cap %",
        "downside_capture_%": "Downside Cap %", "corr_bench": "Korelasyon", "tracking_error_%": "TE %",
    })
    goster = [c for c in ["Getiri %", "Yıllık %", "Vol %", "Sharpe", "Sortino", "Maks DD %",
                          "Beta", "Alpha %", "Upside Cap %", "Downside Cap %", "Korelasyon", "TE %", "Gün"] if c in met.columns]
    st.dataframe(met[goster].round(2), use_container_width=True)
    port_r = bt["metrik"].loc["Portföy"]
    fark = []
    for ad in ("BIST100", "Mevduat", "TÜFE"):
        if ad in bt["metrik"].index:
            fark.append(f"{ad} farkı **{port_r['getiri_%'] - bt['metrik'].loc[ad, 'getiri_%']:+.1f} puan**")
    if fark:
        st.markdown("📊 Portföy getirisi — " + " · ".join(fark))
    # Alpha / Beta / Capture özeti
    if "beta" in bt["metrik"].columns and pd.notna(port_r.get("beta")):
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Beta (BIST100)", _f(port_r.get("beta"), 2))
        c2.metric("Alpha % (yıllık)", _f(port_r.get("alpha_%"), 1),
                  help="Jensen alpha: risksiz faiz + beta×piyasa üzerindeki fazla getiri")
        c3.metric("Upside Capture %", _f(port_r.get("upside_capture_%"), 0),
                  help="Piyasa yükselirken portföy ne kadar yakalıyor (>100 = daha agresif)")
        c4.metric("Downside Capture %", _f(port_r.get("downside_capture_%"), 0),
                  help="Piyasa düşerken portföy ne kadar kaybediyor (<100 = koruma)")
        st.caption("Downside Capture < 100 ve Upside Capture ≥ 100 → asimetrik koruma. Beta ≈ 1 piyasa kadar hareket.")
    st.line_chart(bt["nav"])
    ay_s = bt["aylik"]
    c1, c2, c3 = st.columns(3)
    c1.metric("Pozitif ay oranı", f"%{(ay_s > 0).mean() * 100:.0f}")
    c2.metric("En iyi ay", f"%{ay_s.max():.1f}", ay_s.idxmax())
    c3.metric("En kötü ay", f"%{ay_s.min():.1f}", ay_s.idxmin())
    st.caption("Aylık getiri (%)")
    st.bar_chart(ay_s)
    with st.expander("Fon katkıları"):
        st.dataframe(bt["katki"].round(2), use_container_width=True)


# ── Sekme 3: Yeniden dengeleme ──────────────────────────────────────────────
def _tab_denge(c: _Ctx):
    st = c.st
    sp = _sanal_portfoy(c)
    poz = sp.get("pozisyonlar") or {}
    kayitlar = kayit_yukle()
    res = st.session_state.get("ak_sonuc")
    hedefler = {}
    if res and not res["port"].get("error"):
        hedefler["🎯 Güncel akıllı portföy"] = res["port"]["weights"]
    for k in kayitlar:
        hedefler[f"💾 {k['ad']} ({k['tarih'][:10]})"] = k["agirliklar"]
    if not poz:
        st.info("'💼 Portföyüm' sayfasında fon pozisyonu (adet, maliyet) bulunamadı. Orada pozisyon ekleyip tekrar gelin.")
        return
    if not hedefler:
        st.info("Hedef portföy yok: önce portföyü oluşturun veya kaydedilmiş bir portföy seçin.")
        return
    n_fon = sum(1 for v in poz.values() if str(v.get("tur", "FON")).upper() != "HISSE")
    st.caption(f"Portföyüm: **{n_fon} fon** pozisyonu (hisseler hesaba katılmaz). Hedef ağırlıklara ulaşmak için AL/SAT/TUT planı çıkarır; "
               "emir vermez.")
    d1, d2, d3, d4 = st.columns(4)
    hedef_ad = d1.selectbox("Hedef portföy", list(hedefler), key="ak_dn_hedef")
    ek_nakit = d2.number_input("Eklenecek nakit (TL)", 0.0, 1e10, 0.0, 1000.0, key="ak_dn_nakit")
    tol = d3.number_input("Tolerans (puan)", 0.0, 20.0, 2.0, 0.5, key="ak_dn_tol",
                          help="Hedeften bu kadar puandan az sapan fonlara dokunulmaz (işlem maliyetini azaltır).")
    min_isl = d4.number_input("Min. işlem tutarı (TL)", 0.0, 1e9, 500.0, 100.0, key="ak_dn_min")
    if st.button("🔁 Planı hesapla", type="primary", key="ak_dn_btn", use_container_width=True):
        try:
            hedef_w = hedefler[hedef_ad]
            kodlar = sorted(set(str(k).upper() for k, v in poz.items() if str(v.get("tur", "FON")).upper() != "HISSE") | set(hedef_w))
            fy = _son_fiyatlar(c, kodlar)
            ad_map = {}
            if res:
                ad_map = {str(r["kod"]): _ad(r) for _, r in res["skorlu"].iterrows()}
            plan = yeniden_dengele(poz, hedef_w, fy, ek_nakit=ek_nakit, tolerans=tol, min_islem=min_isl, ad_map=ad_map)
            if res and "df" in plan:
                val = res["skorlu"].drop_duplicates("kod").set_index(res["skorlu"].drop_duplicates("kod")["kod"].astype(str))
                for col, yeni in (("valor_geri_alis", "valör"), ("risk_seviye", "risk"), ("akilli_skor_v2", "skor")):
                    if col in val.columns:
                        plan["df"][yeni] = plan["df"]["kod"].map(val[col])
            plan["hedef_ad"] = hedef_ad
            st.session_state.ak_plan = plan
        except Exception as e:
            st.error(f"Plan hatası: {e}")
    plan = st.session_state.get("ak_plan")
    if not plan:
        return
    if plan.get("error"):
        st.warning(plan["error"])
        return
    st.markdown(f"**Hedef:** {plan.get('hedef_ad')}")
    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Toplam (hedef bazı)", f"{_f(plan['toplam'], 0)} ₺")
    m2.metric("Toplam alış", f"{_f(plan['alis'], 0)} ₺")
    m3.metric("Toplam satış", f"{_f(plan['satis'], 0)} ₺")
    m4.metric("Devir oranı", f"%{plan['devir_%']:.1f}", help="Portföyün ne kadarının el değiştireceği")
    m5.metric("Kalan nakit", f"{_f(plan['nakit_fark'], 0)} ₺", help="Satış − alış + eklenen nakit")
    df = plan["df"].copy()
    sirali = df.assign(_s=df["eylem"].map({"SAT (çık)": 0, "SAT": 1, "AL": 2, "TUT": 3})).sort_values(["_s", "işlem_TL"]).drop(columns="_s")
    goster = sirali.copy()
    for col, d in (("mevcut_TL", 0), ("işlem_TL", 0), ("yaklaşık_adet", 2), ("tahmini_K/Z_TL", 0), ("fiyat", 4)):
        if col in goster.columns:
            goster[col] = goster[col].map(lambda v, d=d: _f(v, d))
    for col in ("mevcut_%", "hedef_%", "fark_puan"):
        goster[col] = goster[col].round(2)
    st.dataframe(goster, use_container_width=True, height=420)
    if plan.get("atlanan"):
        st.caption("ℹ Hesaba katılmayan hisse pozisyonları: " + ", ".join(plan["atlanan"]))
    if "valör" in df.columns and (df.loc[df["eylem"].str.startswith("SAT"), "valör"] > 0).any():
        mv = df.loc[df["eylem"].str.startswith("SAT"), "valör"].max()
        st.caption(f"⏳ Satılacak fonların en uzun geri alım valörü {mv:.0f} gün — alışlar için nakdin hesaba geçişini bekleyebilirsiniz.")
    st.caption("⚠ 'Tahmini K/Z' ortalama maliyete göredir; stopaj/vergi, komisyon ve valör hesaba katılmamıştır. "
               "Bu bir işlem planı önerisidir, yatırım tavsiyesi değildir.")
    if c.excel_btn:
        c.excel_btn(sirali, f"tefas_yeniden_dengeleme_{datetime.now():%Y%m%d_%H%M}.xlsx",
                    meta={"mod": "yeniden_dengeleme", "hedef": plan.get("hedef_ad")}, key="xl_ak_dn")
    if res:
        with st.expander("📋 Mevcut fonlarınızın akıllı karnesi"):
            sk = res["skorlu"].drop_duplicates("kod")
            hav = set(res["havuz"]["kod"].astype(str))
            tutulan = [str(k).upper() for k, v in poz.items() if str(v.get("tur", "FON")).upper() != "HISSE"]
            kr = sk[sk["kod"].astype(str).isin(tutulan)].copy()
            if kr.empty:
                st.caption("Fonlarınız bu tarama verisinde bulunamadı (kod uyuşmuyor veya serbest hariç tutuldu).")
            else:
                kr["sıra"] = kr["akilli_skor_v2"].rank(ascending=False, method="min")
                sira_all = sk["akilli_skor_v2"].rank(ascending=False, method="min")
                kr["evren_sırası"] = sira_all.loc[kr.index]
                kr["kalite_havuzunda"] = kr["kod"].astype(str).map(lambda k: "✓" if k in hav else "✗")
                cols = [x for x in ("kod", "ad", "akilli_skor_v2", "evren_sırası", "risk_seviye", "kalite_havuzunda",
                                    "getiri_1y", "sharpe", "max_drawdown") if x in kr.columns]
                st.dataframe(kr[cols].sort_values("akilli_skor_v2", ascending=False), use_container_width=True)


# ── Sekme 4: Hedef bazlı kurulum ────────────────────────────────────────────
def _port_from_weights(havuz: pd.DataFrame, weights: dict, yontem: str) -> dict:
    kod_s = havuz["kod"].astype(str)
    sec = havuz[kod_s.isin(weights)].copy().reset_index(drop=True)
    sec["agirlik_%"] = sec["kod"].astype(str).map(lambda k: round(weights[k] * 100, 2))
    return {"secili": sec.sort_values("agirlik_%", ascending=False).reset_index(drop=True), "weights": weights,
            "yontem": yontem, "n": len(sec)}


def _tab_hedef(c: _Ctx):
    st = c.st
    res = st.session_state.get("ak_sonuc")
    if not res:
        st.info("Önce '🎯 Portföy & 20 Tavsiye' sekmesinde havuzu oluşturun (aday fonlar oradan gelir).")
        return
    st.caption("Hedef getiri ve kabul edeceğiniz düşüşü girin; aday fonlardan binlerce kombinasyon denenir, kısıtlara uyan "
               "**en yüksek Sharpe'lı** portföy bulunur. Uygun kombinasyon yoksa en yakını ve ulaşılabilir sınırlar gösterilir.")
    h1, h2, h3, h4 = st.columns(4)
    hedef = h1.number_input("Hedef yıllık getiri %", 0.0, 500.0, 50.0, 5.0, key="ak_h_get")
    dd = h2.number_input("Kabul edilen maks. düşüş %", 0.5, 80.0, 10.0, 0.5, key="ak_h_dd")
    mv = h3.number_input("Maks. volatilite % (0 = yok)", 0.0, 100.0, 0.0, 1.0, key="ak_h_vol")
    pen = h4.selectbox("Veri penceresi (ay)", [6, 12, 24, 36], index=1, key="ak_h_ay")
    i1, i2, i3, i4 = st.columns(4)
    n_fon = i1.slider("Fon sayısı", 4, 15, 8, key="ak_h_n")
    mw = i2.slider("Tek fon max %", 10, 50, 25, key="ak_h_mw") / 100.0
    aday_n = i3.slider("Aday fon sayısı", 15, 60, 30, key="ak_h_aday")
    n_ornek = i4.selectbox("Denenecek kombinasyon", [2000, 4000, 8000], index=1, key="ak_h_ornek")
    if st.button("🎚️ Portföyü ara", type="primary", key="ak_h_btn", use_container_width=True):
        try:
            hv = res["havuz"].head(aday_n)
            seri = serileri_getir(st, c.get_analiz, hv["kod"].astype(str).tolist(), periyod=int(pen) + 1,
                                  ilerleme="Aday fiyatları alınıyor…")
            skorlar = {str(r["kod"]): float(r["akilli_skor_v2"]) for _, r in hv.iterrows()}
            r = hedef_bazli_ara(seri, skorlar, hedef_getiri=hedef, max_dd=dd, max_vol=(mv or None), n_fon=n_fon,
                                max_w=mw, ay=int(pen), rf=c.rf, n_ornek=int(n_ornek))
            r["girdi"] = {"hedef": hedef, "dd": dd, "pen": int(pen)}
            st.session_state.ak_hedef = r
        except Exception as e:
            st.error(f"Arama hatası: {e}")
    r = st.session_state.get("ak_hedef")
    if not r:
        return
    if r.get("error"):
        st.warning(r["error"])
        return
    e = r["en_iyi"]
    if r["uygun"]:
        st.success(f"✅ Kısıtlara uyan **{r['n_uygun']:,}** kombinasyon bulundu (denenen {r['n_ornek']:,}); en yüksek Sharpe'lısı:".replace(",", "."))
    else:
        u = r["ulasilabilir"]
        st.warning(f"Kısıtların hepsini sağlayan kombinasyon bulunamadı. Bu aday havuzunda ulaşılabilen: en yüksek yıllık getiri "
                   f"≈ %{u['yillik_max_%']:.0f}, en sığ düşüş ≈ {u['dd_en_iyi_%']:.1f}%. En yakın kombinasyon gösteriliyor — "
                   "hedefi/düşüş sınırını gevşetmeyi veya aday sayısını artırmayı deneyin.")
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Yıllık getiri %", _f(e["yillik_%"]))
    m2.metric("Volatilite %", _f(e["vol_%"]))
    m3.metric("Maks. düşüş %", _f(e["max_dd_%"]))
    m4.metric("Sharpe", _f(e["sharpe"], 2))
    hv = res["havuz"].drop_duplicates("kod").set_index(res["havuz"].drop_duplicates("kod")["kod"].astype(str))
    tab = pd.DataFrame([{"kod": k, "ad": str(hv.loc[k, "ad"])[:50] if k in hv.index and "ad" in hv.columns else k,
                         "ağırlık_%": round(w * 100, 2),
                         "risk": hv.loc[k, "risk_seviye"] if k in hv.index and "risk_seviye" in hv.columns else ""}
                        for k, w in sorted(e["agirlik"].items(), key=lambda x: -x[1])])
    st.dataframe(tab, use_container_width=True)
    if r.get("alternatifler"):
        with st.expander("Alternatif kombinasyonlar"):
            for i, a in enumerate(r["alternatifler"], 1):
                st.markdown(f"**{i}.** getiri %{_f(a['yillik_%'])} · vol %{_f(a['vol_%'])} · DD {_f(a['max_dd_%'])}% · "
                            f"Sharpe {_f(a['sharpe'], 2)} — " + ", ".join(f"`{k}` %{w * 100:.0f}" for k, w in sorted(a["agirlik"].items(), key=lambda x: -x[1])))
    st.warning("⚠ Bu, **geçmiş** verilerde hedefe en iyi uyan kombinasyondur (aşırı uyum riski). Aynı sonucun gelecekte tekrarlanması "
               "garanti değildir; hedef ne kadar yüksekse risk o kadar artar.")
    port_h = _port_from_weights(res["havuz"], e["agirlik"], "hedef_bazli")
    b1, b2, b3 = st.columns(3)
    nm = b1.text_input("Kayıt adı", value=f"Hedef %{r['girdi']['hedef']:.0f}/DD{r['girdi']['dd']:.0f} {datetime.now():%d.%m}", key="ak_h_ad")
    if b2.button("💾 Kaydet", key="ak_h_kaydet", use_container_width=True):
        try:
            fy = _son_fiyatlar(c, list(e["agirlik"]))
            sk = {str(k): float(v) for k, v in zip(port_h["secili"]["kod"], port_h["secili"]["akilli_skor_v2"])}
            kyt = kayit_olustur(nm, port_h, res["profil"], fy, sk, {"hedef": r["girdi"]})
            if len(kyt["baslangic_fiyat"]) < 2:
                st.error("Fiyatlar alınamadı; kaydedilemedi.")
            else:
                lst = kayit_yukle()
                lst.append(kyt)
                kayit_yaz(lst)
                st.success("Kaydedildi (💾 Kayıtlı & izleme).")
        except Exception as ex:
            st.error(f"Kayıt hatası: {ex}")
    if c.sepet_ekle and b3.button("🛒 Sepete ekle", key="ak_h_sepet", use_container_width=True):
        n = c.sepet_ekle(list(e["agirlik"]), ad_map={str(r_["kod"]): _ad(r_) for _, r_ in port_h["secili"].iterrows()}, kaynak="akilli_hedef")
        st.success(f"{n} fon sepete eklendi")


# ── Sekme 5: Kayıtlı & izleme ───────────────────────────────────────────────
def _tab_kayit(c: _Ctx):
    st = c.st
    lst = kayit_yukle()
    with st.expander("📤 Dışa / içe aktar (Streamlit Cloud'da yenilemede dosya silinebilir — yedek alın)"):
        e1, e2 = st.columns(2)
        e1.download_button("⬇ Kayıtları JSON indir", data=json.dumps({"portfoyler": lst}, ensure_ascii=False, indent=2),
                           file_name="akilli_portfoyler.json", mime="application/json", key="ak_json_dl")
        up = e2.file_uploader("JSON yükle (birleştirir)", type=["json"], key="ak_json_up")
        if up is not None and st.button("İçe aktar", key="ak_json_imp"):
            try:
                d = json.loads(up.getvalue().decode("utf-8"))
                yeni = d.get("portfoyler") if isinstance(d, dict) else d
                ids = {k["id"] for k in lst}
                eklenen = [k for k in (yeni or []) if isinstance(k, dict) and k.get("id") and k["id"] not in ids]
                kayit_yaz(lst + eklenen)
                st.success(f"{len(eklenen)} kayıt eklendi")
                st.rerun()
            except Exception as ex:
                st.error(f"İçe aktarma hatası: {ex}")
    if not lst:
        st.info("Henüz kayıtlı portföy yok. '🎯 Portföy & 20 Tavsiye' veya '🎚️ Hedef bazlı' sekmesinde **Kaydet**'e basın.")
        return
    etiket = {k["id"]: f"{k['ad']} — {k['tarih'][:10]} ({k.get('profil', '')})" for k in lst}
    sid = st.selectbox("Kayıtlı portföy", list(etiket), format_func=lambda i: etiket[i], key="ak_kyt_sec")
    kyt = next(k for k in lst if k["id"] == sid)
    gun = (datetime.now() - datetime.fromisoformat(kyt["tarih"])).days
    st.caption(f"Oluşturulma: {kyt['tarih'][:16].replace('T', ' ')} ({gun} gün önce) · yöntem: "
               f"{AGIRLIK_YONTEMLERI.get(kyt.get('yontem'), kyt.get('yontem'))} · {len(kyt['agirliklar'])} fon")
    a1, a2 = st.columns([3, 1])
    bist = a1.checkbox("BIST100 ile kıyasla", value=False, key="ak_kyt_bist")
    if a2.button("📊 Güncel durumu getir", type="primary", key="ak_kyt_btn", use_container_width=True):
        try:
            ay = max(2, int(math.ceil(gun / 30.0)) + 2)
            seri = serileri_getir(st, c.get_analiz, list(kyt["agirliklar"]), periyod=ay, ilerleme="Güncel fiyatlar alınıyor…")
            iz = izleme_hesapla(kyt, seri, rf=c.rf)
            if not iz.get("error") and bist:
                bm = benchmark_serileri(iz["nav"].index, c.cfg, bist=True)
                iz["bist"] = bm.get("BIST100")
            st.session_state.ak_iz = {"id": sid, **iz}
        except Exception as ex:
            st.error(f"İzleme hatası: {ex}")
    iz = st.session_state.get("ak_iz")
    if iz and iz.get("id") == sid:
        if iz.get("error"):
            st.warning(iz["error"])
        else:
            m = iz["metrik"]
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Kayıttan beri getiri %", _f(iz["toplam_%"], 2))
            m2.metric("Gün", iz["gun"])
            m3.metric("Maks. düşüş %", _f(m.get("max_dd_%")))
            m4.metric("Volatilite %", _f(m.get("vol_%")))
            nav_df = pd.DataFrame({"Portföy": iz["nav"]})
            if iz.get("bist") is not None:
                b = iz["bist"].reindex(iz["nav"].index, method="ffill")
                nav_df["BIST100"] = b / b.dropna().iloc[0] * 100.0 if b.notna().any() else np.nan
            st.line_chart(nav_df)
            d = iz["df"].copy()
            st.dataframe(d, use_container_width=True)
            kay = d[d["kayma_puan"].abs() >= 3]
            if not kay.empty:
                st.info("🔁 Ağırlığı hedeften ≥3 puan kayan fonlar: " + ", ".join(
                    f"{r.kod} ({r.kayma_puan:+.1f})" for r in kay.itertuples()) + " — '🔁 Yeniden dengeleme' sekmesi bu kaydı hedef alabilir.")
            if iz.get("eksik"):
                st.caption("Fiyatı alınamayan fonlar: " + ", ".join(iz["eksik"]))
    res = st.session_state.get("ak_sonuc")
    with st.expander("🔄 Son taramaya göre değişim kontrolü"):
        if not res:
            st.caption("Önce '🎯 Portföy & 20 Tavsiye' sekmesinde güncel veriyle portföyü oluşturun.")
        else:
            dk = degisim_kontrolu(kyt, res["port"], res["skorlu"], res["havuz"])
            if dk.get("yeni") is not None:
                st.markdown(f"**Yeni portföyde olup kayıtta olmayan:** {', '.join(dk['yeni']) or '—'}")
                st.markdown(f"**Kayıtta olup yeni portföyden çıkan:** {', '.join(dk['cikan']) or '—'}")
                st.dataframe(dk["agirlik_df"], use_container_width=True)
            if dk.get("skor_df") is not None:
                st.caption("Kayıtlı fonların güncel skoru / sırası")
                st.dataframe(dk["skor_df"], use_container_width=True)
    x1, x2 = st.columns([3, 1])
    onay = x1.checkbox("Bu kaydı silmek istiyorum", key=f"ak_del_ok_{sid}")
    if x2.button("🗑 Sil", key="ak_del", disabled=not onay, use_container_width=True):
        kayit_yaz([k for k in lst if k["id"] != sid])
        st.rerun()


# ── Ana giriş ───────────────────────────────────────────────────────────────
def render(st, core, get_analiz, sepet_ekle=None, download_excel_button=None, show_df=None, sanal_portfoy_getir=None):
    st.header("🧠 Akıllı Portföy")
    st.caption("Gündem rejimi · profil skoru · 20 tavsiye · backtest (alpha/beta/capture) · dengeleme · hedef · kayıt")
    c = _Ctx(st, core, get_analiz, sepet_ekle, download_excel_button, show_df, sanal_portfoy_getir)
    df_src = _veri_kaynagi(c)
    t0, t1, t2, t3, t4, t5 = st.tabs([
        "📰 Gündem & filtre", "🎯 Portföy & 20 Tavsiye", "🧪 Geriye dönük test",
        "🔁 Yeniden dengeleme", "🎚️ Hedef bazlı kurulum", "💾 Kayıtlı & izleme",
    ])
    for tab, fn in (
        (t0, lambda: _tab_gundem(c, df_src)),
        (t1, lambda: _tab_portfoy(c, df_src)),
        (t2, lambda: _tab_backtest(c)),
        (t3, lambda: _tab_denge(c)),
        (t4, lambda: _tab_hedef(c)),
        (t5, lambda: _tab_kayit(c)),
    ):
        with tab:
            try:
                fn()
            except Exception as e:
                st.error(f"Bu sekmede beklenmeyen hata: {e}")
    st.caption("⚠ Geçmiş performans geleceği garanti etmez. Bu çıktılar otomatik skor/sıralama/simülasyondur; yatırım tavsiyesi değildir.")
