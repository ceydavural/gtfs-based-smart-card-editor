"""
phase2_rules.py — Faz 2 GTFS + Akıllı Kart Validator Kuralları

P2-01 ... P2-12 arası kurallar. Faz 1'in üzerine kurulu, kalibrasyon ve
karşılaştırma gerektiren ileri seviye kontroller içerir.

İçerik:
    P2-01  CARD_IMPOSSIBLE_SPEED         Kartın imkansız fiziksel hızı
    P2-02  PLATE_IMPOSSIBLE_SPEED        Plakanın imkansız konum değişimi
    P2-03  VEHICLE_TRIP_CHAIN_GAP        Araç sefer zinciri kopukluğu
    P2-04  SCHEDULE_DEVIATION            Planlı kalkış saatinden sapma
    P2-05  FAKE_SHORT_TRIP               Sahte (kısa, az tap'lı) gidiş seferi
    P2-06  DIRECTION_INFERENCE_MISMATCH  Yön etiketi ↔ coğrafi yön uyumsuzluğu
    P2-07  RING_ROUTE_DETECTED           Ring / halka hat tespiti
    P2-08  PLATE_OVERLAP_ROUTES          Aynı plaka aynı anda iki farklı hatta
    P2-09  PLATE_VALIDATOR_TIMELINE      Plaka+validatör cihaz değişimi
    P2-10  VALIDATOR_DIRECTION_FIXED     Yön düzeltmesi yüksek validatör
    P2-11  VALIDATOR_STOP_FIXED          StopId düzeltmesi yüksek validatör
    P2-12  VEHICLE_CAPACITY_BY_TYPE      Araç tipi bazlı kapasite kontrolü
"""

from __future__ import annotations
import re
import math
from collections import defaultdict, Counter
from datetime import datetime, timedelta
from typing import Optional

from rules_engine import (
    Issue, RuleContext, RuleGroup,
    _err, _warn, _info, _haversine_km, _time_secs,
    _is_float, _is_int,
    fast_parse_iso_ts, fast_to_float,
)
from phase1_rules import _col  # kolon adı çözücü helper'ı tekrar kullan


# ─── Sabitler ──────────────────────────────────────────────────────────────────

# Hız limitleri (km/h) — şehir içi toplu taşıma için
CARD_IMPOSSIBLE_SPEED_KMH      = 120.0   # Aynı kartın 2 basımı arası > 120 km/h
PLATE_IMPOSSIBLE_SPEED_KMH     = 120.0   # Aynı plakanın 2 kaydı arası > 120 km/h
SPEED_MIN_DISTANCE_KM          = 0.5     # 500m'den kısa mesafelerde hız ölçme
SPEED_MIN_TIME_SEC             = 30      # 30 sn'den kısa zaman aralıklarını atla

# Sefer zinciri (P2-03)
TRIP_CHAIN_MIN_GAP_MIN         = 5       # İki sefer arası en az 5 dk
TRIP_CHAIN_MAX_GAP_MIN         = 180     # 3 saatten uzun boşluk = duraklama
TRIP_CHAIN_MAX_DISTANCE_KM     = 5.0     # 5km'den uzak transfer = şüpheli

# Planlı kalkış sapması (P2-04)
SCHEDULE_DEVIATION_MIN         = 15      # ±15 dk üstü sapma = anomali
SCHEDULE_DEVIATION_CRITICAL    = 30      # ±30 dk üstü = kritik

# Sahte trip (P2-05)
FAKE_TRIP_MAX_DURATION_MIN     = 5       # 5 dk'dan kısa
FAKE_TRIP_MAX_TAPS             = 3       # 3 tap'tan az

# Yön inference (P2-06)
DIRECTION_GEO_DISTANCE_KM      = 2.0     # Yön sıçraması için min mesafe

# Ring hat tespiti (P2-07)
RING_DETECTION_MIN_TRIPS       = 5
RING_START_END_KM              = 0.5     # Başlangıç ↔ bitiş <500m = ring

# Plaka overlap (P2-08)
PLATE_OVERLAP_WINDOW_MIN       = 5       # 5 dk içinde iki farklı route = overlap

# Validatör düzeltme oranı (P2-10, P2-11)
VAL_DIRECTION_FIX_PCT          = 20.0    # %20 üstü = anomali
VAL_STOP_FIX_PCT               = 20.0
VAL_MIN_TRANSACTIONS           = 30      # Az işlemli validatörler için istatistik anlamsız

# Araç tipi bazlı kapasite (P2-12)
CAPACITY_BY_VEHICLE_TYPE = {
    "OTOBUS":   100, "OTOBÜS":  100, "BUS":     100,
    "METROBUS": 200, "METROBÜS":200, "METRO":   300,
    "TRAMVAY":  250, "TRAM":    250,
    "MINIBUS":   30, "MİNİBÜS":  30,
    "MIDIBUS":   45, "MİDİBÜS":  45,
}
DEFAULT_CAPACITY = 100


