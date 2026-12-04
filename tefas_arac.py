# -*- coding: utf-8 -*-
"""
tefas_arac.py — Analiz Araçları (tefas_gui.py "🛠️ Analiz Araçları" ve "📅 Günlük Özet" sayfaları)

Fon tarafı : Monte Carlo + stres testi · birleşik varlık dağılımı & gizli risk · rejim/yakalama/faktör maruziyeti ·
             kurucu karnesi · fon akışı (anlık görüntü geçmişi) · vergi duyarlı net getiri
Hisse tarafı: hisse tarayıcı + faktör profili + karma (hisse+fon) portföy · temettü takvimi · haber duyarlılığı
Piyasa     : kategori / sektör / makro ısı haritası
Takip      : kayıtlı portföyler için otomatik uyarı üretimi, günlük özet
Mantık pandas/numpy; ağ erişimi (yfinance) hata verirse ilgili araç sessizce "veri yok" der.
Not: Çıktılar bilgi amaçlıdır, yatırım/vergi tavsiyesi değildir.
"""
from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

import tefas_akilli as A

try:
    import tefas_cache as _tc
except Exception:  # pragma: no cover
    _tc = None

GUN = 252
YF_LOG = {"ok": 0, "hata": 0, "son_hata": "", "son_ok": None}
SNAP = Path(__file__).resolve().parent / "panel_data" / "fon_snapshot.csv"
_f = A._f


# ═══════════════════════════════════════════════════════════════════════════
# Veri: yfinance (cache'li, hata toleranslı)
# ═══════════════════════════════════════════════════════════════════════════
def _periyod_str(ay: int) -> str:
    return "1mo" if ay <= 1 else "3mo" if ay <= 3 else "6mo" if ay <= 6 else "1y" if ay <= 12 else "2y" if ay <= 24 else "5y" if ay <= 60 else "10y"


def yf_seri(sembol: str, ay: int = 13, ttl_saat: float = 6.0) -> pd.Series | None:
    """Kapanış serisi (tz'siz, normalize). Disk cache + bayat fallback."""
    anahtar = f"yf_{sembol}"
    s = _tc.oku(anahtar, ay, ttl_saat) if _tc else None
    if s is not None:
        return s
    try:
        import yfinance as yf
        h = yf.Ticker(sembol).history(period=_periyod_str(ay), auto_adjust=True)
        if h is None or h.empty:
            raise ValueError("boş")
        c = h["Close"].dropna()
        idx = pd.to_datetime(c.index)
        if getattr(idx, "tz", None) is not None:
            idx = idx.tz_localize(None)
        c.index = idx.normalize()
        c = c[~c.index.duplicated(keep="last")].sort_index()
        if len(c) >= 5:
            if _tc:
                _tc.yaz(anahtar, c, ay)
            YF_LOG["ok"] += 1
            YF_LOG["son_ok"] = datetime.now().isoformat(timespec="seconds")
            return c
    except Exception as e:
        YF_LOG["hata"] += 1
        YF_LOG["son_hata"] = f"{sembol}: {str(e)[:100]}"
    return _tc.oku(anahtar, ay, bayat_ok=True) if _tc else None


def yf_ohlcv(sembol: str, ay: int = 13, ttl_saat: float = 6.0) -> pd.DataFrame | None:
    """Open/High/Low/Close/Volume (tz'siz). Disk cache + bayat fallback."""
    anahtar = f"ohlcv_{sembol}"
    d = _tc.oku_df(anahtar, ay, ttl_saat) if _tc else None
    if d is not None:
        return d
    try:
        import yfinance as yf
        h = yf.Ticker(sembol).history(period=_periyod_str(ay), auto_adjust=True)
        if h is None or h.empty:
            raise ValueError("boş")
        d = h[[c for c in ("Open", "High", "Low", "Close", "Volume") if c in h.columns]].dropna(subset=["Close"]).copy()
        idx = pd.to_datetime(d.index)
        if getattr(idx, "tz", None) is not None:
            idx = idx.tz_localize(None)
        d.index = idx.normalize()
        d = d[~d.index.duplicated(keep="last")].sort_index()
        if len(d) >= 5:
            if _tc:
                _tc.yaz_df(anahtar, d, ay)
            YF_LOG["ok"] += 1
            YF_LOG["son_ok"] = datetime.now().isoformat(timespec="seconds")
            return d
    except Exception as e:
        YF_LOG["hata"] += 1
        YF_LOG["son_hata"] = f"{sembol}: {str(e)[:100]}"
    return _tc.oku_df(anahtar, ay, bayat_ok=True) if _tc else None


def yf_splits(sembol: str) -> pd.Series | None:
    """Bölünme/bedelsiz oranları (Yahoo)."""
    try:
        import yfinance as yf
        sp = yf.Ticker(sembol).splits
        if sp is None or len(sp) == 0:
            return None
        idx = pd.to_datetime(sp.index)
        if getattr(idx, "tz", None) is not None:
            idx = idx.tz_localize(None)
        return pd.Series(sp.to_numpy(dtype=float), index=idx.normalize())
    except Exception:
        return None


def yf_temettu(sembol: str) -> pd.Series | None:
    try:
        import yfinance as yf
        d = yf.Ticker(sembol).dividends
        if d is None or len(d) == 0:
            return None
        idx = pd.to_datetime(d.index)
        if getattr(idx, "tz", None) is not None:
            idx = idx.tz_localize(None)
        d = pd.Series(d.to_numpy(dtype=float), index=idx.normalize())
        return d.sort_index()
    except Exception:
        return None


def yf_temel(sembol: str) -> dict:
    """F/K, PD/DD, ROE, temettü verimi, büyüme (yfinance .info; alan yoksa boş)."""
    out: dict = {}
    try:
        import yfinance as yf
        inf = yf.Ticker(sembol).info or {}
        mp = {"fk": "trailingPE", "pd_dd": "priceToBook", "roe": "returnOnEquity", "temettu_verimi": "dividendYield",
              "buyume": "earningsGrowth", "piyasa_degeri": "marketCap", "kar_marji": "profitMargins"}
        for k, v in mp.items():
            x = inf.get(v)
            if isinstance(x, (int, float)) and x == x:
                out[k] = float(x)
        for k in ("roe", "buyume", "kar_marji"):  # oran → %
            if k in out:
                out[k] *= 100.0
        if "temettu_verimi" in out and out["temettu_verimi"] < 1:  # bazı sürümlerde oran, bazılarında %
            out["temettu_verimi"] *= 100.0
    except Exception:
        pass
    return out


def yf_haber(sembol: str, limit: int = 15) -> list[dict]:
    try:
        import yfinance as yf
        items = yf.Ticker(sembol).news or []
    except Exception:
        return []
    out = []
    for it in items[:limit]:
        if not isinstance(it, dict):
            continue
        cont = it.get("content") if isinstance(it.get("content"), dict) else {}
        baslik = it.get("title") or cont.get("title")
        if not baslik:
            continue
        link = it.get("link") or ((cont.get("canonicalUrl") or {}).get("url") if isinstance(cont.get("canonicalUrl"), dict) else None)
        out.append({"baslik": str(baslik), "link": link, "tarih": it.get("providerPublishTime") or cont.get("pubDate")})
    return out


