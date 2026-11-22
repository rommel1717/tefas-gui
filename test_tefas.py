# -*- coding: utf-8 -*-
"""Otomatik testler: python -m pytest -q test_tefas.py   (gerçek API/ağ gerekmez; sentetik veri kullanır)"""
import re
import zlib
from datetime import date

import numpy as np
import pandas as pd
import pytest

import tefas_akilli as A
import tefas_arac as T
import tefas_cache as C


# ── sentetik veri ───────────────────────────────────────────────────────────
def make_df(n=200, seed=1):
    rng = np.random.default_rng(seed)
    return pd.DataFrame({
        "kod": [f"F{i:03d}" for i in range(n)],
        "ad": [f"Fon {i}" + (" Serbest Fon" if i % 17 == 0 else "") for i in range(n)],
        "kategori": rng.choice(["Hisse", "Borclanma", "Altin", "Para Piyasasi", "Karma"], n),
        "kurucu": rng.choice(["AK PORTFOY", "IS PORTFOY", "QNB PORTFOY", "TEK FON KURUCU"], n),
        "getiri_1a": rng.normal(3, 3, n), "getiri_3a": rng.normal(10, 8, n), "getiri_6a": rng.normal(20, 10, n),
        "getiri_1y": rng.normal(50, 25, n), "getiri_3y": rng.normal(150, 60, n), "sharpe": rng.normal(1, .8, n),
        "sortino": rng.normal(1.5, 1, n), "max_drawdown": -rng.uniform(1, 40, n), "volatilite": rng.uniform(2, 40, n),
        "kazanma_orani": rng.uniform(45, 75, n), "en_kotu_gun": -rng.uniform(.5, 9, n), "likidite_skor": rng.uniform(0, 100, n),
        "risk_skor": rng.uniform(0, 60, n), "reel_1y": rng.normal(8, 20, n), "vs_mevduat": rng.normal(3, 10, n),
        "bist_korelasyon": rng.uniform(-.2, .95, n), "calmar": rng.normal(1.5, 1, n),
        "valor_geri_alis": rng.choice([0, 1, 2, 3, 5], n), "giris_kom": rng.uniform(0, 1, n), "cikis_kom": rng.uniform(0, 1, n),
        "buyukluk": rng.uniform(1e7, 1e9, n), "yatirimci": rng.integers(100, 50000, n).astype(float), "fiyat": rng.uniform(1, 50, n),
    })


def fon_serisi(kod, periyod=13, kisa=False):
    h = zlib.crc32(kod.encode())
    rng = np.random.default_rng(h)
    n = int(periyod * 21)
    if kisa:
        n = min(n, 50)
    idx = pd.bdate_range(end="2026-11-20", periods=n)
    cl = int(kod[1:]) % 4
    f = np.random.default_rng(100 + cl).normal(0.0012, 0.01, len(idx) + 500)[-n:]
    r = 0.6 * f + rng.normal(0.0006, 0.006, n)
    return pd.Series(100 * np.cumprod(1 + r), index=idx)


def seriler(kodlar, periyod=13):
    return {k: fon_serisi(k, periyod, kisa=(zlib.crc32(k.encode()) % 11 == 0)) for k in kodlar}


class FakeSt:
    class SS(dict):
        pass

    class Bar:
        def progress(self, *a, **k): return self
        def empty(self): pass

    def __init__(self):
        self.session_state = self.SS()

    def progress(self, *a, **k):
        return self.Bar()


@pytest.fixture
def tmp_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "KLASOR", tmp_path / "cache")
    return tmp_path


@pytest.fixture(scope="module")
def havuz():
    sk = A.akilli_skor_hesapla(make_df()[lambda d: ~A.serbest_maske(d)], "Dengeli")
    return sk, A.havuz_sec(sk)