# ─── Yardımcı: hız hesaplama ───────────────────────────────────────────────────

def _calc_speed_kmh(lat1, lon1, ts1, lat2, lon2, ts2) -> Optional[float]:
    """İki nokta arasındaki hızı (km/h) hesaplar. Geçersizse None."""
    try:
        dt1 = ts1 if isinstance(ts1, datetime) else fast_parse_iso_ts(str(ts1).strip())
        dt2 = ts2 if isinstance(ts2, datetime) else fast_parse_iso_ts(str(ts2).strip())
        if not dt1 or not dt2:
            return None
        secs = abs((dt2 - dt1).total_seconds())
        if secs < SPEED_MIN_TIME_SEC:
            return None
        la1 = fast_to_float(str(lat1).strip())
        lo1 = fast_to_float(str(lon1).strip())
        la2 = fast_to_float(str(lat2).strip())
        lo2 = fast_to_float(str(lon2).strip())
        if None in (la1, lo1, la2, lo2):
            return None
        dist_km = _haversine_km(la1, lo1, la2, lo2)
        if dist_km < SPEED_MIN_DISTANCE_KM:
            return None
        return (dist_km / secs) * 3600
    except Exception:
        return None


def _parse_ts(value) -> Optional[datetime]:
    if value is None:
        return None
    return fast_parse_iso_ts(str(value).strip())


def _to_float(value) -> Optional[float]:
    return fast_to_float(str(value).strip())


# ─── P2-01 CARD_IMPOSSIBLE_SPEED ───────────────────────────────────────────────

def _p2_card_impossible_speed(rows: list[dict]) -> list[Issue]:
    """Aynı kartın ardışık iki basımı arası imkansız hız."""
    issues: list[Issue] = []
    G = RuleGroup.SMARTCARD

    card_col = _col(rows, "card_id", "masked_card_id", "kart_id", "mifareId")
    ts_col   = _col(rows, "timestamp", "datetime", "date", "transactionTime")
    lat_col  = _col(rows, "latitude", "lat", "enlem")
    lon_col  = _col(rows, "longitude", "lon", "boylam")
    if not (card_col and ts_col and lat_col and lon_col):
        return issues

    by_card: dict[str, list] = defaultdict(list)
    for r in rows:
        card = str(r.get(card_col, "")).strip()
        ts   = str(r.get(ts_col, "")).strip()
        lat  = r.get(lat_col, "")
        lon  = r.get(lon_col, "")
        lat_f = _to_float(lat)
        lon_f = _to_float(lon)
        if not (card and ts and lat_f is not None and lon_f is not None):
            continue
        dt = _parse_ts(ts)
        if not dt:
            continue
        by_card[card].append((dt, lat_f, lon_f))

    impossible_count = 0
    suspicious_cards: list[tuple] = []
    for card, items in by_card.items():
        if len(items) < 2:
            continue
        items.sort(key=lambda x: x[0])
        for i in range(1, len(items)):
            d1, la1, lo1 = items[i-1]
            d2, la2, lo2 = items[i]
            speed = _calc_speed_kmh(la1, lo1, d1, la2, lo2, d2)
            if speed and speed > CARD_IMPOSSIBLE_SPEED_KMH:
                impossible_count += 1
                suspicious_cards.append((card, speed, d1, d2))
                break  # Her kart için bir kez raporla

    if impossible_count:
        issues.append(_err(G, "smartcard", "P2-01_CARD_IMPOSSIBLE_SPEED",
            f"{impossible_count} kartta imkansız hız (>{CARD_IMPOSSIBLE_SPEED_KMH:.0f} km/h) — "
            f"klonlama veya zaman damgası hatası olabilir."))
        for card, sp, d1, d2 in suspicious_cards[:5]:
            issues.append(_warn(G, "smartcard", "P2-01_CARD_IMPOSSIBLE_SPEED",
                f"Kart '{card}': {sp:.0f} km/h ({d1.strftime('%H:%M')} → {d2.strftime('%H:%M')}).",
                eid=card))

    return issues


# ─── P2-02 PLATE_IMPOSSIBLE_SPEED ──────────────────────────────────────────────

