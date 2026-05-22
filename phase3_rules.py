"""
phase3_rules.py — Faz 3 GTFS + Akıllı Kart Validator Kuralları

Faz 1 ve Faz 2'nin üzerine inşa edilmiştir. Karmaşık zaman serisi davranışını,
operasyonel konfigürasyon değişimini ve doluluk pipeline çıktısının tamlığını
inceler. Tek bir kayda değil; gün bazlı trende, plaka/cihaz değişim olaylarına
ve eş zamanlı çakışmalara bakar.

Kural kodları (P3-XX):
    P3-01  CONFIG_BREAK_DAY                  Geçiş günü / konfigürasyon kırılması
    P3-02  ALIGHTING_TIME_MISSING            İniş zamanı tüm tahminlerde boş
    P3-03  POST_VALIDATOR_CHANGE_DEGRADATION Cihaz değişimi sonrası kopma örüntüsü
    P3-04  PLATE_ROUTE_SIMULTANEOUS          Aynı plaka aynı dar pencerede iki hatta
"""

from __future__ import annotations
import statistics
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Optional

from rules_engine import (
    Issue, RuleContext, RuleGroup,
    _err, _warn, _info,
    _is_float,
)
from phase1_rules import _col


# ─── Sabitler ──────────────────────────────────────────────────────────────────

# P3-01: konfigürasyon kırılması
CONFIG_BREAK_MIN_DAYS               = 4       # En az 4 gün veri olmalı
CONFIG_BREAK_TRIP_COUNT_PCT         = 30.0    # observed_trip_ids medyanı ≥ %30 fark
CONFIG_BREAK_TAP_SPAN_PCT           = 30.0    # tap span medyanı ≥ %30 fark

# P3-02: alighting_time
ALIGHTING_TIME_FILL_CRITICAL_PCT    = 1.0     # %1'in altı → kritik
ALIGHTING_TIME_FILL_WARN_PCT        = 5.0     # %5'in altı → uyarı
ALIGHTING_TIME_FILL_PARTIAL_PCT     = 50.0    # %50'nin altı → bilgi

# P3-03: validatör değişimi sonrası kopma
POST_CHANGE_MIN_TAPS_BEFORE         = 30      # değişim öncesi en az 30 tap
POST_CHANGE_MIN_TAPS_AFTER          = 30      # değişim sonrası en az 30 tap
POST_CHANGE_ERROR_SPIKE_PCT         = 20.0    # error oranı +20 puan artarsa şüpheli
POST_CHANGE_ERROR_SPIKE_FACTOR      = 2.0     # veya 2x'lenirse

# P3-04: gerçek eş zamanlı plaka
PLATE_SIMULTANEOUS_WINDOW_SEC       = 60      # 60 sn pencere — "anlık" çakışma


# ─── Yardımcılar ───────────────────────────────────────────────────────────────

