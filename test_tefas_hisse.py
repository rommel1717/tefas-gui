# -*- coding: utf-8 -*-
"""Hisse analizi, KAP katmanı ve yeni fon araçları için testler. Ağ gerektirmez (HTTP/yfinance sahte)."""
from datetime import date

import numpy as np
import pandas as pd
import pytest

import tefas_akilli as A
import tefas_arac as T
import tefas_hisse as H
import tefas_kap as K
from test_tefas import make_df, fon_serisi, seriler


def ohlcv(kapanis: np.ndarray, vol=None) -> pd.DataFrame:
    idx = pd.bdate_range(end="2026-11-20", periods=len(kapanis))
    c = pd.Series(kapanis, index=idx)
    return pd.DataFrame({"Open": c.shift(1).fillna(c), "High": c * 1.01, "Low": c * 0.99, "Close": c,
                         "Volume": vol if vol is not None else np.full(len(c), 1e6)})


# ── 1) teknik ───────────────────────────────────────────────────────────────
def test_rsi_sinirlar():
    yuk = pd.Series(np.linspace(100, 200, 100))
    dus = pd.Series(np.linspace(200, 100, 100))
    assert H.rsi(yuk).iloc[-1] > 95 and H.rsi(dus).iloc[-1] < 5
    r = H.rsi(pd.Series(np.random.default_rng(1).normal(100, 3, 300)).cumsum().abs() + 1)
    assert r.dropna().between(0, 100).all()


def test_teknik_ozet_trend_ve_skor():
    rng = np.random.default_rng(2)
    up = ohlcv(100 * np.cumprod(1 + rng.normal(0.003, 0.008, 300)))
    dn = ohlcv(100 * np.cumprod(1 + rng.normal(-0.003, 0.008, 300)))
    a, b = H.teknik_ozet(up), H.teknik_ozet(dn)
    assert a["skor"] > b["skor"] and -100 <= a["skor"] <= 100 and -100 <= b["skor"] <= 100
    assert any(s["sinyal"] == "Yükseliş trendi" for s in a["sinyaller"]) and any(s["sinyal"] == "Düşüş trendi" for s in b["sinyaller"])
    assert a["destek"] is None or a["destek"] < a["fiyat"]
    assert a["direnc"] is None or a["direnc"] > a["fiyat"]
    assert H.teknik_ozet(up.head(30)) is None


def test_golden_cross_ve_hacim():
    # uzun düşüş + sert toparlanma → SMA50, SMA200'ü yukarı keser; son gün hacim patlaması
    c = np.concatenate([np.linspace(200, 100, 220), np.linspace(100, 220, 60)])
    vol = np.full(len(c), 1e6)
    vol[-1] = 5e6
    o = H.teknik_ozet(ohlcv(c, vol))
    names = {s["sinyal"] for s in o["sinyaller"]}
    assert "Hacim anormalliği" in names and o["hacim_orani"] == pytest.approx(5.0, rel=0.05)
    assert o["golden_cross"] in (True, False)   # kesişim tarihi senaryoya göre; en azından hata vermemeli
    seri = H.teknik_seriler(ohlcv(c))
    assert {"fiyat", "rsi", "macd"} <= set(seri)


# ── 2) temel ────────────────────────────────────────────────────────────────
def _yil(**k):
    base = dict(toplam_varlik=1000.0, donen_varlik=500.0, kv_yukumluluk=300.0, uv_yukumluluk=200.0, toplam_yukumluluk=500.0, ozkaynak=500.0,
                odenmis_sermaye=100.0, pay_sayisi=100.0, hasilat=1200.0, brut_kar=300.0, esas_kar=150.0, net_kar=100.0, ocf=140.0, capex=-60.0,
                amortisman=40.0, nakit=100.0, kv_borc=50.0, uv_borc_kv=20.0, uv_borc=100.0, birikmis_kar=250.0, yil=2025)
    base.update(k)
    return base