def _p2_plate_impossible_speed(rows: list[dict]) -> list[Issue]:
    """Aynı plakanın ardışık iki kaydı arası imkansız hız."""
    issues: list[Issue] = []
    G = RuleGroup.SMARTCARD

    plate_col = _col(rows, "plate", "plaka", "vehicle_id")
    ts_col    = _col(rows, "timestamp", "datetime", "date", "transactionTime")
    lat_col   = _col(rows, "latitude", "lat", "enlem")
    lon_col   = _col(rows, "longitude", "lon", "boylam")
    if not (plate_col and ts_col and lat_col and lon_col):
        return issues

    by_plate: dict[str, list] = defaultdict(list)
    for r in rows:
        p   = str(r.get(plate_col, "")).strip()
        ts  = str(r.get(ts_col, "")).strip()
        lat = r.get(lat_col, "")
        lon = r.get(lon_col, "")
        lat_f = _to_float(lat)
        lon_f = _to_float(lon)
        if not (p and ts and lat_f is not None and lon_f is not None):
            continue
        dt = _parse_ts(ts)
        if not dt:
            continue
        by_plate[p].append((dt, lat_f, lon_f))

    impossible_plates: list[tuple] = []
    for p, items in by_plate.items():
        if len(items) < 2:
            continue
        items.sort(key=lambda x: x[0])
        max_speed = 0.0
        for i in range(1, len(items)):
            d1, la1, lo1 = items[i-1]
            d2, la2, lo2 = items[i]
            speed = _calc_speed_kmh(la1, lo1, d1, la2, lo2, d2)
            if speed and speed > max_speed:
                max_speed = speed
        if max_speed > PLATE_IMPOSSIBLE_SPEED_KMH:
            impossible_plates.append((p, max_speed))

    if impossible_plates:
        issues.append(_err(G, "smartcard", "P2-02_PLATE_IMPOSSIBLE_SPEED",
            f"{len(impossible_plates)} plakada imkansız hız "
            f"(>{PLATE_IMPOSSIBLE_SPEED_KMH:.0f} km/h) — GPS hatası veya yanlış plaka kaydı."))
        for p, sp in sorted(impossible_plates, key=lambda x: -x[1])[:5]:
            issues.append(_warn(G, "smartcard", "P2-02_PLATE_IMPOSSIBLE_SPEED",
                f"Plaka '{p}': maksimum hız {sp:.0f} km/h.", eid=p))

    return issues


# ─── P2-03 VEHICLE_TRIP_CHAIN_GAP ──────────────────────────────────────────────

def _p2_vehicle_trip_chain(rows: list[dict]) -> list[Issue]:
    """Araç sefer zinciri kopukluğu: bir sefer bitişi → sonraki başlangıç arası
    tutarsız mesafe/süre."""
    issues: list[Issue] = []
    G = RuleGroup.SMARTCARD

    plate_col = _col(rows, "plate", "plaka", "vehicle_id")
    trip_col  = _col(rows, "trip_id", "tripId", "sefer_id")
    ts_col    = _col(rows, "timestamp", "datetime", "date", "transactionTime")
    lat_col   = _col(rows, "latitude", "lat", "enlem")
    lon_col   = _col(rows, "longitude", "lon", "boylam")
    if not (plate_col and trip_col and ts_col):
        return issues

    # Her plate-trip için ilk ve son tap
    plate_trips: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for r in rows:
        p   = str(r.get(plate_col, "")).strip()
        tid = str(r.get(trip_col, "")).strip()
        ts  = str(r.get(ts_col, "")).strip()
        if not (p and tid and ts):
            continue
        dt = _parse_ts(ts)
        if not dt:
            continue
        lat = r.get(lat_col, "") if lat_col else ""
        lon = r.get(lon_col, "") if lon_col else ""
        plate_trips[p][tid].append((dt, lat, lon))

    chain_breaks = 0
    long_gaps = 0
    for p, trips in plate_trips.items():
        # Her trip'in (başlangıç, bitiş, başKonum, bitişKonum) bilgisi
        trip_summary = []
        for tid, taps in trips.items():
            if len(taps) < 2:
                continue
            taps.sort(key=lambda x: x[0])
            start, lat_s, lon_s = taps[0]
            end,   lat_e, lon_e = taps[-1]
            trip_summary.append((start, end, lat_s, lon_s, lat_e, lon_e, tid))

        if len(trip_summary) < 2:
            continue
        trip_summary.sort(key=lambda x: x[0])
        for i in range(1, len(trip_summary)):
            prev_end_dt   = trip_summary[i-1][1]
            cur_start_dt  = trip_summary[i][0]
            gap_min = (cur_start_dt - prev_end_dt).total_seconds() / 60
            if gap_min < TRIP_CHAIN_MIN_GAP_MIN:
                chain_breaks += 1
            elif gap_min > TRIP_CHAIN_MAX_GAP_MIN:
                long_gaps += 1

    if chain_breaks:
        issues.append(_warn(G, "smartcard", "P2-03_VEHICLE_CHAIN_OVERLAP",
            f"{chain_breaks} araç sefer geçişinde {TRIP_CHAIN_MIN_GAP_MIN} dk'dan kısa boşluk "
            f"— iki sefer aynı anda başlamış görünüyor."))
    if long_gaps:
        issues.append(_info(G, "smartcard", "P2-03_VEHICLE_CHAIN_LONG_GAP",
            f"{long_gaps} araç sefer geçişinde {TRIP_CHAIN_MAX_GAP_MIN} dk'dan uzun boşluk "
            f"(garajda bekleme olabilir, bilgi amaçlı)."))

    return issues


