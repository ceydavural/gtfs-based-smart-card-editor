"""
phase1_rules.py — Faz 1 Akıllı Kart / Validatör Kuralları

Ar-Ge dokümanında "Faz 1" veya faz etiketi olmayan kuralları uygular.
rules_engine.py ana motoruna ek olarak çağrılır.

Kural kodları (P1-XX):
  P1-01  TIMESTAMP_CLUSTERING        — saat tek değere yığılma
  P1-02  DUPLICATE_BOARDING_ROW      — tam satır duplicate (kart+ts+vid+trip+stop)
  P1-03  COORD_OUT_OF_BBOX           — koordinat şehir/ülke sınırı dışı
  P1-04  SC_COORD_NULL_ISLAND        — akıllı kart satırında lat=0,lon=0
  P1-05  COORD_STOP_MISMATCH         — koordinat ↔ stop_id mesafe tutarsız
  P1-06  GPS_FROZEN_VALIDATOR        — validatör hep aynı koordinatı üretiyor
  P1-07  TRIP_ALL_SAME_STOP          — sefer içinde tüm basımlar tek durakta
  P1-08  TRIP_FEW_DISTINCT_STOPS     — seferde çok az farklı durak
  P1-09  DIRECTION_MISSING_INVALID   — yön alanı eksik / standart dışı (SC)
  P1-10  SC_DIRECTION_IMBALANCE      — SC tarafında yön dengesizliği
  P1-11  SC_TRIP_DURATION_ANOMALY    — SC trip süresi sıfır/kısa/uzun
  P1-12  SC_TRIP_ID_REUSE            — tripId farklı plate/saat üzerinde tekrar
  P1-13  SC_STOP_ORDER_BACKWARDS     — SC trip içinde stop_order geri gidiyor
  P1-14  PLATE_FORMAT_INVALID        — plate alanı plaka format şablonuna uymuyor
  P1-15  SHAPE_ID_COVERAGE           — GTFS tripler için shape_id kapsama
  P1-16  COLUMN_DOMAIN_MISMAP        — kolon yanlış eşlenmiş (plaka alanında durak vb.)
  P1-17  RANDOM_OUTLIER_COORD        — örüntüsüz rastgele dış koordinat
  P1-18  TRANSFER_INCONSISTENT       — isTransfer önceki basımla uyumsuz
"""

from __future__ import annotations
import re
from collections import Counter, defaultdict
from datetime import datetime
from typing import Optional

from rules_engine import (
    Issue, RuleContext, RuleGroup,
    _err, _warn, _info,
    _is_float, _is_int, _haversine_km, _time_secs,
)

# ──────────────────────────────────────────────────────────────
# Sabitler
# ──────────────────────────────────────────────────────────────

# Türkiye sınırlarını çevreleyen geniş bounding box (lat, lon)
# Şehir bazlı bbox geçirilmediyse default olarak kullanılır.
DEFAULT_BBOX = (35.5, 42.5, 25.5, 45.0)   # (lat_min, lat_max, lon_min, lon_max)

# Türk plaka format şablonu: "34 ABC 123", "06 AB 1234", "34ABC123"
PLATE_REGEX = re.compile(r"^\s*(\d{2})\s*[A-ZÇĞİÖŞÜ]{1,3}\s*\d{2,4}\s*$",
                         re.IGNORECASE)

# Yön normalizasyonu için kabul edilen değerler
VALID_DIRECTIONS = {
    "0", "1", "GİDİŞ", "GIDIS", "DÖNÜŞ", "DONUS", "RING", "FORWARD", "BACKWARD",
    "G", "D", "OUTBOUND", "INBOUND",
}

# Eşikler
TIMESTAMP_CLUSTER_MIN_COUNT      = 50      # aynı timestamp'a ait satır >= 50
TIMESTAMP_CLUSTER_MIN_PCT        = 1.0     # toplam veri içinde >= %1
COORD_STOP_MISMATCH_KM           = 0.5     # SC koord ↔ GTFS stop > 500 m → uyarı
COORD_STOP_MISMATCH_CRITICAL_KM  = 2.0     # > 2 km → kritik
GPS_FROZEN_MIN_RECORDS           = 20      # en az 20 kayıt olmalı
GPS_FROZEN_UNIQUE_RATIO          = 0.05    # unique koord / total < %5
TRIP_FEW_STOP_THRESHOLD          = 3       # distinct stop < 3
TRIP_FEW_STOP_MIN_TAPS           = 10      # ama tap sayısı >= 10
SC_TRIP_TOO_SHORT_MIN            = 2.0     # dakika
SC_TRIP_TOO_LONG_MIN             = 480.0   # dakika (8 saat)
SC_TRIP_REUSE_GAP_MIN            = 60      # dakika boşluk → reuse adayı
DIRECTION_IMBALANCE_PCT          = 50.0    # min/max oranı < %50
TRANSFER_WINDOW_MIN              = 90      # transfer için max dakika

# ──────────────────────────────────────────────────────────────
# Yardımcılar
# ──────────────────────────────────────────────────────────────

def _col(rows: list[dict], *candidates: str) -> Optional[str]:
    """Satırlardaki olası kolon adlarından ilk bulunan."""
    if not rows:
        return None
    first = rows[0]
    for c in candidates:
        if c in first:
            return c
    return None


def _parse_ts(value: str) -> Optional[datetime]:
    """ISO benzeri timestamp parse. Başarısızsa None."""
    if not value:
        return None
    v = value.strip()
    for fmt in (
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S.%f",
        "%Y-%m-%d %H:%M:%S.%f",
        "%d.%m.%Y %H:%M:%S",
        "%d/%m/%Y %H:%M:%S",
    ):
        try:
            return datetime.strptime(v[:len(fmt)+6 if "%f" in fmt else len(fmt)+0]
                                     if len(v) > 19 else v, fmt[:len(v)])
        except Exception:
            pass
    try:
        return datetime.fromisoformat(v[:19])
    except Exception:
        return None