def _parse_ts(value) -> Optional[datetime]:
    """ISO benzeri timestamp parse. Başarısızsa None."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    for fmt in (
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S.%f",
        "%Y-%m-%d %H:%M:%S.%f",
        "%d.%m.%Y %H:%M:%S",
        "%d/%m/%Y %H:%M:%S",
    ):
        try:
            return datetime.strptime(text[:26], fmt)
        except Exception:
            pass
    try:
        return datetime.fromisoformat(text[:19])
    except Exception:
        return None


def _median(xs: list[float]) -> Optional[float]:
    cleaned = [x for x in xs if x is not None]
    if not cleaned:
        return None
    return statistics.median(cleaned)


def _pct_change(old: float, new: float) -> float:
    """İki sayı arası yüzde değişim (yön korumalı)."""
    if old is None or new is None:
        return 0.0
    if old <= 0:
        return 100.0 if new > 0 else 0.0
    return (new - old) / old * 100.0


# ─── P3-01 CONFIG_BREAK_DAY ────────────────────────────────────────────────────

def _p3_config_break_day(ctx: RuleContext) -> list[Issue]:
    """Yön bazlı gün serisinde `observed_trip_ids` ve `median_tap_span` aynı anda
    önemli ölçüde değişiyorsa validatör/aktarım konfigürasyonu o tarihte
    değişmiş olabilir."""
    issues: list[Issue] = []
    G = RuleGroup.SMARTCARD

    rows = ctx.smartcard_rows or []
    if not rows:
        return issues

    ts_col   = _col(rows, "timestamp", "datetime", "date", "transactionTime")
    trip_col = _col(rows, "trip_id", "tripId", "sefer_id")
    dir_col  = _col(rows, "direction", "yon", "direction_id")
    if not (ts_col and trip_col):
        return issues

    # (gün, yön) -> { trip_id -> [datetime, ...] }
    by_day_dir: dict[tuple[str, str], dict[str, list[datetime]]] = defaultdict(lambda: defaultdict(list))
    for r in rows:
        ts  = str(r.get(ts_col, "")).strip()
        tid = str(r.get(trip_col, "")).strip()
        d   = str(r.get(dir_col, "")).strip() if dir_col else ""
        if not (ts and tid):
            continue
        dt = _parse_ts(ts)
        if not dt:
            continue
        date_key = dt.strftime("%Y-%m-%d")
        by_day_dir[(date_key, d)][tid].append(dt)

    if not by_day_dir:
        return issues

    # Her (gün, yön) için (observed_trip_count, median_tap_span_sec)
    metrics: dict[tuple[str, str], tuple[int, float]] = {}
    for key, trips in by_day_dir.items():
        observed = len(trips)
        spans: list[float] = []
        for _tid, dts in trips.items():
            if len(dts) < 2:
                continue
            dts.sort()
            spans.append((dts[-1] - dts[0]).total_seconds())
        med_span = _median(spans) or 0.0
        metrics[key] = (observed, med_span)

    # Yön bazında günlere böl
    by_dir_days: dict[str, list[tuple[str, int, float]]] = defaultdict(list)
    for (date, d), (obs, span) in metrics.items():
        by_dir_days[d].append((date, obs, span))

    break_days: list[tuple[str, str, str]] = []  # (yön, gün, açıklama)
    for d, items in by_dir_days.items():
        if len(items) < CONFIG_BREAK_MIN_DAYS:
            continue
        items.sort(key=lambda x: x[0])

        # Her aday gün için: önceki günlerin medyanı vs. sonraki günlerin medyanı
        best: Optional[tuple[float, str, str]] = None  # (score, day, desc)
        for i in range(1, len(items) - 1):
            before = items[:i]
            after  = items[i+1:]
            if len(before) < 2 or len(after) < 2:
                continue

            med_obs_before  = _median([x[1] for x in before]) or 0
            med_obs_after   = _median([x[1] for x in after])  or 0
            med_span_before = _median([x[2] for x in before]) or 0.0
            med_span_after  = _median([x[2] for x in after])  or 0.0

            obs_delta_pct  = abs(_pct_change(med_obs_before, med_obs_after))
            span_delta_pct = abs(_pct_change(med_span_before, med_span_after))

            if (obs_delta_pct  >= CONFIG_BREAK_TRIP_COUNT_PCT and
                span_delta_pct >= CONFIG_BREAK_TAP_SPAN_PCT):
                score = obs_delta_pct + span_delta_pct
                cur_date = items[i][0]
                desc = (f"observed_trip_ids medyan {med_obs_before:.0f}→{med_obs_after:.0f} "
                        f"(%{obs_delta_pct:.0f}), tap_span medyan "
                        f"{med_span_before/60:.0f}dk→{med_span_after/60:.0f}dk "
                        f"(%{span_delta_pct:.0f})")
                if best is None or score > best[0]:
                    best = (score, cur_date, desc)
        if best is not None:
            _score, day, desc = best
            dir_label = d or "?"
            break_days.append((dir_label, day, desc))

    if break_days:
        issues.append(_warn(G, "smartcard", "P3-01_CONFIG_BREAK_DAY",
            f"{len(break_days)} yön bazlı seride trip coverage ve tap span aynı anda "
            f"≥%{CONFIG_BREAK_TRIP_COUNT_PCT:.0f} kırılıyor — "
            f"validatör veya aktarım konfigürasyonu değişmiş olabilir."))
        for dlabel, day, desc in break_days[:10]:
            issues.append(_info(G, "smartcard", "P3-01_CONFIG_BREAK_DAY",
                f"Yön '{dlabel}', {day}: {desc}", eid=day))

    return issues


# ─── P3-02 ALIGHTING_TIME_MISSING ──────────────────────────────────────────────

def _p3_alighting_time_missing(ctx: RuleContext) -> list[Issue]:
    """İniş tahmini var ama alighting_time tüm/çoğu kayıtta boş —
    pipeline iniş zamanını hesaplayamıyor demektir."""
    issues: list[Issue] = []
    G = RuleGroup.ALIGHTING

    rows = ctx.occupancy_rows or []
    if not rows:
        return issues

    at_col   = _col(rows, "alighting_time", "alightingTime", "alight_time", "inis_zamani")
    src_col  = _col(rows, "alighting_source", "alightingSource", "alight_source", "inis_kaynak")
    stop_col = _col(rows, "alighting_stop_id", "alightingStop", "alight_stop_id", "inis_durak_id")

    if not at_col:
        # alighting_time kolonu hiç yoksa pipeline bu adımı üretmiyor
        return issues

    valid_sources = {"OBSERVED", "PROBABILISTIC", "TERMINAL",
                     "TERMINAL_NO_DOWNSTREAM", "NEXT_BOARDING"}
    has_pred = 0
    has_time = 0
    for r in rows:
        stop_v = str(r.get(stop_col, "")).strip() if stop_col else ""
        src_v  = str(r.get(src_col,  "")).strip().upper() if src_col else ""
        time_v = str(r.get(at_col,   "")).strip()

        is_pred = bool(stop_v) or (src_v in valid_sources)
        if not is_pred:
            continue
        has_pred += 1
        if time_v and time_v.lower() not in {"none", "null", "nan", "nat"}:
            has_time += 1

    if has_pred == 0:
        return issues

    fill_pct = has_time / has_pred * 100.0

    if fill_pct < ALIGHTING_TIME_FILL_CRITICAL_PCT:
        issues.append(_err(G, "occupancy", "P3-02_ALIGHTING_TIME_EMPTY",
            f"İniş tahminlerinin %{fill_pct:.1f}'inde alighting_time dolu "
            f"({has_time}/{has_pred}) — pipeline iniş zamanını hesaplayamıyor."))
    elif fill_pct < ALIGHTING_TIME_FILL_WARN_PCT:
        issues.append(_warn(G, "occupancy", "P3-02_ALIGHTING_TIME_MISSING",
            f"İniş tahminlerinin yalnızca %{fill_pct:.1f}'inde alighting_time dolu "
            f"({has_time}/{has_pred}); büyük çoğunlukta iniş zamanı yok."))
    elif fill_pct < ALIGHTING_TIME_FILL_PARTIAL_PCT:
        issues.append(_info(G, "occupancy", "P3-02_ALIGHTING_TIME_PARTIAL",
            f"İniş zamanı doluluk oranı %{fill_pct:.1f} ({has_time}/{has_pred}) — "
            f"yalnızca bir kısım kayıtta hesaplanıyor."))

    return issues


# ─── P3-03 POST_VALIDATOR_CHANGE_DEGRADATION ──────────────────────────────────

def _p3_post_validator_change_degradation(rows: list[dict]) -> list[Issue]:
    """Bir plakada validatör değişimi sonrası kalite örüntüsü (eksik koordinat,
    geçersiz yön) bozuluyor mu? P2-09 yalnızca cihaz değişimini saptar; bu
    kural değişim sonrası hata oranı sıçramasını arar."""
    issues: list[Issue] = []
    G = RuleGroup.VALIDATOR

    plate_col = _col(rows, "plate", "plaka", "vehicle_id")
    val_col   = _col(rows, "validatorNo", "validator_no", "validator_id")
    ts_col    = _col(rows, "timestamp", "datetime", "date", "transactionTime")
    lat_col   = _col(rows, "latitude", "lat", "enlem")
    lon_col   = _col(rows, "longitude", "lon", "boylam")
    dir_col   = _col(rows, "direction", "yon", "direction_id")
    if not (plate_col and val_col and ts_col):
        return issues

    valid_dirs = {"0", "1", "GİDİŞ", "GIDIS", "DÖNÜŞ", "DONUS", "RING",
                  "FORWARD", "BACKWARD", "OUTBOUND", "INBOUND"}

    # plate -> [(dt, validator, coord_ok, dir_ok)]
    plate_events: dict[str, list] = defaultdict(list)
    for r in rows:
        p = str(r.get(plate_col, "")).strip()
        v = str(r.get(val_col, "")).strip()
        ts = str(r.get(ts_col, "")).strip()
        if not (p and v and ts):
            continue
        dt = _parse_ts(ts)
        if not dt:
            continue

        lat = r.get(lat_col, "") if lat_col else ""
        lon = r.get(lon_col, "") if lon_col else ""
        coord_ok = False
        if _is_float(lat) and _is_float(lon):
            try:
                la, lo = float(lat), float(lon)
                coord_ok = not (la == 0.0 and lo == 0.0)
            except Exception:
                coord_ok = False

        if dir_col:
            d_raw = str(r.get(dir_col, "")).strip().upper()
            dir_ok = d_raw in valid_dirs
        else:
            dir_ok = True

        plate_events[p].append((dt, v, coord_ok, dir_ok))

    def err_pct(seg: list) -> float:
        n = len(seg)
        if n == 0:
            return 0.0
        bad = sum(1 for x in seg if not x[2] or not x[3])
        return bad / n * 100.0

    degraded: list[tuple] = []
    for p, evs in plate_events.items():
        if len(evs) < POST_CHANGE_MIN_TAPS_BEFORE + POST_CHANGE_MIN_TAPS_AFTER:
            continue
        evs.sort(key=lambda x: x[0])

        # İlk validatör değişim noktası
        change_idx: Optional[int] = None
        for i in range(1, len(evs)):
            if evs[i][1] != evs[i-1][1]:
                change_idx = i
                break
        if change_idx is None:
            continue

        before = evs[:change_idx]
        after  = evs[change_idx:]
        if len(before) < POST_CHANGE_MIN_TAPS_BEFORE or len(after) < POST_CHANGE_MIN_TAPS_AFTER:
            continue

        b_pct = err_pct(before)
        a_pct = err_pct(after)
        delta = a_pct - b_pct
        factor = (a_pct / b_pct) if b_pct > 0 else (10.0 if a_pct > 0 else 0.0)

        if delta >= POST_CHANGE_ERROR_SPIKE_PCT or \
           (b_pct > 0 and factor >= POST_CHANGE_ERROR_SPIKE_FACTOR):
            old_val = before[-1][1]
            new_val = after[0][1]
            change_time = after[0][0]
            degraded.append((p, old_val, new_val, change_time, b_pct, a_pct))

    if degraded:
        issues.append(_warn(G, "smartcard", "P3-03_POST_VALIDATOR_CHANGE_DEGRADATION",
            f"{len(degraded)} plakada validatör değişimi sonrası kalite örüntüsü "
            f"bozuluyor (eksik koord / geçersiz yön oranı sıçraması)."))
        for p, ov, nv, t, b, a in sorted(degraded, key=lambda x: -(x[5]-x[4]))[:10]:
            issues.append(_info(G, "smartcard", "P3-03_POST_VALIDATOR_CHANGE_DEGRADATION",
                f"Plaka '{p}': validatör {ov}→{nv} ({t.strftime('%Y-%m-%d %H:%M')}), "
                f"hata oranı %{b:.1f}→%{a:.1f}.", eid=p))

    return issues


# ─── P3-04 PLATE_ROUTE_SIMULTANEOUS ────────────────────────────────────────────

def _p3_plate_route_simultaneous(rows: list[dict]) -> list[Issue]:
    """Aynı plakada PLATE_SIMULTANEOUS_WINDOW_SEC sn içinde iki farklı hatta basım
    var mı? P2-08 ardışık taplara bakar; bu kural dar zaman penceresi içinde
    GERÇEK eş zamanlı çakışmayı arar (klonlanmış plaka, kolon eşleme hatası)."""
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

    window = timedelta(seconds=PLATE_SIMULTANEOUS_WINDOW_SEC)
    overlaps: list[tuple] = []
    for p, items in by_plate.items():
        if len(items) < 2:
            continue
        items.sort(key=lambda x: x[0])
        found = False
        for i in range(len(items)):
            t_i, r_i = items[i]
            j = i + 1
            while j < len(items) and (items[j][0] - t_i) <= window:
                t_j, r_j = items[j]
                if r_j and r_i and r_j != r_i:
                    delta_sec = (t_j - t_i).total_seconds()
                    overlaps.append((p, r_i, r_j, t_i, delta_sec))
                    found = True
                    break
                j += 1
            if found:
                break  # plaka başına ilk olayı raporla

    if overlaps:
        issues.append(_err(G, "smartcard", "P3-04_PLATE_ROUTE_SIMULTANEOUS",
            f"{len(overlaps)} plakada {PLATE_SIMULTANEOUS_WINDOW_SEC} sn içinde "
            f"iki farklı hatta basım — gerçek eş zamanlı çakışma, klonlama veya "
            f"kolon eşleme hatası."))
        for p, r1, r2, t, dlt in overlaps[:10]:
            issues.append(_warn(G, "smartcard", "P3-04_PLATE_ROUTE_SIMULTANEOUS",
                f"Plaka '{p}': {t.strftime('%Y-%m-%d %H:%M:%S')} hat {r1} → {r2} "
                f"({dlt:.0f} sn arayla).", eid=p))

    return issues


# ─── Ana giriş noktası ─────────────────────────────────────────────────────────

def run_phase3_checks(ctx: RuleContext) -> list[Issue]:
    """Faz 3 kurallarının tümünü çalıştırır.

    Args:
        ctx: RuleContext — smartcard_rows, occupancy_rows ve GTFS files dolu olmalı.

    Returns:
        list[Issue]: Tespit edilen tüm Faz 3 sorunları.
    """
    issues: list[Issue] = []
    rows = ctx.smartcard_rows or []

    if rows:
        issues.extend(_p3_post_validator_change_degradation(rows))
        issues.extend(_p3_plate_route_simultaneous(rows))

    issues.extend(_p3_config_break_day(ctx))
    issues.extend(_p3_alighting_time_missing(ctx))

    return issues