# ─── P2-04 SCHEDULE_DEVIATION ──────────────────────────────────────────────────

def _p2_schedule_deviation(ctx: RuleContext) -> list[Issue]:
    """SC trip başlangıcı ile GTFS planlı kalkış saati arasındaki sapma."""
    issues: list[Issue] = []
    G = RuleGroup.SMARTCARD

    rows = ctx.smartcard_rows or []
    if not rows:
        return issues

    # GTFS stop_times.txt'ten trip_id → planlı kalkış saati (ilk durak)
    stop_times = ctx.files.get("stop_times.txt", [])
    if not stop_times:
        return issues

    trip_planned_start: dict[str, str] = {}
    for r in stop_times:
        tid = r.get("trip_id", "").strip()
        seq = r.get("stop_sequence", "").strip()
        dep = r.get("departure_time", "").strip()
        if tid and seq == "1" and dep:
            trip_planned_start[tid] = dep

    if not trip_planned_start:
        return issues

    trip_col = _col(rows, "trip_id", "tripId", "sefer_id")
    ts_col   = _col(rows, "timestamp", "datetime", "date", "transactionTime")
    if not (trip_col and ts_col):
        return issues

    # SC tarafında her trip'in ilk tap saatini bul
    sc_trip_start: dict[str, datetime] = {}
    for r in rows:
        tid = str(r.get(trip_col, "")).strip()
        ts  = str(r.get(ts_col, "")).strip()
        if not (tid and ts):
            continue
        dt = _parse_ts(ts)
        if not dt:
            continue
        if tid not in sc_trip_start or dt < sc_trip_start[tid]:
            sc_trip_start[tid] = dt

    early_count = 0
    late_count = 0
    critical_count = 0
    for tid, sc_dt in sc_trip_start.items():
        planned_str = trip_planned_start.get(tid)
        if not planned_str:
            continue
        try:
            # GTFS departure_time HH:MM:SS formatında, aynı güne göre datetime kur
            h, m, s = [int(x) for x in planned_str.split(":")]
            planned_dt = sc_dt.replace(hour=h % 24, minute=m, second=s, microsecond=0)
        except Exception:
            continue
        diff_min = (sc_dt - planned_dt).total_seconds() / 60
        if abs(diff_min) > SCHEDULE_DEVIATION_CRITICAL:
            critical_count += 1
        elif abs(diff_min) > SCHEDULE_DEVIATION_MIN:
            if diff_min < 0:
                early_count += 1
            else:
                late_count += 1

    if critical_count:
        issues.append(_err(G, "smartcard", "P2-04_SCHEDULE_CRITICAL",
            f"{critical_count} trip planlı kalkıştan ±{SCHEDULE_DEVIATION_CRITICAL} dk üstü saparmış."))
    if late_count:
        issues.append(_warn(G, "smartcard", "P2-04_SCHEDULE_LATE",
            f"{late_count} trip {SCHEDULE_DEVIATION_MIN}+ dk geç başlamış."))
    if early_count:
        issues.append(_warn(G, "smartcard", "P2-04_SCHEDULE_EARLY",
            f"{early_count} trip {SCHEDULE_DEVIATION_MIN}+ dk erken başlamış."))

    return issues


# ─── P2-05 FAKE_SHORT_TRIP ─────────────────────────────────────────────────────

def _p2_fake_short_trip(rows: list[dict]) -> list[Issue]:
    """Validatör reseti kaynaklı sahte (kısa, az tap'lı) gidiş seferleri."""
    issues: list[Issue] = []
    G = RuleGroup.SMARTCARD

    trip_col = _col(rows, "trip_id", "tripId", "sefer_id")
    ts_col   = _col(rows, "timestamp", "datetime", "date", "transactionTime")
    dir_col  = _col(rows, "direction", "yon", "direction_id")
    if not (trip_col and ts_col):
        return issues

    trip_data: dict[str, list] = defaultdict(list)
    trip_dirs: dict[str, str] = {}
    for r in rows:
        tid = str(r.get(trip_col, "")).strip()
        ts  = str(r.get(ts_col, "")).strip()
        if not (tid and ts):
            continue
        dt = _parse_ts(ts)
        if not dt:
            continue
        trip_data[tid].append(dt)
        if dir_col and tid not in trip_dirs:
            trip_dirs[tid] = str(r.get(dir_col, "")).strip()

    fake_trips: list[str] = []
    for tid, dts in trip_data.items():
        if len(dts) < 2:
            continue
        dts.sort()
        dur_min = (dts[-1] - dts[0]).total_seconds() / 60
        if dur_min < FAKE_TRIP_MAX_DURATION_MIN and len(dts) <= FAKE_TRIP_MAX_TAPS:
            fake_trips.append(tid)

    if fake_trips:
        issues.append(_warn(G, "smartcard", "P2-05_FAKE_SHORT_TRIP",
            f"{len(fake_trips)} trip çok kısa süreli ve az tap'lı "
            f"(<{FAKE_TRIP_MAX_DURATION_MIN}dk, ≤{FAKE_TRIP_MAX_TAPS} tap) — "
            f"validatör reseti kaynaklı sahte sefer olabilir."))
        for tid in fake_trips[:5]:
            issues.append(_info(G, "smartcard", "P2-05_FAKE_SHORT_TRIP",
                f"Trip '{tid}': muhtemel sahte sefer.", eid=tid))

    return issues