def _to_float(v) -> Optional[float]:
    try:
        return float(str(v).strip())
    except Exception:
        return None


# ──────────────────────────────────────────────────────────────
# Ana fonksiyon
# ──────────────────────────────────────────────────────────────

def run_phase1_checks(ctx: RuleContext,
                       bbox: tuple = DEFAULT_BBOX) -> list[Issue]:
    """
    Faz 1 ve fazsız kuralları çalıştırır.

    bbox: (lat_min, lat_max, lon_min, lon_max) — şehir bbox geçirilebilir
    """
    issues: list[Issue] = []
    rows = ctx.smartcard_rows or []

    if rows:
        issues.extend(_p1_timestamp_clustering(rows))
        issues.extend(_p1_duplicate_boarding(rows))
        issues.extend(_p1_coord_bbox(rows, bbox))
        issues.extend(_p1_sc_null_island(rows))
        issues.extend(_p1_coord_stop_mismatch(rows, ctx))
        issues.extend(_p1_gps_frozen_validator(rows))
        issues.extend(_p1_trip_stop_diversity(rows))
        issues.extend(_p1_direction_invalid(rows))
        issues.extend(_p1_sc_direction_imbalance(rows, ctx))
        issues.extend(_p1_sc_trip_duration(rows))
        issues.extend(_p1_sc_trip_id_reuse(rows))
        issues.extend(_p1_sc_stop_order_backwards(rows))
        issues.extend(_p1_plate_format(rows))
        issues.extend(_p1_column_domain_mismap(rows))
        issues.extend(_p1_random_outlier_coord(rows, bbox))
        issues.extend(_p1_transfer_consistency(rows))

    # GTFS tarafı kontrolleri
    issues.extend(_p1_shape_id_coverage(ctx))

    return issues


# ──────────────────────────────────────────────────────────────
# P1-01  TIMESTAMP_CLUSTERING
# ──────────────────────────────────────────────────────────────

def _p1_timestamp_clustering(rows: list[dict]) -> list[Issue]:
    """Aynı timestamp değerine yığılan kayıt grupları."""
    issues: list[Issue] = []
    G = RuleGroup.SMARTCARD

    ts_col = _col(rows, "timestamp", "datetime", "time", "zaman",
                  "saat", "boarding_time", "date", "transactionTime", "tap_time")
    if not ts_col:
        return issues

    total = len(rows)
    if total == 0:
        return issues

    ts_counts: Counter = Counter(
        str(r.get(ts_col, "")).strip() for r in rows if str(r.get(ts_col, "")).strip()
    )

    flagged = []
    for ts, cnt in ts_counts.most_common(20):
        pct = cnt / total * 100
        if cnt >= TIMESTAMP_CLUSTER_MIN_COUNT and pct >= TIMESTAMP_CLUSTER_MIN_PCT:
            flagged.append((ts, cnt, pct))

    if flagged:
        top = ", ".join(f"{ts}({cnt:,}, %{pct:.1f})" for ts, cnt, pct in flagged[:5])
        issues.append(_warn(G, "smartcard", "P1-01_TIMESTAMP_CLUSTERING",
            f"{len(flagged)} farklı timestamp değerinde anormal yığılma — "
            f"validatör saati veya batch import şüphesi. "
            f"En çok tekrar edenler: {top}"))

    return issues


# ──────────────────────────────────────────────────────────────
# P1-02  DUPLICATE_BOARDING_ROW
# ──────────────────────────────────────────────────────────────

def _p1_duplicate_boarding(rows: list[dict]) -> list[Issue]:
    """Tam satır duplicate: aynı kart+ts+vid+trip+stop."""
    issues: list[Issue] = []
    G = RuleGroup.SMARTCARD

    card_col = _col(rows, "card_id", "masked_card_id", "kart_id", "mifareId")
    ts_col   = _col(rows, "timestamp", "datetime", "time", "zaman", "boarding_time", "date", "transactionTime")
    val_col  = _col(rows, "validatorNo", "validator_no", "validator_id")
    trip_col = _col(rows, "trip_id", "tripId", "sefer_id")
    stop_col = _col(rows, "stop_id", "stopId", "durak_id")

    if not (card_col and ts_col):
        return issues

    keys: Counter = Counter()
    for r in rows:
        key = (
            str(r.get(card_col, "")).strip(),
            str(r.get(ts_col, "")).strip(),
            str(r.get(val_col, "")).strip() if val_col else "",
            str(r.get(trip_col, "")).strip() if trip_col else "",
            str(r.get(stop_col, "")).strip() if stop_col else "",
        )
        if key[0] and key[1]:
            keys[key] += 1

    dups = [(k, c) for k, c in keys.items() if c > 1]
    if dups:
        total_dup_rows = sum(c - 1 for _, c in dups)
        issues.append(_err(G, "smartcard", "P1-02_DUPLICATE_BOARDING_ROW",
            f"{len(dups)} farklı (kart+zaman+validatör+sefer+durak) kombinasyonu "
            f"birden fazla satırda tekrar ediyor — toplam {total_dup_rows} fazla satır."))

        # Örnekler (ilk 5)
        for (card, ts, vid, trip, stop), cnt in sorted(dups,
                                                       key=lambda x: -x[1])[:5]:
            issues.append(_info(G, "smartcard", "P1-02_DUPLICATE_BOARDING_ROW",
                f"Kart '{card}' @ {ts} (val={vid}, trip={trip}, stop={stop}) "
                f"= {cnt} kayıt.", eid=card))

    return issues


# ──────────────────────────────────────────────────────────────
# P1-03  COORD_OUT_OF_BBOX
# ──────────────────────────────────────────────────────────────

