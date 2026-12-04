# -*- coding: utf-8 -*-
"""
tefas_kap.py — KAP (Kamuyu Aydınlatma Platformu) veri katmanı + İş Yatırım + Yahoo Finance yedeği

Kaynak sırası (bilanço/gelir/nakit akımı): 1) KAP (resmi finansal rapor Excel'i)
  2) İş Yatırım MaliTablo API  3) Yahoo Finance.
Fiyat serileri KAP'ta yoktur → fiyatlar yfinance'tan gelir. Bildirimler (temettü, geri alım, sermaye artırımı) KAP'tan.

KAP bağımlılığı (isteğe bağlı):   pip install kap-mcp --no-deps      (Python 3.12+; eski Python için --ignore-requires-python)
  → Yalnızca paketin ayrıştırıcıları (parser.py / parser_bddk.py) ve şirket listesi (bist_oid_master.json) dosya yolundan
    yüklenir; paketin ağır MCP bağımlılıkları (fastmcp, httpx...) GEREKMEZ. Gerekenler: pandas, requests, lxml, openpyxl/xlrd.
KAP uç noktaları resmî API değildir (kap.org.tr/tr/api); değişirse katman otomatik İş Yatırım / Yahoo'ya düşer.
İş Yatırım: https://www.isyatirim.com.tr  MaliTablo endpoint (XI_29 / UFRS).
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import time
import zipfile
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

KAP_BASE = "https://kap.org.tr/tr/api"
HEADERS = {"User-Agent": "Mozilla/5.0"}
KLASOR = Path(__file__).resolve().parent / "panel_data" / "kap_cache"
LOG = {"ok": 0, "hata": 0, "son_hata": "", "son_ok": None}

_PARSERLER: dict | None = None
_MASTER: dict | None = None


# ═══════════════════════════════════════════════════════════════════════════
# Paket / ayrıştırıcı / şirket listesi
# ═══════════════════════════════════════════════════════════════════════════
def paket_klasoru() -> Path | None:
    """kap-mcp paketinin klasörü (import ETMEDEN). KAP_PAKET_YOLU ortam değişkeniyle de verilebilir."""
    env = os.environ.get("KAP_PAKET_YOLU")
    if env and Path(env).exists():
        return Path(env)
    try:
        spec = importlib.util.find_spec("kap")
        if spec and spec.submodule_search_locations:
            return Path(list(spec.submodule_search_locations)[0])
    except Exception:
        pass
    return None


def _dosyadan_yukle(ad: str, yol: Path):
    spec = importlib.util.spec_from_file_location(ad, str(yol))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def parserlar() -> dict | None:
    """{'ifrs': fn, 'bddk': fn|None} — paket __init__'ini (fastmcp) tetiklemeden yüklenir."""
    global _PARSERLER
    if _PARSERLER is not None:
        return _PARSERLER or None
    k = paket_klasoru()
    out: dict = {}
    if k:
        try:
            out["ifrs"] = _dosyadan_yukle("kap_parser_ifrs", k / "parser.py").parse_financial_bytes
            if (k / "parser_bddk.py").exists():
                try:
                    out["bddk"] = _dosyadan_yukle("kap_parser_bddk", k / "parser_bddk.py").parse_bddk_bytes
                except Exception:
                    out["bddk"] = None
        except Exception as e:
            LOG["son_hata"] = f"parser yüklenemedi: {e}"
            out = {}
    _PARSERLER = out
    return out or None


def master() -> dict:
    """{TICKER: {oid, unvan, sector_group, alt_sektor, parser_family}}"""
    global _MASTER
    if _MASTER is not None:
        return _MASTER
    d: dict = {}
    k = paket_klasoru()
    for yol in ([k / "data" / "bist_oid_master.json"] if k else []) + [KLASOR / "bist_oid_master.json"]:
        try:
            if yol.exists():
                data = json.loads(yol.read_text(encoding="utf-8"))
                d = {e["ticker"].upper(): e for e in data.get("entries", []) if e.get("ticker")}
                if d:
                    break
        except Exception:
            continue
    _MASTER = d
    return d


def kap_hazir() -> bool:
    return bool(parserlar()) and bool(master())


def sirket(ticker: str) -> dict | None:
    return master().get(str(ticker).upper().replace(".IS", ""))