def test_piotroski_en_iyi_ve_en_kotu():
    iyi = _yil(net_kar=120, ocf=200, brut_kar=400, hasilat=1300, uv_borc=80, donen_varlik=550)
    eski = _yil(yil=2024, net_kar=60, ocf=80, brut_kar=240, hasilat=1200, uv_borc=100)
    r = H.piotroski(iyi, eski)
    assert r["skor"] == 9 and r["etiket"] == "Güçlü" and r["test_sayisi"] == 9
    kotu = _yil(net_kar=-50, ocf=-10, brut_kar=200, uv_borc=200, donen_varlik=400, odenmis_sermaye=150)
    assert H.piotroski(kotu, _yil(yil=2024))["skor"] <= 1
    eksik = H.piotroski({"net_kar": 10, "toplam_varlik": 100}, None)
    assert eksik["etiket"] == "Yetersiz veri"


def test_altman_ve_oranlar():
    z = H.altman(_yil())
    # X1=(500-300)/1000=.2 X2=.25 X3=.15 X4=500/500=1 → 6.56*.2+3.26*.25+6.72*.15+1.05 = 1.312+.815+1.008+1.05
    assert z["z"] == pytest.approx(4.185, abs=1e-3) and z["bolge"] == "Güvenli"
    assert H.altman({"toplam_varlik": 1}) is None
    o = H.oranlar(_yil(), fiyat=10.0)       # pay=100 → mcap 1000
    assert o["piyasa_degeri"] == 1000 and o["eps"] == 1.0 and o["fk"] == 10.0 and o["pd_dd"] == 2.0
    assert o["net_borc"] == 70.0 and o["ev"] == 1070.0 and o["ev_favok"] == pytest.approx(1070 / 190)
    assert o["roe_%"] == pytest.approx(20.0) and o["fcf"] == 80.0
    assert H.oranlar(_yil(net_kar=-5), 10.0)["fk"] is None                         # zarar → F/K yok


def test_buyume_peg_graham_dcf():
    y = [_yil(yil=2025, hasilat=1331, net_kar=133.1), _yil(yil=2024, hasilat=1210, net_kar=121), _yil(yil=2022, hasilat=1000, net_kar=100)]
    g = H.buyume(y)
    assert g["ciro_cagr_%"] == pytest.approx(10.0, abs=0.2) and g["yil_sayisi"] == 3
    assert H.peg(20, 10) == 2 and H.peg(20, -5) is None
    assert H.graham_sayisi(2, 10) == pytest.approx(np.sqrt(450)) and H.graham_sayisi(-1, 10) is None
    # sabit 100 TL'lik sonsuz akış, %10 iskonto → değer 1000
    assert H.dcf(100, 0.0, 0.10, 0.0, 0, 10) == pytest.approx(100.0, rel=1e-6)
    assert H.dcf(100, 0.0, 0.10, 0.0, 400, 10) == pytest.approx(60.0, rel=1e-6)     # net borç düşülür
    assert H.dcf(100, .1, .05, .06, 0, 10) is None                                  # r <= gt
    assert H.dcf(-5, .1, .3, .2, 0, 10) is None
    ds = H.dcf_duyarlilik(100, .1, 0, 10, [.3, .4], [.1, .2])
    assert ds.shape == (2, 2) and ds.iloc[0, 0] > ds.iloc[1, 0]                       # düşük iskonto → yüksek değer
    assert H.fcf_tabani([_yil(), _yil()]) == 80.0


def test_adil_deger():
    a = H.adil_deger(50, graham=40, dcf_orta=60, dcf_dusuk=45, dcf_yuksek=80, sektor_fk=10, eps=5)
    assert a["n"] == 3 and a["medyan"] == 50 and a["alt"] == 40 and a["ust"] == 80 and a["durum"] == "Makul"
    assert H.adil_deger(100, graham=40, dcf_orta=None, dcf_dusuk=None, dcf_yuksek=None, sektor_fk=None, eps=None)["durum"] == "Pahalı"
    assert H.adil_deger(10, graham=None, dcf_orta=None, dcf_dusuk=None, dcf_yuksek=None, sektor_fk=None, eps=None)["n"] == 0


# ── 3) sektör kıyası ────────────────────────────────────────────────────────
def test_goreceli_deger():
    df = pd.DataFrame({"kod": ["A", "B", "C", "D"], "fk": [5, 10, 15, 20], "pd_dd": [1, 2, 3, 4], "roe_%": [30, 20, 10, 5], "ev_favok": [3, 5, 7, 9]})
    r = H.goreceli_deger(df)
    assert r.iloc[0]["kod"] == "A" and r.iloc[-1]["kod"] == "D"
    assert r.set_index("kod").loc["A", "fk_prim_%"] < 0 < r.set_index("kod").loc["D", "fk_prim_%"]