def _p1_coord_bbox(rows: list[dict], bbox: tuple) -> list[Issue]:
    """Koordinat şehir/ülke bounding box dışında."""
    issues: list[Issue] = []
    G = RuleGroup.SMARTCARD
    lat_min, lat_max, lon_min, lon_max = bbox

    lat_col = _col(rows, "latitude", "lat", "enlem")
    lon_col = _col(rows, "longitude", "lon", "boylam")
    val_col = _col(rows, "validatorNo", "validator_no", "validator_id")
    if not (lat_col and lon_col):
        return issues

    by_validator: Counter = Counter()
    total_outside = 0
    total = 0
    for r in rows:
        lat = _to_float(r.get(lat_col, ""))
        lon = _to_float(r.get(lon_col, ""))
        if lat is None or lon is None:
            continue
        if lat == 0.0 and lon == 0.0:
            continue   # P1-04'de ayrıca işleniyor
        total += 1
        if not (lat_min <= lat <= lat_max and lon_min <= lon <= lon_max):
            total_outside += 1
            vid = str(r.get(val_col, "")).strip() if val_col else "?"
            by_validator[vid] += 1

    if total == 0:
        return issues

    pct = total_outside / total * 100
    if total_outside == 0:
        return issues
    if pct >= 5:
        sev = "ERROR"
    elif pct >= 1:
        sev = "WARNING"
    else:
        sev = "INFO"

    msg = (f"{total_outside:,} / {total:,} basım kabul edilen bbox "
           f"[lat {lat_min}-{lat_max}, lon {lon_min}-{lon_max}] dışında "
           f"(%{pct:.2f}).")
    if sev == "ERROR":
        issues.append(_err(G, "smartcard", "P1-03_COORD_OUT_OF_BBOX", msg))
    elif sev == "WARNING":
        issues.append(_warn(G, "smartcard", "P1-03_COORD_OUT_OF_BBOX", msg))
    else:
        issues.append(_info(G, "smartcard", "P1-03_COORD_OUT_OF_BBOX", msg))

    # Validatör kümeleme: belirli cihazlarda yoğunlaşıyor mu
    if by_validator:
        top = by_validator.most_common(5)
        if top and top[0][1] >= 10:
            top_str = ", ".join(f"{v}({c})" for v, c in top)
            issues.append(_warn(G, "smartcard", "P1-03_COORD_OUT_OF_BBOX_BY_VALIDATOR",
                f"Bbox dışı basımlar belirli validatörlerde yoğunlaşıyor: {top_str}"))

    return issues


# ──────────────────────────────────────────────────────────────
# P1-04  SC_COORD_NULL_ISLAND
# ──────────────────────────────────────────────────────────────

def _p1_sc_null_island(rows: list[dict]) -> list[Issue]:
    """Akıllı kart satırında lat=0, lon=0 (koordinat hiç gelmemiş)."""
    issues: list[Issue] = []
    G = RuleGroup.SMARTCARD

    lat_col = _col(rows, "latitude", "lat", "enlem")
    lon_col = _col(rows, "longitude", "lon", "boylam")
    val_col = _col(rows, "validatorNo", "validator_no", "validator_id")
    if not (lat_col and lon_col):
        return issues

    by_validator: Counter = Counter()
    total = 0
    for r in rows:
        lat = _to_float(r.get(lat_col, ""))
        lon = _to_float(r.get(lon_col, ""))
        if lat == 0.0 and lon == 0.0:
            total += 1
            vid = str(r.get(val_col, "")).strip() if val_col else "?"
            by_validator[vid] += 1

    if total == 0:
        return issues

    pct = total / len(rows) * 100
    sev_fn = _err if pct >= 5 else _warn
    issues.append(sev_fn(G, "smartcard", "P1-04_SC_COORD_NULL_ISLAND",
        f"{total:,} basımda koordinat (0,0) — GPS hiç gelmemiş (%{pct:.2f})."))

    if by_validator:
        top = by_validator.most_common(5)
        if top[0][1] >= 5:
            top_str = ", ".join(f"{v}({c})" for v, c in top)
            issues.append(_warn(G, "smartcard", "P1-04_NULL_ISLAND_BY_VALIDATOR",
                f"(0,0) basımları validatör bazında: {top_str}"))

    return issues


# ──────────────────────────────────────────────────────────────
# P1-05  COORD_STOP_MISMATCH
# ──────────────────────────────────────────────────────────────