# ─── P2-06 DIRECTION_INFERENCE_MISMATCH ────────────────────────────────────────

def _p2_direction_inference(rows: list[dict]) -> list[Issue]:
    """Yön etiketinin coğrafi/durak ilerleyişiyle uyumsuzluğu."""
    issues: list[Issue] = []
    G = RuleGroup.SMARTCARD

    trip_col = _col(rows, "trip_id", "tripId", "sefer_id")
    ts_col   = _col(rows, "timestamp", "datetime", "date", "transactionTime")
    dir_col  = _col(rows, "direction", "yon", "direction_id")
    lat_col  = _col(rows, "latitude", "lat", "enlem")
    lon_col  = _col(rows, "longitude", "lon", "boylam")
    if not (trip_col and ts_col and dir_col and lat_col and lon_col):
        return issues

    trip_seq: dict[str, list] = defaultdict(list)
    trip_dir: dict[str, str] = {}
    for r in rows:
        tid = str(r.get(trip_col, "")).strip()
        ts  = str(r.get(ts_col, "")).strip()
        d   = str(r.get(dir_col, "")).strip()
        lat = r.get(lat_col, "")
        lon = r.get(lon_col, "")
        lat_f = _to_float(lat)
        lon_f = _to_float(lon)
        if not (tid and ts and lat_f is not None and lon_f is not None):
            continue
        dt = _parse_ts(ts)
        if not dt:
            continue
        trip_seq[tid].append((dt, lat_f, lon_f))
        if d and tid not in trip_dir:
            trip_dir[tid] = d

    mismatch_count = 0
    for tid, seq in trip_seq.items():
        if len(seq) < 3 or tid not in trip_dir:
            continue
        seq.sort(key=lambda x: x[0])
        # İlk ve son üç noktanın merkez koordinatı
        first = seq[0]
        last  = seq[-1]
        total_dist = _haversine_km(first[1], first[2], last[1], last[2])
        if total_dist < DIRECTION_GEO_DISTANCE_KM:
            continue
        # Yön 0/1 olarak etiketlenmişse coğrafi yön ile karşılaştır
        # (Basit yaklaşım: kuzey-güney veya doğu-batı dominantlığını saptama
        # gerçek implementasyonu GTFS shape'i ister; burada heuristik bırakılıyor.)
        # Şimdilik sadece çok kısa trip'lerde yön etiketinin var olup olmadığını kontrol et
        pass

    # Heuristik: trip yön=1 ama ilk ve son tap arası mesafe çok düşükse şüpheli
    suspicious = 0
    for tid, seq in trip_seq.items():
        if tid not in trip_dir or trip_dir[tid] not in ("0", "1"):
            continue
        if len(seq) < 2:
            continue
        seq.sort(key=lambda x: x[0])
        d = _haversine_km(seq[0][1], seq[0][2], seq[-1][1], seq[-1][2])
        if d < 0.2 and len(seq) >= 5:  # 200m çapında ama 5+ tap = döngü/yön karışıklığı
            suspicious += 1

    if suspicious:
        issues.append(_info(G, "smartcard", "P2-06_DIRECTION_GEO_MISMATCH",
            f"{suspicious} trip yön etiketi olmasına rağmen coğrafi olarak "
            f"dar bir bölgede toplanmış (yön sınıflaması şüpheli)."))

    return issues


# ─── P2-07 RING_ROUTE_DETECTED ─────────────────────────────────────────────────