# ── cache ───────────────────────────────────────────────────────────────────
def test_cache_roundtrip_ttl_ve_periyod(tmp_cache):
    s = fon_serisi("F001", 6)
    assert C.yaz("fon_F001", s, 6)
    assert len(C.oku("fon_F001", 6)) == len(s)
    assert C.oku("fon_F001", 12) is None                      # daha uzun periyod → cache yetersiz
    p = C._yol("fon_F001")
    p.write_text(re.sub(r"ts=\d+", "ts=1", p.read_text(encoding="utf-8")), encoding="utf-8")  # çok eski zaman damgası
    assert C.oku("fon_F001", 6, ttl_saat=1) is None           # TTL doldu
    assert C.oku("fon_F001", 6, ttl_saat=1, bayat_ok=True) is not None
    n, mb = C.boyut()
    assert n == 1 and mb > 0
    assert C.temizle() == 1


def test_serileri_getir_diskten_ve_api_cokunce(tmp_cache):
    sayac = {"n": 0}

    class Api:
        def fiyat(self, k, periyod=1):
            sayac["n"] += 1
            s = fon_serisi(k, periyod)
            return pd.DataFrame({"tarih": s.index, "fiyat": s.values})

    class An:
        rf, api = 0.4, Api()

    st = FakeSt()
    assert len(A.serileri_getir(st, lambda: An(), ["F001", "F002"], periyod=6)) == 2 and sayac["n"] == 2
    st.session_state.clear()
    A.serileri_getir(st, lambda: An(), ["F001", "F002"], periyod=6)
    assert sayac["n"] == 2                                     # ikinci oturum diskten

    class Bad:
        def fiyat(self, *a, **k): raise RuntimeError("down")

    class AnB:
        rf, api = 0.4, Bad()

    st.session_state.clear()
    for p in C.KLASOR.glob("*.csv"):
        p.write_text(re.sub(r"ts=\d+", "ts=1", p.read_text(encoding="utf-8")), encoding="utf-8")
    assert len(A.serileri_getir(st, lambda: AnB(), ["F001"], periyod=6)) == 1   # bayat fallback


# ── akıllı portföy ──────────────────────────────────────────────────────────
def test_serbest_maske_turkce():
    d = pd.DataFrame({"ad": ["A SERBEST FON", "B Hisse", "C Serbest (Döviz)"], "kategori": ["x", "Hisse", "y"]})
    assert A.serbest_maske(d).tolist() == [True, False, True]


def test_skor_aralik_ve_risk_seviyesi(havuz):
    sk, _ = havuz
    assert sk["akilli_skor_v2"].between(0, 100).all()
    assert set(sk["risk_seviye"].dropna()) <= {"Düşük", "Orta", "Yüksek"}


@pytest.mark.parametrize("yontem", list(A.AGIRLIK_YONTEMLERI))
def test_portfoy_agirliklari(havuz, yontem):
    _, h = havuz
    seri = seriler(h.head(30)["kod"].tolist())
    pt = A.portfoy_olustur(h, n_fon=10, max_w=.2, yontem=yontem, seri=seri, max_korr=.9, aday_n=30)
    w = pt["secili"]["agirlik_%"]
    assert abs(w.sum() - 100) < .1 and w.max() <= 20.5 and len(w) == 10
    assert pt["gercek"] is not None


def test_20_tavsiye_benzersiz(havuz):
    sk, h = havuz
    pt = A.portfoy_olustur(h)
    tv = A.tavsiyeler_olustur(sk, h, pt)
    assert len(tv) == 20 and len({t["kod"] for t in tv}) == 20
    assert all("risk_notlari" in t for t in tv)