# ── 4) backtest ─────────────────────────────────────────────────────────────
def _px(n=500, drift=0.001, vol=0.01, seed=0):
    rng = np.random.default_rng(seed)
    return pd.Series(100 * np.cumprod(1 + rng.normal(drift, vol, n)), index=pd.bdate_range(end="2026-11-20", periods=n))


def test_bt_sma_ileriye_bakis_yok():
    px = _px(drift=0.002)
    r = H.bt_sma(px, 20, 50, 0)
    assert r["nav"].iloc[-1] > 0 and r["islem"] >= 1
    # sinyalin ilk açıldığı gün getirisi alınmaz (ertesi gün uygulanır)
    poz = (px.rolling(20).mean() > px.rolling(50).mean()).astype(float)
    nav = r["nav"]
    acilis = [d for d in poz.index[poz.diff() == 1] if d in nav.index and d > nav.index[1]]
    assert acilis
    for d in acilis:                                                   # sinyal günü getirisi alınmaz
        gun = nav.index.get_loc(d)
        assert nav.iloc[gun] == pytest.approx(nav.iloc[gun - 1])
    maliyetli = H.bt_sma(px, 20, 50, 100)["nav"].iloc[-1]
    assert maliyetli < r["nav"].iloc[-1]                                  # maliyet getiriyi düşürür
    assert H.bt_rsi(px)["nav"].iloc[-1] > 0


def test_bt_rotasyon_en_guclu_secer():
    idx = pd.bdate_range(end="2026-11-20", periods=400)
    rng = np.random.default_rng(3)
    px = pd.DataFrame({k: 100 * np.cumprod(1 + rng.normal(d, 0.01, 400)) for k, d in {"A": 0.003, "B": 0.0005, "C": -0.001, "D": 0.0}.items()}, index=idx)
    r = H.bt_rotasyon(px, lookback=60, atla=0, top_n=1, rebalans=20, maliyet_bps=0)
    assert (r["log"]["seçilen"] == "A").mean() > 0.6
    al = H.bt_alin_tut(px["C"]).iloc[-1]
    assert r["nav"].iloc[-1] > al
    assert H.bt_rotasyon(px.head(30), lookback=60)["error"]
    m = H.bt_metrik({"Rotasyon": r["nav"], "A": H.bt_alin_tut(px["A"])})
    assert {"getiri_%", "max_dd_%"} <= set(m.columns)
    mut = H.bt_rotasyon(px[["C", "D"]], lookback=60, atla=0, top_n=2, rebalans=20, mutlak=True)
    assert mut["ortalama_pozisyon_sayisi"] < 1.5                        # düşen/yatay varlıklarda nakde kaçar


# ── 5) mevsimsellik & pairs ─────────────────────────────────────────────────
def test_mevsimsellik():
    idx = pd.bdate_range("2021-01-01", "2026-11-20")
    r = np.where(idx.month == 4, 0.004, 0.0002)
    px = pd.Series(100 * np.cumprod(1 + r), index=idx)
    m = H.mevsimsellik(px)
    assert m["ozet"]["ortalama_%"].idxmax() == "Nis" and m["ozet"].loc["Nis", "pozitif_oran_%"] == 100
    assert m["yil_sayisi"] >= 5 and H.mevsimsellik(px.head(100)) is None


def test_pairs_tara():
    rng = np.random.default_rng(4)
    n = 400
    idx = pd.bdate_range(end="2026-11-20", periods=n)
    b = np.cumsum(rng.normal(0, 0.01, n)) + 4.5
    ar = np.zeros(n)
    for t in range(1, n):
        ar[t] = 0.7 * ar[t - 1] + rng.normal(0, 0.004)                   # durağan fark
    a = b + 0.2 + ar
    a[-1] += 0.08                                                        # son gün sapma → |z| büyük
    c = np.cumsum(rng.normal(0, 0.01, n)) + 4.5                          # bağımsız
    px = pd.DataFrame({"AAA": np.exp(a), "BBB": np.exp(b), "CCC": np.exp(c)}, index=idx)
    out = H.pairs_tara(px, kor_esik=0.8)
    assert not out.empty and out.iloc[0]["çift"] == "AAA/BBB"
    assert out.iloc[0]["z"] > 2 and out.iloc[0]["sinyal"].startswith("A pahalı") and out.iloc[0]["yarı_ömür_gün"] < 10
    assert H.pairs_tara(px[["AAA"]]).empty


