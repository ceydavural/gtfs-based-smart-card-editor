"""
Akilli Kart / Islem CSV Analiz Araci
=====================================

Kullanim:
    python smartcard_analyzer.py 2026-04-19_enriched.csv
    python smartcard_analyzer.py veri.csv --json rapor.json
    python smartcard_analyzer.py veri.csv --sep ";"
    python smartcard_analyzer.py veri.csv --sample 200000

Bu script bir akilli kart / GTFS-enriched islem CSV'sini analiz eder.
Sutun isimleri Turkce (kart_id, hat_id...) veya Ingilizce (card_id, route_id...)
olabilir; yaygin alternatifler otomatik algilanir.

Kontroller (15 baslikta):
  1.  Dosya boyut/encoding/separator
  2.  Sutun listesi + her sutunun dolulik orani
  3.  Beklenen kolon var mi (timestamp, route, stop, card, vehicle, trip, lat/lon...)
  4.  Tarih/saat parse hatalari, tarih araligi, anormal tarihler
  5.  Aykiri / "unknown" / placeholder degerler (null, none, -, n/a, 0...)
  6.  Tekrarli (duplicate) satirlar
  7.  Bos zorunlu alanlar
  8.  Koordinat sagligi (NaN, sifir, range disinda)
  9.  Saatlik dagilim (peak hour, dead hours)
  10. Kart bazinda istatistikler (en cok, ortalama, dagilim)
  11. Hat / durak / arac bazinda dagilim
  12. Yon (direction) dengesi
  13. Bilet tipi dagilimi
  14. Sayisal sutunlarda outlier analizi (IQR)
  15. Kategorik sutunlarda kardinalite / uzun-kuyruk degerleri

Bagimlilik: pandas, numpy
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import sys
from collections import Counter
from datetime import datetime
from typing import Any

import numpy as np
import pandas as pd


class C:
    R = "\033[31m"; G = "\033[32m"; Y = "\033[33m"; B = "\033[34m"
    M = "\033[35m"; Cy = "\033[36m"; W = "\033[37m"
    BOLD = "\033[1m"; DIM = "\033[2m"; RST = "\033[0m"

    @classmethod
    def disable(cls):
        for k in list(vars(cls)):
            if not k.startswith("_") and isinstance(getattr(cls, k), str):
                setattr(cls, k, "")


# ----------------------------------------------------------------------
# Sutun isim alternatifleri
# ----------------------------------------------------------------------
COL_ALIASES: dict[str, list[str]] = {
    "timestamp":     ["timestamp", "time", "datetime", "tarih", "islem_tarihi",
                      "transaction_time", "transaction_date", "date_time", "islem_zamani"],
    "card_id":       ["card_id", "kart_id", "masked_card_id", "cardid", "kartid",
                      "card_no", "kart_no"],
    "route_id":      ["route_id", "route_no", "hat_id", "hat_no", "routeid", "hat",
                      "line_id", "line_no", "hat_kod", "route_code"],
    "stop_id":       ["stop_id", "durak_id", "stopid", "durak_no", "durak_kod",
                      "stop_code"],
    "stop_name":     ["stop_name", "durak_adi", "stopname", "durak_isim"],
    "trip_id":       ["trip_id", "sefer_id", "tripid", "sefer_no"],
    "vehicle_id":    ["vehicle_id", "arac_id", "vehicle_no", "arac_no",
                      "vehicle_plate", "arac_plaka", "plaka", "vehicleid"],
    "ticket_type":   ["ticket_type", "bilet_tipi", "ticket", "kart_tipi", "card_type"],
    "direction":     ["direction", "direction_id", "yon", "gidis_donus", "yon_id"],
    "lat":           ["latitude", "lat", "stop_lat", "enlem"],
    "lon":           ["longitude", "lon", "long", "stop_lon", "boylam"],
    "amount":        ["amount", "tutar", "ucret", "fare", "fee", "price"],
    "agency":        ["agency", "operator", "isletme", "isletmeci"],
}

PLACEHOLDER_VALUES = {"unknown", "null", "none", "n/a", "na", "-", "nan", "?", "bilinmiyor"}

REQUIRED_KEYS = ["timestamp", "card_id", "route_id"]  # bunlar olmazsa is yapilmiyor


# ----------------------------------------------------------------------
# Yardimcilar
# ----------------------------------------------------------------------
def hr(c="-", n=78): return c * n
def section(t, color=C.Cy):
    print(); print(f"{color}{C.BOLD}{t}{C.RST}"); print(f"{color}{hr()}{C.RST}")
def err(m): print(f"  {C.R}X  {m}{C.RST}")
def warn(m): print(f"  {C.Y}!  {m}{C.RST}")
def ok(m): print(f"  {C.G}OK {m}{C.RST}")
def info(m): print(f"  {C.DIM}-  {m}{C.RST}")
def fmt(n):
    try: return f"{int(n):,}".replace(",", ".")
    except Exception: return str(n)


def detect_separator(path: str, sample_bytes: int = 65536) -> str:
    with open(path, "rb") as f:
        head = f.read(sample_bytes)
    text = head.decode("utf-8", errors="replace")
    candidates = [",", ";", "\t", "|"]
    counts = {sep: text.count(sep) for sep in candidates}
    sep = max(counts, key=counts.get)
    return sep if counts[sep] > 0 else ","


def detect_encoding(path: str) -> str:
    """Once utf-8, sonra utf-8-sig, sonra latin-1 deneriz."""
    for enc in ("utf-8", "utf-8-sig", "latin-1", "cp1254"):
        try:
            with open(path, "r", encoding=enc) as f:
                f.read(8192)
            return enc
        except UnicodeDecodeError:
            continue
    return "utf-8"


def find_col(df: pd.DataFrame, key: str) -> str | None:
    cols_lower = {c.lower().strip(): c for c in df.columns}
    for alias in COL_ALIASES.get(key, []):
        if alias.lower() in cols_lower:
            return cols_lower[alias.lower()]
    return None


def is_placeholder(v: Any) -> bool:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return True
    s = str(v).strip().lower()
    return s in PLACEHOLDER_VALUES


# ----------------------------------------------------------------------
# Ana analiz
# ----------------------------------------------------------------------
def analyze(path: str, json_out: str | None = None, sep: str | None = None,
            sample: int | None = None, max_show: int = 15) -> dict:
    if not os.path.exists(path):
        err(f"Dosya bulunamadi: {path}"); sys.exit(1)

    size_b = os.path.getsize(path)
    print(f"{C.BOLD}{C.Cy}Akilli Kart CSV Analizi{C.RST}")
    print(f"  Dosya: {C.W}{path}{C.RST}")
    print(f"  Boyut: {fmt(size_b)} byte ({size_b / 1_048_576:.1f} MB)")

    encoding = detect_encoding(path)
    if sep is None:
        sep = detect_separator(path)
    print(f"  Encoding: {encoding}, Separator: {repr(sep)}")

    report: dict[str, Any] = {
        "file": os.path.basename(path),
        "size_bytes": size_b,
        "encoding": encoding,
        "separator": sep,
        "analyzed_at": datetime.now().isoformat(timespec="seconds"),
        "issues": [],
    }

    # ---- Yukleme ----
    section("1. CSV YUKLENIYOR")
    try:
        df = pd.read_csv(path, sep=sep, encoding=encoding, dtype=str,
                         keep_default_na=False, na_values=[""],
                         on_bad_lines="warn", engine="python",
                         nrows=sample)
    except Exception as e:
        err(f"CSV okunamadi: {e}")
        sys.exit(1)

    n_total = len(df)
    n_cols = len(df.columns)
    print(f"  {fmt(n_total)} satir, {n_cols} kolon yuklendi"
          + (f" (sample={fmt(sample)})" if sample else ""))
    report["rows"] = int(n_total)
    report["columns"] = list(df.columns)

    # ---- 2. Sutun listesi & dolulik ----
    section("2. SUTUN LISTESI VE DOLULUK")
    coverage = {}
    for c in df.columns:
        s = df[c]
        n_null = int(s.isna().sum())
        n_empty = int((s.astype(str).str.strip() == "").sum())
        n_placeholder = int(s.astype(str).str.strip().str.lower().isin(PLACEHOLDER_VALUES).sum())
        n_bad = n_null + n_empty + n_placeholder
        cov = (1 - n_bad / max(n_total, 1)) * 100
        coverage[c] = {"coverage_pct": round(cov, 1),
                       "null": n_null, "empty": n_empty, "placeholder": n_placeholder}
        flag = C.G if cov >= 95 else (C.Y if cov >= 50 else C.R)
        print(f"  {flag}{cov:>5.1f}%{C.RST}  {c:<28}  "
              f"null={fmt(n_null)} empty={fmt(n_empty)} placeholder={fmt(n_placeholder)}")
    report["coverage"] = coverage

    # ---- 3. Beklenen kolonlar ----
    section("3. BEKLENEN KOLON ESLESMELERI")
    detected = {}
    for key in COL_ALIASES.keys():
        col = find_col(df, key)
        detected[key] = col
        if col:
            ok(f"{key:<14} -> {col}")
        else:
            (warn if key not in REQUIRED_KEYS else err)(f"{key:<14} -> bulunamadi")
            if key in REQUIRED_KEYS:
                report["issues"].append({"sev": "error", "msg": f"Zorunlu kolon yok: {key}"})
    report["detected_columns"] = detected

    # ---- 4. Tarih/Saat ----
    section("4. TARIH / SAAT ANALIZI")
    ts_col = detected["timestamp"]
    if ts_col:
        ts = pd.to_datetime(df[ts_col], errors="coerce", utc=False)
        n_bad = int(ts.isna().sum())
        n_total_ts = len(ts)
        if n_bad:
            err(f"{fmt(n_bad)} satirda parse edilemeyen timestamp ({n_bad/n_total_ts*100:.1f}%)")
            report["issues"].append({"sev": "error", "msg": "timestamp parse hatasi", "count": n_bad})
        valid_ts = ts.dropna()
        if not valid_ts.empty:
            tmin, tmax = valid_ts.min(), valid_ts.max()
            ok(f"Tarih araligi: {tmin} -> {tmax}")
            report["timestamp_range"] = {"min": str(tmin), "max": str(tmax)}
            span_days = (tmax - tmin).days + 1
            info(f"Yayilim: {span_days} gun")
            unique_days = valid_ts.dt.date.nunique()
            info(f"Farkli gun sayisi: {unique_days}")

            # Anormal tarihler (1900 oncesi, 2050 sonrasi)
            n_old = int((valid_ts < pd.Timestamp("2000-01-01")).sum())
            n_new = int((valid_ts > pd.Timestamp("2050-01-01")).sum())
            if n_old: warn(f"{fmt(n_old)} satirda 2000 oncesi tarih")
            if n_new: warn(f"{fmt(n_new)} satirda 2050 sonrasi tarih")

            # Saatlik dagilim
            print(f"\n  Saatlik islem dagilimi:")
            hourly = valid_ts.dt.hour.value_counts().sort_index()
            max_h = hourly.max() if len(hourly) else 1
            for h, count in hourly.items():
                bar = "#" * int(count / max_h * 40)
                print(f"    {h:>2}:00  {bar:<40} {fmt(count)}")
            report["hourly"] = {int(k): int(v) for k, v in hourly.items()}

            peak_h = int(hourly.idxmax()); peak_v = int(hourly.max())
            print(f"\n  Peak saat: {peak_h}:00 ({fmt(peak_v)} islem)")

            # Olu saatler
            dead = [int(h) for h in range(24) if hourly.get(h, 0) == 0]
            if dead:
                info(f"Hic islem olmayan saatler: {dead}")

            # Haftanin gunu
            if span_days >= 7:
                day_names = ["Pzt", "Sal", "Car", "Per", "Cum", "Cmt", "Paz"]
                dow = valid_ts.dt.dayofweek.value_counts().sort_index()
                print(f"\n  Haftalik dagilim:")
                for d, cnt in dow.items():
                    info(f"{day_names[int(d)]}: {fmt(cnt)}")
    else:
        warn("timestamp kolonu yok, zaman bazli analiz atlandi")

    # ---- 5. Placeholder degerler ----
    section("5. PLACEHOLDER / SUPHE DEGERLER")
    placeholder_cols = []
    for c in df.columns:
        s = df[c].astype(str).str.strip().str.lower()
        n_ph = int(s.isin(PLACEHOLDER_VALUES).sum())
        if n_ph > 0:
            pct = n_ph / n_total * 100
            placeholder_cols.append((c, n_ph, pct))
    if placeholder_cols:
        for c, n, p in sorted(placeholder_cols, key=lambda x: -x[1])[:max_show]:
            warn(f"{c}: {fmt(n)} placeholder deger (%{p:.1f}) "
                 f"[unknown/null/none/-/n/a/nan/?]")
            report["issues"].append({"sev": "warning", "col": c,
                                     "msg": "placeholder degerler", "count": n})
    else:
        ok("Hic placeholder deger yok")

    # ---- 6. Tekrar (duplicate) satirlar ----
    section("6. TEKRARLI SATIRLAR")
    n_dup = int(df.duplicated().sum())
    if n_dup:
        err(f"{fmt(n_dup)} tam tekrarli satir (%{n_dup/n_total*100:.1f})")
        report["issues"].append({"sev": "error", "msg": "tekrarli satir", "count": n_dup})
    else:
        ok("Tekrarli satir yok")

    # Kart+timestamp duplicates (cift basim)
    if detected["card_id"] and ts_col:
        sub = df[[detected["card_id"], ts_col]].dropna()
        n_dup_pair = int(sub.duplicated().sum())
        if n_dup_pair:
            warn(f"{fmt(n_dup_pair)} adet ayni kart+ayni timestamp (cift basim?)")
            report["issues"].append({"sev": "warning",
                                     "msg": "ayni kart+timestamp", "count": n_dup_pair})

    # ---- 7. Koordinat sagligi ----
    section("7. KOORDINAT SAGLIGI")
    if detected["lat"] and detected["lon"]:
        la = pd.to_numeric(df[detected["lat"]], errors="coerce")
        lo = pd.to_numeric(df[detected["lon"]], errors="coerce")
        n_nan = int(la.isna().sum() + lo.isna().sum())
        n_zero = int(((la == 0) | (lo == 0)).sum())
        n_off = int(((~la.between(-90, 90)) | (~lo.between(-180, 180))).sum() - la.isna().sum() - lo.isna().sum())
        n_off = max(n_off, 0)
        if n_nan: err(f"{fmt(n_nan)} satirda parse edilemeyen lat/lon")
        if n_zero: warn(f"{fmt(n_zero)} satirda lat=0 veya lon=0 (suphe)")
        if n_off: err(f"{fmt(n_off)} satirda range disi koordinat")
        valid = pd.DataFrame({"la": la, "lo": lo}).dropna()
        valid = valid[(valid["la"].between(-90, 90)) & (valid["lo"].between(-180, 180))]
        valid = valid[(valid["la"] != 0) & (valid["lo"] != 0)]
        if not valid.empty:
            ok(f"Gecerli koord: {fmt(len(valid))} / {fmt(n_total)}")
            info(f"BBox: lat[{valid['la'].min():.4f}..{valid['la'].max():.4f}] "
                 f"lon[{valid['lo'].min():.4f}..{valid['lo'].max():.4f}]")
            info(f"Merkez: {valid['la'].mean():.4f}, {valid['lo'].mean():.4f}")
            report["bbox"] = {"lat_min": float(valid["la"].min()),
                              "lat_max": float(valid["la"].max()),
                              "lon_min": float(valid["lo"].min()),
                              "lon_max": float(valid["lo"].max())}
    else:
        info("lat/lon kolonu yok, atlandi")

    # ---- 8. Kart istatistikleri ----
    section("8. KART BAZINDA ISTATISTIKLER")
    if detected["card_id"]:
        cc = df[detected["card_id"]]
        clean = cc.astype(str).str.strip()
        clean = clean[~clean.str.lower().isin(PLACEHOLDER_VALUES) & (clean != "")]
        n_unique = clean.nunique()
        ok(f"Benzersiz kart: {fmt(n_unique)}")
        per_card = clean.value_counts()
        info(f"Kart basi islem: min {per_card.min()}, "
             f"medyan {int(per_card.median())}, ortalama {per_card.mean():.1f}, "
             f"max {per_card.max()}")
        # En cok basan ilk 10
        top = per_card.head(10)
        print(f"\n  En cok basim yapan ilk 10 kart:")
        for k, v in top.items():
            info(f"{k}: {fmt(v)} basim")
        # Anormal yuksek (3 sigma uzeri)
        m, s = per_card.mean(), per_card.std()
        thr = m + 3 * s
        anom = per_card[per_card > thr]
        if len(anom):
            warn(f"{fmt(len(anom))} kart 3-sigma usti basim ({thr:.0f}+)")
            report["issues"].append({"sev": "warning",
                                     "msg": "anormal yuksek basim", "count": int(len(anom))})

    # ---- 9. Hat / durak / arac dagilimi ----
    section("9. HAT / DURAK / ARAC DAGILIMI")
    for label, key in [("Hat", "route_id"), ("Durak", "stop_id"),
                        ("Arac", "vehicle_id"), ("Sefer", "trip_id")]:
        col = detected[key]
        if col:
            s = df[col].astype(str).str.strip()
            s = s[~s.str.lower().isin(PLACEHOLDER_VALUES) & (s != "")]
            n_u = s.nunique()
            ok(f"{label:<6} ({col}): {fmt(n_u)} farkli deger, {fmt(len(s))} dolu satir")
            top = s.value_counts().head(5)
            for k, v in top.items():
                pct = v / len(s) * 100
                info(f"{k}: {fmt(v)} (%{pct:.1f})")

    # ---- 10. Yon dengesi ----
    section("10. YON DAGILIMI")
    if detected["direction"]:
        d = df[detected["direction"]].astype(str).str.strip()
        d_clean = d[d != ""]
        counts = d_clean.value_counts()
        print(f"  Yon dagilimi:")
        for k, v in counts.items():
            info(f"{k}: {fmt(v)} (%{v/len(d_clean)*100:.1f})")
        if len(counts) == 2:
            mn, mx = counts.min(), counts.max()
            if mn / mx < 0.3:
                warn(f"Yon dengesizligi: {mn}/{mx} = {mn/mx*100:.0f}%")
        # Hat bazinda yon
        if detected["route_id"]:
            tmp = df[[detected["route_id"], detected["direction"]]].dropna()
            tmp.columns = ["r", "d"]
            tmp["d"] = tmp["d"].astype(str).str.strip()
            pv = tmp.pivot_table(index="r", columns="d", aggfunc="size", fill_value=0)
            one_dir = pv[(pv == 0).any(axis=1)] if len(pv.columns) >= 2 else pv
            if len(one_dir):
                warn(f"{len(one_dir)} hat tek yonde islem (yalnizca bir yon dolu)")
    else:
        info("direction kolonu yok, atlandi")

    # ---- 11. Bilet tipi ----
    section("11. BILET TIPI DAGILIMI")
    if detected["ticket_type"]:
        t = df[detected["ticket_type"]].astype(str).str.strip()
        t_clean = t[~t.str.lower().isin(PLACEHOLDER_VALUES) & (t != "")]
        counts = t_clean.value_counts()
        for k, v in counts.head(15).items():
            info(f"{k}: {fmt(v)} (%{v/len(t_clean)*100:.1f})")
        if len(counts) > 15:
            info(f"...+ {len(counts)-15} daha")
    else:
        info("ticket_type kolonu yok, atlandi")

    # ---- 12. Sayisal sutunlar - outlier ----
    section("12. SAYISAL SUTUN OUTLIER ANALIZI (IQR)")
    numeric_found = False
    for c in df.columns:
        s = pd.to_numeric(df[c], errors="coerce")
        if s.notna().sum() < n_total * 0.5:
            continue  # cogunlukla sayi degil, atla
        if c in [detected["lat"], detected["lon"]]:
            continue
        v = s.dropna()
        if v.empty: continue
        q1, q3 = v.quantile(0.25), v.quantile(0.75)
        iqr = q3 - q1
        lo_th, hi_th = q1 - 1.5 * iqr, q3 + 1.5 * iqr
        outliers = ((v < lo_th) | (v > hi_th)).sum()
        numeric_found = True
        msg = (f"{c}: min={v.min():.2f} max={v.max():.2f} "
               f"medyan={v.median():.2f} IQR=[{q1:.2f},{q3:.2f}] "
               f"outlier={fmt(int(outliers))}")
        if outliers > 0:
            warn(msg)
        else:
            ok(msg)
    if not numeric_found:
        info("Sayisal sutun bulunamadi")

    # ---- 13. Kategorik sutun kardinalite ----
    section("13. KATEGORIK SUTUN KARDINALITELERI")
    for c in df.columns:
        s = df[c].astype(str).str.strip()
        s = s[s != ""]
        if s.empty: continue
        nunique = s.nunique()
        if nunique == 1:
            warn(f"{c}: TEK deger -> {repr(s.iloc[0])} (anlamli mi?)")
        elif nunique == n_total:
            info(f"{c}: tum satirlar farkli ({fmt(nunique)}) (ID gibi)")
        else:
            top_pct = s.value_counts(normalize=True).iloc[0] * 100
            info(f"{c}: {fmt(nunique)} farkli deger, en sik %{top_pct:.1f}")

    # ---- 14. Veri kalite ozeti ----
    section("14. VERI KALITE OZETI", color=C.M)
    n_err = sum(1 for i in report["issues"] if i["sev"] == "error")
    n_warn = sum(1 for i in report["issues"] if i["sev"] == "warning")
    print(f"  {C.R}Hata:{C.RST}    {n_err}")
    print(f"  {C.Y}Uyari:{C.RST}   {n_warn}")
    print(f"  {C.DIM}Toplam:{C.RST}  {n_err + n_warn}")

    # genel kalite skoru (basit heuristik)
    avg_cov = np.mean([v["coverage_pct"] for v in coverage.values()]) if coverage else 0
    score = max(0, min(100, avg_cov - 5 * n_err - 1 * n_warn))
    print(f"\n  Ortalama dolulik: {avg_cov:.1f}%")
    color = C.G if score >= 80 else (C.Y if score >= 60 else C.R)
    print(f"  {color}Kalite skoru:    {score:.0f}/100{C.RST}")
    report["quality_score"] = round(score, 0)
    report["avg_coverage_pct"] = round(avg_cov, 1)

    # ---- 15. Tavsiyeler ----
    section("15. TAVSIYELER")
    recs = []
    for c, info_ in coverage.items():
        if info_["coverage_pct"] < 50:
            recs.append(f"{c} sutunu cogunlukla bos (%{info_['coverage_pct']}). "
                        f"Gerekli mi, yoksa kaldirilmali mi?")
    if not detected["timestamp"]:
        recs.append("Timestamp kolonu yok - zaman bazli analiz mumkun degil.")
    if not detected["route_id"]:
        recs.append("route_id kolonu yok - hat bazli analiz yapilamiyor.")
    if not detected["card_id"]:
        recs.append("card_id kolonu yok - kart davranis analizi yapilamiyor.")
    if not detected["lat"] or not detected["lon"]:
        recs.append("Koordinat yok - cografi analiz/harita yapilamaz.")
    if n_dup > 0:
        recs.append(f"{fmt(n_dup)} tam tekrarli satir var - dedup'lanmali.")
    if not recs:
        ok("Onemli bir tavsiye yok, veri analiz icin uygun.")
    else:
        for r in recs:
            warn(r)

    if json_out:
        with open(json_out, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2, default=str)
        print(f"\n  Detayli rapor: {json_out}")

    return report


def main():
    p = argparse.ArgumentParser(description="Akilli kart / islem CSV analizi")
    p.add_argument("csv_path")
    p.add_argument("--json", default=None)
    p.add_argument("--sep", default=None, help="Sutun ayraci (otomatik bulunur)")
    p.add_argument("--sample", type=int, default=None,
                   help="Sadece ilk N satiri al (cok buyuk dosyalar icin)")
    p.add_argument("--max-show", type=int, default=15)
    p.add_argument("--no-color", action="store_true")
    args = p.parse_args()

    if args.no_color: C.disable()
    analyze(args.csv_path, json_out=args.json, sep=args.sep,
            sample=args.sample, max_show=args.max_show)


if __name__ == "__main__":
    main()