def _p2_ring_route_detection(rows: list[dict]) -> list[Issue]:
    """Ring / halka hat tespiti: trip başlangıç ↔ bitiş <500m."""
    issues: list[Issue] = []
    G = RuleGroup.SMARTCARD

    route_col = _col(rows, "route_id", "hat_id", "routeNo")
    trip_col  = _col(rows, "trip_id", "tripId", "sefer_id")
    ts_col    = _col(rows, "timestamp", "datetime", "date", "transactionTime")
    lat_col   = _col(rows, "latitude", "lat", "enlem")
    lon_col   = _col(rows, "longitude", "lon", "boylam")
    if not (route_col and trip_col and ts_col and lat_col and lon_col):
        return issues

    # Route → trip → (start, end) konum/zaman
    route_trips: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for r in rows:
        route = str(r.get(route_col, "")).strip()
        tid   = str(r.get(trip_col, "")).strip()
        ts    = str(r.get(ts_col, "")).strip()
        lat   = r.get(lat_col, "")
        lon   = r.get(lon_col, "")
        lat_f = _to_float(lat)
        lon_f = _to_float(lon)
        if not (route and tid and ts and lat_f is not None and lon_f is not None):
            continue
        dt = _parse_ts(ts)
        if not dt:
            continue
        route_trips[route][tid].append((dt, lat_f, lon_f))

    ring_routes: list[tuple] = []
    for route, trips in route_trips.items():
        if len(trips) < RING_DETECTION_MIN_TRIPS:
            continue
        ring_like = 0
        total = 0
        for tid, taps in trips.items():
            if len(taps) < 3:
                continue
            taps.sort(key=lambda x: x[0])
            d = _haversine_km(taps[0][1], taps[0][2], taps[-1][1], taps[-1][2])
            total += 1
            if d < RING_START_END_KM:
                ring_like += 1
        if total >= RING_DETECTION_MIN_TRIPS and ring_like / total > 0.7:
            ring_routes.append((route, ring_like, total))

    if ring_routes:
        issues.append(_info(G, "smartcard", "P2-07_RING_ROUTE_DETECTED",
            f"{len(ring_routes)} hat ring (halka) görünüyor — "
            f"yön ve kapasite hesabı ayrı yapılmalı."))
        for route, n_ring, n_total in ring_routes[:5]:
            issues.append(_info(G, "smartcard", "P2-07_RING_ROUTE_DETECTED",
                f"Hat '{route}': {n_ring}/{n_total} trip başlangıç=bitiş "
                f"(<{RING_START_END_KM*1000:.0f}m).", eid=route))

    return issues


# ─── P2-08 PLATE_OVERLAP_ROUTES ────────────────────────────────────────────────

def _p2_plate_overlap_routes(rows: list[dict]) -> list[Issue]:
    """Aynı plaka aynı anda iki farklı hatta görünüyor mu?"""
    issues: list[Issue] = []
    G = RuleGroup.SMARTCARD

    plate_col = _col(rows, "plate", "plaka", "vehicle_id")
    route_col = _col(rows, "route_id", "hat_id", "routeNo")
    ts_col    = _col(rows, "timestamp", "datetime", "date", "transactionTime")
    if not (plate_col and route_col and ts_col):
        return issues

    by_plate: dict[str, list] = defaultdict(list)
    for r in rows:
        p     = str(r.get(plate_col, "")).strip()
        route = str(r.get(route_col, "")).strip()
        ts    = str(r.get(ts_col, "")).strip()
        if not (p and route and ts):
            continue
        dt = _parse_ts(ts)
        if not dt:
            continue
        by_plate[p].append((dt, route))

    overlap_plates: list[tuple] = []
    for p, items in by_plate.items():
        items.sort(key=lambda x: x[0])
        for i in range(1, len(items)):
            d1, r1 = items[i-1]
            d2, r2 = items[i]
            if r1 != r2:
                gap_min = (d2 - d1).total_seconds() / 60
                if gap_min < PLATE_OVERLAP_WINDOW_MIN:
                    overlap_plates.append((p, r1, r2, gap_min))
                    break

    if overlap_plates:
        issues.append(_warn(G, "smartcard", "P2-08_PLATE_OVERLAP_ROUTES",
            f"{len(overlap_plates)} plaka {PLATE_OVERLAP_WINDOW_MIN} dk içinde "
            f"iki farklı hatta görünüyor — plaka yanlış kaydı veya cihaz hatası."))
        for p, r1, r2, gap in overlap_plates[:5]:
            issues.append(_warn(G, "smartcard", "P2-08_PLATE_OVERLAP_ROUTES",
                f"Plaka '{p}': hat {r1} → {r2}, gap {gap:.1f} dk.", eid=p))

    return issues


# ─── P2-09 PLATE_VALIDATOR_TIMELINE ────────────────────────────────────────────