def test_backtest_hedef_denge_kayit(havuz, tmp_path, monkeypatch):
    sk, h = havuz
    seri = seriler(h.head(30)["kod"].tolist(), 25)
    pt = A.portfoy_olustur(h, n_fon=8, seri=seri)
    bt = A.backtest_hesapla(seri, pt["weights"], ay=12, bist=False, cfg={"mevduat_yillik": 45, "tufe_yillik": 33})
    assert {"Portföy", "Mevduat", "TÜFE"} <= set(bt["metrik"].index)
    sc = {r.kod: r.akilli_skor_v2 for r in h.head(30).itertuples()}
    hb = A.hedef_bazli_ara(seri, sc, hedef_getiri=30, max_dd=15, max_vol=None, n_fon=8, max_w=.25)
    assert hb["uygun"] and abs(sum(hb["en_iyi"]["agirlik"].values()) - 1) < 1e-6
    imk = A.hedef_bazli_ara(seri, sc, hedef_getiri=900, max_dd=0.5, max_vol=None, n_fon=8, max_w=.25)
    assert imk["uygun"] is False
    poz = {"F001": {"adet": 1000, "maliyet": 90, "tur": "FON"}, "THYAO": {"adet": 5, "maliyet": 1, "tur": "HISSE"}}
    fy = {k: float(v.iloc[-1]) for k, v in seri.items()}
    pl = A.yeniden_dengele(poz, pt["weights"], fy, ek_nakit=10000)
    assert "THYAO" in pl["atlanan"] and pl["devir_%"] > 0
    monkeypatch.setattr(A, "DEPO", tmp_path / "k.json")
    rec = A.kayit_olustur("t", pt, "Dengeli", fy, sc, {})
    assert A.kayit_yaz([rec]) and A.kayit_yukle()[0]["id"] == rec["id"]


# ── risk simülasyonu ────────────────────────────────────────────────────────
def _rets(n=8, ay=13):
    px, _ = A.ortak_pencere(seriler([f"F{i:03d}" for i in range(1, n + 1) if i % 11 != 0], ay), 12, 60)
    return px.pct_change().dropna()


def test_monte_carlo_sirali_ve_beklenen_getiri():
    r = _rets()
    w = np.ones(r.shape[1])
    mc = T.monte_carlo(r, w, n=2000, beklenen_yillik=40.0)
    y = mc["yuzdelik"]
    assert y[5] < y[25] < y[50] < y[75] < y[95]
    assert 30 < mc["ort_%"] < 52                               # ortalama hedefe yakın
    assert mc["var95_%"] == pytest.approx(-y[5], abs=1e-6)
    assert mc["fan"].shape[1] == 5
    assert T.monte_carlo(r.iloc[:10], w)["error"]


def test_tarihsel_stres_ve_faktor():
    r = _rets()
    pr = pd.Series(r.to_numpy() @ (np.ones(r.shape[1]) / r.shape[1]), index=r.index)
    st = T.tarihsel_stres(pr)
    assert len(st) == 5 and st.iloc[0]["en_kötü_%"] < 0 and st.iloc[-1]["en_kötü_%"] <= 0
    rng = np.random.default_rng(3)
    b = pd.Series(rng.normal(0, .01, 300), index=pd.bdate_range(end="2026-11-20", periods=300))
    y = 0.8 * b + rng.normal(0, .002, 300)
    fm = T.faktor_maruziyet(y, pd.DataFrame({"BIST100": b}))
    assert fm["beta"]["BIST100"] == pytest.approx(0.8, abs=0.1) and fm["r2"] > 0.8
    assert T.stres_senaryo({"BIST100": 0.8, "USD/TRY": -0.1}, {"BIST100": -20, "USD/TRY": 10}) == pytest.approx(-17.0)
    yk = T.yakalama(y, b)
    assert 60 < yk["yukari_yakalama_%"] < 100 and yk["beta"] == pytest.approx(0.8, abs=0.1)
    assert not T.rejim_tablosu(y, b).empty


