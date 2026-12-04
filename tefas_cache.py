# -*- coding: utf-8 -*-
"""tefas_cache.py — fiyat serileri için diske kalıcı cache (panel_data/fiyat_cache/*.csv).
İlk satır meta: '# periyod=13;ts=1732290000'. TTL dolunca yeniden çekilir; çekme başarısızsa bayat veri kullanılabilir."""
from __future__ import annotations

import time
from pathlib import Path

import pandas as pd

KLASOR = Path(__file__).resolve().parent / "panel_data" / "fiyat_cache"


def _yol(anahtar: str) -> Path:
    safe = "".join(ch if (ch.isalnum() or ch in "-_.") else "_" for ch in str(anahtar))
    return KLASOR / f"{safe}.csv"


def oku(anahtar: str, periyod: float, ttl_saat: float = 12.0, bayat_ok: bool = False) -> pd.Series | None:
    p = _yol(anahtar)
    try:
        if not p.exists():
            return None
        with p.open(encoding="utf-8") as f:
            ilk = f.readline().strip().lstrip("#").strip()
        meta = dict(kv.split("=", 1) for kv in ilk.split(";") if "=" in kv)
        per, ts = float(meta.get("periyod", 0)), float(meta.get("ts", 0))
        if per + 1e-9 < periyod:
            return None
        if not bayat_ok and (time.time() - ts) > ttl_saat * 3600:
            return None
        df = pd.read_csv(p, comment="#")
        s = pd.Series(pd.to_numeric(df["fiyat"], errors="coerce").to_numpy(), index=pd.to_datetime(df["tarih"], errors="coerce"))
        s = s[s.index.notna()].dropna().sort_index()
        return s if len(s) >= 5 else None
    except Exception:
        return None


def yaz(anahtar: str, seri: pd.Series, periyod: float) -> bool:
    try:
        KLASOR.mkdir(parents=True, exist_ok=True)
        with _yol(anahtar).open("w", encoding="utf-8", newline="") as f:
            f.write(f"# periyod={periyod};ts={time.time():.0f}\n")
            seri.rename("fiyat").to_csv(f, index_label="tarih", header=True)
        return True
    except Exception:
        return False


def boyut() -> tuple[int, float]:
    """(dosya sayısı, MB)"""
    try:
        fs = list(KLASOR.glob("*.csv"))
        return len(fs), sum(x.stat().st_size for x in fs) / 1e6
    except Exception:
        return 0, 0.0


def temizle(max_gun: float | None = None) -> int:
    """max_gun None → hepsini sil; aksi halde bu günden eski dosyaları sil. Silinen sayısını döndürür."""
    n = 0
    try:
        for x in KLASOR.glob("*.csv"):
            if max_gun is None or (time.time() - x.stat().st_mtime) > max_gun * 86400:
                x.unlink()
                n += 1
    except Exception:
        pass
    return n


# ── DataFrame cache (OHLCV vb.) ─────────────────────────────────────────────
def oku_df(anahtar: str, periyod: float, ttl_saat: float = 6.0, bayat_ok: bool = False) -> pd.DataFrame | None:
    p = _yol("df_" + str(anahtar))
    try:
        if not p.exists():
            return None
        with p.open(encoding="utf-8") as f:
            ilk = f.readline().strip().lstrip("#").strip()
        meta = dict(kv.split("=", 1) for kv in ilk.split(";") if "=" in kv)
        per, ts = float(meta.get("periyod", 0)), float(meta.get("ts", 0))
        if per + 1e-9 < periyod:
            return None
        if not bayat_ok and (time.time() - ts) > ttl_saat * 3600:
            return None
        df = pd.read_csv(p, comment="#", index_col=0, parse_dates=True)
        return df if len(df) >= 5 else None
    except Exception:
        return None


def yaz_df(anahtar: str, df: pd.DataFrame, periyod: float) -> bool:
    try:
        KLASOR.mkdir(parents=True, exist_ok=True)
        with _yol("df_" + str(anahtar)).open("w", encoding="utf-8", newline="") as f:
            f.write(f"# periyod={periyod};ts={time.time():.0f}\n")
            df.to_csv(f, index_label="tarih")
        return True
    except Exception:
        return False