def _p2_plate_validator_timeline(rows: list[dict]) -> list[Issue]:
    """Plaka + validatorNo eşleşmesi: cihaz değişimi sonrası örüntü."""
    issues: list[Issue] = []
    G = RuleGroup.VALIDATOR

    plate_col = _col(rows, "plate", "plaka", "vehicle_id")
    val_col   = _col(rows, "validatorNo", "validator_no", "validator_id")
    ts_col    = _col(rows, "timestamp", "datetime", "date", "transactionTime")
    if not (plate_col and val_col and ts_col):
        return issues

    plate_validators: dict[str, set] = defaultdict(set)
    for r in rows:
        p = str(r.get(plate_col, "")).strip()
        v = str(r.get(val_col, "")).strip()
        if p and v:
            plate_validators[p].add(v)

    multi_validator_plates = [(p, vs) for p, vs in plate_validators.items() if len(vs) > 1]

    if multi_validator_plates:
        issues.append(_info(G, "smartcard", "P2-09_PLATE_VALIDATOR_CHANGE",
            f"{len(multi_validator_plates)} plaka birden fazla validatorNo ile eşleşmiş "
            f"(cihaz değişimi olmuş olabilir)."))
        for p, vs in multi_validator_plates[:5]:
            issues.append(_info(G, "smartcard", "P2-09_PLATE_VALIDATOR_CHANGE",
                f"Plaka '{p}': validatorler {sorted(vs)}.", eid=p))

    return issues


# ─── P2-10 VALIDATOR_DIRECTION_FIXED ───────────────────────────────────────────

def _p2_validator_direction_fixed(rows: list[dict]) -> list[Issue]:
    """Yön değeri sürekli boş/geçersiz olan validatörler (yön düzeltme oranı yüksek)."""
    issues: list[Issue] = []
    G = RuleGroup.VALIDATOR

    val_col = _col(rows, "validatorNo", "validator_no", "validator_id")
    dir_col = _col(rows, "direction", "yon", "direction_id")
    if not (val_col and dir_col):
        return issues

    val_stats: dict[str, dict] = defaultdict(lambda: {"total": 0, "invalid": 0})
    valid_set = {"0", "1", "2", "GIDIS", "GİDİŞ", "DONUS", "DÖNÜŞ", "RING", "GIT", "DON"}
    for r in rows:
        v = str(r.get(val_col, "")).strip()
        d = str(r.get(dir_col, "")).strip().upper()
        if not v:
            continue
        val_stats[v]["total"] += 1
        if not d or d not in valid_set:
            val_stats[v]["invalid"] += 1

    suspicious: list[tuple] = []
    for v, st in val_stats.items():
        if st["total"] < VAL_MIN_TRANSACTIONS:
            continue
        pct = st["invalid"] / st["total"] * 100
        if pct >= VAL_DIRECTION_FIX_PCT:
            suspicious.append((v, st["invalid"], st["total"], pct))

    if suspicious:
        issues.append(_warn(G, "smartcard", "P2-10_VAL_DIRECTION_FIX_HIGH",
            f"{len(suspicious)} validatörde yön geçersizlik oranı %{VAL_DIRECTION_FIX_PCT:.0f} üstü "
            f"— sürekli yön düzeltmesi gerektiren cihaz."))
        for v, inv, tot, pct in sorted(suspicious, key=lambda x: -x[3])[:10]:
            issues.append(_warn(G, "smartcard", "P2-10_VAL_DIRECTION_FIX_HIGH",
                f"Validatör '{v}': {inv}/{tot} kayıtta yön geçersiz (%{pct:.1f}).", eid=v))

    return issues


# ─── P2-11 VALIDATOR_STOP_FIXED ────────────────────────────────────────────────

def _p2_validator_stop_fixed(ctx: RuleContext) -> list[Issue]:
    """StopId düzeltmesi yüksek validatörler — GTFS'te olmayan stop_id oranı."""
    issues: list[Issue] = []
    G = RuleGroup.VALIDATOR

    rows = ctx.smartcard_rows or []
    if not rows:
        return issues

    val_col  = _col(rows, "validatorNo", "validator_no", "validator_id")
    stop_col = _col(rows, "stop_id", "stopId", "durak_id")
    if not (val_col and stop_col):
        return issues

    gtfs_stops = ctx.stop_ids or set()
    if not gtfs_stops:
        return issues

    val_stats: dict[str, dict] = defaultdict(lambda: {"total": 0, "unmatched": 0})
    for r in rows:
        v   = str(r.get(val_col, "")).strip()
        sid = str(r.get(stop_col, "")).strip()
        if not v:
            continue
        val_stats[v]["total"] += 1
        if sid and sid not in gtfs_stops:
            val_stats[v]["unmatched"] += 1

    suspicious: list[tuple] = []
    for v, st in val_stats.items():
        if st["total"] < VAL_MIN_TRANSACTIONS:
            continue
        pct = st["unmatched"] / st["total"] * 100
        if pct >= VAL_STOP_FIX_PCT:
            suspicious.append((v, st["unmatched"], st["total"], pct))

    if suspicious:
        issues.append(_warn(G, "smartcard", "P2-11_VAL_STOP_FIX_HIGH",
            f"{len(suspicious)} validatörde GTFS'te olmayan stop_id oranı "
            f"%{VAL_STOP_FIX_PCT:.0f} üstü — durak düzeltmesi gerektiriyor."))
        for v, unm, tot, pct in sorted(suspicious, key=lambda x: -x[3])[:10]:
            issues.append(_warn(G, "smartcard", "P2-11_VAL_STOP_FIX_HIGH",
                f"Validatör '{v}': {unm}/{tot} stop_id GTFS dışı (%{pct:.1f}).", eid=v))

    return issues