def _p1_coord_stop_mismatch(rows: list[dict], ctx: RuleContext) -> list[Issue]:
    """SC koordinatı ile GTFS stop_id koordinatı arasındaki mesafe."""
    issues: list[Issue] = []
    G = RuleGroup.SMARTCARD

    # GTFS stop koordinat sözlüğü
    stop_coords: dict[str, tuple] = {}
    for r in ctx.rows("stops.txt"):
        sid = r.get("stop_id", "").strip()
        lat, lon = _to_float(r.get("stop_lat", "")), _to_float(r.get("stop_lon", ""))
        if sid and lat is not None and lon is not None:
            stop_coords[sid] = (lat, lon)

    if not stop_coords:
        return issues

    lat_col  = _col(rows, "latitude", "lat", "enlem")
    lon_col  = _col(rows, "longitude", "lon", "boylam")
    stop_col = _col(rows, "stop_id", "stopId", "durak_id")
    val_col  = _col(rows, "validatorNo", "validator_no", "validator_id")
    if not (lat_col and lon_col and stop_col):
        return issues

    mismatches = 0
    criticals  = 0
    checked    = 0
    by_validator: Counter = Counter()

    for r in rows:
        sid = str(r.get(stop_col, "")).strip()
        if not sid or sid not in stop_coords:
            continue
        lat = _to_float(r.get(lat_col, ""))
        lon = _to_float(r.get(lon_col, ""))
        if lat is None or lon is None or (lat == 0.0 and lon == 0.0):
            continue
        gs_lat, gs_lon = stop_coords[sid]
        d = _haversine_km(lat, lon, gs_lat, gs_lon)
        checked += 1
        if d >= COORD_STOP_MISMATCH_CRITICAL_KM:
            criticals += 1
            vid = str(r.get(val_col, "")).strip() if val_col else "?"
            by_validator[vid] += 1
        elif d >= COORD_STOP_MISMATCH_KM:
            mismatches += 1

    if checked == 0:
        return issues

    if criticals:
        pct = criticals / checked * 100
        issues.append(_err(G, "smartcard", "P1-05_COORD_STOP_MISMATCH",
            f"{criticals:,} basımda koordinat ile stop_id arası "
            f">{COORD_STOP_MISMATCH_CRITICAL_KM} km (%{pct:.2f}, KRİTİK)."))

    if mismatches:
        pct = mismatches / checked * 100
        issues.append(_warn(G, "smartcard", "P1-05_COORD_STOP_MISMATCH",
            f"{mismatches:,} basımda koordinat ile stop_id arası "
            f"{COORD_STOP_MISMATCH_KM}-{COORD_STOP_MISMATCH_CRITICAL_KM} km "
            f"(%{pct:.2f})."))

    if by_validator:
        top = by_validator.most_common(5)
        if top[0][1] >= 5:
            top_str = ", ".join(f"{v}({c})" for v, c in top)
            issues.append(_warn(G, "smartcard",
                "P1-05_COORD_STOP_MISMATCH_BY_VALIDATOR",
                f"Koord-stop tutarsızlığı belirli validatörlerde yoğun: {top_str}"))

    return issues


# ──────────────────────────────────────────────────────────────
# P1-06  GPS_FROZEN_VALIDATOR
# ──────────────────────────────────────────────────────────────

def _p1_gps_frozen_validator(rows: list[dict]) -> list[Issue]:
    """Validatör için unique koordinat sayısı çok düşük (GPS donmuş)."""
    issues: list[Issue] = []
    G = RuleGroup.VALIDATOR

    val_col = _col(rows, "validatorNo", "validator_no", "validator_id")
    lat_col = _col(rows, "latitude", "lat", "enlem")
    lon_col = _col(rows, "longitude", "lon", "boylam")
    if not (val_col and lat_col and lon_col):
        return issues

    coords_per_val: dict[str, list] = defaultdict(list)
    for r in rows:
        vid = str(r.get(val_col, "")).strip()
        lat = _to_float(r.get(lat_col, ""))
        lon = _to_float(r.get(lon_col, ""))
        if not vid or lat is None or lon is None:
            continue
        if lat == 0.0 and lon == 0.0:
            continue
        coords_per_val[vid].append((round(lat, 5), round(lon, 5)))

    for vid, coords in coords_per_val.items():
        n = len(coords)
        if n < GPS_FROZEN_MIN_RECORDS:
            continue
        unique = len(set(coords))
        ratio = unique / n
        if ratio < GPS_FROZEN_UNIQUE_RATIO:
            top_coord = Counter(coords).most_common(1)[0]
            issues.append(_err(G, "smartcard", "P1-06_GPS_FROZEN_VALIDATOR",
                f"Validatör {vid}: {n:,} kayıttan sadece {unique} benzersiz koordinat "
                f"(%{ratio*100:.1f}) — GPS donmuş. En çok tekrar eden: "
                f"{top_coord[0]} ({top_coord[1]} kez).",
                eid=vid))

    return issues


# ──────────────────────────────────────────────────────────────
# P1-07 & P1-08  TRIP_STOP_DIVERSITY
# ──────────────────────────────────────────────────────────────

def _p1_trip_stop_diversity(rows: list[dict]) -> list[Issue]:
    """Sefer içinde durak çeşitliliği analizi."""
    issues: list[Issue] = []
    G = RuleGroup.SMARTCARD

    trip_col = _col(rows, "trip_id", "tripId", "sefer_id")
    stop_col = _col(rows, "stop_id", "stopId", "durak_id")
    if not (trip_col and stop_col):
        return issues

    trip_stops: dict[str, list] = defaultdict(list)
    for r in rows:
        tid = str(r.get(trip_col, "")).strip()
        sid = str(r.get(stop_col, "")).strip()
        if tid and sid:
            trip_stops[tid].append(sid)

    single_stop_trips = []
    few_stop_trips    = []

    for tid, stops in trip_stops.items():
        n = len(stops)
        distinct = len(set(stops))
        if n >= TRIP_FEW_STOP_MIN_TAPS:
            if distinct == 1:
                single_stop_trips.append((tid, n, stops[0]))
            elif distinct < TRIP_FEW_STOP_THRESHOLD:
                few_stop_trips.append((tid, n, distinct))

    if single_stop_trips:
        issues.append(_err(G, "smartcard", "P1-07_TRIP_ALL_SAME_STOP",
            f"{len(single_stop_trips)} seferde tüm basımlar tek durakta. "
            f"Örnek (ilk 3):"))
        for tid, n, sid in single_stop_trips[:3]:
            issues.append(_err(G, "smartcard", "P1-07_TRIP_ALL_SAME_STOP",
                f"Trip '{tid}': {n} basımın hepsi durak '{sid}'.",
                eid=tid))

    if few_stop_trips:
        issues.append(_warn(G, "smartcard", "P1-08_TRIP_FEW_DISTINCT_STOPS",
            f"{len(few_stop_trips)} seferde durak çeşitliliği düşük "
            f"(distinct < {TRIP_FEW_STOP_THRESHOLD}, tap >= {TRIP_FEW_STOP_MIN_TAPS})."))
        for tid, n, distinct in few_stop_trips[:5]:
            issues.append(_info(G, "smartcard", "P1-08_TRIP_FEW_DISTINCT_STOPS",
                f"Trip '{tid}': {n} basım, sadece {distinct} farklı durak.",
                eid=tid))

    return issues