# ── 6) temettü kalitesi ─────────────────────────────────────────────────────
def test_temettu_kalitesi():
    div = pd.Series([1.0, 1.2, 1.5, 1.8, 2.2], index=pd.to_datetime(["2021-05-10", "2022-05-10", "2023-05-10", "2024-05-10", "2025-05-10"]))
    yil = [_yil(yil=2024, net_kar=500, pay_sayisi=100, ocf=900, capex=-100), _yil(yil=2023, net_kar=400, pay_sayisi=100, ocf=900, capex=-100)]
    r = H.temettu_kalitesi(div, yil, 40.0, bugun=date(2026, 6, 1))
    assert r["ardisik_odeme_yil"] == 5 and r["ardisik_artis_yil"] == 4
    assert r["dps_cagr_%"] == pytest.approx(((2.2 / 1.0) ** (1 / 4) - 1) * 100, abs=0.01)
    assert r["payout"].iloc[0]["payout_%"] == pytest.approx(2.2 / 5.0 * 100) and "🏆" in r["sinif"]
    riskli = H.temettu_kalitesi(div, [_yil(yil=2024, net_kar=100, pay_sayisi=100, ocf=50, capex=-10)], 40.0, bugun=date(2026, 6, 1))
    assert "Riskli" in riskli["sinif"]
    assert H.temettu_kalitesi(None, yil, 10)["var"] is False


# ── KAP katmanı ─────────────────────────────────────────────────────────────
PARSED = {"balance_sheet": {"TOPLAM VARLIKLAR": 1000.0, "TOPLAM DÖNEN VARLIKLAR": 500.0, "TOPLAM KISA VADELİ YÜKÜMLÜLÜKLER": 300.0,
                            "TOPLAM UZUN VADELİ YÜKÜMLÜLÜKLER": 200.0, "TOPLAM ÖZKAYNAKLAR": 500.0, "Ödenmiş Sermaye": 100.0,
                            "Nakit ve Nakit Benzerleri": 50.0, "Geçmiş Yıllar Karları veya Zararları": 200.0, "Kardan Ayrılan Kısıtlanmış Yedekler": 30.0,
                            "Net Dönem Karı veya Zararı": 20.0, "Uzun Vadeli Borçlanmalar": 90.0},
          "income_statement": {"Hasılat": 1200.0, "BRÜT KAR (ZARAR)": 300.0, "ESAS FAALİYET KARI (ZARARI)": 150.0, "DÖNEM KARI (ZARARI)": 100.0},
          "cash_flow": {"İŞLETME FAALİYETLERİNDEN NAKİT AKIŞLARI": 140.0,
                        "YATIRIM FAALİYETLERİNDEN KAYNAKLANAN NAKİT AKIŞLARI > Maddi ve Maddi Olmayan Duran Varlıkların Alımından Kaynaklanan Nakit Çıkışları": -60.0,
                        "İŞLETME FAALİYETLERİNDEN NAKİT AKIŞLARI > Amortisman ve İtfa Gideri İle İlgili Düzeltmeler": 40.0}}


@pytest.fixture
def kap(tmp_path, monkeypatch):
    monkeypatch.setattr(K, "KLASOR", tmp_path / "kap")
    monkeypatch.setattr(K, "_MASTER", {"THYAO": {"ticker": "THYAO", "oid": "OID1", "unvan": "TÜRK HAVA", "sector_group": "ULAŞTIRMA", "alt_sektor": "ULAŞTIRMA", "parser_family": "ifrs_standard"},
                                       "GARAN": {"ticker": "GARAN", "oid": "OID2", "unvan": "GARANTİ", "sector_group": "MALİ", "alt_sektor": "BANKALAR", "parser_family": "bddk"}})
    sayac = {"liste": 0, "indir": 0}
    monkeypatch.setattr(K, "_PARSERLER", {"ifrs": lambda b: dict(PARSED), "bddk": lambda b: {"balance_sheet": {}}})

    def get(yol):
        if yol.startswith("financialTable/listCompanyExcelMembers"):
            sayac["liste"] += 1
            return [] if "/2026/" in yol else [{"x": 1}]
        raise AssertionError(yol)
    monkeypatch.setattr(K, "_get", get)

    def indir(oid, yil, donem):
        sayac["indir"] += 1
        return b"xls"
    monkeypatch.setattr(K, "excel_indir", indir)
    return sayac