def test_birlesik_dagilim():
    v = {"A": {"hisse": 90, "nakit": 10}, "B": {"hisse": 88, "nakit": 12}, "C": {"tahvil": 80, "altin": 20}}
    r = T.birlesik_dagilim(v, {"A": .4, "B": .4, "C": .2})
    assert r["dagilim"].idxmax() == "hisse" and r["benzer_ciftler"][0][:2] == ("A", "B")
    assert r["etkin_sinif"] > 1

    class Api:
        def dagilimlar(self): return pd.DataFrame({"kod": ["A", "B"], "x": [1, 2]})
        def dagilim_ozet(self, row): return {"hisse": 80.0, "x": "metin", "nakit": 0}
    class An: api = Api()
    assert T.dagilim_vektorleri(An(), ["A", "ZZZ"]) == {"A": {"hisse": 80.0}}


# ── kurucu / akış / vergi ───────────────────────────────────────────────────
def test_kurucu_karnesi():
    k = T.kurucu_karnesi(make_df(), min_fon=3)
    assert "TEK FON KURUCU" in set(k["kurucu"]) and k["skor_medyan"].is_monotonic_decreasing
    assert T.kurucu_karnesi(make_df().head(5), min_fon=10).empty


def test_akis_analizi(tmp_path):
    yol = tmp_path / "snap.csv"
    d0 = make_df(50)
    d1 = d0.copy()
    d1.loc[0, ["buyukluk", "yatirimci"]] = [d0.loc[0, "buyukluk"] * 1.6, d0.loc[0, "yatirimci"] * 1.3]
    d1.loc[1, "buyukluk"] = d0.loc[1, "buyukluk"] * 0.7
    assert T.snapshot_kaydet(d0, yol, "2026-10-01")
    assert T.akis_analizi(yol).empty                          # tek görüntü → analiz yok
    assert T.snapshot_kaydet(d1, yol, "2026-11-01")
    assert T.snapshot_kaydet(d1, yol, "2026-11-01")           # aynı gün tekrar → çoğalmaz
    assert T.snapshot_tarihleri(yol) == ["2026-10-01", "2026-11-01"]
    a = T.akis_analizi(yol).set_index("kod")
    assert a.loc["F000", "sinyal"] == "🔥 Kalabalık giriş" and a.loc["F001", "sinyal"] == "🚪 Çıkış başladı"


def test_vergi():
    assert T.net_getiri(100, 17.5) == pytest.approx(82.5)
    assert T.net_getiri(-10, 17.5) == -10                      # zararda stopaj yok
    assert T.esdeger_brut(82.5, 17.5) == pytest.approx(100)
    d = pd.DataFrame({"kod": ["H", "B", "S"], "ad": ["X Hisse Senedi Fonu", "Y Borçlanma", "Z Hisse Serbest Fon"],
                      "kategori": ["Hisse", "Borc", "Serbest"], "getiri_1y": [60.0, 70.0, 65.0]})
    t = T.vergi_tablosu(d, T.VERGI_SINIFLARI).set_index("kod")
    assert t.loc["H", "stopaj_%"] == 0 and t.loc["B", "stopaj_%"] == 17.5 and t.loc["S", "stopaj_%"] == 17.5
    assert t.loc["H", "net_%"] == 60 and t.index[0] == "H"    # vergi sonrası hisse yoğun fon öne geçti
    t2 = T.vergi_tablosu(d, T.VERGI_SINIFLARI, override={"B": "Hisse senedi yoğun (TEFAS'ta işlem gören)"})
    assert t2.set_index("kod").loc["B", "stopaj_%"] == 0