# ═══════════════════════════════════════════════════════════════════════════
# 1) Monte Carlo + stres testi
# ═══════════════════════════════════════════════════════════════════════════
def monte_carlo(rets: pd.DataFrame, w, *, gun: int = GUN, n: int = 5000, blok: int = 10,
                beklenen_yillik: float | None = None, hedef: float | None = None, seed: int = 7) -> dict:
    """Blok bootstrap: tarihsel günlük portföy getirilerinden blok blok örnekleyerek `gun` günlük yollar üretir.
    beklenen_yillik (%) verilirse ortalama getiri bu değere ayarlanır (geçmiş getiri aşırıysa dengeler)."""
    w = np.asarray(w, dtype=float)
    w = w / w.sum()
    pr = rets.to_numpy() @ w
    T = len(pr)
    if T < 30:
        return {"error": "Simülasyon için en az ~30 günlük veri gerekir."}
    if beklenen_yillik is not None:
        pr = pr - pr.mean() + (1 + beklenen_yillik / 100.0) ** (1.0 / GUN) - 1
    blok = int(max(1, min(blok, T)))
    rng = np.random.default_rng(seed)
    nb = int(math.ceil(gun / blok))
    starts = rng.integers(0, T, size=(n, nb))
    idx = ((starts[:, :, None] + np.arange(blok)[None, None, :]) % T).reshape(n, -1)[:, :gun]
    cum = np.cumprod(1 + pr[idx], axis=1)
    son = cum[:, -1] - 1
    tepe = np.maximum.accumulate(np.concatenate([np.ones((n, 1)), cum], axis=1), axis=1)[:, 1:]
    dd = (cum / tepe - 1).min(axis=1)
    pc = {p: float(np.percentile(son, p) * 100) for p in (5, 25, 50, 75, 95)}
    q5 = np.percentile(son, 5)
    adim = max(1, gun // 60)
    fan = pd.DataFrame(np.percentile(cum - 1, [5, 25, 50, 75, 95], axis=0)[:, ::adim].T * 100,
                       columns=["%5", "%25", "Medyan", "%75", "%95"])
    fan.index = np.arange(1, gun + 1)[::adim]
    out = {
        "yuzdelik": pc, "var95_%": float(-q5 * 100), "cvar95_%": float(-son[son <= q5].mean() * 100),
        "p_kayip_%": float((son < 0).mean() * 100), "p_kayip10_%": float((son < -0.10).mean() * 100),
        "dd_medyan_%": float(np.median(dd) * 100), "dd_kotu95_%": float(np.percentile(dd, 5) * 100),
        "fan": fan, "n": n, "gun": gun, "ort_%": float(son.mean() * 100),
    }
    if hedef is not None:
        out["p_hedef_%"] = float((son >= hedef / 100.0).mean() * 100)
    return out


def tarihsel_stres(pr: pd.Series, pencereler=(1, 5, 20, 60)) -> pd.DataFrame:
    """Portföyün tarihteki en kötü 1/5/20/60 günlük dönemleri + maks. düşüş."""
    cum = (1 + pr.fillna(0)).cumprod()
    rows = []
    for p in pencereler:
        if len(cum) <= p:
            continue
        rp = cum / cum.shift(p) - 1
        bit = rp.idxmin()
        bas = cum.index[max(0, cum.index.get_loc(bit) - p)]
        rows.append({"dönem": f"{p} gün", "en_kötü_%": float(rp.min() * 100), "başlangıç": bas.date(), "bitiş": bit.date()})
    dd = cum / cum.cummax() - 1
    if len(dd):
        dip = dd.idxmin()
        tepe = cum.loc[:dip].idxmax()
        rows.append({"dönem": "Maks. düşüş", "en_kötü_%": float(dd.min() * 100), "başlangıç": tepe.date(), "bitiş": dip.date()})
    return pd.DataFrame(rows)


def faktor_maruziyet(y: pd.Series, X: pd.DataFrame, min_gun: int = 60) -> dict | None:
    """OLS: y = a + Σ b_i·x_i. Günlük getiriler. t-istatistikleri ve R² döner."""
    d = pd.concat([y.rename("__y"), X], axis=1).dropna()
    if len(d) < min_gun or X.shape[1] == 0:
        return None
    Y = d["__y"].to_numpy()
    M = np.column_stack([np.ones(len(d)), d[list(X.columns)].to_numpy()])
    beta = np.linalg.lstsq(M, Y, rcond=None)[0]
    res = Y - M @ beta
    n, k = M.shape
    s2 = float(res @ res) / max(n - k, 1)
    se = np.sqrt(np.clip(np.diag(s2 * np.linalg.pinv(M.T @ M)), 0, None))
    sst = float(((Y - Y.mean()) ** 2).sum())
    t = np.where(se > 0, beta / np.where(se > 0, se, 1), np.nan)
    return {"beta": dict(zip(X.columns, beta[1:])), "t": dict(zip(X.columns, t[1:])),
            "alfa_yillik_%": float(((1 + beta[0]) ** GUN - 1) * 100), "r2": float(1 - (res @ res) / sst) if sst > 0 else float("nan"), "n": n}


def stres_senaryo(betalar: dict, soklar: dict) -> float:
    """Doğrusal duyarlılıkla beklenen portföy etkisi (%). soklar: {'BIST100': -20, 'USD/TRY': +15}"""
    return float(sum(betalar.get(k, 0.0) * v for k, v in soklar.items()))


def yakalama(r: pd.Series, b: pd.Series) -> dict | None:
    d = pd.concat([r.rename("r"), b.rename("b")], axis=1).dropna()
    if len(d) < 40:
        return None
    up, dn = d[d["b"] > 0], d[d["b"] < 0]
    out = {"gun": len(d)}
    out["yukari_yakalama_%"] = float(up["r"].mean() / up["b"].mean() * 100) if len(up) > 5 and up["b"].mean() != 0 else float("nan")
    out["asagi_yakalama_%"] = float(dn["r"].mean() / dn["b"].mean() * 100) if len(dn) > 5 and dn["b"].mean() != 0 else float("nan")
    var_b = float(d["b"].var())
    out["beta"] = float(d["r"].cov(d["b"]) / var_b) if var_b > 0 else float("nan")
    out["korelasyon"] = float(d["r"].corr(d["b"]))
    return out


def rejim_tablosu(r: pd.Series, b: pd.Series, pencere: int = 60, esik: float = 8.0) -> pd.DataFrame:
    """Piyasa rejimlerine göre portföy davranışı: b'nin son `pencere` günlük getirisine (±esik %) ve oynaklığına göre."""
    d = pd.concat([r.rename("r"), b.rename("b")], axis=1).dropna()
    if len(d) < pencere + 30:
        return pd.DataFrame()
    iz = (1 + d["b"]).rolling(pencere).apply(np.prod, raw=True) - 1
    vol = d["b"].rolling(20).std()
    d["trend"] = np.where(iz > esik / 100, "Yükseliş", np.where(iz < -esik / 100, "Düşüş", "Yatay"))
    med = vol.median()
    d["vol"] = np.where(vol > med, "Yüksek oynaklık", "Düşük oynaklık")
    d = d.dropna(subset=["trend"]).iloc[pencere:]
    rows = []
    for kolon in ("trend", "vol"):
        for ad, g in d.groupby(kolon):
            if len(g) < 5:
                continue
            rows.append({"rejim": ad, "gün": len(g), "portföy_yıllık_%": float(((1 + g["r"]).prod() ** (GUN / len(g)) - 1) * 100),
                         "piyasa_yıllık_%": float(((1 + g["b"]).prod() ** (GUN / len(g)) - 1) * 100),
                         "pozitif_gün_%": float((g["r"] > 0).mean() * 100)})
    return pd.DataFrame(rows)


# ═══════════════════════════════════════════════════════════════════════════
# 2) Birleşik varlık dağılımı & gizli risk
# ═══════════════════════════════════════════════════════════════════════════
def dagilim_vektorleri(analiz, kodlar) -> dict:
    """analiz.api.dagilimlar() / dagilim_ozet() → {kod: {varlık: %}}"""
    out: dict = {}
    try:
        dag = analiz.api.dagilimlar()
        if dag is None or getattr(dag, "empty", True):
            return out
        kk = dag["kod"].astype(str).str.upper()
        for k in kodlar:
            rr = dag[kk == str(k).upper()]
            if rr.empty:
                continue
            oz = analiz.api.dagilim_ozet(rr.iloc[0]) or {}
            v = {str(a): float(b) for a, b in oz.items() if isinstance(b, (int, float, np.floating)) and b == b and b > 0}
            if v:
                out[str(k)] = v
    except Exception:
        pass
    return out


def birlesik_dagilim(vekt: dict, weights: dict) -> dict | None:
    kodlar = [k for k in vekt if k in weights]
    if len(kodlar) < 1:
        return None
    M = pd.DataFrame({k: pd.Series(vekt[k]) for k in kodlar}).fillna(0.0)
    w = pd.Series({k: weights[k] for k in kodlar}, dtype=float)
    w = w / w.sum()
    dist = (M * w).sum(axis=1).sort_values(ascending=False)
    nrm = np.maximum(np.linalg.norm(M.to_numpy(), axis=0), 1e-12)
    Mn = M.to_numpy() / nrm
    sim = pd.DataFrame(Mn.T @ Mn, index=M.columns, columns=M.columns)
    toplam = float(dist.sum()) or 1.0
    hhi = float(((dist / toplam) ** 2).sum())
    cift = [(a, b, float(sim.loc[a, b])) for i, a in enumerate(M.columns) for b in M.columns[i + 1:] if sim.loc[a, b] >= 0.90]
    return {"dagilim": dist, "fon_dagilim": M, "benzerlik": sim, "etkin_sinif": 1.0 / hhi if hhi > 0 else float("nan"),
            "benzer_ciftler": sorted(cift, key=lambda x: -x[2]), "kapsanan": len(kodlar), "toplam": len(weights)}


# ═══════════════════════════════════════════════════════════════════════════
# 3) Kurucu karnesi
# ═══════════════════════════════════════════════════════════════════════════
def kurucu_karnesi(df: pd.DataFrame, min_fon: int = 3, kolon: str = "kurucu") -> pd.DataFrame:
    if kolon not in df.columns:
        return pd.DataFrame()
    d = df if "akilli_skor_v2" in df.columns else A.akilli_skor_hesapla(df, "Dengeli")
    d = d[d["akilli_skor_v2"].notna()].copy()
    d[kolon] = d[kolon].astype(str).str.strip()
    d = d[~d[kolon].isin(["", "nan", "None"])]
    q75 = d["akilli_skor_v2"].quantile(0.75) if len(d) else np.nan
    rows = []
    for ad, g in d.groupby(kolon):
        if len(g) < min_fon:
            continue
        rows.append({
            "kurucu": ad[:45], "fon_sayısı": len(g), "skor_medyan": g["akilli_skor_v2"].median(),
            "skor_std": g["akilli_skor_v2"].std(ddof=0),
            "üst_çeyrek_oranı_%": float((g["akilli_skor_v2"] >= q75).mean() * 100),
            "getiri_1y_medyan": A._num(g, "getiri_1y").median(), "sharpe_medyan": A._num(g, "sharpe").median(),
            "maks_dd_medyan": A._num(g, "max_drawdown").median(),
            "büyüklük_toplam": A._num(g, "buyukluk").sum() if "buyukluk" in g.columns else np.nan,
            "en_iyi_fon": str(g.sort_values("akilli_skor_v2", ascending=False).iloc[0].get("kod", "")),
        })
    out = pd.DataFrame(rows)
    return out.sort_values("skor_medyan", ascending=False).reset_index(drop=True) if not out.empty else out


# ═══════════════════════════════════════════════════════════════════════════
# 4) Fon akışı (anlık görüntü geçmişi)
# ═══════════════════════════════════════════════════════════════════════════
def snapshot_kaydet(df: pd.DataFrame, yol: Path | None = None, tarih: str | None = None, saklama_gun: int = 400) -> bool:
    yol = yol or SNAP
    if df is None or df.empty or "kod" not in df.columns:
        return False
    cols = [c for c in ("kod", "buyukluk", "yatirimci", "fiyat") if c in df.columns]
    if len(cols) < 2:
        return False
    t = tarih or date.today().isoformat()
    yeni = df[cols].copy()
    yeni["kod"] = yeni["kod"].astype(str)
    for c in cols[1:]:
        yeni[c] = pd.to_numeric(yeni[c], errors="coerce")
    yeni["tarih"] = t
    try:
        if yol.exists():
            eski = pd.read_csv(yol)
            eski = eski[eski["tarih"].astype(str) != t]
            yeni = pd.concat([eski, yeni], ignore_index=True)
        sinir = (pd.Timestamp(t) - pd.Timedelta(days=saklama_gun)).date().isoformat()
        yeni = yeni[yeni["tarih"].astype(str) >= sinir]
        yol.parent.mkdir(parents=True, exist_ok=True)
        yeni.to_csv(yol, index=False)
        return True
    except Exception:
        return False


def snapshot_tarihleri(yol: Path | None = None) -> list[str]:
    yol = yol or SNAP
    try:
        return sorted(pd.read_csv(yol, usecols=["tarih"])["tarih"].astype(str).unique().tolist()) if yol.exists() else []
    except Exception:
        return []


def akis_analizi(yol: Path | None = None, hedef_gun: int = 30, min_gun: int = 5) -> pd.DataFrame:
    """Son anlık görüntü ile ~hedef_gun önceki arasında büyüklük/yatırımcı/net akış değişimi."""
    yol = yol or SNAP
    try:
        d = pd.read_csv(yol)
    except Exception:
        return pd.DataFrame()
    if d.empty:
        return pd.DataFrame()
    d["t"] = pd.to_datetime(d["tarih"])
    son_t = d["t"].max()
    adaylar = sorted(d.loc[d["t"] <= son_t - pd.Timedelta(days=min_gun), "t"].unique())
    if not adaylar:
        return pd.DataFrame()
    hedef = son_t - pd.Timedelta(days=hedef_gun)
    onc_t = min(adaylar, key=lambda x: abs((pd.Timestamp(x) - hedef).days))
    s1 = d[d["t"] == son_t].drop_duplicates("kod").set_index("kod")
    s0 = d[d["t"] == onc_t].drop_duplicates("kod").set_index("kod")
    ortak = s1.index.intersection(s0.index)
    rows = []
    for k in ortak:
        a, b = s0.loc[k], s1.loc[k]
        row = {"kod": k, "önceki": pd.Timestamp(onc_t).date(), "son": son_t.date(), "gün": int((son_t - pd.Timestamp(onc_t)).days)}
        if "buyukluk" in d.columns and a.get("buyukluk", 0) and a["buyukluk"] > 0 and b.get("buyukluk") == b.get("buyukluk"):
            row["büyüklük_değişim_%"] = (b["buyukluk"] / a["buyukluk"] - 1) * 100
            if "fiyat" in d.columns and a.get("fiyat", 0) and a["fiyat"] > 0 and b.get("fiyat") == b.get("fiyat"):
                row["fiyat_değişim_%"] = (b["fiyat"] / a["fiyat"] - 1) * 100
                row["net_akış_%"] = (b["buyukluk"] - a["buyukluk"] * (b["fiyat"] / a["fiyat"])) / a["buyukluk"] * 100
        if "yatirimci" in d.columns and a.get("yatirimci", 0) and a["yatirimci"] > 0 and b.get("yatirimci") == b.get("yatirimci"):
            row["yatırımcı_değişim_%"] = (b["yatirimci"] / a["yatirimci"] - 1) * 100
        rows.append(row)
    out = pd.DataFrame(rows)
    if out.empty:
        return out

    def sinyal(r):
        akis, yat = r.get("net_akış_%"), r.get("yatırımcı_değişim_%")
        if akis == akis and akis is not None and akis >= 20 and (yat is None or yat != yat or yat >= 10):
            return "🔥 Kalabalık giriş"
        if akis == akis and akis is not None and akis <= -10:
            return "🚪 Çıkış başladı"
        if yat == yat and yat is not None and yat <= -10:
            return "👥 Yatırımcı kaybı"
        return ""
    out["sinyal"] = out.apply(sinyal, axis=1)
    return out


# ═══════════════════════════════════════════════════════════════════════════
# 5) Vergi duyarlı net getiri  (oranlar düzenlenebilir; 2026 kamuya açık kaynaklara göre varsayılan)
# ═══════════════════════════════════════════════════════════════════════════
VERGI_SINIFLARI = {
    "Hisse senedi yoğun (TEFAS'ta işlem gören)": 0.0,
    "Diğer fonlar (para piyasası, borçlanma, değişken, karma, döviz, serbest...)": 17.5,
    "Eski alım (9.7.2025 öncesi, kendi oranınız)": 15.0,
}


def vergi_sinifi(r) -> str:
    """Ad/kategoriden TAHMİNİ sınıf: unvanında 'hisse senedi' geçen (serbest olmayan) fonlar hisse yoğun varsayılır."""
    metin = " ".join(A._ascii_kucuk(r.get(c, "")) for c in ("ad", "kategori", "baskin_tur", "tur"))
    keys = list(VERGI_SINIFLARI)
    if "hisse" in metin and "serbest" not in metin and "degisken" not in metin and "karma" not in metin:
        return keys[0]
    return keys[1]


def net_getiri(brut_pct: float, stopaj_pct: float) -> float:
    """Stopaj yalnızca kazanç üzerinden kesilir (zarar varsa 0)."""
    if brut_pct is None or brut_pct != brut_pct:
        return float("nan")
    return float(brut_pct - max(brut_pct, 0.0) * stopaj_pct / 100.0)


def vergi_tablosu(df: pd.DataFrame, oranlar: dict, override: dict | None = None, kolon: str = "getiri_1y") -> pd.DataFrame:
    """Fon bazlı brüt → net getiri ve vergi sonrası sıra değişimi."""
    if kolon not in df.columns:
        return pd.DataFrame()
    d = df.drop_duplicates("kod").copy() if "kod" in df.columns else df.copy()
    d["vergi_sınıfı"] = d.apply(vergi_sinifi, axis=1)
    if override:
        d["vergi_sınıfı"] = [override.get(str(k), s) for k, s in zip(d["kod"], d["vergi_sınıfı"])]
    d["stopaj_%"] = d["vergi_sınıfı"].map(lambda s: oranlar.get(s, 17.5))
    d["brüt_%"] = pd.to_numeric(d[kolon], errors="coerce")
    d["net_%"] = [net_getiri(b, s) for b, s in zip(d["brüt_%"], d["stopaj_%"])]
    d["brüt_sıra"] = d["brüt_%"].rank(ascending=False, method="min")
    d["net_sıra"] = d["net_%"].rank(ascending=False, method="min")
    d["sıra_değişimi"] = d["brüt_sıra"] - d["net_sıra"]
    cols = [c for c in ("kod", "ad", "vergi_sınıfı", "stopaj_%", "brüt_%", "net_%", "brüt_sıra", "net_sıra", "sıra_değişimi") if c in d.columns]
    return d[cols].sort_values("net_%", ascending=False).reset_index(drop=True)


def esdeger_brut(hedef_net_pct: float, stopaj_pct: float) -> float:
    """Belirli bir net getiri için gereken brüt getiri."""
    return hedef_net_pct / (1 - stopaj_pct / 100.0) if hedef_net_pct > 0 else hedef_net_pct


# ═══════════════════════════════════════════════════════════════════════════
# 6) Hisse tarayıcı, faktör profili, karma portföy
# ═══════════════════════════════════════════════════════════════════════════
VARSAYILAN_HISSELER = ("THYAO ASELS BIMAS KCHOL SAHOL EREGL TUPRS AKBNK GARAN ISCTR YKBNK FROTO TOASO SISE PGSUS TCELL "
                       "TTKOM EKGYO PETKM KRDMD SASA ENKAI ARCLK MGROS VAKBN HALKB TAVHL DOHOL ASTOR OYAKC").split()

HISSE_PROFILLER = {
    "Dengeli": {"getiri_6a": (0.10, True), "getiri_12a": (0.10, True), "rs_3a": (0.06, True), "sharpe": (0.12, True),
                "vol": (0.08, False), "max_dd": (0.08, True), "yakin52": (0.06, True), "fk": (0.10, False),
                "pd_dd": (0.08, False), "roe": (0.10, True), "temettu_verimi": (0.06, True), "buyume": (0.06, True)},
    "Değer": {"fk": (0.25, False), "pd_dd": (0.25, False), "temettu_verimi": (0.15, True), "roe": (0.10, True),
              "max_dd": (0.10, True), "vol": (0.05, False), "getiri_12a": (0.05, True), "sharpe": (0.05, True)},
    "Momentum": {"getiri_3a": (0.15, True), "getiri_6a": (0.20, True), "getiri_12a": (0.15, True), "rs_3a": (0.15, True),
                 "yakin52": (0.15, True), "sharpe": (0.10, True), "trend": (0.10, True)},
    "Kalite": {"roe": (0.25, True), "kar_marji": (0.15, True), "buyume": (0.15, True), "vol": (0.15, False),
               "max_dd": (0.10, True), "sharpe": (0.10, True), "fk": (0.10, False)},
    "Temettü": {"temettu_verimi": (0.40, True), "roe": (0.15, True), "vol": (0.15, False), "max_dd": (0.10, True),
                "pd_dd": (0.10, False), "sharpe": (0.10, True)},
}
FAKTORLER = {
    "Değer": [("fk", False), ("pd_dd", False)],
    "Momentum": [("getiri_6a", True), ("getiri_12a", True), ("rs_3a", True), ("yakin52", True)],
    "Kalite": [("roe", True), ("buyume", True), ("kar_marji", True)],
    "Düşük oynaklık": [("vol", False), ("max_dd", True)],
    "Temettü": [("temettu_verimi", True)],
}


def hisse_metrikleri(px: pd.Series, bench: pd.Series | None = None, rf: float = 0.40) -> dict:
    px = px.dropna()
    n = len(px)
    if n < 60:
        return {}

    def g(d):
        return float((px.iloc[-1] / px.iloc[-1 - d] - 1) * 100) if n > d else float("nan")
    r = px.pct_change().dropna()
    pen = px.iloc[-GUN:]
    vol = float(r.iloc[-GUN:].std() * math.sqrt(GUN) * 100)
    yil = (g(252) if n > 252 else float((px.iloc[-1] / px.iloc[0]) ** (GUN / max(n - 1, 1)) * 100 - 100))
    ma50 = px.iloc[-50:].mean() if n >= 50 else np.nan
    ma200 = px.iloc[-200:].mean() if n >= 200 else np.nan
    out = {"fiyat": float(px.iloc[-1]), "getiri_1a": g(21), "getiri_3a": g(63), "getiri_6a": g(126), "getiri_12a": g(252) if n > 252 else yil,
           "vol": vol, "max_dd": float((pen / pen.cummax() - 1).min() * 100),
           "yakin52": float(px.iloc[-1] / pen.max() * 100),
           "trend": 100.0 if (px.iloc[-1] > ma50 and (ma200 != ma200 or ma50 > ma200)) else 0.0}
    out["sharpe"] = (yil / 100.0 - rf) / (vol / 100.0) if vol > 0 else float("nan")
    if bench is not None and len(bench.dropna()) > 63:
        b = bench.dropna()
        out["rs_3a"] = out["getiri_3a"] - float((b.iloc[-1] / b.iloc[-64] - 1) * 100)
        out["rs_12a"] = out["getiri_12a"] - (float((b.iloc[-1] / b.iloc[-253] - 1) * 100) if len(b) > 252 else float("nan"))
    return out


def hisse_skorla(df: pd.DataFrame, profil: str = "Dengeli") -> pd.DataFrame:
    """Profil ağırlıklarıyla 0-100 skor + faktör skorları (Değer/Momentum/Kalite/Düşük oynaklık/Temettü)."""
    w = HISSE_PROFILLER.get(profil) or HISSE_PROFILLER["Dengeli"]
    out = df.copy().reset_index(drop=True)
    num = pd.Series(0.0, index=out.index)
    den = pd.Series(0.0, index=out.index)
    for col, (wt, yi) in w.items():
        if col not in out.columns:
            continue
        p = A._pct_rank(A._num(out, col), yi)
        m = p.notna()
        num[m] += p[m] * wt
        den[m] += wt
    out["hisse_skor"] = (num / den.replace(0, np.nan)).round(2)
    for ad, parcalar in FAKTORLER.items():
        ps = [A._pct_rank(A._num(out, c), yi) for c, yi in parcalar if c in out.columns]
        out[f"f_{ad}"] = pd.concat(ps, axis=1).mean(axis=1).round(0) if ps else np.nan
    return out


def karma_izgara(fon_seri: dict, fon_w: dict, hisse_seri: dict, hisse_w: dict, *, paylar=(0, 10, 20, 30, 40, 50),
                 ay: int = 12, rf: float = 0.40) -> pd.DataFrame:
    """Hisse payı arttıkça portföy metriklerinin değişimi (fon sepeti + hisse sepeti)."""
    seri = {**{f"F_{k}": v for k, v in fon_seri.items()}, **{f"H_{k}": v for k, v in hisse_seri.items()}}
    fw = {k: v for k, v in fon_w.items() if k in fon_seri}
    hw = {k: v for k, v in hisse_w.items() if k in hisse_seri}
    rows = []
    for p in paylar:
        w = {}
        if p < 100 and fw:
            tf = sum(fw.values())
            w.update({f"F_{k}": v / tf * (1 - p / 100.0) for k, v in fw.items()})
        if p > 0 and hw:
            th = sum(hw.values())
            w.update({f"H_{k}": v / th * (p / 100.0) for k, v in hw.items()})
        g = A.gercek_metrik(seri, w, ay=ay, rf=rf)
        if g:
            m = g["metrik"]
            rows.append({"hisse_payı_%": p, "yıllık_%": m["yillik_%"], "vol_%": m["vol_%"], "sharpe": m["sharpe"],
                         "maks_dd_%": m["max_dd_%"], "ort_korelasyon": m["ort_korelasyon"]})
    out = pd.DataFrame(rows)
    if not out.empty:
        out["en_iyi_sharpe"] = np.where(out["sharpe"] == out["sharpe"].max(), "★", "")
    return out


# ═══════════════════════════════════════════════════════════════════════════
# 7) Temettü takvimi
# ═══════════════════════════════════════════════════════════════════════════
def temettu_projeksiyon(pozisyonlar: dict, div_hist: dict, fiyat: dict | None = None, bugun: date | None = None) -> dict:
    """Son 12 ay temettü geçmişini bugünkü adetlere uygulayıp önümüzdeki 12 ay için tahmini gelir/takvim çıkarır."""
    bugun = pd.Timestamp(bugun or date.today())
    fiyat = fiyat or {}
    rows, takvim = [], []
    aylik = pd.Series(0.0, index=range(1, 13))
    for k, p in (pozisyonlar or {}).items():
        k = str(k).upper()
        if str(p.get("tur", "")).upper() != "HISSE":
            continue
        adet = float(p.get("adet") or 0)
        d = div_hist.get(k)
        if adet <= 0:
            continue
        if d is None or len(d) == 0:
            rows.append({"kod": k, "adet": adet, "dps_12a": 0.0, "tahmini_gelir_TL": 0.0, "verim_%": np.nan, "son_ödeme": None, "not": "temettü geçmişi yok"})
            continue
        son12 = d[(d.index > bugun - pd.Timedelta(days=365)) & (d.index <= bugun)]
        dps = float(son12.sum())
        for t, tutar in son12.items():
            gelir = adet * float(tutar)
            aylik[(t + pd.Timedelta(days=365)).month] += gelir
            takvim.append({"kod": k, "tahmini_tarih": (t + pd.Timedelta(days=365)).date(), "DPS": float(tutar), "gelir_TL": gelir})
        px = fiyat.get(k)
        rows.append({"kod": k, "adet": adet, "dps_12a": dps, "tahmini_gelir_TL": adet * dps,
                     "verim_%": dps / px * 100 if px else np.nan, "son_ödeme": d.index[-1].date(), "not": ""})
    df = pd.DataFrame(rows)
    tk = pd.DataFrame(takvim)
    if not tk.empty:
        tk = tk[tk["tahmini_tarih"] >= bugun.date()].sort_values("tahmini_tarih").reset_index(drop=True)
    return {"df": df, "takvim": tk, "aylik": aylik, "toplam": float(df["tahmini_gelir_TL"].sum()) if not df.empty else 0.0}


# ═══════════════════════════════════════════════════════════════════════════
# 8) Haber duyarlılığı (sözlük tabanlı, deneysel)
# ═══════════════════════════════════════════════════════════════════════════
_POZ = ("rekor", "artis", "yukseld", "kar artis", "net kar", "temettu", "geri alim", "anlasma", "siparis", "hedef fiyat yukselt",
        "guclu", "buyume", "onay", "ihracat", "yeni yatirim", "ortaklik", "olumlu", "beat", "surge", "record", "upgrade",
        "buyback", "dividend", "contract", "raises", "profit jumps", "outperform")
_NEG = ("zarar", "dustu", "dusus", "iptal", "dava", "sorusturma", "ceza", "temerrut", "konkordato", "iflas", "kayip", "uyari",
        "olumsuz", "islem yasagi", "hedef fiyat indir", "zayif", "daralma", "miss", "plunge", "loss", "lawsuit", "probe",
        "downgrade", "fraud", "default", "recall", "layoff", "underperform", "cuts")


def baslik_duyarlilik(baslik: str) -> float:
    t = A._ascii_kucuk(baslik)
    p = sum(1 for k in _POZ if k in t)
    n = sum(1 for k in _NEG if k in t)
    return (p - n) / max(1, p + n) if (p + n) else 0.0


def haber_ozeti(basliklar: list[str]) -> dict:
    sk = [(b, baslik_duyarlilik(b)) for b in basliklar if str(b).strip()]
    if not sk:
        return {"n": 0, "ort": 0.0, "etiket": "veri yok", "pozitif": [], "negatif": []}
    ort = float(np.mean([s for _, s in sk]))
    return {"n": len(sk), "ort": ort, "etiket": "Olumlu" if ort > 0.2 else "Olumsuz" if ort < -0.2 else "Nötr",
            "pozitif": [b for b, s in sorted(sk, key=lambda x: -x[1]) if s > 0][:3],
            "negatif": [b for b, s in sorted(sk, key=lambda x: x[1]) if s < 0][:3]}


# ═══════════════════════════════════════════════════════════════════════════
# 9) Isı haritaları (kategori / sektör / makro)
# ═══════════════════════════════════════════════════════════════════════════
SEKTORLER = {"Bankacılık": "XBANK.IS", "Sınai": "XUSIN.IS", "Holding": "XHOLD.IS", "Ulaştırma": "XULAS.IS", "Elektrik": "XELKT.IS",
             "GYO": "XGMYO.IS", "Tekstil": "XTEKS.IS", "Gıda": "XGIDA.IS", "Kimya/Petrol": "XKMYA.IS", "Metal Ana": "XMANA.IS",
             "Metal Eşya": "XMESY.IS", "Taş Toprak": "XTAST.IS", "Turizm": "XTRZM.IS", "İletişim": "XILTM.IS",
             "Teknoloji": "XUTEK.IS", "Ticaret": "XTCRT.IS", "Sigorta": "XSGRT.IS"}
MAKRO = {"BIST100": "XU100.IS", "USD/TRY": "USDTRY=X", "EUR/TRY": "EURTRY=X", "Altın (USD/ons)": "GC=F", "Brent": "BZ=F"}


def kategori_isi(df: pd.DataFrame, min_fon: int = 3) -> pd.DataFrame:
    kol = A._tur_kolonu(df)
    if not kol:
        return pd.DataFrame()
    d = df.copy()
    d[kol] = d[kol].astype(str)
    rows = []
    for ad, g in d.groupby(kol):
        if len(g) < min_fon:
            continue
        rows.append({"kategori": ad[:40], "fon": len(g), **{c: A._num(g, c).median() for c in ("getiri_1a", "getiri_3a", "getiri_6a", "getiri_1y", "sharpe", "max_drawdown", "volatilite") if c in g.columns}})
    out = pd.DataFrame(rows)
    return out.sort_values("getiri_3a" if "getiri_3a" in out.columns else "fon", ascending=False).reset_index(drop=True) if not out.empty else out


def getiri_tablosu(seriler: dict, donemler=(("1H", 5), ("1A", 21), ("3A", 63), ("6A", 126), ("12A", 252))) -> pd.DataFrame:
    rows = []
    for ad, s in seriler.items():
        s = s.dropna()
        row = {"seri": ad}
        for etiket, d in donemler:
            row[etiket] = float((s.iloc[-1] / s.iloc[-1 - d] - 1) * 100) if len(s) > d else np.nan
        rows.append(row)
    return pd.DataFrame(rows).set_index("seri") if rows else pd.DataFrame()


# ═══════════════════════════════════════════════════════════════════════════
# 10) Otomatik uyarılar
# ═══════════════════════════════════════════════════════════════════════════
ESIK_VARSAYILAN = {"kayma_puan": 5.0, "tepe_dusus_%": 8.0, "skor_dusus": 10.0, "tek_fon_max_%": 35.0}


def uyari_uret(kayitlar: list[dict], series: dict, skorlu: pd.DataFrame | None = None, havuz: pd.DataFrame | None = None,
               esik: dict | None = None, cfg: dict | None = None, rf: float = 0.40) -> list[dict]:
    """Her kayıtlı portföy için: ağırlık kayması, tepe noktasından düşüş, skor düşüşü/havuzdan çıkış, yoğunlaşma, mevduat altı kalma."""
    e = {**ESIK_VARSAYILAN, **(esik or {})}
    cfg = cfg or {}
    out = []
    sk_idx, havkod = None, set()
    if skorlu is not None and not skorlu.empty and "kod" in skorlu.columns:
        u = skorlu.drop_duplicates("kod")
        sk_idx = pd.to_numeric(u["akilli_skor_v2"], errors="coerce").set_axis(u["kod"].astype(str))
    if havuz is not None and "kod" in havuz.columns:
        havkod = set(havuz["kod"].astype(str))
    for k in kayitlar:
        ad = k.get("ad", "?")
        w0 = k.get("agirliklar") or {}
        for kod, w in w0.items():
            if w * 100 > e["tek_fon_max_%"]:
                out.append({"seviye": "info", "portföy": ad, "tür": "yoğunlaşma", "mesaj": f"{kod} ağırlığı %{w * 100:.0f} (eşik %{e['tek_fon_max_%']:.0f})"})
        iz = A.izleme_hesapla(k, series, rf=rf)
        if not iz.get("error"):
            nav = iz["nav"]
            tepe_dus = float((nav.iloc[-1] / nav.cummax().iloc[-1] - 1) * 100)
            if tepe_dus <= -e["tepe_dusus_%"]:
                out.append({"seviye": "uyari", "portföy": ad, "tür": "düşüş", "mesaj": f"Tepe noktasından %{tepe_dus:.1f} geride"})
            for r in iz["df"].itertuples():
                if abs(r.kayma_puan) >= e["kayma_puan"]:
                    out.append({"seviye": "info", "portföy": ad, "tür": "kayma", "mesaj": f"{r.kod} ağırlığı hedeften {r.kayma_puan:+.1f} puan kaydı → yeniden dengeleme düşünülebilir"})
            try:
                mev = float(cfg.get("mevduat_yillik"))
                gun = max(iz["gun"], 1)
                if gun >= 60 and iz["toplam_%"] < ((1 + mev / 100) ** (gun / 365.0) - 1) * 100:
                    out.append({"seviye": "uyari", "portföy": ad, "tür": "mevduat", "mesaj": f"Kayıttan beri getiri (%{iz['toplam_%']:.1f}) aynı sürede mevduatın altında"})
            except (TypeError, ValueError):
                pass
        for kod in w0:
            if sk_idx is not None:
                eski = (k.get("skorlar") or {}).get(kod)
                yeni = sk_idx.get(kod)
                if kod not in sk_idx.index:
                    continue
                if eski is not None and yeni == yeni and eski - yeni >= e["skor_dusus"]:
                    out.append({"seviye": "uyari", "portföy": ad, "tür": "skor", "mesaj": f"{kod} skoru {eski:.0f} → {yeni:.0f}"})
                elif havkod and kod not in havkod:
                    out.append({"seviye": "info", "portföy": ad, "tür": "havuz", "mesaj": f"{kod} artık kalite havuzunda değil"})
    return out


# ═══════════════════════════════════════════════════════════════════════════
# 11) Fon ikame önerisi · 14) Kategori sıralaması · 19) Veri sağlığı
# ═══════════════════════════════════════════════════════════════════════════
MALIYET_KOLONLARI = ("ter", "toplam_gider_orani", "yillik_maliyet", "giris_kom", "cikis_kom")


def _maliyet(r) -> float | None:
    v = [A._g(r, c) for c in MALIYET_KOLONLARI]
    v = [x for x in v if x is not None]
    return float(sum(v)) if v else None


def fon_ikame(skorlu: pd.DataFrame, kod: str, n: int = 5, ayni_tur: bool = True, min_skor_artis: float = 0.0) -> pd.DataFrame:
    """Bir fonun daha yüksek skorlu (ve mümkünse daha ucuz/az riskli) alternatiflerini listeler."""
    d = skorlu.drop_duplicates("kod")
    cur = d[d["kod"].astype(str) == str(kod)]
    if cur.empty or "akilli_skor_v2" not in d.columns:
        return pd.DataFrame()
    cur = cur.iloc[0]
    pool = d[d["kod"].astype(str) != str(kod)]
    tcol = A._tur_kolonu(d)
    if ayni_tur and tcol:
        pool = pool[pool[tcol].astype(str) == str(cur[tcol])]
    pool = pool[A._num(pool, "akilli_skor_v2") >= float(cur["akilli_skor_v2"]) + float(min_skor_artis)]
    mc = _maliyet(cur)
    rows = []
    for _, r in pool.sort_values("akilli_skor_v2", ascending=False).head(max(n * 3, n)).iterrows():
        neden = [f"skor {r['akilli_skor_v2'] - cur['akilli_skor_v2']:+.0f}"]
        dd = A._g(r, "max_drawdown"), A._g(cur, "max_drawdown")
        if None not in dd and dd[0] > dd[1] + 1:
            neden.append(f"düşüş daha sığ ({dd[0]:.0f}% vs {dd[1]:.0f}%)")
        sh = A._g(r, "sharpe"), A._g(cur, "sharpe")
        if None not in sh and sh[0] > sh[1] + 0.2:
            neden.append(f"Sharpe {sh[0]:.2f} vs {sh[1]:.2f}")
        mr = _maliyet(r)
        dm = (mr - mc) if (mr is not None and mc is not None) else None
        if dm is not None and dm < -0.05:
            neden.append(f"maliyet {dm:+.2f} puan")
        rows.append({"kod": r["kod"], "ad": A._ad(r)[:45], "skor": r["akilli_skor_v2"], "Δskor": r["akilli_skor_v2"] - cur["akilli_skor_v2"],
                     "getiri_1y": A._g(r, "getiri_1y"), "Δgetiri_1y": (A._g(r, "getiri_1y") or 0) - (A._g(cur, "getiri_1y") or 0),
                     "sharpe": A._g(r, "sharpe"), "max_dd": A._g(r, "max_drawdown"), "vol": A._g(r, "volatilite"),
                     "maliyet_fark": dm, "risk": r.get("risk_seviye"), "neden": "; ".join(neden)})
    out = pd.DataFrame(rows)
    return out.head(n) if not out.empty else out


def tekrar_analizi(skorlu: pd.DataFrame, weights: dict, series: dict, esik: float = 0.90, ay: int = 12) -> list[dict]:
    """Portföyde birbirine çok benzeyen (korelasyon ≥ esik) fon çiftleri; hangisinin zayıf olduğunu skora göre söyler."""
    px, _ = A.ortak_pencere({k: series[k] for k in weights if k in series}, ay, min_gun=60)
    if px is None or px.shape[1] < 2:
        return []
    cr = px.pct_change().dropna().corr()
    sk = skorlu.drop_duplicates("kod").set_index(skorlu.drop_duplicates("kod")["kod"].astype(str))["akilli_skor_v2"] if "kod" in skorlu.columns else pd.Series(dtype=float)
    out = []
    kolonlar = list(cr.columns)
    for i, a in enumerate(kolonlar):
        for b in kolonlar[i + 1:]:
            if cr.loc[a, b] >= esik:
                sa, sb = sk.get(a, np.nan), sk.get(b, np.nan)
                zayif, guclu = (a, b) if (sa == sa and sb == sb and sa < sb) or (sa != sa) else (b, a)
                out.append({"fon_a": a, "fon_b": b, "korelasyon": float(cr.loc[a, b]), "zayıf": zayif, "güçlü": guclu,
                            "ağırlık_a": weights.get(a), "ağırlık_b": weights.get(b)})
    return sorted(out, key=lambda x: -x["korelasyon"])


def kategori_siralama(skorlu: pd.DataFrame, min_fon: int = 3) -> pd.DataFrame:
    """Her fona kendi kategorisinde sıra/yüzdelik ekler (skor ve 1Y getiri)."""
    tcol = A._tur_kolonu(skorlu)
    d = skorlu.drop_duplicates("kod").copy()
    if not tcol or "akilli_skor_v2" not in d.columns:
        return pd.DataFrame()
    d["_kat"] = d[tcol].astype(str)
    g = d.groupby("_kat")
    d["kat_n"] = g["kod"].transform("count")
    d["kat_sira"] = g["akilli_skor_v2"].rank(ascending=False, method="min")
    d["kat_ust_%"] = (d["kat_sira"] / d["kat_n"] * 100).round(1)
    if "getiri_1y" in d.columns:
        d["kat_sira_1y"] = g["getiri_1y"].rank(ascending=False, method="min")
    d.loc[d["kat_n"] < min_fon, ["kat_sira", "kat_ust_%"]] = np.nan
    return d


def kategori_sampiyonlari(skorlu: pd.DataFrame, min_fon: int = 3) -> pd.DataFrame:
    d = kategori_siralama(skorlu, min_fon)
    if d.empty:
        return d
    top = d[d["kat_sira"] == 1].sort_values("akilli_skor_v2", ascending=False)
    cols = [c for c in ("_kat", "kod", "ad", "akilli_skor_v2", "getiri_1y", "sharpe", "max_drawdown", "kat_n") if c in top.columns]
    return top[cols].rename(columns={"_kat": "kategori"}).reset_index(drop=True)


KRITIK_KOLONLAR = ("getiri_1y", "sharpe", "max_drawdown", "volatilite", "likidite_skor", "kategori", "kurucu", "buyukluk", "yatirimci")


def veri_sagligi(df: pd.DataFrame | None, *, kap_durum: dict | None = None, kayitlar: list | None = None,
                 snapshot_tarih: list | None = None, cache_klasor: Path | None = None, simdi: float | None = None) -> pd.DataFrame:
    """Tüm veri kaynaklarının durumunu tek tabloda toplar. durum: ✅ iyi · ⚠️ dikkat · ❌ sorun."""
    import time as _t
    simdi = simdi or _t.time()
    rows: list[dict] = []

    def ekle(k, sev, ayrinti):
        rows.append({"kontrol": k, "durum": {"ok": "✅", "uyari": "⚠️", "hata": "❌"}[sev], "ayrıntı": ayrinti})

    if df is None or len(df) == 0:
        ekle("Tarama verisi", "hata", "Henüz tarama yapılmadı (Fon Tarama / Tüm Fon Sıralaması).")
    else:
        ekle("Tarama verisi", "ok" if len(df) >= 100 else "uyari", f"{len(df)} fon")
        eksik, dusuk = [], []
        for c in KRITIK_KOLONLAR:
            if c not in df.columns:
                eksik.append(c)
                continue
            oran = float(pd.to_numeric(df[c], errors="coerce").notna().mean()) if c not in ("kategori", "kurucu") else float(df[c].astype(str).replace({"nan": np.nan, "": np.nan}).notna().mean())
            if oran < 0.8:
                dusuk.append(f"{c} %{oran * 100:.0f}")
        ekle("Kolon doluluğu", "uyari" if (eksik or dusuk) else "ok",
             ("yok: " + ", ".join(eksik) + "; " if eksik else "") + ("düşük doluluk: " + ", ".join(dusuk) if dusuk else "" if eksik else "kritik kolonlar ≥%80 dolu"))
        sus = 0
        if "getiri_1y" in df.columns:
            sus += int((pd.to_numeric(df["getiri_1y"], errors="coerce").abs() > 1000).sum())
        if "sharpe" in df.columns:
            sus += int((pd.to_numeric(df["sharpe"], errors="coerce").abs() > 20).sum())
        ekle("Aykırı değerler", "uyari" if sus else "ok", f"{sus} şüpheli değer (|1Y getiri|>%1000 veya |Sharpe|>20)" if sus else "belirgin aykırı değer yok")
        if "kod" in df.columns:
            dup = int(df["kod"].duplicated().sum())
            ekle("Tekrarlı kayıt", "uyari" if dup else "ok", f"{dup} tekrar eden fon kodu" if dup else "tekrar yok")
    kl = cache_klasor or (_tc.KLASOR if _tc else None)
    try:
        dosyalar = list(Path(kl).glob("*.csv")) if kl and Path(kl).exists() else []
    except Exception:
        dosyalar = []
    if dosyalar:
        yas = [(simdi - f.stat().st_mtime) / 3600 for f in dosyalar]
        ekle("Fiyat cache'i", "ok" if min(yas) < 48 else "uyari",
             f"{len(dosyalar)} dosya · en yeni {min(yas):.0f} sa, en eski {max(yas):.0f} sa önce · {sum(f.stat().st_size for f in dosyalar) / 1e6:.1f} MB")
    else:
        ekle("Fiyat cache'i", "uyari", "boş (ilk çalıştırmada normal)")
    tarih = snapshot_tarih if snapshot_tarih is not None else snapshot_tarihleri()
    if tarih:
        gun = (date.today() - date.fromisoformat(tarih[-1])).days
        ekle("Fon akışı anlık görüntüleri", "ok" if gun <= 7 else "uyari", f"{len(tarih)} gün · son: {tarih[-1]} ({gun} gün önce)")
    else:
        ekle("Fon akışı anlık görüntüleri", "uyari", "henüz kayıt yok")
    kay = kayitlar if kayitlar is not None else A.kayit_yukle()
    if kay:
        kodlar = {k for kt in kay for k in kt.get("agirliklar", {})}
        if df is not None and "kod" in df.columns and kodlar:
            bulunan = len(kodlar & set(df["kod"].astype(str)))
            ekle("Kayıtlı portföyler", "ok" if bulunan == len(kodlar) else "uyari", f"{len(kay)} portföy · {len(kodlar)} fonun {bulunan}'i güncel taramada var")
        else:
            ekle("Kayıtlı portföyler", "ok", f"{len(kay)} portföy")
    else:
        ekle("Kayıtlı portföyler", "ok", "kayıt yok")
    top = YF_LOG["ok"] + YF_LOG["hata"]
    if top == 0:
        ekle("Yahoo Finance (yfinance)", "ok", "bu oturumda henüz çağrı yapılmadı")
    else:
        oran = YF_LOG["hata"] / top
        ekle("Yahoo Finance (yfinance)", "ok" if oran < 0.1 else "uyari" if oran < 0.5 else "hata",
             f"{YF_LOG['ok']} başarılı / {YF_LOG['hata']} hatalı" + (f" · son hata: {YF_LOG['son_hata']}" if YF_LOG["son_hata"] else ""))
    kd = kap_durum
    if kd is None:
        try:
            import tefas_kap as _K
            kd = _K.durum()
        except Exception:
            kd = None
    if kd is None:
        ekle("KAP", "uyari", "tefas_kap modülü yüklenemedi")
    elif not kd.get("parser") or not kd.get("sirket_sayisi"):
        ekle("KAP", "uyari", "kap-mcp ayrıştırıcıları bulunamadı → bilanço verisi Yahoo'dan gelir (kurulum: pip install kap-mcp --no-deps)")
    else:
        lg = kd.get("log", {})
        top = lg.get("ok", 0) + lg.get("hata", 0)
        sev = "ok" if top == 0 or lg.get("hata", 0) / top < 0.2 else "uyari"
        ekle("KAP", sev, f"{kd['sirket_sayisi']} şirket listede · {lg.get('ok', 0)} başarılı / {lg.get('hata', 0)} hatalı istek · "
                         f"{kd.get('cache_dosya', 0)} bilanço cache'te" + (f" · son hata: {lg['son_hata']}" if lg.get("son_hata") else ""))
    return pd.DataFrame(rows)


# ═══════════════════════════════════════════════════════════════════════════
# Streamlit arayüzü
# ═══════════════════════════════════════════════════════════════════════════
def _kaynak_df(c):
    st = c.st
    for key in ("son_siralama", "son_tarama"):
        d = st.session_state.get(key)
        if d is not None and hasattr(d, "empty") and not d.empty:
            return d
    return None


def _evren(c, serbest_haric: bool = True):
    """Tarama verisi → (skorlu df). Serbest fonları isteğe bağlı çıkarır."""
    d = _kaynak_df(c)
    if d is None:
        return None
    if serbest_haric:
        d = d[~A.serbest_maske(d)]
    return A.akilli_skor_hesapla(d, "Dengeli") if not d.empty else None


def _portfoyum_agirlik(c) -> dict:
    """'Portföyüm' fon pozisyonlarının güncel değer ağırlıkları."""
    sp = A._sanal_portfoy(c)
    poz = {str(k).upper(): v for k, v in (sp.get("pozisyonlar") or {}).items() if str(v.get("tur", "FON")).upper() != "HISSE"}
    if not poz:
        return {}
    fy = A._son_fiyatlar(c, list(poz))
    deg = {k: float(v.get("adet") or 0) * float(fy.get(k) or v.get("maliyet") or 0) for k, v in poz.items()}
    tot = sum(deg.values())
    return {k: v / tot for k, v in deg.items() if v > 0} if tot > 0 else {}


def _portfoy_sec(c, key: str):
    """(ad, {kod: ağırlık}) — akıllı portföy / kayıtlı / Portföyüm / manuel."""
    st = c.st
    secenekler: dict = {}
    res = st.session_state.get("ak_sonuc")
    if res and not res["port"].get("error"):
        secenekler["🎯 Güncel akıllı portföy"] = lambda: res["port"]["weights"]
    for k in A.kayit_yukle():
        secenekler[f"💾 {k['ad']} ({k['tarih'][:10]})"] = (lambda k=k: k["agirliklar"])
    secenekler["💼 Portföyüm (fon pozisyonları)"] = lambda: _portfoyum_agirlik(c)
    secenekler["✍️ Manuel kod listesi (eşit ağırlık)"] = None
    ad = st.selectbox("Portföy", list(secenekler), key=f"{key}_pf")
    if secenekler[ad] is None:
        txt = st.text_input("Fon kodları (virgülle)", "", key=f"{key}_man", placeholder="örn: AFT, TCD, IPB")
        kodlar = [x.strip().upper() for x in txt.replace(";", ",").split(",") if x.strip()]
        return (ad, {k: 1.0 / len(kodlar) for k in kodlar}) if kodlar else (ad, {})
    try:
        w = secenekler[ad]()
    except Exception:
        w = {}
    return ad, dict(w or {})


def _renkli(st, df: pd.DataFrame, cmap="RdYlGn", **kw):
    try:
        st.dataframe(df.style.background_gradient(cmap=cmap, **kw).format("{:.1f}", na_rep="—"), use_container_width=True)
    except Exception:
        st.dataframe(df.round(1), use_container_width=True)


def _fon_getiri_df(c, weights: dict, ay: int):
    seri = A.serileri_getir(c.st, c.get_analiz, list(weights), periyod=ay + 1, ilerleme="Fiyatlar alınıyor…")
    px, dusen = A.ortak_pencere({k: seri[k] for k in weights if k in seri}, ay, min_gun=60)
    if px is None:
        return None, None, seri
    rets = px.pct_change().dropna()
    w = np.array([weights[k] for k in rets.columns], dtype=float)
    return rets, w / w.sum(), seri


def _tab_risk(c):
    st = c.st
    ad, weights = _portfoy_sec(c, "ar_risk")
    if not weights:
        st.info("Portföy bulunamadı. Önce 🧠 Akıllı Portföy sayfasında oluşturup kaydedin ya da kod girin.")
        return
    a1, a2, a3, a4 = st.columns(4)
    ay = a1.selectbox("Geçmiş veri (ay)", [6, 12, 24, 36], index=1, key="ar_r_ay")
    gun = a2.selectbox("Simülasyon ufku", [63, 126, 252], index=2, format_func=lambda g: {63: "3 ay", 126: "6 ay", 252: "1 yıl"}[g], key="ar_r_gun")
    ben = a3.number_input("Beklenen yıllık getiri % (0 = tarihsel)", 0.0, 300.0, 0.0, 5.0, key="ar_r_ben",
                          help="Geçmiş getiri aşırı yüksekse (ör. yüksek enflasyonlu dönem) ortalamayı burada sabitleyin.")
    hedef = a4.number_input("Hedef getiri % (olasılık için)", 0.0, 500.0, 40.0, 5.0, key="ar_r_hedef")
    if st.button("🎲 Simülasyonu çalıştır", type="primary", key="ar_r_btn", use_container_width=True):
        rets, w, seri = _fon_getiri_df(c, weights, ay)
        if rets is None:
            st.warning("Yeterli ortak fiyat geçmişi yok.")
            return
        mc = monte_carlo(rets, w, gun=int(gun), n=5000, beklenen_yillik=(ben or None), hedef=hedef)
        pr = pd.Series(rets.to_numpy() @ w, index=rets.index)
        # faktör duyarlılığı (BIST, USD/TRY, Altın) — ağ yoksa atlanır
        bm = {n: yf_seri(s, ay + 2) for n, s in (("BIST100", "XU100.IS"), ("USD/TRY", "USDTRY=X"), ("Altın (USD)", "GC=F"))}
        X = pd.DataFrame({n: s.pct_change() for n, s in bm.items() if s is not None}).reindex(pr.index).dropna(how="all")
        fm = faktor_maruziyet(pr, X.fillna(0.0)) if X.shape[1] else None
        st.session_state.ar_risk = {"mc": mc, "stres": tarihsel_stres(pr), "fm": fm, "ad": ad, "n_fon": rets.shape[1], "gun": int(gun)}
    r = st.session_state.get("ar_risk")
    if not r:
        return
    mc = r["mc"]
    if mc.get("error"):
        st.warning(mc["error"])
        return
    y = mc["yuzdelik"]
    st.markdown(f"**{r['ad']}** · {r['n_fon']} fon · {mc['n']:,} simülasyon".replace(",", "."))
    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Kötü senaryo (%5)", f"%{y[5]:.1f}")
    m2.metric("Medyan", f"%{y[50]:.1f}")
    m3.metric("İyi senaryo (%95)", f"%{y[95]:.1f}")
    m4.metric("Zarar olasılığı", f"%{mc['p_kayip_%']:.0f}")
    m5.metric("CVaR %95", f"%{-mc['cvar95_%']:.1f}", help="En kötü %5'lik dilimin ortalaması")
    if "p_hedef_%" in mc:
        st.caption(f"Hedef getiriye ulaşma olasılığı: **%{mc['p_hedef_%']:.0f}** · %10'dan fazla kaybetme olasılığı: **%{mc['p_kayip10_%']:.0f}** · "
                   f"tipik maks. düşüş (medyan) {mc['dd_medyan_%']:.1f}% · kötü durumda (%5) {mc['dd_kotu95_%']:.1f}%")
    st.line_chart(mc["fan"])
    st.caption("Fan grafiği: günler boyunca kümülatif getiri (%) bantları (%5–%95).")
    st.markdown("**Tarihsel en kötü dönemler**")
    st.dataframe(r["stres"].round(2), use_container_width=True)
    fm = r.get("fm")
    if fm:
        st.markdown(f"**Piyasa duyarlılığı** (R²={fm['r2']:.2f}, alfa ≈ %{fm['alfa_yillik_%']:.1f}/yıl)")
        bt = pd.DataFrame({"beta": fm["beta"], "t-istatistiği": fm["t"]}).round(2)
        st.dataframe(bt, use_container_width=True)
        s1, s2, s3 = st.columns(3)
        senaryolar = {"BIST100 −%20": {"BIST100": -20}, "USD/TRY +%15": {"USD/TRY": 15}, "BIST −%20 & USD +%10": {"BIST100": -20, "USD/TRY": 10}}
        for col, (nm, sk) in zip((s1, s2, s3), senaryolar.items()):
            col.metric(nm, f"%{stres_senaryo(fm['beta'], sk):+.1f}", help="Doğrusal beta tahmini: gerçek şokta fark edebilir")
    else:
        st.caption("ℹ BIST/USD/Altın verisi alınamadığı için faktör duyarlılığı ve senaryo şokları gösterilemiyor (yfinance erişimi gerekir).")
    st.caption("⚠ Simülasyon geçmişin istatistiksel yapısını yeniden örnekler; yapısal değişimleri ve nadir olayları yakalamaz.")


def _tab_dagilim(c):
    st = c.st
    ad, weights = _portfoy_sec(c, "ar_dag")
    if not weights:
        st.info("Portföy bulunamadı.")
        return
    if st.button("🧬 Dağılımı çıkar", type="primary", key="ar_d_btn", use_container_width=True):
        with st.spinner("Fon içerikleri alınıyor…"):
            vekt = dagilim_vektorleri(c.get_analiz(), list(weights))
        st.session_state.ar_dag = {"ad": ad, "res": birlesik_dagilim(vekt, weights)}
    r = st.session_state.get("ar_dag")
    if not r:
        return
    b = r["res"]
    if not b:
        st.warning("Fon varlık dağılımı alınamadı (API bu fonlar için veri vermiyor olabilir).")
        return
    d = b["dagilim"]
    m1, m2, m3 = st.columns(3)
    m1.metric("Kapsanan fon", f"{b['kapsanan']}/{b['toplam']}")
    m2.metric("Etkin varlık sınıfı", _f(b["etkin_sinif"], 1), help="1/HHI: yüksek = daha çeşitli")
    m3.metric("En büyük sınıf", f"{d.index[0]} %{d.iloc[0]:.0f}")
    st.caption("Birleşik varlık dağılımı (%)")
    st.bar_chart(d)
    if b["benzer_ciftler"]:
        st.warning("⚠ **Gizli risk:** içerikleri çok benzeyen fon çiftleri (benzerlik ≥ 0.90): " + ", ".join(
            f"{a}–{bb} ({s:.2f})" for a, bb, s in b["benzer_ciftler"][:6]) + " — farklı fon görünseler de aynı riski taşıyorlar.")
    else:
        st.success("İçerik benzerliği yüksek fon çifti yok.")
    with st.expander("Fon bazlı içerik ve benzerlik matrisi"):
        st.dataframe(b["fon_dagilim"].round(1), use_container_width=True)
        _renkli(st, b["benzerlik"], cmap="RdYlGn_r", vmin=0, vmax=1)


def _tab_rejim(c):
    st = c.st
    ad, weights = _portfoy_sec(c, "ar_rej")
    if not weights:
        st.info("Portföy bulunamadı.")
        return
    a1, a2 = st.columns(2)
    ay = a1.selectbox("Pencere (ay)", [12, 24, 36], index=1, key="ar_rj_ay")
    ref = a2.selectbox("Piyasa referansı", ["BIST100", "USD/TRY", "Altın (USD)"], key="ar_rj_ref")
    simge = {"BIST100": "XU100.IS", "USD/TRY": "USDTRY=X", "Altın (USD)": "GC=F"}[ref]
    if st.button("🌡️ Rejim analizini çalıştır", type="primary", key="ar_rj_btn", use_container_width=True):
        rets, w, _ = _fon_getiri_df(c, weights, ay)
        b = yf_seri(simge, ay + 2)
        if rets is None or b is None:
            st.warning("Fiyat serisi ya da referans verisi alınamadı (yfinance erişimi gerekir).")
            return
        pr = pd.Series(rets.to_numpy() @ w, index=rets.index)
        bg = b.pct_change().dropna()
        st.session_state.ar_rej = {"ad": ad, "ref": ref, "yk": yakalama(pr, bg), "rj": rejim_tablosu(pr, bg),
                                   "fm": faktor_maruziyet(pr, pd.DataFrame({ref: bg}))}
    r = st.session_state.get("ar_rej")
    if not r:
        return
    st.markdown(f"**{r['ad']}** vs **{r['ref']}**")
    if r.get("yk"):
        y = r["yk"]
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Yukarı yakalama %", _f(y["yukari_yakalama_%"], 0), help="Piyasa yükselirken portföyün yakaladığı pay")
        m2.metric("Aşağı yakalama %", _f(y["asagi_yakalama_%"], 0), help="Piyasa düşerken yakalanan pay (düşük iyi)")
        m3.metric("Beta", _f(y["beta"], 2))
        m4.metric("Korelasyon", _f(y["korelasyon"], 2))
        if y["yukari_yakalama_%"] == y["yukari_yakalama_%"] and y["asagi_yakalama_%"] == y["asagi_yakalama_%"]:
            fark = y["yukari_yakalama_%"] - y["asagi_yakalama_%"]
            st.caption("📌 " + ("Yükselişi düşüşten daha fazla yakalıyor (olumlu asimetri)." if fark > 0 else "Düşüşü yükselişten daha fazla yakalıyor (olumsuz asimetri)."))
    if r.get("rj") is not None and not r["rj"].empty:
        st.markdown("**Rejime göre davranış**")
        st.dataframe(r["rj"].round(1), use_container_width=True)
    else:
        st.caption("Rejim tablosu için daha uzun veri gerekir.")


def _tab_kurucu(c):
    st = c.st
    sh = st.checkbox("Serbest fonları hariç tut", True, key="ar_k_sh")
    d = _evren(c, sh)
    if d is None:
        st.info("Önce Fon Tarama / Tüm Fon Sıralaması ile veri üretin.")
        return
    mf = st.slider("Kurucu başına en az fon", 2, 15, 3, key="ar_k_min")
    k = kurucu_karnesi(d, mf)
    if k.empty:
        st.info("Veride 'kurucu' kolonu yok ya da koşulu sağlayan kurucu yok.")
        return
    st.dataframe(k.round(2), use_container_width=True, height=460)
    st.caption("Skor: Akıllı Portföy 'Dengeli' profili. Üst çeyrek oranı: kurucunun fonlarının evrenin en iyi %25'ine girme payı. "
               "Küçük örneklemde (az fon) sonuçlar şans eseri olabilir.")


def _tab_akis(c):
    st = c.st
    d = _kaynak_df(c)
    tarihler = snapshot_tarihleri()
    if d is not None:
        if date.today().isoformat() not in tarihler and snapshot_kaydet(d):
            tarihler = snapshot_tarihleri()
    c1, c2 = st.columns([3, 1])
    c1.caption(f"Kayıtlı anlık görüntü: **{len(tarihler)}** gün" + (f" ({tarihler[0]} → {tarihler[-1]})" if tarihler else "")
               + " · Fon büyüklüğü/yatırımcı sayısı her gün veri açıldığında otomatik kaydedilir; akış tahmini ≥2 farklı gün gerektirir.")
    if c2.button("📸 Şimdi kaydet", key="ar_a_snap", use_container_width=True, disabled=d is None):
        st.success("Kaydedildi" if snapshot_kaydet(d) else "Kaydedilemedi (büyüklük/yatırımcı kolonları yok olabilir)")
    a1, a2 = st.columns(2)
    hedef = a1.slider("Karşılaştırma aralığı (gün)", 7, 90, 30, key="ar_a_gun")
    sh = a2.checkbox("Serbest fonları gizle", True, key="ar_a_sh")
    ak = akis_analizi(hedef_gun=int(hedef))
    if ak.empty:
        st.info("Henüz karşılaştırılacak iki farklı gün yok. Birkaç gün/hafta sonra tekrar bakın — geçmiş biriktikçe analiz zenginleşir.")
        return
    if sh and d is not None and "kod" in d.columns:
        sk = set(d.loc[A.serbest_maske(d), "kod"].astype(str))
        ak = ak[~ak["kod"].isin(sk)]
    st.caption(f"Dönem: {ak['önceki'].iloc[0]} → {ak['son'].iloc[0]} ({ak['gün'].iloc[0]} gün)")
    g1, g2 = st.columns(2)
    if "net_akış_%" in ak.columns:
        g1.markdown("**En yüksek net giriş (%)**")
        g1.dataframe(ak.sort_values("net_akış_%", ascending=False).head(12)[["kod", "net_akış_%", "yatırımcı_değişim_%", "sinyal"]].round(1), use_container_width=True)
        g2.markdown("**En yüksek net çıkış (%)**")
        g2.dataframe(ak.sort_values("net_akış_%").head(12)[["kod", "net_akış_%", "yatırımcı_değişim_%", "sinyal"]].round(1), use_container_width=True)
    sig = ak[ak["sinyal"] != ""]
    if not sig.empty:
        st.markdown("**Sinyaller**")
        st.dataframe(sig.round(1), use_container_width=True)
    st.caption("Net akış ≈ büyüklük değişimi − fiyat etkisi. Yaklaşık bir tahmindir; büyüklük verisindeki gecikmeler hata payı yaratır.")


def _tab_vergi(c):
    st = c.st
    st.caption("Bireysel yatırımcı için tahmini stopaj etkisi. Oranlar **düzenlenebilir**; varsayılanlar 2026 kamuya açık kaynaklara göre "
               "(TEFAS'ta işlem gören hisse senedi yoğun fonlar %0, diğer fonlar %17,5). Alım tarihine ve fon niteliğine göre "
               "farklı oran uygulanabilir; kesin bilgi için aracı kurumunuza/mevzuata bakın.")
    oranlar = {}
    cols = st.columns(len(VERGI_SINIFLARI))
    for col, (ad, v) in zip(cols, VERGI_SINIFLARI.items()):
        oranlar[ad] = col.number_input(ad, 0.0, 40.0, v, 0.5, key=f"ar_v_{ad[:12]}")
    d = _kaynak_df(c)
    t1, t2 = st.tabs(["Fon sıralaması: brüt → net", "Hesap makinesi"])
    with t1:
        if d is None:
            st.info("Önce tarama verisi üretin.")
        else:
            kol = st.selectbox("Getiri kolonu", [x for x in ("getiri_1y", "getiri_6a", "getiri_3a", "getiri_3y") if x in d.columns] or ["getiri_1y"], key="ar_v_kol")
            tab = vergi_tablosu(d[~A.serbest_maske(d)] if st.checkbox("Serbest fonları hariç tut", True, key="ar_v_sh") else d, oranlar, kolon=kol)
            if tab.empty:
                st.warning("Getiri kolonu bulunamadı.")
            else:
                st.dataframe(tab.head(60).round(2), use_container_width=True, height=440)
                yuk = tab[tab["sıra_değişimi"] >= 10].head(5)
                if not yuk.empty:
                    st.info("Vergi sonrası öne geçenler: " + ", ".join(f"{r.kod} (+{int(r.sıra_değişimi)})" for r in yuk.itertuples()))
                st.caption("Sınıf, fon adı/kategorisinden tahmin edilir (unvanında 'hisse senedi' geçen ve serbest/karma/değişken olmayan fonlar hisse yoğun sayılır) — "
                           "gerçek portföy yapısını doğrulayın.")
    with t2:
        k1, k2, k3 = st.columns(3)
        tutar = k1.number_input("Yatırım tutarı (TL)", 0.0, 1e12, 100000.0, 10000.0, key="ar_v_tutar")
        brut = k2.number_input("Brüt getiri %", -90.0, 1000.0, 60.0, 5.0, key="ar_v_brut")
        sn = k3.selectbox("Sınıf", list(oranlar), index=1, key="ar_v_sn")
        net = net_getiri(brut, oranlar[sn])
        m1, m2, m3 = st.columns(3)
        m1.metric("Net getiri %", f"{net:.1f}")
        m2.metric("Vergi (TL)", _f(tutar * (brut - net) / 100, 0))
        m3.metric("Net kazanç (TL)", _f(tutar * net / 100, 0))
        if oranlar[sn] > 0:
            st.caption(f"Bu net getiriyi %0 stopajlı bir fonda yakalamak için brüt getirinin ≈ %{net:.1f} olması yeter; "
                       f"yani %17,5 stopajlı fonun brütü %{brut:.0f} ise hisse yoğun fonun %{net:.0f} brüt getirisi eşdeğerdir.")


def _hisse_listesi(c) -> list[str]:
    st = c.st
    sp = A._sanal_portfoy(c)
    mevcut = [str(k).upper() for k, v in (sp.get("pozisyonlar") or {}).items() if str(v.get("tur", "")).upper() == "HISSE"]
    txt = st.text_area("Hisse kodları (boşluk/virgül ile)", " ".join(VARSAYILAN_HISSELER), height=90, key="ar_h_liste",
                       help="Liste örnektir; güncel endeks bileşenleri için kendi listenizi girin.")
    kodlar = [x.strip().upper() for x in txt.replace(",", " ").split() if x.strip()]
    if mevcut and st.checkbox(f"Portföyümdeki hisseleri de ekle ({len(mevcut)})", True, key="ar_h_ekle"):
        kodlar += [k for k in mevcut if k not in kodlar]
    return list(dict.fromkeys(kodlar))


def _tab_hisse(c):
    st = c.st
    kodlar = _hisse_listesi(c)
    h1, h2, h3 = st.columns(3)
    profil = h1.selectbox("Skor profili", list(HISSE_PROFILLER), key="ar_h_profil")
    temel = h2.checkbox("Temel verileri de çek (F/K, PD/DD, ROE — yavaş)", False, key="ar_h_temel")
    n_top = h3.slider("Karma portföyde hisse sayısı", 3, 15, 8, key="ar_h_top")
    if st.button("📈 Hisseleri tara", type="primary", key="ar_h_btn", use_container_width=True) and kodlar:
        bar = st.progress(0.0, text="Hisse fiyatları alınıyor…")
        bench = yf_seri("XU100.IS", 14)
        rows, seri = [], {}
        for i, k in enumerate(kodlar):
            s = yf_seri(f"{k}.IS", 14)
            bar.progress((i + 1) / len(kodlar), text=f"Hisse fiyatları alınıyor… {i + 1}/{len(kodlar)}")
            if s is None:
                continue
            m = hisse_metrikleri(s, bench, c.rf)
            if not m:
                continue
            if temel:
                m.update(yf_temel(f"{k}.IS"))
            seri[k] = s
            rows.append({"kod": k, **m})
        bar.empty()
        if not rows:
            st.warning("Hiçbir hisse için veri alınamadı (yfinance erişimi gerekir).")
            return
        st.session_state.ar_hisse = {"df": pd.DataFrame(rows), "seri": seri, "profil": profil}
    r = st.session_state.get("ar_hisse")
    if not r:
        return
    sk = hisse_skorla(r["df"], profil)
    sk = sk.sort_values("hisse_skor", ascending=False).reset_index(drop=True)
    st.caption(f"{len(sk)} hisse · profil: **{profil}** (profili değiştirince tekrar taramadan yeniden skorlanır)")
    cols = [x for x in ("kod", "hisse_skor", "getiri_1a", "getiri_3a", "getiri_6a", "getiri_12a", "rs_3a", "vol", "max_dd", "sharpe",
                        "yakin52", "trend", "fk", "pd_dd", "roe", "temettu_verimi") if x in sk.columns]
    st.dataframe(sk[cols].round(2), use_container_width=True, height=420)
    st.markdown("**Faktör profili (0–100; yüksek = o faktörde güçlü)**")
    fk = [x for x in sk.columns if x.startswith("f_")]
    if fk:
        _renkli(st, sk.set_index("kod")[fk].head(15), vmin=0, vmax=100)
    # karma portföy
    st.markdown("### 🧩 Karma portföy (hisse + fon)")
    res = st.session_state.get("ak_sonuc")
    fw = res["port"]["weights"] if res and not res["port"].get("error") else {}
    if not fw:
        st.info("Karma analiz için önce 🧠 Akıllı Portföy sayfasında bir fon portföyü oluşturun.")
        return
    top = sk.head(n_top)["kod"].tolist()
    if st.button("🧩 Hisse payı ızgarasını hesapla", key="ar_h_karma", use_container_width=True):
        seri_f = A.serileri_getir(st, c.get_analiz, list(fw), periyod=13, ilerleme="Fon fiyatları alınıyor…")
        hs = {k: r["seri"][k] for k in top if k in r["seri"]}
        invv = {k: 1.0 / max(float(sk.loc[sk["kod"] == k, "vol"].iloc[0]), 1.0) for k in hs}
        st.session_state.ar_karma = {"iz": karma_izgara(seri_f, fw, hs, invv, ay=12, rf=c.rf), "top": list(hs)}
    kz = st.session_state.get("ar_karma")
    if kz is not None:
        if kz["iz"].empty:
            st.warning("Yeterli ortak veri yok.")
        else:
            st.caption("Hisse sepeti: " + ", ".join(kz["top"]) + " (ters volatilite ağırlıklı)")
            st.dataframe(kz["iz"].round(2), use_container_width=True)
            st.bar_chart(kz["iz"].set_index("hisse_payı_%")["sharpe"])
            st.caption("Sharpe en yüksek olan pay (★) geçmiş veriye göre en verimli karışımdır; gelecekte aynı kalması garanti değildir.")


def _tab_temettu(c):
    st = c.st
    sp = A._sanal_portfoy(c)
    poz = {str(k).upper(): v for k, v in (sp.get("pozisyonlar") or {}).items() if str(v.get("tur", "")).upper() == "HISSE"}
    with st.expander("✍️ Manuel pozisyon ekle (opsiyonel)", expanded=not poz):
        txt = st.text_input("Kod:adet (virgülle)", "", key="ar_t_man", placeholder="THYAO:100, ASELS:250")
        for part in txt.split(","):
            if ":" in part:
                k, a = part.split(":", 1)
                try:
                    poz[k.strip().upper()] = {"adet": float(a), "tur": "HISSE", "maliyet": 0}
                except ValueError:
                    pass
    if not poz:
        st.info("'Portföyüm'de hisse pozisyonu yok. Yukarıdan manuel ekleyebilirsiniz.")
        return
    if st.button("💵 Temettü takvimini hesapla", type="primary", key="ar_t_btn", use_container_width=True):
        bar = st.progress(0.0, text="Temettü geçmişi alınıyor…")
        dh, fy = {}, {}
        for i, k in enumerate(poz):
            dh[k] = yf_temettu(f"{k}.IS")
            s = yf_seri(f"{k}.IS", 2)
            if s is not None:
                fy[k] = float(s.iloc[-1])
            bar.progress((i + 1) / len(poz))
        bar.empty()
        st.session_state.ar_temettu = temettu_projeksiyon(poz, dh, fy)
    r = st.session_state.get("ar_temettu")
    if not r:
        return
    st.metric("Tahmini yıllık temettü geliri", f"{_f(r['toplam'], 0)} ₺", help="Son 12 ay ödemelerinin bugünkü adetlere uygulanması (brüt)")
    st.dataframe(r["df"].round(2), use_container_width=True)
    ay_ad = {1: "Oca", 2: "Şub", 3: "Mar", 4: "Nis", 5: "May", 6: "Haz", 7: "Tem", 8: "Ağu", 9: "Eyl", 10: "Eki", 11: "Kas", 12: "Ara"}
    st.caption("Aylık beklenen gelir (₺)")
    st.bar_chart(r["aylik"].rename(index=ay_ad))
    if not r["takvim"].empty:
        st.markdown("**Önümüzdeki 12 ayın tahmini takvimi**")
        st.dataframe(r["takvim"].round(2), use_container_width=True)
    st.caption("⚠ Geçmiş ödemeler gelecekte tekrarlanmayabilir; tutar ve tarihler şirketin kararına bağlıdır. Tutarlar brüt, stopaj hariçtir.")


def _tab_haber(c):
    st = c.st
    kodlar = st.text_input("Hisse kodları", "THYAO ASELS BIMAS", key="ar_n_kod")
    liste = [x.strip().upper() for x in kodlar.replace(",", " ").split() if x.strip()]
    if st.button("📰 Haberleri çek ve puanla", type="primary", key="ar_n_btn", use_container_width=True) and liste:
        out = {}
        for k in liste:
            h = yf_haber(f"{k}.IS")
            out[k] = {"haber": h, "ozet": haber_ozeti([x["baslik"] for x in h])}
        st.session_state.ar_haber = out
    r = st.session_state.get("ar_haber")
    if r:
        tab = pd.DataFrame([{"kod": k, "haber": v["ozet"]["n"], "duyarlılık": round(v["ozet"]["ort"], 2), "etiket": v["ozet"]["etiket"]} for k, v in r.items()])
        st.dataframe(tab, use_container_width=True)
        for k, v in r.items():
            if v["haber"]:
                with st.expander(f"{k} — {v['ozet']['etiket']} ({v['ozet']['n']} haber)"):
                    for h in v["haber"]:
                        s = baslik_duyarlilik(h["baslik"])
                        st.markdown(f"{'🟢' if s > 0 else '🔴' if s < 0 else '⚪'} {h['baslik']}" + (f" — [link]({h['link']})" if h.get("link") else ""))
    st.markdown("**KAP / haber başlığı yapıştır**")
    txt = st.text_area("Her satıra bir başlık", "", height=120, key="ar_n_yapistir")
    if txt.strip():
        satirlar = [x for x in txt.splitlines() if x.strip()]
        oz = haber_ozeti(satirlar)
        st.metric("Ortalama duyarlılık", f"{oz['ort']:+.2f}", oz["etiket"])
        st.dataframe(pd.DataFrame({"başlık": satirlar, "puan": [baslik_duyarlilik(x) for x in satirlar]}), use_container_width=True)
    st.caption("⚠ Sözlük tabanlı basit bir sezgiseldir (deneysel): ironi/olumsuzlama/bağlamı anlamaz. KAP bildirimleri için resmi/lisanslı veri kaynağı "
               "bağlanırsa aynı puanlama fonksiyonu kullanılabilir.")


def _tab_isi(c):
    st = c.st
    t1, t2, t3 = st.tabs(["Fon kategorileri", "BIST sektörleri", "Makro"])
    with t1:
        d = _kaynak_df(c)
        if d is None:
            st.info("Önce tarama verisi üretin.")
        else:
            k = kategori_isi(d, st.slider("Kategori başına en az fon", 2, 20, 3, key="ar_i_min"))
            if k.empty:
                st.info("Kategori kolonu yok.")
            else:
                _renkli(st, k.set_index("kategori").drop(columns=["fon"]), cmap="RdYlGn")
                st.caption("Hücreler kategori medyanıdır (maks. düşüş/volatilite hariç yüksek = iyi).")
    with t2:
        st.caption("Yahoo Finance sektör endeksleri; bazı endeksler için veri bulunamayabilir.")
        if st.button("🗺️ Sektörleri getir", key="ar_i_sek", use_container_width=True):
            ser = {n: yf_seri(s, 13) for n, s in SEKTORLER.items()}
            st.session_state.ar_sek = {n: s for n, s in ser.items() if s is not None}
        sk = st.session_state.get("ar_sek")
        if sk:
            _renkli(st, getiri_tablosu(sk).sort_values("3A", ascending=False))
        elif sk is not None:
            st.warning("Sektör verisi alınamadı.")
    with t3:
        if st.button("🌍 Makro verileri getir", key="ar_i_mak", use_container_width=True):
            ser = {n: yf_seri(s, 13) for n, s in MAKRO.items()}
            st.session_state.ar_mak = {n: s for n, s in ser.items() if s is not None}
        mk = st.session_state.get("ar_mak")
        if mk:
            _renkli(st, getiri_tablosu(mk))
            if len(mk) >= 2:
                st.markdown("**Günlük getiri korelasyonu**")
                cr = pd.DataFrame({n: s.pct_change() for n, s in mk.items()}).corr()
                _renkli(st, cr, cmap="RdYlGn_r", vmin=-1, vmax=1)
        elif mk is not None:
            st.warning("Makro veri alınamadı (yfinance erişimi gerekir).")


def _tab_uyari(c, alarm_kaydet=None, alarm_webhook=None):
    st = c.st
    kayitlar = A.kayit_yukle()
    if not kayitlar:
        st.info("Kayıtlı portföy yok. 🧠 Akıllı Portföy sayfasında bir portföyü kaydedin.")
        return
    e1, e2, e3, e4 = st.columns(4)
    esik = {"kayma_puan": e1.number_input("Ağırlık kayması (puan)", 1.0, 30.0, 5.0, 0.5, key="ar_u_kay"),
            "tepe_dusus_%": e2.number_input("Tepeden düşüş %", 1.0, 50.0, 8.0, 0.5, key="ar_u_dus"),
            "skor_dusus": e3.number_input("Skor düşüşü (puan)", 1.0, 50.0, 10.0, 1.0, key="ar_u_skor"),
            "tek_fon_max_%": e4.number_input("Tek fon max %", 10.0, 100.0, 35.0, 1.0, key="ar_u_tek")}
    if st.button("🔔 Uyarıları kontrol et", type="primary", key="ar_u_btn", use_container_width=True):
        kodlar = sorted({k for kt in kayitlar for k in kt.get("agirliklar", {})})
        seri = A.serileri_getir(st, c.get_analiz, kodlar, periyod=14, ilerleme="Fiyatlar alınıyor…")
        res = st.session_state.get("ak_sonuc") or {}
        st.session_state.ar_uyari = uyari_uret(kayitlar, seri, res.get("skorlu"), res.get("havuz"), esik, c.cfg, c.rf)
    u = st.session_state.get("ar_uyari")
    if u is None:
        return
    if not u:
        st.success("✅ Eşiklere takılan uyarı yok.")
        return
    for x in u:
        (st.warning if x["seviye"] == "uyari" else st.info)(f"**{x['portföy']}** · {x['tür']} — {x['mesaj']}")
    b1, b2 = st.columns(2)
    if alarm_kaydet and b1.button("📥 Alarm paneline gönder", key="ar_u_panel", use_container_width=True):
        for x in u:
            alarm_kaydet(f"[{x['portföy']}] {x['mesaj']}", seviye=x["seviye"])
        st.success(f"{len(u)} uyarı alarm paneline eklendi")
    if alarm_webhook and b2.button("📤 Webhook'a gönder", key="ar_u_hook", use_container_width=True):
        st.info(str(alarm_webhook("\n".join(f"[{x['portföy']}] {x['mesaj']}" for x in u))))
    st.caption("Streamlit arka planda çalışmadığı için kontrol uygulama açıkken manuel/sayfa ziyaretinde yapılır. Otomatik zamanlama için bu "
               "fonksiyon bir cron betiğinden de çağrılabilir (uyari_uret).")


def _tab_ikame(c):
    st = c.st
    sh = st.checkbox("Serbest fonları hariç tut", True, key="ar_ik_sh")
    d = _evren(c, sh)
    if d is None:
        st.info("Önce tarama verisi üretin.")
        return
    ad, weights = _portfoy_sec(c, "ar_ik")
    kodlar = list(weights) if weights else []
    kod = st.selectbox("Değiştirmeyi düşündüğünüz fon", kodlar, key="ar_ik_kod") if kodlar else st.text_input("Fon kodu", "", key="ar_ik_kodm").strip().upper()
    a1, a2, a3 = st.columns(3)
    n = a1.slider("Alternatif sayısı", 3, 15, 5, key="ar_ik_n")
    ayni = a2.checkbox("Aynı kategoriden", True, key="ar_ik_ayni")
    artis = a3.number_input("En az skor artışı", 0.0, 50.0, 3.0, 1.0, key="ar_ik_art")
    if kod and st.button("🔁 Alternatifleri bul", type="primary", key="ar_ik_btn", use_container_width=True):
        mevcut = d[d["kod"].astype(str) == kod]
        if mevcut.empty:
            st.warning(f"{kod} tarama verisinde yok.")
        else:
            st.session_state.ar_ikame = {"kod": kod, "cur": mevcut.iloc[0], "tab": fon_ikame(d, kod, n, ayni, artis)}
    r = st.session_state.get("ar_ikame")
    if r:
        cur = r["cur"]
        st.markdown(f"**{r['kod']}** — skor {_f(cur.get('akilli_skor_v2'), 0)} · 1Y %{_f(cur.get('getiri_1y'))} · Sharpe {_f(cur.get('sharpe'), 2)} · risk {cur.get('risk_seviye')}")
        if r["tab"].empty:
            st.success("Seçtiğiniz kriterlerde belirgin şekilde daha iyi alternatif yok — fon kendi kategorisinde güçlü.")
        else:
            st.dataframe(r["tab"].round(2), use_container_width=True)
    if len(weights) >= 2 and st.button("🧬 Portföydeki tekrarlayan fonları bul", key="ar_ik_dup", use_container_width=True):
        seri = A.serileri_getir(c.st, c.get_analiz, list(weights), periyod=13, ilerleme="Fiyatlar alınıyor…")
        st.session_state.ar_dup = tekrar_analizi(d, weights, seri)
    dup = st.session_state.get("ar_dup")
    if dup is not None:
        if not dup:
            st.success("Portföyde birbirine çok benzeyen (ρ ≥ 0.90) fon çifti yok.")
        else:
            st.warning(f"{len(dup)} çift birbirine çok benzer; zayıf olanı çıkarıp ağırlığı güçlüye aktarmak veya farklı bir fonla değiştirmek çeşitliliği artırır.")
            st.dataframe(pd.DataFrame(dup).round(2), use_container_width=True)


def _tab_kategori(c):
    st = c.st
    sh = st.checkbox("Serbest fonları hariç tut", True, key="ar_kt_sh")
    d = _evren(c, sh)
    if d is None:
        st.info("Önce tarama verisi üretin.")
        return
    ks = kategori_siralama(d, st.slider("Kategoride en az fon", 2, 15, 3, key="ar_kt_min"))
    if ks.empty:
        st.info("Kategori kolonu yok.")
        return
    kod = st.text_input("Fon kodu (kategori konumu için)", "", key="ar_kt_kod").strip().upper()
    if kod:
        r = ks[ks["kod"].astype(str) == kod]
        if r.empty:
            st.warning("Bu kod taramada yok.")
        else:
            r = r.iloc[0]
            if r["kat_n"] == r["kat_n"] and r.get("kat_sira") == r.get("kat_sira"):
                m1, m2, m3 = st.columns(3)
                m1.metric("Kategori", str(r["_kat"])[:30])
                m2.metric("Skor sırası", f"{int(r['kat_sira'])}/{int(r['kat_n'])}")
                m3.metric("Üst dilim", f"%{r['kat_ust_%']:.0f}")
            top = ks[ks["_kat"] == r["_kat"]].sort_values("akilli_skor_v2", ascending=False).head(10)
            st.dataframe(top[[x for x in ("kod", "ad", "akilli_skor_v2", "getiri_1y", "sharpe", "max_drawdown", "kat_sira") if x in top.columns]].round(2), use_container_width=True)
    st.markdown("**🥇 Kategori şampiyonları**")
    st.dataframe(kategori_sampiyonlari(d).round(2), use_container_width=True, height=380)


def _tab_saglik(c):
    st = c.st
    df = _kaynak_df(c)
    try:
        import tefas_kap as K
        kd = K.durum()
    except Exception:
        K, kd = None, None
    if st.button("🔬 Canlı bağlantı testi yap (yfinance + KAP)", key="ar_sg_test", use_container_width=True):
        yf_ok = yf_seri("XU100.IS", 1, ttl_saat=0) is not None
        kap_ok, kap_msg = K.erisim_testi() if K else (False, "modül yok")
        st.session_state.ar_sg = {"yf": yf_ok, "kap": kap_ok, "kap_msg": kap_msg}
    t = st.session_state.get("ar_sg")
    if t:
        a, b = st.columns(2)
        (a.success if t["yf"] else a.error)("Yahoo Finance: " + ("erişilebiliyor" if t["yf"] else "erişilemedi"))
        (b.success if t["kap"] else b.error)(f"KAP: {'erişilebiliyor' if t['kap'] else 'erişilemedi'} ({t['kap_msg']})")
    st.dataframe(veri_sagligi(df, kap_durum=kd), use_container_width=True, hide_index=True)
    st.caption("Sonuçlara güven için: ✅ olmayan satırlara bakın. Eksik/eski veri portföy skorlarını ve simülasyonları sessizce bozabilir.")


def _tab_cache(c):
    st = c.st
    n, mb = (_tc.boyut() if _tc else (0, 0.0))
    st.metric("Diskteki fiyat cache'i", f"{n} dosya", f"{mb:.1f} MB")
    st.caption("Fon fiyatları 12 saat, yfinance serileri 6 saat taze sayılır; süre dolunca yeniden çekilir, bağlantı yoksa bayat veri kullanılır.")
    k1, k2 = st.columns(2)
    if k1.button("🧹 30 günden eskileri sil", key="ar_c_old", use_container_width=True) and _tc:
        st.success(f"{_tc.temizle(30)} dosya silindi")
    if k2.button("🗑 Hepsini sil", key="ar_c_all", use_container_width=True) and _tc:
        st.success(f"{_tc.temizle(None)} dosya silindi")


def render(st, core, get_analiz, sepet_ekle=None, download_excel_button=None, show_df=None, sanal_portfoy_getir=None,
           alarm_kaydet=None, alarm_webhook=None):
    st.header("🛠️ Analiz Araçları")
    st.caption("Risk simülasyonu · varlık dağılımı · rejim · kurucu karnesi · fon akışı · vergi · hisse tarayıcı · temettü · haber · ısı haritaları · uyarılar")
    c = A._Ctx(st, core, get_analiz, sepet_ekle, download_excel_button, show_df, sanal_portfoy_getir)
    d = _kaynak_df(c)
    if d is not None and date.today().isoformat() not in snapshot_tarihleri():
        snapshot_kaydet(d)  # fon akışı geçmişi için günlük otomatik anlık görüntü
    adlar = ["🎲 Risk simülasyonu", "🧬 Varlık dağılımı", "🌡️ Rejim & faktör", "🏢 Kurucu karnesi", "🌊 Fon akışı", "🧾 Vergi",
             "📈 Hisse tarayıcı", "💵 Temettü", "📰 Haber", "🗺️ Isı haritaları", "🔔 Uyarılar", "🔁 Fon ikame", "🥇 Kategori sıralaması",
             "🩺 Veri sağlığı", "⚙️ Cache"]
    tabs = st.tabs(adlar)
    fns = [_tab_risk, _tab_dagilim, _tab_rejim, _tab_kurucu, _tab_akis, _tab_vergi, _tab_hisse, _tab_temettu, _tab_haber, _tab_isi,
           lambda cc: _tab_uyari(cc, alarm_kaydet, alarm_webhook), _tab_ikame, _tab_kategori, _tab_saglik, _tab_cache]
    for tab, fn in zip(tabs, fns):
        with tab:
            try:
                fn(c)
            except Exception as e:
                st.error(f"Bu araçta beklenmeyen hata: {e}")
    st.caption("⚠ Geçmiş performans geleceği garanti etmez. Çıktılar bilgi amaçlıdır; yatırım veya vergi tavsiyesi değildir.")


# ═══════════════════════════════════════════════════════════════════════════
# 📅 Günlük özet
# ═══════════════════════════════════════════════════════════════════════════
def render_ozet(st, core, get_analiz, sanal_portfoy_getir=None, alarm_kaydet=None, **_):
    st.header("📅 Günlük Özet")
    c = A._Ctx(st, core, get_analiz, None, None, None, sanal_portfoy_getir)
    st.caption(f"{datetime.now():%d.%m.%Y %H:%M} · kayıtlı portföyler, uyarılar, piyasa nabzı, temettüler ve skor değişimleri tek ekranda")
    if not st.button("🔄 Özeti hazırla / yenile", type="primary", key="oz_btn", use_container_width=True) and "oz_sonuc" not in st.session_state:
        st.info("Düğmeye basın (fiyatlar disk cache'inden gelir; ilk çalıştırma yavaş olabilir).")
        return
    if st.session_state.get("oz_btn"):
        sonuc: dict = {}
        kayitlar = A.kayit_yukle()
        seri = {}
        if kayitlar:
            kodlar = sorted({k for kt in kayitlar for k in kt.get("agirliklar", {})})
            seri = A.serileri_getir(st, get_analiz, kodlar, periyod=14, ilerleme="Portföy fiyatları alınıyor…")
        satirlar = []
        for k in kayitlar:
            iz = A.izleme_hesapla(k, seri, rf=c.rf)
            if iz.get("error"):
                satirlar.append({"portföy": k["ad"], "gün": None, "toplam_%": None, "son_1g_%": None})
                continue
            nav = iz["nav"]
            satirlar.append({"portföy": k["ad"], "gün": iz["gun"], "toplam_%": iz["toplam_%"],
                             "son_1g_%": float((nav.iloc[-1] / nav.iloc[-2] - 1) * 100) if len(nav) > 1 else None})
        sonuc["portfoyler"] = pd.DataFrame(satirlar)
        res = st.session_state.get("ak_sonuc") or {}
        sonuc["uyarilar"] = uyari_uret(kayitlar, seri, res.get("skorlu"), res.get("havuz"), None, c.cfg, c.rf) if kayitlar else []
        piyasa = {n: yf_seri(s, 2) for n, s in MAKRO.items()}
        sonuc["piyasa"] = getiri_tablosu({n: s for n, s in piyasa.items() if s is not None}) if any(v is not None for v in piyasa.values()) else pd.DataFrame()
        sp = A._sanal_portfoy(c)
        hpoz = {str(k).upper(): v for k, v in (sp.get("pozisyonlar") or {}).items() if str(v.get("tur", "")).upper() == "HISSE"}
        if hpoz:
            dh = {k: yf_temettu(f"{k}.IS") for k in hpoz}
            sonuc["temettu"] = temettu_projeksiyon(hpoz, dh)
        st.session_state.oz_sonuc = sonuc
    s = st.session_state.get("oz_sonuc") or {}
    a, b = st.columns([3, 2])
    with a:
        st.subheader("💾 Kayıtlı portföyler")
        if s.get("portfoyler") is not None and not s["portfoyler"].empty:
            st.dataframe(s["portfoyler"].round(2), use_container_width=True)
        else:
            st.caption("Kayıtlı portföy yok.")
    with b:
        st.subheader("📊 Piyasa nabzı (%)")
        if s.get("piyasa") is not None and not s["piyasa"].empty:
            _renkli(st, s["piyasa"][[x for x in ("1H", "1A") if x in s["piyasa"].columns]])
        else:
            st.caption("Piyasa verisi alınamadı.")
    st.subheader("🔔 Uyarılar")
    u = s.get("uyarilar") or []
    if not u:
        st.success("Aktif uyarı yok.")
    for x in u[:12]:
        (st.warning if x["seviye"] == "uyari" else st.info)(f"**{x['portföy']}** · {x['tür']} — {x['mesaj']}")
    if u and alarm_kaydet and st.button("📥 Alarm paneline gönder", key="oz_alarm"):
        for x in u:
            alarm_kaydet(f"[{x['portföy']}] {x['mesaj']}", seviye=x["seviye"])
        st.success("Gönderildi")
    t = s.get("temettu")
    if t and not t["takvim"].empty:
        st.subheader("💵 Yaklaşan temettüler (tahmini)")
        st.dataframe(t["takvim"].head(6).round(2), use_container_width=True)
    ak = akis_analizi()
    if not ak.empty and (ak["sinyal"] != "").any():
        st.subheader("🌊 Fon akışı sinyalleri")
        st.dataframe(ak[ak["sinyal"] != ""].head(10).round(1), use_container_width=True)
    res = st.session_state.get("ak_sonuc")
    if res and not res["port"].get("error"):
        st.subheader("🧠 Son akıllı portföy")
        st.caption(f"{res['zaman']} · {res['profil']} · {res['port']['n']} fon")
    st.caption("⚠ Bilgi amaçlıdır; yatırım tavsiyesi değildir.")