# ──────────────────────────────────────────────────────────────
# P1-09  DIRECTION_MISSING_INVALID
# ──────────────────────────────────────────────────────────────

def _p1_direction_invalid(rows: list[dict]) -> list[Issue]:
    """SC direction alanı boş veya tanınmayan değer."""
    issues: list[Issue] = []
    G = RuleGroup.SMARTCARD

    dir_col = _col(rows, "direction", "yon", "direction_id", "yön")
    if not dir_col:
        issues.append(_info(G, "smartcard", "P1-09_DIRECTION_MISSING_INVALID",
            "Akıllı kart verisinde 'direction' kolonu yok."))
        return issues

    missing = 0
    invalid: Counter = Counter()
    total   = 0
    for r in rows:
        v = str(r.get(dir_col, "")).strip()
        total += 1
        if not v:
            missing += 1
            continue
        if v.upper() not in VALID_DIRECTIONS:
            invalid[v] += 1

    if total == 0:
        return issues

    if missing:
        pct = missing / total * 100
        sev_fn = _err if pct >= 10 else _warn
        issues.append(sev_fn(G, "smartcard", "P1-09_DIRECTION_MISSING",
            f"{missing:,} basımda yön bilgisi boş (%{pct:.1f})."))

    if invalid:
        top = ", ".join(f"'{v}'({c})" for v, c in invalid.most_common(5))
        total_inv = sum(invalid.values())
        issues.append(_warn(G, "smartcard", "P1-09_DIRECTION_INVALID",
            f"{total_inv:,} basımda tanınmayan yön değeri "
            f"(beklenen: Gidiş/Dönüş/Ring/0/1). En sık görülen: {top}"))

    return issues


# ──────────────────────────────────────────────────────────────
# P1-10  SC_DIRECTION_IMBALANCE
# ──────────────────────────────────────────────────────────────

def _p1_sc_direction_imbalance(rows: list[dict], ctx: RuleContext) -> list[Issue]:
    """SC tarafında hat bazında gidiş/dönüş dengesizliği. GTFS dağılımıyla kıyaslar."""
    issues: list[Issue] = []
    G = RuleGroup.SMARTCARD

    route_col = _col(rows, "route_id", "hat_id", "routeid", "routeNo", "route_no")
    dir_col   = _col(rows, "direction", "yon", "direction_id")
    if not (route_col and dir_col):
        return issues

    # GTFS yön dağılımı
    gtfs_dir: dict[str, Counter] = defaultdict(Counter)
    for r in ctx.rows("trips.txt"):
        rid = r.get("route_id", "").strip()
        did = r.get("direction_id", "").strip()
        if rid:
            gtfs_dir[rid][did] += 1

    sc_dir: dict[str, Counter] = defaultdict(Counter)
    for r in rows:
        rid = str(r.get(route_col, "")).strip()
        d   = str(r.get(dir_col, "")).strip().upper()
        if not rid or not d:
            continue
        # Normalize Turkish direction strings to 0/1
        if d in ("0", "GIDIS", "GİDİŞ", "OUTBOUND", "G", "FORWARD"):
            sc_dir[rid]["0"] += 1
        elif d in ("1", "DONUS", "DÖNÜŞ", "INBOUND", "D", "BACKWARD"):
            sc_dir[rid]["1"] += 1
        elif d == "RING":
            sc_dir[rid]["RING"] += 1
        else:
            sc_dir[rid]["?"] += 1

    for rid, counts in sc_dir.items():
        # Ring hatlar atlanır
        if counts.get("RING", 0) > 0:
            continue
        fwd, back = counts.get("0", 0), counts.get("1", 0)
        total = fwd + back
        if total < 20:
            continue

        # GTFS de tek yön ise atla
        gtfs_counts = gtfs_dir.get(rid, Counter())
        gtfs_fwd, gtfs_back = gtfs_counts.get("0", 0), gtfs_counts.get("1", 0)
        gtfs_one_way = (gtfs_fwd == 0 or gtfs_back == 0)
        if gtfs_one_way:
            continue

        if fwd == 0 or back == 0:
            issues.append(_warn(G, "smartcard", "P1-10_SC_DIRECTION_ONE_WAY",
                f"Hat '{rid}': SC verisinde sadece tek yön var "
                f"(0:{fwd}, 1:{back}), GTFS çift yön bekliyor.",
                eid=rid))
            continue

        ratio = min(fwd, back) / max(fwd, back) * 100
        if ratio < DIRECTION_IMBALANCE_PCT:
            issues.append(_warn(G, "smartcard", "P1-10_SC_DIRECTION_IMBALANCE",
                f"Hat '{rid}' SC yön oranı dengesiz: 0:{fwd}, 1:{back} "
                f"(oran %{ratio:.0f}).", eid=rid))

    return issues


# ──────────────────────────────────────────────────────────────
# P1-11  SC_TRIP_DURATION_ANOMALY
# ──────────────────────────────────────────────────────────────