# ── hisse araçları ──────────────────────────────────────────────────────────
def test_hisse_metrik_skor_karma():
    rng = np.random.default_rng(5)
    idx = pd.bdate_range(end="2026-11-20", periods=300)
    bench = pd.Series(100 * np.cumprod(1 + rng.normal(0.0008, 0.012, 300)), index=idx)
    rows = []
    for i, k in enumerate(["AAA", "BBB", "CCC", "DDD", "EEE", "FFF"]):
        px = pd.Series(100 * np.cumprod(1 + rng.normal(0.0004 * i, 0.015, 300)), index=idx)
        m = T.hisse_metrikleri(px, bench)
        assert m["getiri_12a"] == pytest.approx((px.iloc[-1] / px.iloc[-253] - 1) * 100) and "rs_3a" in m
        rows.append({"kod": k, **m, "fk": 5 + i * 3, "pd_dd": 1 + i * .3, "roe": 30 - i * 4, "temettu_verimi": 5 - i * .5, "buyume": i})
    # fiyat tabanlı rastgele metrikleri çıkar → yalnızca temel veriler belirleyici olsun
    df = T.hisse_skorla(pd.DataFrame(rows).drop(columns=["vol", "max_dd", "getiri_12a", "sharpe"]), "Değer")
    assert df.sort_values("hisse_skor").iloc[-1]["kod"] == "AAA"      # en ucuz/yüksek ROE → değer profilinde en üstte
    assert {"f_Değer", "f_Momentum", "f_Kalite", "f_Düşük oynaklık", "f_Temettü"} <= set(df.columns)
    assert T.hisse_metrikleri(pd.Series([1.0] * 10)) == {}
    fs = seriler(["F001", "F002", "F003", "F004"])
    hs = {"AAA": pd.Series(100 * np.cumprod(1 + rng.normal(0.001, 0.02, 300)), index=idx),
          "BBB": pd.Series(100 * np.cumprod(1 + rng.normal(0.001, 0.02, 300)), index=idx)}
    iz = T.karma_izgara({k: v for k, v in fs.items()}, {k: 1 for k in fs}, hs, {"AAA": 1, "BBB": 1}, ay=12)
    assert list(iz["hisse_payı_%"])[:2] == [0, 10] and (iz["en_iyi_sharpe"] == "★").sum() == 1


def test_temettu_projeksiyon():
    bugun = date(2026, 11, 22)
    d = pd.Series([1.0, 2.0, 0.5], index=pd.to_datetime(["2026-03-20", "2026-09-10", "2025-03-15"]))   # sonuncusu 12 aydan eski
    r = T.temettu_projeksiyon({"THYAO": {"adet": 100, "tur": "HISSE"}, "F001": {"adet": 5, "tur": "FON"}}, {"THYAO": d}, {"THYAO": 300.0}, bugun)
    assert r["toplam"] == pytest.approx(300.0)                 # (1+2) × 100
    assert r["aylik"][3] == pytest.approx(100.0) and r["aylik"][9] == pytest.approx(200.0)
    assert r["df"].iloc[0]["verim_%"] == pytest.approx(1.0)
    assert list(r["takvim"]["tahmini_tarih"]) == [date(2027, 3, 20), date(2027, 9, 10)]


def test_haber_duyarlilik():
    assert T.baslik_duyarlilik("Şirket rekor kâr açıkladı, temettü dağıtacak") > 0
    assert T.baslik_duyarlilik("Şirkete soruşturma ve dava, zarar büyüdü") < 0
    assert T.baslik_duyarlilik("Genel kurul toplantısı yapıldı") == 0
    o = T.haber_ozeti(["Rekor kar", "Dava açıldı", "Zarar", "Zarar ve iflas"])
    assert o["etiket"] == "Olumsuz" and o["n"] == 4 and T.haber_ozeti([])["n"] == 0


def test_isi_haritalari():
    k = T.kategori_isi(make_df())
    assert {"kategori", "fon", "getiri_3a"} <= set(k.columns)
    t = T.getiri_tablosu({"X": pd.Series(np.linspace(100, 200, 300))})
    assert t.loc["X", "12A"] == pytest.approx((200 / (100 + 100 * (300 - 1 - 252) / 299) - 1) * 100, rel=1e-6)