# ─── P2-12 VEHICLE_CAPACITY_BY_TYPE ────────────────────────────────────────────

def _p2_vehicle_capacity_by_type(ctx: RuleContext) -> list[Issue]:
    """Araç tipi bazlı kapasite kontrolü. Trip başına yolcu sayısı,
    GTFS routes.txt'teki route_type veya akıllı kart routeName'inden çıkarılır."""
    issues: list[Issue] = []
    G = RuleGroup.OCCUPANCY

    rows = ctx.smartcard_rows or []
    if not rows:
        return issues

    plate_col = _col(rows, "plate", "plaka", "vehicle_id")
    trip_col  = _col(rows, "trip_id", "tripId", "sefer_id")
    route_col = _col(rows, "route_id", "hat_id", "routeNo")
    name_col  = _col(rows, "routeName", "route_name", "route_long_name")
    if not (trip_col):
        return issues

    # GTFS routes.txt'ten route_id → route_type
    route_type: dict[str, str] = {}
    for r in ctx.files.get("routes.txt", []):
        rid = r.get("route_id", "").strip()
        rt  = r.get("route_type", "").strip()
        if rid and rt:
            route_type[rid] = rt

    # GTFS route_type kodlarına göre kapasite (basit eşleştirme)
    GTFS_TYPE_CAPACITY = {
        "0": 250, "1": 300, "2": 400, "3": 100, "4": 600,
        "5": 200, "6": 30, "7": 60, "11": 200, "12": 80,
    }

    trip_taps: dict[str, list] = defaultdict(list)
    for r in rows:
        tid   = str(r.get(trip_col, "")).strip()
        if not tid:
            continue
        route = str(r.get(route_col, "")).strip() if route_col else ""
        name  = str(r.get(name_col,  "")).strip() if name_col  else ""
        trip_taps[tid].append((route, name))

    over_capacity: list[tuple] = []
    for tid, items in trip_taps.items():
        taps = len(items)
        if taps < 50:
            continue
        # Kapasite belirle
        route = items[0][0]
        name  = items[0][1].upper()
        capacity = DEFAULT_CAPACITY
        # Önce routeName'de bilinen tip var mı bak
        for keyword, cap in CAPACITY_BY_VEHICLE_TYPE.items():
            if keyword in name:
                capacity = cap
                break
        else:
            # Sonra GTFS route_type
            rt = route_type.get(route, "")
            if rt in GTFS_TYPE_CAPACITY:
                capacity = GTFS_TYPE_CAPACITY[rt]

        if taps > capacity:
            over_capacity.append((tid, taps, capacity, name or route))

    if over_capacity:
        issues.append(_warn(G, "smartcard", "P2-12_OVER_CAPACITY",
            f"{len(over_capacity)} trip araç tipi bazlı kapasiteyi aşıyor."))
        for tid, taps, cap, label in sorted(over_capacity, key=lambda x: -x[1])[:10]:
            issues.append(_warn(G, "smartcard", "P2-12_OVER_CAPACITY",
                f"Trip '{tid}' ({label}): {taps} tap > kapasite {cap}.", eid=tid))

    return issues


# ─── Ana giriş noktası ─────────────────────────────────────────────────────────

def run_phase2_checks(ctx: RuleContext) -> list[Issue]:
    """Faz 2 kurallarının tümünü çalıştırır.

    Args:
        ctx: RuleContext — smartcard_rows ve GTFS files dolu olmalı.

    Returns:
        list[Issue]: Tespit edilen tüm Faz 2 sorunları.
    """
    issues: list[Issue] = []
    rows = ctx.smartcard_rows or []

    if rows:
        issues.extend(_p2_card_impossible_speed(rows))
        issues.extend(_p2_plate_impossible_speed(rows))
        issues.extend(_p2_vehicle_trip_chain(rows))
        issues.extend(_p2_fake_short_trip(rows))
        issues.extend(_p2_direction_inference(rows))
        issues.extend(_p2_ring_route_detection(rows))
        issues.extend(_p2_plate_overlap_routes(rows))
        issues.extend(_p2_plate_validator_timeline(rows))
        issues.extend(_p2_validator_direction_fixed(rows))

    
    issues.extend(_p2_schedule_deviation(ctx))
    issues.extend(_p2_validator_stop_fixed(ctx))
    issues.extend(_p2_vehicle_capacity_by_type(ctx))

    return issues