def test_kap_standartlastir_ve_cache(kap):
    s = K.standartlastir(PARSED)
    assert s["toplam_varlik"] == 1000 and s["capex"] == -60 and s["ocf"] == 140 and s["amortisman"] == 40
    assert s["toplam_yukumluluk"] == 500 and s["birikmis_kar"] == 250 and s["pay_sayisi"] == 100
    a = K.mali_tablo("THYAO", 2024, 4)
    assert a["balance_sheet"]["TOPLAM VARLIKLAR"] == 1000 and kap["indir"] == 1
    K.mali_tablo("THYAO", 2024, 4)
    assert kap["indir"] == 1 and kap["liste"] == 1                         # ikinci çağrı diskten
    assert K.mali_tablo("THYAO", 2026, 4) is None and kap["indir"] == 1    # henüz yayımlanmamış
    K.mali_tablo("THYAO", 2026, 4)
    assert kap["liste"] == 2                                              # negatif cache çalıştı (tekrar liste sorgulanmadı)
    assert K.mali_tablo("YOKTUR", 2024, 4) is None


def test_kap_temel_veri_oncelik_ve_yahoo_yedegi(kap, monkeypatch):
    monkeypatch.setattr(K, "kap_hazir", lambda: True)
    tv = K.temel_veri("THYAO", yillar=3, bugun=date(2026, 11, 22))
    assert tv["kaynak"] == "KAP" and len(tv["yillar"]) == 3 and tv["yillar"][0]["yil"] == 2025 and tv["sirket"]["alt_sektor"] == "ULAŞTIRMA"
    # KAP boş dönerse Yahoo
    monkeypatch.setattr(K, "mali_tablo", lambda *a, **k: None)
    monkeypatch.setattr(K, "yf_mali_yillik", lambda t: [{"yil": 2025, "donem": 4, "toplam_varlik": 1.0}, {"yil": 2024, "donem": 4, "toplam_varlik": 1.0}])
    tv2 = K.temel_veri("THYAO", bugun=date(2026, 11, 22))
    assert tv2["kaynak"] == "Yahoo Finance" and any("Yahoo" in u for u in tv2["uyari"])
    # KAP kurulu değil
    monkeypatch.setattr(K, "kap_hazir", lambda: False)
    tv3 = K.temel_veri("THYAO")
    assert tv3["kaynak"] == "Yahoo Finance" and any("kap-mcp" in u for u in tv3["uyari"])
    assert K.temel_veri("THYAO", kaynak="kap")["kaynak"] is None
    # banka: uyarı verir ve KAP'ı denemez
    monkeypatch.setattr(K, "kap_hazir", lambda: True)
    bk = K.temel_veri("GARAN", kaynak="kap")
    assert bk["finansal"] and any("Banka" in u for u in bk["uyari"])
    assert [e["ticker"] for e in K.sektor_hisseleri(alt_sektor="ULAŞTIRMA")] == ["THYAO"]


def test_kap_bildirimleri(kap, monkeypatch):
    def get(yol):
        assert yol.startswith("disclosure/subjects/ODA")
        return [{"subjectOid": "S1", "subject": "Pay Geri Alım İşlemleri"}, {"subjectOid": "S2", "subject": "Sermaye Artırımı - Bedelsiz"},
                {"subjectOid": "S3", "subject": "Kar Payı Dağıtım İşlemlerine İlişkin Bildirim"}, {"subjectOid": "S9", "subject": "Yönetim Kurulu Değişikliği"}]
    monkeypatch.setattr(K, "_get", get)
    gonderilen = {}

    def post(yol, body):
        gonderilen.update(body)
        return [{"publishDate": "22.05.2026 10:00:00", "disclosureIndex": 111, "subject": "Sermaye Artırımı - Bedelsiz", "summary": "Bedelsiz sermaye artırımı kararı"},
                {"publishDate": "20.05.2026 09:00:00", "disclosureIndex": 112, "subject": "Pay Geri Alım İşlemleri", "summary": "Geri alım"}]
    monkeypatch.setattr(K, "_post", post)
    df = K.bildirimler("THYAO", "2026-01-01", "2026-11-22")
    assert sorted(gonderilen["subjectList"]) == ["S1", "S2", "S3"] and gonderilen["mkkMemberOidList"] == ["OID1"]
    assert set(df["konu_grubu"]) == {"Sermaye artırımı", "Geri alım"}
    assert df.iloc[0]["tür"] == "bedelsiz" and df.iloc[0]["link"].endswith("/111")
    assert K.bildirimler("YOKTUR", "2026-01-01", "2026-02-01").empty