def _p1_sc_trip_duration(rows: list[dict]) -> list[Issue]:
    """Akıllı kart trip'lerinin süre dağılımında uçlar."""
    issues: list[Issue] = []
    G = RuleGroup.SMARTCARD

    trip_col = _col(rows, "trip_id", "tripId", "sefer_id")
    ts_col   = _col(rows, "timestamp", "datetime", "time", "boarding_time", "date", "transactionTime")
    if not (trip_col and ts_col):
        return issues

    trip_times: dict[str, list] = defaultdict(list)
    for r in rows:
        tid = str(r.get(trip_col, "")).strip()
        ts  = str(r.get(ts_col, "")).strip()
        if not tid or not ts:
            continue
        try:
            dt = datetime.fromisoformat(ts[:19])
        except Exception:
            continue
        trip_times[tid].append(dt)

    zero, short, long_ = [], [], []
    for tid, times in trip_times.items():
        if len(times) < 2:
            continue
        times.sort()
        dur_min = (times[-1] - times[0]).total_seconds() / 60
        if dur_min == 0:
            zero.append((tid, len(times)))
        elif dur_min < SC_TRIP_TOO_SHORT_MIN:
            short.append((tid, dur_min, len(times)))
        elif dur_min > SC_TRIP_TOO_LONG_MIN:
            long_.append((tid, dur_min, len(times)))

    if zero:
        issues.append(_err(G, "smartcard", "P1-11_SC_TRIP_ZERO_DURATION",
            f"{len(zero)} SC trip'te ilk-son basım aynı saatte (sıfır süreli)."))
        for tid, n in zero[:3]:
            issues.append(_err(G, "smartcard", "P1-11_SC_TRIP_ZERO_DURATION",
                f"Trip '{tid}': {n} basım, sıfır süre.", eid=tid))

    if short:
        issues.append(_warn(G, "smartcard", "P1-11_SC_TRIP_TOO_SHORT",
            f"{len(short)} SC trip < {SC_TRIP_TOO_SHORT_MIN} dk (aşırı kısa)."))
        for tid, dur, n in short[:3]:
            issues.append(_info(G, "smartcard", "P1-11_SC_TRIP_TOO_SHORT",
                f"Trip '{tid}': {dur:.1f} dk, {n} basım.", eid=tid))

    if long_:
        issues.append(_warn(G, "smartcard", "P1-11_SC_TRIP_TOO_LONG",
            f"{len(long_)} SC trip > {SC_TRIP_TOO_LONG_MIN/60:.0f} saat (aşırı uzun)."))
        for tid, dur, n in long_[:3]:
            issues.append(_info(G, "smartcard", "P1-11_SC_TRIP_TOO_LONG",
                f"Trip '{tid}': {dur:.0f} dk, {n} basım.", eid=tid))

    return issues


# ──────────────────────────────────────────────────────────────
# P1-12  SC_TRIP_ID_REUSE
# ──────────────────────────────────────────────────────────────

def _p1_sc_trip_id_reuse(rows: list[dict]) -> list[Issue]:
    """Aynı tripId farklı plate veya zaman bloklarında kullanılmış mı?"""
    issues: list[Issue] = []
    G = RuleGroup.SMARTCARD

    trip_col  = _col(rows, "trip_id", "tripId", "sefer_id")
    plate_col = _col(rows, "plate", "plaka", "vehicle_id", "arac_id")
    ts_col    = _col(rows, "timestamp", "datetime", "time", "boarding_time", "date", "transactionTime")
    if not (trip_col and ts_col):
        return issues

    trip_plates: dict[str, set] = defaultdict(set)
    trip_times: dict[str, list] = defaultdict(list)

    for r in rows:
        tid = str(r.get(trip_col, "")).strip()
        if not tid:
            continue
        if plate_col:
            p = str(r.get(plate_col, "")).strip()
            if p:
                trip_plates[tid].add(p)
        ts = str(r.get(ts_col, "")).strip()
        try:
            dt = datetime.fromisoformat(ts[:19])
            trip_times[tid].append(dt)
        except Exception:
            pass

    multi_plate = [(tid, plates) for tid, plates in trip_plates.items()
                   if len(plates) > 1]
    if multi_plate:
        issues.append(_err(G, "smartcard", "P1-12_TRIP_ID_REUSE_PLATE",
            f"{len(multi_plate)} tripId birden fazla plakada kullanılmış."))
        for tid, plates in multi_plate[:5]:
            issues.append(_err(G, "smartcard", "P1-12_TRIP_ID_REUSE_PLATE",
                f"Trip '{tid}': plakalar {sorted(plates)}.", eid=tid))

    # Zaman boşluğu (60+ dk) kontrolü
    big_gap_trips = []
    for tid, times in trip_times.items():
        if len(times) < 2:
            continue
        times.sort()
        for i in range(len(times) - 1):
            gap = (times[i+1] - times[i]).total_seconds() / 60
            if gap > SC_TRIP_REUSE_GAP_MIN:
                big_gap_trips.append((tid, gap))
                break

    if big_gap_trips:
        issues.append(_warn(G, "smartcard", "P1-12_TRIP_ID_REUSE_GAP",
            f"{len(big_gap_trips)} tripId içinde {SC_TRIP_REUSE_GAP_MIN}+ dk boşluk "
            f"(aynı tripId iki farklı sefere yayılmış olabilir)."))
        for tid, gap in big_gap_trips[:5]:
            issues.append(_info(G, "smartcard", "P1-12_TRIP_ID_REUSE_GAP",
                f"Trip '{tid}': iç boşluk {gap:.0f} dk.", eid=tid))

    return issues


# ──────────────────────────────────────────────────────────────
# P1-13  SC_STOP_ORDER_BACKWARDS
# ──────────────────────────────────────────────────────────────