# ── uyarılar ────────────────────────────────────────────────────────────────
def test_uyari_uret(havuz):
    sk, h = havuz
    kodlar = h.head(8)["kod"].tolist()
    seri = seriler(kodlar, 6)
    w = {k: 1 / 8 for k in kodlar}
    w[kodlar[0]], w[kodlar[1]] = 0.5, 0.0625                    # yoğunlaşma
    fy0 = {k: float(seri[k].iloc[len(seri[k]) // 3]) for k in kodlar}
    kyt = {"ad": "T", "tarih": str(seri[kodlar[0]].index[len(seri[kodlar[0]]) // 3].date()), "agirliklar": w,
           "baslangic_fiyat": fy0, "skorlar": {k: 99.0 for k in kodlar}}   # eski skorlar çok yüksek → skor düşüşü uyarısı
    u = T.uyari_uret([kyt], seri, sk, h, cfg={"mevduat_yillik": 300})
    turler = {x["tür"] for x in u}
    assert {"yoğunlaşma", "skor", "mevduat"} <= turler
    assert T.uyari_uret([], seri) == []


# ── profiller ───────────────────────────────────────────────────────────────
def test_profiller_cok_ve_tutarli():
    assert len(A.PROFILLER) >= 14
    for ad, p in A.PROFILLER.items():
        assert abs(sum(v[0] for v in p["w"].values()) - 1.0) < 0.011 or ad == A.OZEL_ADI, ad     # ağırlıklar ~1
        assert set(p["w"]) <= set(A.OZEL_METRIKLER) and p["oneri"]["yontem"] in A.AGIRLIK_YONTEMLERI
        assert p["oneri"]["max_w"] * p["oneri"]["n_fon"] >= 100, ad                              # tek fon sınırı n ile çelişmesin
    for eski in ("Muhafazakâr", "Dengeli", "Agresif"):
        assert eski in A.PROFILLER


def test_profiller_farkli_sonuc_verir():
    d = make_df()[lambda x: ~A.serbest_maske(x)]
    tops = {}
    for ad in A.PROFILLER:
        sk = A.akilli_skor_hesapla(d, ad)
        assert sk["akilli_skor_v2"].between(0, 100).all()
        tops[ad] = tuple(A.havuz_sec(sk, min_likidite=0, max_risk_skor=None).head(5)["kod"])
    assert len(set(tops.values())) >= 10                                                        # profiller gerçekten farklı fon seçiyor
    # yönelim kontrolü: momentum profili 6 aylık getiride, sermaye koruma düşük oynaklıkta daha iyi
    mom = A.akilli_skor_hesapla(d, "Çok Agresif (Momentum)").nlargest(10, "akilli_skor_v2")
    kor = A.akilli_skor_hesapla(d, "Sermaye Koruma").nlargest(10, "akilli_skor_v2")
    assert mom["getiri_6a"].mean() > kor["getiri_6a"].mean() and kor["volatilite"].mean() < mom["volatilite"].mean()
    bist = A.akilli_skor_hesapla(d, "BIST'ten Bağımsız (Çeşitlendirici)").nlargest(10, "akilli_skor_v2")
    assert bist["bist_korelasyon"].mean() < d["bist_korelasyon"].mean()


def test_ozel_profil_ve_karsilastirma():
    d = make_df()[lambda x: ~A.serbest_maske(x)]
    sk = A.akilli_skor_hesapla(d, A.OZEL_ADI, {"getiri_1y": 10, "volatilite": 0, "sharpe": 0})
    assert sk.nlargest(1, "akilli_skor_v2").iloc[0]["kod"] == d.nlargest(1, "getiri_1y").iloc[0]["kod"]   # yalnız getiri_1y → en yüksek 1Y
    assert A.akilli_skor_hesapla(d, A.OZEL_ADI, {"sharpe": 0})["akilli_skor_v2"].notna().all()               # hepsi 0 → Dengeli'ye düşer
    assert A.profil_ozet("Sermaye Koruma")[0] in ("Düşük oynaklık", "Düşüş sığlığı (maks. düşüş)")
    k = A.profil_karsilastirma(d, n=3)
    assert len(k) == len(A.PROFILLER) - 1 and {"profil", "risk", "1. fon", "ort_1y_%"} <= set(k.columns)