def sektor_hisseleri(alt_sektor: str | None = None, sector_group: str | None = None, parser_family: str | None = "ifrs_standard") -> list[dict]:
    out = []
    for e in master().values():
        if alt_sektor and e.get("alt_sektor") != alt_sektor:
            continue
        if sector_group and e.get("sector_group") != sector_group:
            continue
        if parser_family and e.get("parser_family") != parser_family:
            continue
        out.append(e)
    return sorted(out, key=lambda x: x["ticker"])


def sektorler() -> pd.DataFrame:
    rows = {}
    for e in master().values():
        key = (e.get("sector_group", ""), e.get("alt_sektor", ""))
        rows[key] = rows.get(key, 0) + 1
    return pd.DataFrame([{"ana_sektor": a, "alt_sektor": b, "şirket": n} for (a, b), n in sorted(rows.items())])


# ═══════════════════════════════════════════════════════════════════════════
# HTTP
# ═══════════════════════════════════════════════════════════════════════════
def _istek(yontem: str, yol: str, **kw):
    import requests
    verify = os.environ.get("KAP_SSL_VERIFY", "1") != "0"
    try:
        r = requests.request(yontem, f"{KAP_BASE}/{yol.lstrip('/')}", headers=HEADERS, timeout=45, verify=verify, **kw)
        r.raise_for_status()
        LOG["ok"] += 1
        LOG["son_ok"] = datetime.now().isoformat(timespec="seconds")
        return r
    except Exception as e:
        LOG["hata"] += 1
        LOG["son_hata"] = f"{yol[:40]}: {str(e)[:120]}"
        raise


def _get(yol: str):
    r = _istek("GET", yol)
    return r.json() if "json" in r.headers.get("content-type", "") else r.content


def _post(yol: str, body: dict):
    return _istek("POST", yol, json=body).json()


def erisim_testi(zaman_asimi: float = 8.0) -> tuple[bool, str]:
    """KAP'a hızlı erişim testi (en son bildirimler uç noktası)."""
    try:
        import requests
        r = requests.get(f"{KAP_BASE}/disclosure/subjects/ODA/IGS", headers=HEADERS, timeout=zaman_asimi,
                         verify=os.environ.get("KAP_SSL_VERIFY", "1") != "0")
        return (r.status_code == 200, f"HTTP {r.status_code}")
    except Exception as e:
        return False, str(e)[:100]


# ═══════════════════════════════════════════════════════════════════════════
# Finansal tablolar
# ═══════════════════════════════════════════════════════════════════════════
def _excel_konsolide(b: bytes) -> bool | None:
    try:
        df = pd.read_excel(io.BytesIO(b), sheet_name=0, header=None, nrows=20)
    except Exception:
        try:
            tabs = pd.read_html(io.BytesIO(b))
            df = tabs[0] if tabs else None
        except Exception:
            return None
    if df is None:
        return None
    for i in range(min(20, len(df))):
        for j in range(len(df.columns)):
            v = df.iloc[i, j]
            if v is not None and not pd.isna(v) and "finansal tablo niteli" in str(v).lower():
                if j + 1 < len(df.columns) and pd.notna(df.iloc[i, j + 1]):
                    t = str(df.iloc[i, j + 1]).strip().lower()
                    if "olmayan" in t:
                        return False
                    if "konsolide" in t:
                        return True
    return None


def excel_indir(oid: str, yil: int, donem: int) -> bytes | None:
    """KAP'tan rapor zip/xls'ini indirip (konsolide tercihli) Excel baytlarını döndürür."""
    icerik = _get(f"home-financial/download-file/{oid}/{yil}/{donem}")
    if not isinstance(icerik, (bytes, bytearray)):
        return None
    if icerik[:4] == b"PK\x03\x04":
        adaylar = []
        with zipfile.ZipFile(io.BytesIO(icerik)) as zf:
            for info in zf.infolist():
                if info.filename.lower().endswith((".xls", ".xlsx")):
                    adaylar.append(zf.read(info.filename))
        if len(adaylar) == 1:
            return adaylar[0]
        kons = solo = None
        for b in adaylar:
            k = _excel_konsolide(b)
            if k is True and kons is None:
                kons = b
            elif k is False and solo is None:
                solo = b
        return kons or solo or (adaylar[0] if adaylar else None)
    return bytes(icerik)