def _p1_sc_stop_order_backwards(rows: list[dict]) -> list[Issue]:
    """Aynı SC trip içinde stop_order geriye gidiyor."""
    issues: list[Issue] = []
    G = RuleGroup.SMARTCARD

    trip_col  = _col(rows, "trip_id", "tripId", "sefer_id")
    order_col = _col(rows, "stop_order", "stopOrder", "stop_sequence", "stopSequence",
                     "durak_sira", "siralama")
    ts_col    = _col(rows, "timestamp", "datetime", "time", "boarding_time", "date", "transactionTime")
    if not (trip_col and order_col and ts_col):
        return issues

    trip_seq: dict[str, list] = defaultdict(list)
    for r in rows:
        tid = str(r.get(trip_col, "")).strip()
        ts  = str(r.get(ts_col, "")).strip()
        try:
            order = int(str(r.get(order_col, "")).strip())
        except Exception:
            continue
        try:
            dt = datetime.fromisoformat(ts[:19])
        except Exception:
            continue
        trip_seq[tid].append((dt, order))

    backwards_trips: list[tuple] = []
    for tid, seq in trip_seq.items():
        if len(seq) < 2:
            continue
        seq.sort()
        negatives = 0
        for i in range(len(seq) - 1):
            if seq[i+1][1] < seq[i][1]:
                negatives += 1
        if negatives >= 2:
            backwards_trips.append((tid, negatives, len(seq)))

    if backwards_trips:
        issues.append(_warn(G, "smartcard", "P1-13_STOP_ORDER_BACKWARDS",
            f"{len(backwards_trips)} SC trip'te stop_order ardışık geri sıçrama içeriyor."))
        for tid, neg, n in backwards_trips[:5]:
            issues.append(_info(G, "smartcard", "P1-13_STOP_ORDER_BACKWARDS",
                f"Trip '{tid}': {neg} negatif geçiş ({n} kayıt).", eid=tid))

    return issues


# ──────────────────────────────────────────────────────────────
# P1-14  PLATE_FORMAT_INVALID
# ──────────────────────────────────────────────────────────────

def _p1_plate_format(rows: list[dict]) -> list[Issue]:
    """plate alanı Türk plaka şablonuna uymuyor."""
    issues: list[Issue] = []
    G = RuleGroup.SMARTCARD

    plate_col = _col(rows, "plate", "plaka", "vehicle_id", "arac_id")
    if not plate_col:
        return issues

    invalid: Counter = Counter()
    total = 0
    for r in rows:
        v = str(r.get(plate_col, "")).strip()
        if not v:
            continue
        total += 1
        if not PLATE_REGEX.match(v):
            invalid[v] += 1

    if total == 0:
        return issues

    inv_total = sum(invalid.values())
    if inv_total == 0:
        return issues
    pct = inv_total / total * 100
    sev_fn = _err if pct >= 5 else _warn

    top = ", ".join(f"'{v}'({c})" for v, c in invalid.most_common(5))
    issues.append(sev_fn(G, "smartcard", "P1-14_PLATE_FORMAT_INVALID",
        f"{inv_total:,} / {total:,} satırda plate format şablonuna uymuyor "
        f"(%{pct:.1f}). Örnek değerler: {top}"))

    return issues


# ──────────────────────────────────────────────────────────────
# P1-15  SHAPE_ID_COVERAGE (GTFS Tutarlılığı)
# ──────────────────────────────────────────────────────────────

def _p1_shape_id_coverage(ctx: RuleContext) -> list[Issue]:
    """GTFS tripleri için shape_id kapsama oranı ve eksik referanslar."""
    issues: list[Issue] = []
    G = RuleGroup.QUALITY

    trips = ctx.rows("trips.txt")
    if not trips:
        return issues

    total = len(trips)
    with_shape = sum(1 for r in trips if r.get("shape_id", "").strip())
    pct = with_shape / total * 100 if total else 0

    if pct < 100:
        sev_fn = _warn if pct < 80 else _info
        issues.append(sev_fn(G, "trips.txt", "P1-15_SHAPE_ID_COVERAGE",
            f"{with_shape}/{total} trip'te shape_id var (%{pct:.0f}). "
            f"Eksik shape_id güzergah geometrisi ile doğrulamayı engeller."))

    if ctx.shape_ids:
        unknown_shapes = set()
        for r in trips:
            sh = r.get("shape_id", "").strip()
            if sh and sh not in ctx.shape_ids:
                unknown_shapes.add(sh)
        if unknown_shapes:
            sample = ", ".join(sorted(unknown_shapes)[:5])
            issues.append(_err(G, "trips.txt", "P1-15_SHAPE_ID_UNKNOWN",
                f"{len(unknown_shapes)} trip'te shape_id shapes.txt'te tanımsız. "
                f"Örnekler: {sample}"))

    return issues


# ──────────────────────────────────────────────────────────────
# P1-16  COLUMN_DOMAIN_MISMAP
# ──────────────────────────────────────────────────────────────

def _p1_column_domain_mismap(rows: list[dict]) -> list[Issue]:
    """Plaka alanında durak adı, route alanında araç bilgisi vb."""
    issues: list[Issue] = []
    G = RuleGroup.SMARTCARD

    plate_col = _col(rows, "plate", "plaka", "vehicle_id")
    if plate_col:
        suspicious: Counter = Counter()
        STOP_HINTS = ("DURAK", "STOP", "GARAJ", "TERMINAL", "META",
                      "İSTASYON", "ISTASYON", "OTOGAR")
        for r in rows[:50000]:  # ilk 50K satır yeter
            v = str(r.get(plate_col, "")).strip().upper()
            if not v:
                continue
            if any(h in v for h in STOP_HINTS):
                suspicious[v] += 1
        if suspicious:
            top = ", ".join(f"'{v}'({c})" for v, c in suspicious.most_common(5))
            issues.append(_err(G, "smartcard", "P1-16_COLUMN_DOMAIN_MISMAP",
                f"plate kolonunda durak/terminal benzeri değerler var "
                f"({sum(suspicious.values())} satır) — kolon yanlış eşlenmiş olabilir. "
                f"Örnek: {top}"))

    # route alanında araç plakası örüntüsü
    route_col = _col(rows, "route_id", "hat_id", "routeNo", "route_no")
    if route_col:
        plate_in_route = 0
        for r in rows[:50000]:
            v = str(r.get(route_col, "")).strip()
            if v and PLATE_REGEX.match(v):
                plate_in_route += 1
        if plate_in_route >= 10:
            issues.append(_warn(G, "smartcard", "P1-16_ROUTE_LOOKS_LIKE_PLATE",
                f"route kolonunda {plate_in_route} satır plaka formatına uyuyor — "
                f"kolon karışmış olabilir."))

    return issues