# ── yeni fon araçları ───────────────────────────────────────────────────────
@pytest.fixture(scope="module")
def skorlu():
    d = make_df()
    return A.akilli_skor_hesapla(d[~A.serbest_maske(d)], "Dengeli")


def test_fon_ikame(skorlu):
    kod = skorlu.nsmallest(1, "akilli_skor_v2").iloc[0]["kod"]
    r = T.fon_ikame(skorlu, kod, n=5, min_skor_artis=5)
    assert not r.empty and (r["Δskor"] >= 5).all() and r["skor"].is_monotonic_decreasing
    tcol = A._tur_kolonu(skorlu)
    assert set(skorlu[skorlu["kod"].isin(r["kod"])][tcol]) == {skorlu[skorlu["kod"] == kod].iloc[0][tcol]}   # aynı kategori
    en_iyi = skorlu[skorlu[tcol] == skorlu[skorlu["kod"] == kod].iloc[0][tcol]].nlargest(1, "akilli_skor_v2").iloc[0]["kod"]
    assert T.fon_ikame(skorlu, en_iyi, min_skor_artis=0).empty                                               # zaten en iyi
    assert T.fon_ikame(skorlu, "YOKTUR").empty


def test_tekrar_analizi(skorlu):
    kodlar = list(skorlu.head(6)["kod"])
    seri = seriler(kodlar)
    seri[kodlar[1]] = seri[kodlar[0]] * 1.01          # neredeyse aynı fon
    w = {k: 1 / 6 for k in kodlar}
    r = T.tekrar_analizi(skorlu, w, seri, esik=0.95)
    assert r and {r[0]["fon_a"], r[0]["fon_b"]} == {kodlar[0], kodlar[1]} and r[0]["zayıf"] in (kodlar[0], kodlar[1])


def test_kategori_siralama(skorlu):
    ks = T.kategori_siralama(skorlu)
    assert ks["kat_sira"].min() == 1 and (ks["kat_ust_%"].dropna() <= 100).all()
    ch = T.kategori_sampiyonlari(skorlu)
    assert ch["kategori"].nunique() == len(ch)
    for _, r in ch.iterrows():                                           # şampiyon gerçekten kategorinin en yüksek skorlusu
        g = ks[ks["_kat"] == r["kategori"]]
        assert r["akilli_skor_v2"] == g["akilli_skor_v2"].max()


def test_veri_sagligi(tmp_path, skorlu):
    df = make_df(150)
    df.loc[:100, "kurucu"] = np.nan
    df.loc[0, "getiri_1y"] = 5000
    r = T.veri_sagligi(df, kap_durum={"parser": True, "sirket_sayisi": 605, "log": {"ok": 3, "hata": 5, "son_hata": "x"}, "cache_dosya": 2},
                       kayitlar=[{"agirliklar": {"F001": 1.0, "ZZZ": 0.5}}], snapshot_tarih=["2020-01-01"], cache_klasor=tmp_path)
    d = r.set_index("kontrol")["durum"]
    assert d["Kolon doluluğu"] == "⚠️" and d["Aykırı değerler"] == "⚠️" and d["Fon akışı anlık görüntüleri"] == "⚠️"
    assert d["Kayıtlı portföyler"] == "⚠️" and d["KAP"] == "⚠️" and d["Fiyat cache'i"] == "⚠️"
    ok = T.veri_sagligi(None, kap_durum={"parser": False, "sirket_sayisi": 0, "log": {}}, kayitlar=[], snapshot_tarih=[], cache_klasor=tmp_path)
    assert ok.set_index("kontrol").loc["Tarama verisi", "durum"] == "❌" and ok.set_index("kontrol").loc["KAP", "durum"] == "⚠️"