def _json_temiz(o):
    if isinstance(o, dict):
        return {str(k): _json_temiz(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_json_temiz(v) for v in o]
    if isinstance(o, (np.floating, np.integer)):
        return None if (isinstance(o, np.floating) and np.isnan(o)) else o.item()
    if isinstance(o, float) and o != o:
        return None
    return o


def mali_tablo(ticker: str, yil: int, donem: int = 4, *, indir: bool = True) -> dict | None:
    """Ayrıştırılmış KAP finansal raporu {'balance_sheet','income_statement','cash_flow',...}. Diske kalıcı cache'lenir
    (yayımlanmış raporlar değişmez); henüz yayımlanmamış dönemler 2 gün negatif-cache'lenir."""
    t = str(ticker).upper().replace(".IS", "")
    KLASOR.mkdir(parents=True, exist_ok=True)
    yol = KLASOR / f"{t}_{yil}_{donem}.json"
    try:
        if yol.exists():
            d = json.loads(yol.read_text(encoding="utf-8"))
            if d.get("_yok"):
                if time.time() - d.get("_ts", 0) < 2 * 86400:
                    return None
            else:
                return d
    except Exception:
        pass
    if not indir:
        return None
    e = sirket(t)
    pr = parserlar()
    if not e or not pr:
        return None
    try:
        liste = _get(f"financialTable/listCompanyExcelMembers/{e['oid']}/{yil}/{donem}")
        if isinstance(liste, list) and not liste:
            yol.write_text(json.dumps({"_yok": True, "_ts": time.time()}), encoding="utf-8")
            return None
        b = excel_indir(e["oid"], yil, donem)
        if not b:
            return None
        aile = e.get("parser_family")
        fn = pr.get("bddk") if aile == "bddk" else pr["ifrs"]
        if fn is None:
            return None
        parsed = _json_temiz(fn(b))
        parsed["_meta"] = {"ticker": t, "yil": yil, "donem": donem, "aile": aile, "indirildi": datetime.now().isoformat(timespec="seconds")}
        yol.write_text(json.dumps(parsed, ensure_ascii=False), encoding="utf-8")
        return parsed
    except Exception as ex:
        LOG["son_hata"] = f"{t} {yil}/{donem}: {str(ex)[:120]}"
        return None


# ── Standart kalem kümesi ───────────────────────────────────────────────────
_BS = {"toplam_varlik": ["TOPLAM VARLIKLAR"], "donen_varlik": ["TOPLAM DÖNEN VARLIKLAR"], "nakit": ["Nakit ve Nakit Benzerleri"],
       "stok": ["Stoklar"], "alacak": ["Ticari Alacaklar"], "kv_yukumluluk": ["TOPLAM KISA VADELİ YÜKÜMLÜLÜKLER"],
       "uv_yukumluluk": ["TOPLAM UZUN VADELİ YÜKÜMLÜLÜKLER"], "ozkaynak": ["TOPLAM ÖZKAYNAKLAR"],
       "ana_ozkaynak": ["Ana Ortaklığa Ait Özkaynaklar"], "odenmis_sermaye": ["Ödenmiş Sermaye"],
       "kv_borc": ["Kısa Vadeli Borçlanmalar"], "uv_borc_kv": ["Uzun Vadeli Borçlanmaların Kısa Vadeli Kısımları"],
       "uv_borc": ["Uzun Vadeli Borçlanmalar"], "gecmis_kar": ["Geçmiş Yıllar Karları veya Zararları"],
       "yedekler": ["Kardan Ayrılan Kısıtlanmış Yedekler"], "donem_kari_bs": ["Net Dönem Karı veya Zararı"]}
_IS = {"hasilat": ["Hasılat"], "satis_maliyeti": ["Satışların Maliyeti"], "brut_kar": ["BRÜT KAR (ZARAR)", "TİCARİ FAALİYETLERDEN BRÜT KAR (ZARAR)"],
       "esas_kar": ["ESAS FAALİYET KARI (ZARARI)"], "finansman_gider": ["Finansman Giderleri"],
       "vergi_oncesi": ["SÜRDÜRÜLEN FAALİYETLER VERGİ ÖNCESİ KARI (ZARARI)"], "net_kar": ["DÖNEM KARI (ZARARI)", "DÖNEM NET KARI (ZARARI)"]}
_CF = {"ocf": ["İŞLETME FAALİYETLERİNDEN NAKİT AKIŞLARI"],
       "capex": ["YATIRIM FAALİYETLERİNDEN KAYNAKLANAN NAKİT AKIŞLARI > Maddi ve Maddi Olmayan Duran Varlıkların Alımından Kaynaklanan Nakit Çıkışları"],
       "amortisman": ["İŞLETME FAALİYETLERİNDEN NAKİT AKIŞLARI > Amortisman ve İtfa Gideri İle İlgili Düzeltmeler"]}

STD_ALANLAR = list(_BS) + list(_IS) + list(_CF) + ["toplam_yukumluluk", "birikmis_kar", "pay_sayisi"]


def _bul(sayfa: dict | None, adaylar: list[str]):
    if not isinstance(sayfa, dict):
        return None
    for a in adaylar:
        v = sayfa.get(a)
        if isinstance(v, (int, float)) and v == v:
            return float(v)
    return None


def standartlastir(parsed: dict | None) -> dict:
    """KAP ayrıştırma çıktısı → standart alan adları (TL). Eksik alanlar None."""
    if not parsed:
        return {}
    out = {}
    for sayfa, harita in (("balance_sheet", _BS), ("income_statement", _IS), ("cash_flow", _CF)):
        for k, adaylar in harita.items():
            out[k] = _bul(parsed.get(sayfa), adaylar)
    return _turet(out)


def _turet(o: dict) -> dict:
    kv, uv = o.get("kv_yukumluluk"), o.get("uv_yukumluluk")
    o["toplam_yukumluluk"] = (kv + uv) if (kv is not None and uv is not None) else None
    parts = [o.get(k) for k in ("gecmis_kar", "yedekler", "donem_kari_bs")]
    o["birikmis_kar"] = sum(p for p in parts if p is not None) if any(p is not None for p in parts) else o.get("birikmis_kar")
    if o.get("odenmis_sermaye") and not o.get("pay_sayisi"):
        o["pay_sayisi"] = o["odenmis_sermaye"]  # varsayım: nominal 1 TL/pay (BIST'te yaygın)
    return o


# ═══════════════════════════════════════════════════════════════════════════
# Yahoo yedeği
# ═══════════════════════════════════════════════════════════════════════════
_YF_ESLE = {
    "toplam_varlik": ["Total Assets"], "donen_varlik": ["Current Assets", "Total Current Assets"],
    "nakit": ["Cash And Cash Equivalents", "Cash Cash Equivalents And Short Term Investments"], "stok": ["Inventory"],
    "alacak": ["Accounts Receivable", "Receivables"], "kv_yukumluluk": ["Current Liabilities", "Total Current Liabilities"],
    "uv_yukumluluk": ["Total Non Current Liabilities Net Minority Interest", "Long Term Liabilities"],
    "toplam_yukumluluk": ["Total Liabilities Net Minority Interest", "Total Liabilities"],
    "ozkaynak": ["Stockholders Equity", "Total Equity Gross Minority Interest", "Common Stock Equity"],
    "odenmis_sermaye": ["Common Stock", "Capital Stock"], "pay_sayisi": ["Ordinary Shares Number", "Share Issued"],
    "kv_borc": ["Current Debt", "Current Debt And Capital Lease Obligation"], "uv_borc": ["Long Term Debt", "Long Term Debt And Capital Lease Obligation"],
    "birikmis_kar": ["Retained Earnings"],
    "hasilat": ["Total Revenue", "Operating Revenue"], "satis_maliyeti": ["Cost Of Revenue"], "brut_kar": ["Gross Profit"],
    "esas_kar": ["Operating Income", "EBIT"], "finansman_gider": ["Interest Expense"], "vergi_oncesi": ["Pretax Income"],
    "net_kar": ["Net Income", "Net Income Common Stockholders"],
    "ocf": ["Operating Cash Flow", "Cash Flow From Continuing Operating Activities"], "capex": ["Capital Expenditure"],
    "amortisman": ["Depreciation And Amortization", "Depreciation Amortization Depletion", "Reconciled Depreciation"],
}


def yf_mali_yillik(ticker: str) -> list[dict]:
    """Yahoo yıllık tablolar → standart sözlükler (yeni→eski). Hata/boşlukta []."""
    try:
        import yfinance as yf
        t = yf.Ticker(f"{str(ticker).upper().replace('.IS', '')}.IS")
        frames = [t.financials, t.balance_sheet, t.cashflow]
    except Exception:
        return []
    try:
        cols = sorted({c for f in frames if f is not None and not f.empty for c in f.columns}, reverse=True)
        out = []
        for c in cols:
            d: dict = {"yil": pd.Timestamp(c).year, "donem": 4}
            for k, adaylar in _YF_ESLE.items():
                for f in frames:
                    if f is None or f.empty or c not in f.columns:
                        continue
                    for a in adaylar:
                        if a in f.index and pd.notna(f.loc[a, c]):
                            d[k] = float(f.loc[a, c])
                            break
                    if k in d:
                        break
                d.setdefault(k, None)
            if d.get("uv_borc") is None and d.get("kv_borc") is None:
                pass
            out.append(_turet(d))
        return [x for x in out if x.get("toplam_varlik") or x.get("hasilat")]
    except Exception:
        return []


# ═══════════════════════════════════════════════════════════════════════════
# İş Yatırım MaliTablo API (KAP / Yahoo yedeği)
# ═══════════════════════════════════════════════════════════════════════════
_ISY_ESLE = {
    # Bilanço
    "toplam_varlik": ("2ODB", "1", "1G", "1Z"),
    "donen_varlik": ("1A",),
    "nakit": ("1AA", "1AAA"),
    "stok": ("1AE", "1AF"),
    "alacak": ("1AB", "1AC"),
    "kv_yukumluluk": ("2A",),
    "uv_yukumluluk": ("2B",),
    "ozkaynak": ("2N", "2O", "2C", "2D"),
    "odenmis_sermaye": ("2OA", "2CA", "2C"),  # 2OA = Ödenmiş Sermaye (İşY)
    "kv_borc": ("2AA", "2AAA"),
    "uv_borc": ("2BA", "2BAA"),
    # Gelir
    "hasilat": ("3C", "3A", "3AA"),
    "brut_kar": ("3D", "3CAB"),
    "esas_kar": ("3DF", "3H", "3E"),
    "finansman_gider": ("3K", "3KA"),
    "vergi_oncesi": ("3I",),
    "net_kar": ("3L", "3J", "3I"),
    # Nakit
    "ocf": ("4A", "4AA", "4"),
    "capex": ("4BA", "4CAI"),  # sabit sermaye yatırımları
    "amortisman": (),  # doğrudan kod yok; türetilir
}


def isy_mali_yillik(ticker: str, yillar: int = 4, financial_group: str = "XI_29") -> list[dict]:
    """İş Yatırım MaliTablo → standart yıllık sözlükler (yeni→eski). Hata/boşlukta []."""
    import urllib.request
    import urllib.parse

    kod = str(ticker).upper().replace(".IS", "").strip()
    now = datetime.now()
    # En son tamamlanmış yıl (Mart öncesi → önceki yıl; sonra cari yıl adayı da dene)
    y_son = now.year - 1 if now.month < 4 else now.year
    # Tam 4 dönem iste (API bazı eksik yearN parametrelerinde hata veriyor)
    periods = [(y, 12) for y in range(y_son, y_son - 4, -1)]

    def _call(fg: str, per: list[tuple[int, int]]):
        params = {"companyCode": kod, "exchange": "TRY", "financialGroup": fg}
        for i, (yy, pp) in enumerate(per, 1):
            params[f"year{i}"] = int(yy)
            params[f"period{i}"] = int(pp)
        url = (
            "https://www.isyatirim.com.tr/_layouts/15/IsYatirim.Website/Common/"
            "Data.aspx/MaliTablo?" + urllib.parse.urlencode(params)
        )
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (compatible; TEFAS-KAP/2.1)", "Accept": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=25) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))

    try:
        raw = _call(financial_group, periods)
    except Exception:
        if financial_group != "UFRS":
            return isy_mali_yillik(ticker, yillar=yillar, financial_group="UFRS")
        return []
    if not isinstance(raw, dict) or not raw.get("ok", True):
        # 2026/12 henüz yoksa bir yıl geri kaydır
        if periods[0][0] == now.year:
            periods = [(y, 12) for y in range(now.year - 1, now.year - 5, -1)]
            try:
                raw = _call(financial_group, periods)
            except Exception:
                raw = None
        if not isinstance(raw, dict) or not raw.get("ok", True):
            if financial_group != "UFRS":
                return isy_mali_yillik(ticker, yillar=yillar, financial_group="UFRS")
            return []
    rows = raw.get("value") or []
    if not rows:
        if financial_group != "UFRS":
            return isy_mali_yillik(ticker, yillar=yillar, financial_group="UFRS")
        return []

    def _num(x):
        if x is None or x == "":
            return None
        try:
            return float(str(x).replace(",", "").replace(" ", ""))
        except (TypeError, ValueError):
            return None

    # code → [val1, val2, ...] dönem sırasıyla
    by_code: dict[str, list] = {}
    for r in rows:
        code = str(r.get("itemCode") or "")
        vals = [_num(r.get(f"value{i}")) for i in range(1, len(periods) + 1)]
        by_code[code] = vals

    def _get(codes: tuple, idx: int):
        for c in codes:
            vs = by_code.get(c)
            if vs and idx < len(vs) and vs[idx] is not None:
                return vs[idx]
        return None

    out = []
    for i, (yy, pp) in enumerate(periods):
        d: dict = {"yil": yy, "donem": pp}
        for k, codes in _ISY_ESLE.items():
            d[k] = _get(codes, i)
        # FAVÖK proxy yoksa esas_kar kullanılır (analiz tarafında)
        if d.get("toplam_varlik") is None and d.get("hasilat") is None and d.get("ozkaynak") is None:
            continue
        out.append(_turet(d))
        if len(out) >= yillar:
            break
    return out


# ═══════════════════════════════════════════════════════════════════════════
# Birleşik erişim: KAP → İş Yatırım → Yahoo
# ═══════════════════════════════════════════════════════════════════════════
def temel_veri(ticker: str, yillar: int = 4, kaynak: str = "otomatik", bugun: date | None = None) -> dict:
    """{'kaynak','yillar': [std dict yeni→eski],'sirket','finansal','uyari':[...]}.
    kaynak: otomatik (KAP→İş Yatırım→Yahoo) | kap | isyatirim | yahoo."""
    t = str(ticker).upper().replace(".IS", "")
    bugun = bugun or date.today()
    e = sirket(t)
    uyari: list[str] = []
    finansal = bool(e and e.get("parser_family") in ("bddk", "insurance"))
    sonuc = {"ticker": t, "kaynak": None, "yillar": [], "sirket": e, "finansal": finansal, "uyari": uyari}
    if kaynak in ("otomatik", "kap"):
        if not kap_hazir():
            uyari.append("KAP katmanı hazır değil (kap-mcp ayrıştırıcıları/şirket listesi bulunamadı)." if kaynak == "kap" else
                         "KAP katmanı kurulu değil → İş Yatırım / Yahoo denenecek (kurulum: pip install kap-mcp --no-deps).")
        elif e is None:
            uyari.append(f"{t} KAP şirket listesinde yok → İş Yatırım / Yahoo denenecek.")
        elif finansal:
            uyari.append("Banka/sigorta/finansal kuruluş: standart IFRS tabloları farklıdır; F-skoru, Altman Z ve FCF/EV hesapları anlamlı değildir.")
        else:
            liste = []
            ilk = bugun.year - 1
            for y in range(ilk, ilk - yillar - 1, -1):
                d = mali_tablo(t, y, 4)
                if d:
                    s = standartlastir(d)
                    s.update({"yil": y, "donem": 4})
                    if s.get("toplam_varlik"):
                        liste.append(s)
                if len(liste) >= yillar:
                    break
            if liste:
                sonuc.update({"kaynak": "KAP", "yillar": liste})
                return sonuc
            uyari.append("KAP'tan finansal rapor alınamadı (ağ/endpoint) → İş Yatırım denenecek." if kaynak == "otomatik" else "KAP'tan finansal rapor alınamadı.")
    if kaynak in ("otomatik", "isyatirim"):
        y = isy_mali_yillik(t, yillar=yillar)
        if y:
            sonuc.update({"kaynak": "İş Yatırım", "yillar": y[:yillar]})
            uyari.append("İş Yatırım MaliTablo API (XI_29/UFRS). Dönemler yıllık (12).")
            return sonuc
        uyari.append("İş Yatırım'dan finansal tablo alınamadı." if kaynak == "isyatirim" else "İş Yatırım'dan da alınamadı → Yahoo denenecek.")
    if kaynak in ("otomatik", "yahoo"):
        y = yf_mali_yillik(t)
        if y:
            sonuc.update({"kaynak": "Yahoo Finance", "yillar": y[:yillar]})
            uyari.append("Yahoo Finance verisi: BIST bilançolarında eksik/yaklaşık olabilir, TMS 29 enflasyon düzeltmeleri farklı yansıyabilir.")
        else:
            uyari.append("Yahoo Finance'ten de finansal tablo alınamadı.")
    return sonuc


# ═══════════════════════════════════════════════════════════════════════════
# KAP bildirimleri (temettü, geri alım, sermaye artırımı, ortaklık)
# ═══════════════════════════════════════════════════════════════════════════
KONU_ANAHTAR = {
    "Geri alım": ("geri alim", "geri alım"),
    "Sermaye artırımı": ("sermaye art", "bedelli", "bedelsiz", "tahsisli"),
    "Temettü": ("kar payi", "kar payı", "temettu", "temettü"),
    "Ortaklık / pay alım-satım": ("ortaklik", "ortaklık", "pay alim", "pay alım", "pay satim", "pay satım", "birlesme", "birleşme", "devral"),
}


def bildirim_konulari(sinif: str = "ODA") -> list[dict]:
    try:
        d = _get(f"disclosure/subjects/{sinif}/IGS")
        return d if isinstance(d, list) else []
    except Exception:
        return []


def _norm(s: str) -> str:
    return (s or "").translate(str.maketrans({"İ": "i", "I": "i", "ı": "i", "Ş": "s", "ş": "s", "Ğ": "g", "ğ": "g", "Ü": "u", "ü": "u",
                                              "Ö": "o", "ö": "o", "Ç": "c", "ç": "c"})).lower()


def bildirimler(ticker: str, bas: str, bit: str, konu_gruplari: tuple[str, ...] = ("Geri alım", "Sermaye artırımı", "Temettü", "Ortaklık / pay alım-satım")) -> pd.DataFrame:
    """KAP özel durum bildirimlerini konuya göre süzer. → DataFrame(tarih, konu_grubu, konu, özet, link)."""
    e = sirket(ticker)
    if not e:
        return pd.DataFrame()
    konular = bildirim_konulari("ODA")
    secilen: dict = {}
    for k in konular:
        ad = _norm(str(k.get("subject") or k.get("name") or ""))
        for g in konu_gruplari:
            if any(_norm(a) in ad for a in KONU_ANAHTAR[g]):
                secilen[k.get("subjectOid") or k.get("oid")] = (g, k.get("subject") or k.get("name"))
    if not secilen:
        return pd.DataFrame()
    body = {"fromDate": bas, "toDate": bit, "memberType": "", "mkkMemberOidList": [e["oid"]], "inactiveMkkMemberOidList": [],
            "disclosureClass": "ODA", "subjectList": [o for o in secilen if o], "isLate": "", "mainSector": "", "sector": "",
            "subSector": "", "marketOid": "", "index": "", "bdkReview": "", "bdkMemberOidList": [], "year": "", "term": "",
            "ruleType": "", "period": "", "fromSrc": False, "srcCategory": "", "disclosureIndexList": []}
    try:
        data = _post("disclosure/members/byCriteria", body)
    except Exception:
        return pd.DataFrame()
    rows = []
    for it in data if isinstance(data, list) else []:
        sub = str(it.get("subject") or "")
        grup = next((g for g in konu_gruplari if any(_norm(a) in _norm(sub) for a in KONU_ANAHTAR[g])), "Diğer")
        metin = _norm(sub + " " + str(it.get("summary") or ""))
        if grup == "Sermaye artırımı":
            tur = "bedelsiz" if "bedelsiz" in metin else "bedelli" if "bedelli" in metin else "tahsisli" if "tahsisli" in metin else ""
        else:
            tur = ""
        rows.append({"hisse": str(ticker).upper(), "tarih": str(it.get("publishDate") or "")[:16], "konu_grubu": grup, "tür": tur,
                     "konu": sub, "özet": str(it.get("summary") or "")[:160],
                     "link": f"https://www.kap.org.tr/tr/Bildirim/{it.get('disclosureIndex')}" if it.get("disclosureIndex") else ""})
    df = pd.DataFrame(rows)
    return df.sort_values("tarih", ascending=False).reset_index(drop=True) if not df.empty else df


def durum() -> dict:
    return {"paket": str(paket_klasoru()) if paket_klasoru() else None, "parser": bool(parserlar()), "sirket_sayisi": len(master()),
            "log": dict(LOG), "cache_dosya": len(list(KLASOR.glob("*.json"))) if KLASOR.exists() else 0}