# ──────────────────────────────────────────────────────────────
# P1-17  RANDOM_OUTLIER_COORD
# ──────────────────────────────────────────────────────────────

def _p1_random_outlier_coord(rows: list[dict], bbox: tuple) -> list[Issue]:
    """Bbox dışı koordinatlar herhangi bir örüntü (validator/plate) oluşturmuyor."""
    issues: list[Issue] = []
    G = RuleGroup.SMARTCARD
    lat_min, lat_max, lon_min, lon_max = bbox

    lat_col   = _col(rows, "latitude", "lat", "enlem")
    lon_col   = _col(rows, "longitude", "lon", "boylam")
    val_col   = _col(rows, "validatorNo", "validator_no", "validator_id")
    plate_col = _col(rows, "plate", "plaka", "vehicle_id")
    if not (lat_col and lon_col):
        return issues

    outliers = []
    for r in rows:
        lat = _to_float(r.get(lat_col, ""))
        lon = _to_float(r.get(lon_col, ""))
        if lat is None or lon is None:
            continue
        if lat == 0.0 and lon == 0.0:
            continue
        if not (lat_min <= lat <= lat_max and lon_min <= lon <= lon_max):
            outliers.append(r)

    if not outliers:
        return issues

    val_counter   = Counter(str(r.get(val_col, "?")).strip()   for r in outliers) if val_col else None
    plate_counter = Counter(str(r.get(plate_col, "?")).strip() for r in outliers) if plate_col else None

    total = len(outliers)
    has_pattern = False
    if val_counter:
        top1 = val_counter.most_common(1)[0]
        if top1[1] / total >= 0.30:    # %30+ aynı validatörde toplanıyorsa örüntü
            has_pattern = True
    if plate_counter and not has_pattern:
        top1 = plate_counter.most_common(1)[0]
        if top1[1] / total >= 0.30:
            has_pattern = True

    if not has_pattern:
        issues.append(_warn(G, "smartcard", "P1-17_RANDOM_OUTLIER_COORD",
            f"{total:,} bbox dışı koordinat herhangi bir validatör/plaka örüntüsü "
            f"oluşturmuyor — manuel inceleme kuyruğuna alınması önerilir."))

    return issues


# ──────────────────────────────────────────────────────────────
# P1-18  TRANSFER_INCONSISTENT
# ──────────────────────────────────────────────────────────────

def _p1_transfer_consistency(rows: list[dict]) -> list[Issue]:
    """isTransfer değeri önceki basımla / zaman penceresiyle uyumlu mu?"""
    issues: list[Issue] = []
    G = RuleGroup.SMARTCARD

    card_col  = _col(rows, "card_id", "masked_card_id", "kart_id", "mifareId")
    ts_col    = _col(rows, "timestamp", "datetime", "time", "boarding_time", "date", "transactionTime")
    transfer_col = _col(rows, "isTransfer", "is_transfer", "transfer",
                        "aktarma", "is_aktarma")
    route_col = _col(rows, "route_id", "hat_id", "routeNo")
    if not (card_col and ts_col and transfer_col):
        return issues

    # Kart bazında ardışık basımlar
    by_card: dict[str, list] = defaultdict(list)
    for r in rows:
        card = str(r.get(card_col, "")).strip()
        ts   = str(r.get(ts_col, "")).strip()
        if not card or not ts:
            continue
        try:
            dt = datetime.fromisoformat(ts[:19])
        except Exception:
            continue
        by_card[card].append((dt, r))

    false_positive = 0   # transfer=true ama önceki basım çok eski / hat aynı
    false_negative = 0   # transfer=false ama hat değişmiş ve aktarma penceresinde

    for card, items in by_card.items():
        items.sort(key=lambda x: x[0])
        for i in range(1, len(items)):
            prev_dt, prev_r = items[i-1]
            cur_dt,  cur_r  = items[i]
            gap_min = (cur_dt - prev_dt).total_seconds() / 60
            is_transfer = str(cur_r.get(transfer_col, "")).strip().lower() in (
                "1", "true", "yes", "y", "t", "evet")
            prev_route = str(prev_r.get(route_col, "")).strip() if route_col else ""
            cur_route  = str(cur_r.get(route_col, "")).strip()  if route_col else ""

            # FP: transfer=true ama önceki basım yok / >90 dk önce / aynı hat
            if is_transfer:
                if gap_min > TRANSFER_WINDOW_MIN or (prev_route and prev_route == cur_route):
                    false_positive += 1
            # FN: transfer=false ama hat değişmiş ve <90 dk içinde
            else:
                if (prev_route and cur_route and prev_route != cur_route
                        and gap_min <= TRANSFER_WINDOW_MIN):
                    false_negative += 1

    if false_positive:
        issues.append(_warn(G, "smartcard", "P1-18_TRANSFER_FALSE_POSITIVE",
            f"{false_positive:,} basımda isTransfer=true ama önceki basım "
            f"penceresi dışında veya aynı hatta — yanlış aktarma sınıflaması."))

    if false_negative:
        issues.append(_warn(G, "smartcard", "P1-18_TRANSFER_FALSE_NEGATIVE",
            f"{false_negative:,} basımda hat değişmiş ve aktarma penceresinde "
            f"ama isTransfer=false — aktarma kaçırılmış olabilir."))

    return issues
