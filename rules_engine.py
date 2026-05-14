"""
rules_engine.py — GTFS Kural Motoru

Kural grupları:
  1. STRUCTURE   — dosya varlığı, kolon eksikliği, tip kontrolü
  2. RELATIONS   — referans bütünlüğü (FK kontrolleri)
  3. QUALITY     — veri kalitesi (absürt değerler, hiç uğranmayan duraklar, vs.)
  4. SMARTCARD   — akıllı kart verisi uyum kontrolleri
  5. STATS       — hat bazlı gidiş/dönüş yüzdeleri, istatistik bilgileri

Smartcard kural kodları:
  SC-01  stop_id eşleşmesi
  SC-02  route_id eşleşmesi
  SC-03  trip_id eşleşmesi
  SC-04  GTFS'de var ama kartta hiç görünmeyen stop/route/trip
  SC-05  Anormal kart basım tespiti
  SC-06  Smartcard verisinde "unknown" / boş route_id oranı  ← YENİ
"""

from __future__ import annotations
import re
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from math import radians, sin, cos, sqrt, atan2
from typing import Callable, Optional
from collections import Counter, defaultdict

from schemas import (
    GTFS_SCHEMA, FieldType, FieldDef,
    ROUTE_TYPES, ROUTE_TYPE_NAMES,
    BOOL_VALUES,
)


# ──────────────────────────────────────────────────────────────
# Modeller
# ──────────────────────────────────────────────────────────────

class RuleGroup(Enum):
    STRUCTURE  = "structure"
    RELATIONS  = "relations"
    QUALITY    = "quality"
    SMARTCARD  = "smartcard"
    STATS      = "stats"
    VALIDATOR  = "validator"
    OCCUPANCY  = "occupancy"
    ALIGHTING  = "alighting"


@dataclass
class Issue:
    severity:  str
    group:     RuleGroup
    file:      str
    rule_id:   str
    message:   str
    row:       Optional[int] = None
    column:    Optional[str] = None
    entity_id: Optional[str] = None


@dataclass
class RuleContext:
    files:       dict[str, list[dict]] = field(default_factory=dict)
    stop_ids:    set[str] = field(default_factory=set)
    route_ids:   set[str] = field(default_factory=set)
    trip_ids:    set[str] = field(default_factory=set)
    service_ids: set[str] = field(default_factory=set)
    shape_ids:   set[str] = field(default_factory=set)
    agency_ids:  set[str] = field(default_factory=set)
    smartcard_stop_ids:   set[str] = field(default_factory=set)
    smartcard_route_ids:  set[str] = field(default_factory=set)
    smartcard_trip_ids:   set[str] = field(default_factory=set)
    # Raw smartcard rows for anomaly detection (list of dicts)
    smartcard_rows: list[dict] = field(default_factory=list)
    # Trip-bazlı doluluk satırları (max_onboard, ridership, is_gtfs_trip, ...)
    occupancy_rows: list[dict] = field(default_factory=list)

    def rows(self, fname: str) -> list[dict]:
        return self.files.get(fname, [])


# ──────────────────────────────────────────────────────────────
# Yardımcılar
# ──────────────────────────────────────────────────────────────

def _issue(sev, grp, file, rule_id, msg, row=None, col=None, eid=None):
    return Issue(sev, grp, file, rule_id, msg, row, col, eid)

def _err( g, f, r, m, row=None, col=None, eid=None): return _issue("ERROR",   g, f, r, m, row, col, eid)
def _warn(g, f, r, m, row=None, col=None, eid=None): return _issue("WARNING", g, f, r, m, row, col, eid)
def _info(g, f, r, m, row=None, col=None, eid=None): return _issue("INFO",    g, f, r, m, row, col, eid)

def _is_float(v):
    try: float(str(v).strip()); return True
    except: return False

def _is_int(v):
    try: int(str(v).strip()); return True
    except: return False

def _is_valid_date(v):
    try: datetime.strptime(str(v).strip(), "%Y%m%d"); return True
    except: return False

def _is_valid_time(v):
    parts = str(v).strip().split(":")
    if len(parts) != 3: return False
    try:
        h, m, s = int(parts[0]), int(parts[1]), int(parts[2])
        return h >= 0 and 0 <= m < 60 and 0 <= s < 60
    except: return False

def _time_secs(v) -> Optional[int]:
    if not _is_valid_time(v): return None
    h, m, s = map(int, str(v).strip().split(":"))
    return h*3600 + m*60 + s

def _is_valid_color(v): return bool(re.fullmatch(r"[0-9A-Fa-f]{6}", str(v).strip()))
def _is_valid_url(v):   return str(v).strip().startswith(("http://","https://"))
def _is_valid_email(v): return bool(re.fullmatch(r"[^@]+@[^@]+\.[^@]+", str(v).strip()))

def _haversine_km(lat1, lon1, lat2, lon2):
    R = 6371.0
    dlat, dlon = radians(lat2-lat1), radians(lon2-lon1)
    a = sin(dlat/2)**2 + cos(radians(lat1))*cos(radians(lat2))*sin(dlon/2)**2
    return R * 2 * atan2(sqrt(a), sqrt(1-a))

def _check_field_type(value: str, fdef: FieldDef) -> Optional[str]:
    v = value.strip()
    if not v: return None
    ft = fdef.type
    if ft == FieldType.FLOAT:
        if not _is_float(v): return f"Sayısal değer bekleniyor: '{v}'"
    elif ft == FieldType.INTEGER:
        if not _is_int(v): return f"Tam sayı bekleniyor: '{v}'"
    elif ft == FieldType.NON_NEG_INT:
        if not _is_int(v): return f"Tam sayı bekleniyor: '{v}'"
        if int(v) < 0: return f"Negatif olamaz: {v}"
    elif ft == FieldType.POSITIVE_INT:
        if not _is_int(v): return f"Tam sayı bekleniyor: '{v}'"
        if int(v) <= 0: return f"Pozitif olmalı: {v}"
    elif ft == FieldType.LATITUDE:
        if not _is_float(v): return f"Enlem sayısal değil: '{v}'"
        if not (-90 <= float(v) <= 90): return f"Enlem [-90,90] dışında: {v}"
    elif ft == FieldType.LONGITUDE:
        if not _is_float(v): return f"Boylam sayısal değil: '{v}'"
        if not (-180 <= float(v) <= 180): return f"Boylam [-180,180] dışında: {v}"
    elif ft == FieldType.COLOR:
        if not _is_valid_color(v): return f"6 haneli HEX bekleniyor: '{v}'"
    elif ft == FieldType.DATE:
        if not _is_valid_date(v): return f"YYYYMMDD formatı bekleniyor: '{v}'"
    elif ft == FieldType.TIME:
        if not _is_valid_time(v): return f"HH:MM:SS formatı bekleniyor: '{v}'"
    elif ft == FieldType.URL:
        if not _is_valid_url(v): return f"Geçerli URL bekleniyor (http/https): '{v}'"
    elif ft == FieldType.EMAIL:
        if not _is_valid_email(v): return f"Geçerli e-posta bekleniyor: '{v}'"
    elif ft == FieldType.BOOL:
        if v not in BOOL_VALUES: return f"0 veya 1 olmalı: '{v}'"
    elif ft == FieldType.ENUM:
        if fdef.enum_values and v not in fdef.enum_values:
            return f"Geçersiz değer '{v}', beklenen: {sorted(fdef.enum_values)}"
    return None


# ══════════════════════════════════════════════════════════════
# GRUP 1 — STRUCTURE
# ══════════════════════════════════════════════════════════════

def run_structure_checks(ctx: RuleContext) -> list[Issue]:
    issues: list[Issue] = []
    G = RuleGroup.STRUCTURE

    has_cal = "calendar.txt" in ctx.files
    has_cd  = "calendar_dates.txt" in ctx.files
    if not has_cal and not has_cd:
        issues.append(_err(G, "feed", "MISSING_CALENDAR",
            "calendar.txt veya calendar_dates.txt dosyalarından en az biri gereklidir."))

    for fname, schema in GTFS_SCHEMA.items():
        if fname not in ctx.files:
            if schema.required:
                issues.append(_err(G, fname, "MISSING_REQUIRED_FILE",
                    f"Zorunlu dosya bulunamadı: {fname}"))
            continue

        rows = ctx.files[fname]
        if not rows:
            issues.append(_warn(G, fname, "EMPTY_FILE",
                "Dosya boş veya yalnızca başlık satırı içeriyor."))
            continue

        headers = set(rows[0].keys())

        for fdef in schema.required_fields:
            if fdef.name not in headers:
                issues.append(_err(G, fname, "MISSING_REQUIRED_COLUMN",
                    f"Zorunlu kolon eksik: '{fdef.name}' — {fdef.description}"))

        for row_idx, row in enumerate(rows, start=2):
            for fdef in schema.fields:
                if fdef.name not in headers:
                    continue
                val = row.get(fdef.name, "")
                if fdef.required and not val.strip():
                    issues.append(_err(G, fname, "MISSING_REQUIRED_VALUE",
                        f"'{fdef.name}' boş olamaz.",
                        row=row_idx, col=fdef.name,
                        eid=row.get(schema.required_fields[0].name if schema.required_fields else "", "")))
                    continue
                if val.strip():
                    err = _check_field_type(val, fdef)
                    if err:
                        issues.append(_err(G, fname, "INVALID_FIELD_TYPE",
                            f"[{fdef.name}] {err}",
                            row=row_idx, col=fdef.name,
                            eid=_entity_id(fname, row)))

        if fname == "routes.txt":
            for ri, row in enumerate(rows, 2):
                if not row.get("route_short_name","").strip() and \
                   not row.get("route_long_name","").strip():
                    issues.append(_err(G, fname, "MISSING_ROUTE_NAME",
                        "route_short_name veya route_long_name en az biri gereklidir.",
                        row=ri, col="route_short_name", eid=row.get("route_id","")))

        if fname == "agency.txt" and len(rows) > 1:
            for ai, row in enumerate(rows, 2):
                if not row.get("agency_id","").strip():
                    issues.append(_err(G, fname, "AGENCY_ID_REQUIRED_MULTI",
                        "Birden fazla ajans varken agency_id zorunludur.",
                        row=ai, col="agency_id"))

        if fname == "calendar.txt":
            for ci, row in enumerate(rows, 2):
                sd, ed = row.get("start_date","").strip(), row.get("end_date","").strip()
                if _is_valid_date(sd) and _is_valid_date(ed):
                    if datetime.strptime(sd,"%Y%m%d") > datetime.strptime(ed,"%Y%m%d"):
                        issues.append(_err(G, fname, "START_DATE_AFTER_END",
                            f"start_date ({sd}) end_date ({ed})'den sonra.",
                            row=ci, col="start_date", eid=row.get("service_id","")))

        if fname == "stop_times.txt":
            for si, row in enumerate(rows, 2):
                arr = _time_secs(row.get("arrival_time",""))
                dep = _time_secs(row.get("departure_time",""))
                if arr is not None and dep is not None and dep < arr:
                    issues.append(_err(G, fname, "DEPARTURE_BEFORE_ARRIVAL",
                        f"Kalkış saati varıştan önce: arr={row.get('arrival_time')} dep={row.get('departure_time')}",
                        row=si, col="departure_time", eid=row.get("trip_id","")))

        pk = {"stops.txt":"stop_id","routes.txt":"route_id",
              "trips.txt":"trip_id","agency.txt":"agency_id"}.get(fname)
        if pk and pk in headers:
            seen: set = set()
            for di, row in enumerate(rows, 2):
                val = row.get(pk,"").strip()
                if val and val in seen:
                    issues.append(_err(G, fname, "DUPLICATE_PRIMARY_KEY",
                        f"Tekrar eden {pk}: '{val}'", row=di, col=pk, eid=val))
                if val: seen.add(val)

    return issues


def _entity_id(fname: str, row: dict) -> str:
    pk = {"stops.txt":"stop_id","routes.txt":"route_id","trips.txt":"trip_id",
          "stop_times.txt":"trip_id","calendar.txt":"service_id",
          "shapes.txt":"shape_id"}.get(fname, "")
    return row.get(pk,"")


# ══════════════════════════════════════════════════════════════
# GRUP 2 — RELATIONS
# ══════════════════════════════════════════════════════════════

def run_relation_checks(ctx: RuleContext) -> list[Issue]:
    issues: list[Issue] = []
    G = RuleGroup.RELATIONS

    for i, row in enumerate(ctx.rows("trips.txt"), 2):
        tid = row.get("trip_id","").strip()
        rid = row.get("route_id","").strip()
        if rid and rid not in ctx.route_ids:
            issues.append(_err(G,"trips.txt","UNKNOWN_ROUTE_ID",
                f"route_id '{rid}' routes.txt'de yok.",row=i,col="route_id",eid=tid))
        sid = row.get("service_id","").strip()
        if sid and sid not in ctx.service_ids:
            issues.append(_err(G,"trips.txt","UNKNOWN_SERVICE_ID",
                f"service_id '{sid}' calendar'da yok.",row=i,col="service_id",eid=tid))
        shid = row.get("shape_id","").strip()
        if shid and ctx.shape_ids and shid not in ctx.shape_ids:
            issues.append(_warn(G,"trips.txt","UNKNOWN_SHAPE_ID",
                f"shape_id '{shid}' shapes.txt'de yok.",row=i,col="shape_id",eid=tid))

    for i, row in enumerate(ctx.rows("stop_times.txt"), 2):
        tid = row.get("trip_id","").strip()
        if tid and tid not in ctx.trip_ids:
            issues.append(_err(G,"stop_times.txt","UNKNOWN_TRIP_ID",
                f"trip_id '{tid}' trips.txt'de yok.",row=i,col="trip_id",eid=tid))
        sid = row.get("stop_id","").strip()
        if sid and sid not in ctx.stop_ids:
            issues.append(_err(G,"stop_times.txt","UNKNOWN_STOP_ID",
                f"stop_id '{sid}' stops.txt'de yok.",row=i,col="stop_id",eid=sid))

    if len(ctx.agency_ids - {""}) > 1:
        for i, row in enumerate(ctx.rows("routes.txt"), 2):
            aid = row.get("agency_id","").strip()
            if aid and aid not in ctx.agency_ids:
                issues.append(_err(G,"routes.txt","UNKNOWN_AGENCY_ID",
                    f"agency_id '{aid}' agency.txt'de yok.",
                    row=i,col="agency_id",eid=row.get("route_id","")))

    for i, row in enumerate(ctx.rows("transfers.txt"), 2):
        for fld in ("from_stop_id","to_stop_id"):
            sid = row.get(fld,"").strip()
            if sid and sid not in ctx.stop_ids:
                issues.append(_err(G,"transfers.txt","UNKNOWN_STOP_ID",
                    f"{fld} '{sid}' stops.txt'de yok.",row=i,col=fld,eid=sid))

    for i, row in enumerate(ctx.rows("frequencies.txt"), 2):
        tid = row.get("trip_id","").strip()
        if tid and tid not in ctx.trip_ids:
            issues.append(_err(G,"frequencies.txt","UNKNOWN_TRIP_ID",
                f"trip_id '{tid}' trips.txt'de yok.",row=i,col="trip_id",eid=tid))

    for i, row in enumerate(ctx.rows("stops.txt"), 2):
        ps = row.get("parent_station","").strip()
        if ps and ps not in ctx.stop_ids:
            issues.append(_err(G,"stops.txt","UNKNOWN_PARENT_STATION",
                f"parent_station '{ps}' stops.txt'de yok.",
                row=i,col="parent_station",eid=row.get("stop_id","")))

    seq_map: dict[str,set] = defaultdict(set)
    for i, row in enumerate(ctx.rows("stop_times.txt"), 2):
        tid = row.get("trip_id","").strip()
        seq = row.get("stop_sequence","").strip()
        if tid and _is_int(seq):
            n = int(seq)
            if n in seq_map[tid]:
                issues.append(_err(G,"stop_times.txt","DUPLICATE_STOP_SEQUENCE",
                    f"trip_id '{tid}' için stop_sequence {n} tekrar ediyor.",
                    row=i,col="stop_sequence",eid=tid))
            seq_map[tid].add(n)

    cd_seen: set = set()
    for i, row in enumerate(ctx.rows("calendar_dates.txt"), 2):
        key = (row.get("service_id","").strip(), row.get("date","").strip())
        if key in cd_seen:
            issues.append(_err(G,"calendar_dates.txt","DUPLICATE_SERVICE_DATE",
                f"(service_id,date) tekrar ediyor: {key}",row=i))
        cd_seen.add(key)

    return issues


# ══════════════════════════════════════════════════════════════
# GRUP 3 — QUALITY
# ══════════════════════════════════════════════════════════════

def run_quality_checks(ctx: RuleContext) -> list[Issue]:
    issues: list[Issue] = []
    G = RuleGroup.QUALITY

    stop_rows  = ctx.rows("stops.txt")
    trips_rows = ctx.rows("trips.txt")

    visited = {r.get("stop_id","").strip() for r in ctx.rows("stop_times.txt")}
    for row in stop_rows:
        sid = row.get("stop_id","").strip()
        loc = row.get("location_type","").strip()
        if loc in ("","0") and sid and sid not in visited:
            issues.append(_warn(G,"stops.txt","STOP_NEVER_VISITED",
                f"Durak '{sid}' ({row.get('stop_name','')}) hiçbir seferde kullanılmıyor.",
                eid=sid))

    for i, row in enumerate(stop_rows, 2):
        lat, lon = row.get("stop_lat","").strip(), row.get("stop_lon","").strip()
        if _is_float(lat) and _is_float(lon):
            if float(lat)==0.0 and float(lon)==0.0:
                issues.append(_err(G,"stops.txt","STOP_AT_NULL_ISLAND",
                    f"stop_id '{row.get('stop_id','')}' koordinatı (0,0) — eksik veri.",
                    row=i,col="stop_lat",eid=row.get("stop_id","")))

    stop_coords: dict[str,tuple] = {}
    for row in stop_rows:
        sid  = row.get("stop_id","").strip()
        lat  = row.get("stop_lat","").strip()
        lon  = row.get("stop_lon","").strip()
        if _is_float(lat) and _is_float(lon):
            stop_coords[sid] = (float(lat), float(lon))

    trip_stops: dict[str,list] = defaultdict(list)
    for row in ctx.rows("stop_times.txt"):
        tid = row.get("trip_id","").strip()
        sid = row.get("stop_id","").strip()
        seq = row.get("stop_sequence","").strip()
        if tid and sid and _is_int(seq):
            trip_stops[tid].append((int(seq), sid))

    for tid, stops in trip_stops.items():
        stops.sort()
        for idx in range(len(stops)-1):
            s1, s2 = stops[idx][1], stops[idx+1][1]
            if s1 in stop_coords and s2 in stop_coords:
                d = _haversine_km(*stop_coords[s1], *stop_coords[s2])
                if d > 100:
                    issues.append(_warn(G,"stop_times.txt","ABSURD_STOP_DISTANCE",
                        f"trip '{tid}': {s1}→{s2} = {d:.1f} km (>100 km şüpheli).",eid=tid))
                elif d > 50:
                    issues.append(_info(G,"stop_times.txt","LARGE_STOP_DISTANCE",
                        f"trip '{tid}': {s1}→{s2} = {d:.1f} km (50+ km, kontrol edin).",eid=tid))

    route_dir: dict[str,Counter] = defaultdict(Counter)
    for row in trips_rows:
        rid = row.get("route_id","").strip()
        did = row.get("direction_id","").strip()
        route_dir[rid][did] += 1

    for rid, counts in route_dir.items():
        total = sum(counts.values())
        fwd, back = counts.get("0",0), counts.get("1",0)
        if fwd+back == 0:
            issues.append(_info(G,"trips.txt","ROUTE_NO_DIRECTION",
                f"route_id '{rid}' — direction_id hiç belirtilmemiş.",eid=rid))
        elif fwd==0 or back==0:
            issues.append(_warn(G,"trips.txt","ROUTE_ONE_WAY_ONLY",
                f"route_id '{rid}' — tek yönde sefer var (ileri:{fwd}, geri:{back}).",eid=rid))
        else:
            ratio = min(fwd,back)/max(fwd,back)*100
            msg = (f"route_id '{rid}' — ileri:{fwd} (%{fwd/total*100:.0f}), "
                   f"geri:{back} (%{back/total*100:.0f}), oran:%{ratio:.0f}")
            if ratio < 50:
                issues.append(_warn(G,"trips.txt","ROUTE_IMBALANCED_DIRECTIONS", msg, eid=rid))
            else:
                issues.append(_info(G,"trips.txt","ROUTE_DIRECTION_STATS", msg, eid=rid))

    trip_times: dict[str, dict[int, tuple]] = defaultdict(dict)
    for row in ctx.rows("stop_times.txt"):
        tid = row.get("trip_id","").strip()
        seq = row.get("stop_sequence","").strip()
        if tid and _is_int(seq):
            trip_times[tid][int(seq)] = (
                row.get("arrival_time",""),
                row.get("departure_time",""),
            )

    for tid, times in trip_times.items():
        seqs = sorted(times.keys())
        for idx in range(len(seqs)-1):
            dep1 = _time_secs(times[seqs[idx]][1])
            arr2 = _time_secs(times[seqs[idx+1]][0])
            if dep1 is not None and arr2 is not None:
                diff = arr2 - dep1
                if diff < 0:
                    issues.append(_err(G,"stop_times.txt","BACKWARDS_TRAVEL_TIME",
                        f"trip '{tid}': seq {seqs[idx]}→{seqs[idx+1]} seyahat süresi {diff}s (<0).",eid=tid))
                elif diff == 0 and len(seqs) > 2:
                    issues.append(_info(G,"stop_times.txt","ZERO_TRAVEL_TIME",
                        f"trip '{tid}': seq {seqs[idx]}→{seqs[idx+1]} seyahat süresi sıfır.",eid=tid))

    for tid, times in trip_times.items():
        if not times: continue
        seqs = sorted(times.keys())
        ft = _time_secs(times[seqs[0]][1])
        lt = _time_secs(times[seqs[-1]][0])
        if ft and lt:
            dur = (lt - ft) / 60
            if 0 < dur < 2:
                issues.append(_warn(G,"stop_times.txt","TRIP_TOO_SHORT",
                    f"trip '{tid}': {dur:.1f} dk sefer süresi (çok kısa?).",eid=tid))
            elif dur > 480:
                issues.append(_warn(G,"stop_times.txt","TRIP_TOO_LONG",
                    f"trip '{tid}': {dur:.0f} dk sefer süresi (>8 saat şüpheli).",eid=tid))

    name_coords: dict[str,list] = defaultdict(list)
    for row in stop_rows:
        name = row.get("stop_name","").strip()
        lat  = row.get("stop_lat","").strip()
        lon  = row.get("stop_lon","").strip()
        if name and _is_float(lat) and _is_float(lon):
            name_coords[name].append((float(lat), float(lon), row.get("stop_id","")))
    for name, coords in name_coords.items():
        if len(coords) < 2: continue
        for ci in range(len(coords)):
            for cj in range(ci+1, len(coords)):
                d = _haversine_km(coords[ci][0],coords[ci][1],coords[cj][0],coords[cj][1])
                if d > 1.0:
                    issues.append(_warn(G,"stops.txt","SAME_NAME_DIFFERENT_LOCATION",
                        f"'{name}' adında duraklar {d:.2f} km uzakta: {coords[ci][2]} ve {coords[cj][2]}.",
                        eid=coords[ci][2]))

    return issues


# ══════════════════════════════════════════════════════════════
# GRUP 4 — SMARTCARD
# ══════════════════════════════════════════════════════════════

# Bu kural kodları terminal çıktısında anomali olarak ayrı gösterilir
SMARTCARD_ANOMALY_RULES = {
    "ABNORMAL_DAILY_CARD_TAPS",
    "RAPID_RETAP_SAME_STOP",
    "MIDNIGHT_CARD_ACTIVITY",
    "ABNORMAL_TRIP_CAPACITY",
}


def run_smartcard_checks(ctx: RuleContext) -> list[Issue]:
    """
    Akıllı kart ↔ GTFS çapraz doğrulama:
      SC-01  stop_id eşleşmesi
      SC-02  route_id eşleşmesi
      SC-03  trip_id eşleşmesi
      SC-04  GTFS'de var ama kartta hiç görünmeyen stop/route/trip
      SC-05  Anormal kart basım tespiti
      SC-06  Smartcard verisinde "unknown" / boş route_id oranı  ← YENİ
    """
    issues: list[Issue] = []
    G = RuleGroup.SMARTCARD

    has_sc = (ctx.smartcard_stop_ids or ctx.smartcard_route_ids
              or ctx.smartcard_trip_ids or ctx.smartcard_rows)
    if not has_sc:
        return issues

    # ── SC-01: stop_id ──────────────────────────────────────────────────────
    orphan_stops = ctx.smartcard_stop_ids - ctx.stop_ids
    for sid in sorted(orphan_stops):
        issues.append(_err(G, "stops.txt", "SMARTCARD_STOP_NOT_IN_GTFS",
            f"Akıllı kart stop_id '{sid}' GTFS'de tanımlı değil.", eid=sid))

    unused_stops = ctx.stop_ids - ctx.smartcard_stop_ids
    if unused_stops and ctx.smartcard_stop_ids:
        sample = ", ".join(sorted(unused_stops)[:5])
        extra  = "..." if len(unused_stops) > 5 else ""
        issues.append(_info(G, "stops.txt", "GTFS_STOPS_NOT_IN_SMARTCARD",
            f"{len(unused_stops)} durak GTFS'de var ama akıllı kart verisinde hiç görünmüyor. "
            f"Örnekler: {sample}{extra}"))

    # ── SC-02: route_id ─────────────────────────────────────────────────────
    orphan_routes = ctx.smartcard_route_ids - ctx.route_ids
    for rid in sorted(orphan_routes):
        issues.append(_err(G, "routes.txt", "SMARTCARD_ROUTE_NOT_IN_GTFS",
            f"Akıllı kart route_id '{rid}' GTFS'de tanımlı değil.", eid=rid))

    unused_routes = ctx.route_ids - ctx.smartcard_route_ids
    if unused_routes and ctx.smartcard_route_ids:
        sample = ", ".join(sorted(unused_routes)[:5])
        extra  = "..." if len(unused_routes) > 5 else ""
        issues.append(_info(G, "routes.txt", "GTFS_ROUTES_NOT_IN_SMARTCARD",
            f"{len(unused_routes)} hat GTFS'de var ama akıllı kart verisinde görünmüyor. "
            f"Örnekler: {sample}{extra}"))

    # ── SC-03: trip_id ──────────────────────────────────────────────────────
    if ctx.smartcard_trip_ids:
        orphan_trips = ctx.smartcard_trip_ids - ctx.trip_ids
        for tid in sorted(orphan_trips):
            issues.append(_err(G, "trips.txt", "SMARTCARD_TRIP_NOT_IN_GTFS",
                f"Akıllı kart trip_id '{tid}' GTFS trips.txt'de tanımlı değil.", eid=tid))

        unused_trips = ctx.trip_ids - ctx.smartcard_trip_ids
        if unused_trips:
            sample = ", ".join(sorted(unused_trips)[:5])
            extra  = "..." if len(unused_trips) > 5 else ""
            issues.append(_info(G, "trips.txt", "GTFS_TRIPS_NOT_IN_SMARTCARD",
                f"{len(unused_trips)} sefer GTFS'de var ama akıllı kart verisinde görünmüyor. "
                f"Örnekler: {sample}{extra}"))

        trip_to_route: dict[str, str] = {
            r.get("trip_id","").strip(): r.get("route_id","").strip()
            for r in ctx.rows("trips.txt")
        }
        sc_trip_route: dict[str, str] = {}
        for row in ctx.smartcard_rows:
            tid = str(row.get("trip_id", row.get("sefer_id", ""))).strip()
            rid = str(row.get("route_id", row.get("hat_id", ""))).strip()
            if tid and rid:
                sc_trip_route[tid] = rid

        for tid, sc_rid in sc_trip_route.items():
            gtfs_rid = trip_to_route.get(tid)
            if gtfs_rid and sc_rid and gtfs_rid != sc_rid:
                issues.append(_err(G, "trips.txt", "SMARTCARD_TRIP_ROUTE_MISMATCH",
                    f"trip_id '{tid}': akıllı kartta route='{sc_rid}', "
                    f"GTFS'de route='{gtfs_rid}' — uyuşmazlık.",
                    eid=tid))

    # ── SC-04: Akıllı kart kendi içinde tutarlılık ──────────────────────────
    if ctx.smartcard_rows:
        time_col = None
        for candidate in ("timestamp", "datetime", "time", "zaman", "saat"):
            if ctx.smartcard_rows and candidate in ctx.smartcard_rows[0]:
                time_col = candidate
                break

        if time_col:
            card_trip_time: dict[tuple, list] = defaultdict(list)
            for row in ctx.smartcard_rows:
                card = str(row.get("card_id", row.get("masked_card_id", row.get("kart_id", "")))).strip()
                trip = str(row.get("trip_id", row.get("sefer_id", ""))).strip()
                ts   = str(row.get(time_col, "")).strip()
                if card and trip and ts:
                    card_trip_time[(card, ts)].append(trip)

            for (card, ts), trips in card_trip_time.items():
                if len(set(trips)) > 1:
                    issues.append(_warn(G, "smartcard", "SMARTCARD_CARD_DOUBLE_TAP",
                        f"Kart '{card}' aynı zaman damgasında ({ts}) birden fazla seferde görünüyor: "
                        f"{', '.join(set(trips))}",
                        eid=card))

    # ── SC-05: Anormal kart basım tespiti ────────────────────────────────────
    if ctx.smartcard_rows:
        issues.extend(_detect_card_anomalies(ctx, G))

    # ── SC-06: "unknown" / boş route_id oranı  ← YENİ ──────────────────────
    if ctx.smartcard_rows:
        issues.extend(_check_unknown_route_ids(ctx, G))

    return issues


def _check_unknown_route_ids(ctx: RuleContext, G: RuleGroup) -> list[Issue]:
    """
    SC-06: Smartcard satırlarında route_id alanı "unknown", boş veya null
    olan kayıtların oranını hesaplar.

    Eşikler:
      >= 50% → ERROR   : Verinin yarısından fazlası eşleşemiyor
      >= 20% → WARNING : Önemli kayıp var
      >= 5%  → INFO    : Küçük oran, bilgi amaçlı

    Ayrıca:
      - Her "unknown" route_no için kaç basım etkilendiğini listeler
      - Bu route_no'ların GTFS'de karşılığı var mı kontrol eder
    """
    issues: list[Issue] = []
    rows   = ctx.smartcard_rows
    total  = len(rows)
    if total == 0:
        return issues

    # Kolon adlarını esnek bul
    first = rows[0]
    route_id_col = next(
        (c for c in ("route_id", "hat_id", "routeid") if c in first), None)
    route_no_col = next(
        (c for c in ("route_no", "hat_no", "routeno") if c in first), None)

    if not route_id_col:
        # route_id kolonu hiç yok — bu zaten başka bir kural tarafından yakalanır
        return issues

    # "unknown" / boş / null sayısı
    UNKNOWN_VALUES = {"unknown", "null", "none", "n/a", "-", ""}

    unknown_rows   = []
    known_rows     = []
    for row in rows:
        val = str(row.get(route_id_col, "")).strip().lower()
        if val in UNKNOWN_VALUES:
            unknown_rows.append(row)
        else:
            known_rows.append(row)

    n_unknown = len(unknown_rows)
    n_known   = len(known_rows)
    pct       = n_unknown / total * 100

    if n_unknown == 0:
        issues.append(_info(G, "smartcard", "SC06_ROUTE_ID_UNKNOWN_RATIO",
            f"Tüm {total:,} satırda route_id geçerli — unknown/boş kayıt yok. ✓"))
        return issues

    # Genel seviye kararı
    if pct >= 50:
        sev = "ERROR"
        sev_label = "KRİTİK"
    elif pct >= 20:
        sev = "WARNING"
        sev_label = "UYARI"
    else:
        sev = "INFO"
        sev_label = "BİLGİ"

    issues.append(_issue(sev, G, "smartcard", "SC06_ROUTE_ID_UNKNOWN_RATIO",
        f"{sev_label}: {n_unknown:,} / {total:,} satırda route_id = 'unknown' veya boş "
        f"(%{pct:.1f}) — bu kayıtlar GTFS eşleşmesinden dışlanıyor."))

    # Etkilenen route_no başına kırılım
    if route_no_col:
        route_no_counts: Counter = Counter()
        for row in unknown_rows:
            rno = str(row.get(route_no_col, "?")).strip()
            route_no_counts[rno] += 1

        n_affected_routes = len(route_no_counts)

        # Etkilenen route_no'lar GTFS'te var mı?
        # (ctx.route_ids string set — route_no ile doğrudan karşılaştırılamaz
        #  ama en azından sayısal eşleşme yoksa "GTFS'siz hat" diyebiliriz)
        top10 = route_no_counts.most_common(10)
        top10_str = ", ".join(
            f"Hat {rno} ({cnt:,} basım)" for rno, cnt in top10
        )
        more = f" ... ve {n_affected_routes - 10} hat daha" if n_affected_routes > 10 else ""

        issues.append(_issue(sev, G, "smartcard", "SC06_UNKNOWN_ROUTE_BREAKDOWN",
            f"{n_affected_routes} farklı hat numarasında route_id eksik. "
            f"En çok etkilenen: {top10_str}{more}"))

        # Her bir etkilenen hat için ayrı INFO kaydı (ilk 20)
        for rno, cnt in route_no_counts.most_common(20):
            route_pct = cnt / total * 100
            issues.append(_info(G, "smartcard", "SC06_UNKNOWN_ROUTE_DETAIL",
                f"Hat {rno}: {cnt:,} basım route_id='unknown' "
                f"(%{route_pct:.1f} genel toplam, "
                f"%{cnt/n_unknown*100:.1f} unknown içinde)",
                eid=str(rno)))

    # Kurtarılabilirlik notu
    if n_known > 0 and route_no_col:
        # known satırlarda route_no → route_id eşlemesi var mı?
        known_mapping: dict[str, set] = defaultdict(set)
        for row in known_rows:
            rno = str(row.get(route_no_col, "")).strip()
            rid = str(row.get(route_id_col, "")).strip()
            if rno and rid:
                known_mapping[rno].add(rid)

        unknown_route_nos = {str(r.get(route_no_col,"")).strip() for r in unknown_rows}
        recoverable = {rno for rno in unknown_route_nos if rno in known_mapping}
        unrecoverable = unknown_route_nos - recoverable

        if recoverable:
            issues.append(_info(G, "smartcard", "SC06_ROUTE_ID_RECOVERABLE",
                f"{len(recoverable)} hat numarası için aynı CSV içinde route_id eşlemesi bulunabilir "
                f"(Hat: {', '.join(sorted(recoverable, key=lambda x: int(x) if x.isdigit() else x)[:10])}). "
                f"Bu hatların unknown satırları route_no üzerinden düzeltilebilir."))

        if unrecoverable:
            sample = sorted(unrecoverable, key=lambda x: int(x) if x.isdigit() else x)[:10]
            issues.append(_warn(G, "smartcard", "SC06_ROUTE_ID_UNRECOVERABLE",
                f"{len(unrecoverable)} hat numarası için hiçbir satırda geçerli route_id yok — "
                f"bu hatlar GTFS eşlemesinde tamamen eksik kalacak. "
                f"Hatlar: {', '.join(str(r) for r in sample)}"
                + (f" ... ve {len(unrecoverable)-10} hat daha" if len(unrecoverable) > 10 else "")))

    return issues


def _detect_card_anomalies(ctx: RuleContext, G: RuleGroup) -> list[Issue]:
    """
    Anormal kart basım tespiti:
      A1 — Bir günde aşırı basım (ortalama + 3σ üzeri)
      A2 — Aynı durakta çok kısa aralıkla tekrar basım (< 2 dk)
      A3 — Gece yarısı basımları (00:00–04:00)
      A4 — Tek seferde aşırı yolcu sayısı (kapasite aşımı şüphesi)
    """
    issues: list[Issue] = []
    rows = ctx.smartcard_rows
    if not rows:
        return issues

    def _col(*candidates):
        if not rows: return None
        for c in candidates:
            if c in rows[0]: return c
        return None

    card_col  = _col("card_id", "masked_card_id", "kart_id", "cardid")
    stop_col  = _col("stop_id", "durak_id", "stopid")
    trip_col  = _col("trip_id", "sefer_id", "tripid")
    time_col  = _col("timestamp", "datetime", "time", "zaman", "saat", "boarding_time")

    if not card_col or not time_col:
        return issues

    # A1: Günlük kart basım sayısı anomalisi ─────────────────────────────────
    daily_card: dict[tuple, int] = Counter()
    for row in rows:
        card = str(row.get(card_col, "")).strip()
        ts   = str(row.get(time_col, "")).strip()
        day  = ts[:10] if len(ts) >= 10 else ts[:8]
        if card and day:
            daily_card[(card, day)] += 1

    if daily_card:
        counts = list(daily_card.values())
        n      = len(counts)
        mean   = sum(counts) / n
        var    = sum((x - mean)**2 for x in counts) / n
        std    = var**0.5
        thresh = mean + 3 * std

        for (card, day), cnt in daily_card.items():
            if cnt > thresh and cnt > 10:
                issues.append(_warn(G, "smartcard", "ABNORMAL_DAILY_CARD_TAPS",
                    f"Kart '{card}' {day} tarihinde {cnt} basım yapmış "
                    f"(ortalama {mean:.1f}, eşik {thresh:.1f}) — anormal.",
                    eid=card))

    # A2: Aynı durakta çok kısa aralıkla tekrar basım (< 2 dk) ──────────────
    if stop_col:
        card_stop_times: dict[tuple, list] = defaultdict(list)
        for row in rows:
            card = str(row.get(card_col, "")).strip()
            stop = str(row.get(stop_col, "")).strip()
            ts   = str(row.get(time_col, "")).strip()
            if card and stop and ts:
                card_stop_times[(card, stop)].append(ts)

        for (card, stop), times in card_stop_times.items():
            times_sorted = sorted(times)
            for i in range(len(times_sorted) - 1):
                t1, t2 = times_sorted[i], times_sorted[i+1]
                try:
                    if len(t1) >= 19 and len(t2) >= 19:
                        from datetime import datetime as dt
                        d1 = dt.fromisoformat(t1[:19])
                        d2 = dt.fromisoformat(t2[:19])
                        diff_sec = abs((d2 - d1).total_seconds())
                        if diff_sec < 120 and diff_sec > 0:
                            issues.append(_warn(G, "smartcard", "RAPID_RETAP_SAME_STOP",
                                f"Kart '{card}' durak '{stop}' de {diff_sec:.0f}s arayla tekrar basım "
                                f"({t1} → {t2}).",
                                eid=card))
                except Exception:
                    pass

    # A3: Gece yarısı basımları (00:00–04:00) ─────────────────────────────────
    midnight_cards: Counter = Counter()
    for row in rows:
        card = str(row.get(card_col, "")).strip()
        ts   = str(row.get(time_col, "")).strip()
        hour_str = ""
        if "T" in ts and len(ts) >= 13:
            hour_str = ts[11:13]
        elif len(ts) >= 19 and ts[10] == " ":
            hour_str = ts[11:13]
        elif len(ts) >= 8 and ts[2] == ":":
            hour_str = ts[:2]
        if hour_str and hour_str.isdigit():
            h = int(hour_str)
            if 0 <= h < 4:
                midnight_cards[card] += 1

    for card, cnt in midnight_cards.items():
        if cnt >= 3:
            issues.append(_info(G, "smartcard", "MIDNIGHT_CARD_ACTIVITY",
                f"Kart '{card}' gece 00:00–04:00 arasında {cnt} basım yapmış.",
                eid=card))

    # A4: Tek seferde aşırı yolcu (trip başına benzersiz kart) ───────────────
    if trip_col:
        trip_cards: dict[str, set] = defaultdict(set)
        for row in rows:
            trip = str(row.get(trip_col, "")).strip()
            card = str(row.get(card_col, "")).strip()
            if trip and card:
                trip_cards[trip].add(card)

        if trip_cards:
            trip_counts = [len(v) for v in trip_cards.values()]
            n      = len(trip_counts)
            mean   = sum(trip_counts) / n
            var    = sum((x - mean)**2 for x in trip_counts) / n
            std    = var**0.5
            thresh = mean + 3 * std

            for trip, cards in trip_cards.items():
                cnt = len(cards)
                if cnt > thresh and cnt > 20:
                    issues.append(_warn(G, "smartcard", "ABNORMAL_TRIP_CAPACITY",
                        f"Sefer '{trip}' için {cnt} benzersiz kart basımı var "
                        f"(ortalama {mean:.1f}, eşik {thresh:.1f}) — kapasite aşımı şüphesi.",
                        eid=trip))

    return issues


# ══════════════════════════════════════════════════════════════
# GRUP 5 — STATS
# ══════════════════════════════════════════════════════════════

def run_stat_checks(ctx: RuleContext) -> list[Issue]:
    issues: list[Issue] = []
    G = RuleGroup.STATS

    issues.append(_info(G,"feed","FEED_SUMMARY",
        f"Feed özeti — Durak:{len(ctx.stop_ids)}, Hat:{len(ctx.route_ids)}, "
        f"Sefer:{len(ctx.trip_ids)}, Hizmet:{len(ctx.service_ids)}"))

    rt_counts: Counter = Counter()
    for row in ctx.rows("routes.txt"):
        rt = row.get("route_type","").strip()
        if _is_int(rt) and int(rt) in ROUTE_TYPES:
            rt_counts[int(rt)] += 1
    if rt_counts:
        dist = ", ".join(f"{ROUTE_TYPE_NAMES.get(k,str(k))}:{v}" for k,v in sorted(rt_counts.items()))
        issues.append(_info(G,"routes.txt","ROUTE_TYPE_DISTRIBUTION",f"Hat türü dağılımı — {dist}"))

    stop_usage: Counter = Counter(
        r.get("stop_id","").strip() for r in ctx.rows("stop_times.txt"))
    if stop_usage:
        avg = sum(stop_usage.values()) / len(stop_usage)
        top = stop_usage.most_common(1)[0]
        issues.append(_info(G,"stops.txt","STOP_USAGE_STATS",
            f"Durak kullanım — ort:{avg:.1f} geçiş/durak, "
            f"en yoğun: '{top[0]}' ({top[1]} geçiş)"))

    total_trips = len(ctx.rows("trips.txt"))
    trips_with_shape = sum(1 for r in ctx.rows("trips.txt") if r.get("shape_id","").strip())
    if total_trips:
        issues.append(_info(G,"trips.txt","SHAPE_COVERAGE",
            f"Güzergah geometrisi (shapes.txt) kapsama: "
            f"{trips_with_shape}/{total_trips} sefer (%{trips_with_shape/total_trips*100:.0f})"))

    trips_per_route: Counter = Counter(r.get("route_id","").strip() for r in ctx.rows("trips.txt"))
    if trips_per_route:
        top5 = ", ".join(f"'{r}':{c}" for r,c in trips_per_route.most_common(5))
        issues.append(_info(G,"trips.txt","TRIPS_PER_ROUTE_TOP5",f"En çok seferli 5 hat — {top5}"))

    wb: Counter = Counter(r.get("wheelchair_boarding","0").strip() or "0"
                          for r in ctx.rows("stops.txt"))
    ts = sum(wb.values())
    if ts:
        acc = wb.get("1",0)
        issues.append(_info(G,"stops.txt","WHEELCHAIR_ACCESSIBILITY",
            f"Tekerlekli sandalye erişimi — {acc}/{ts} durak (%{acc/ts*100:.0f})"))

    return issues


# ══════════════════════════════════════════════════════════════
# GRUP 6 — VALIDATOR
# ══════════════════════════════════════════════════════════════

# Bu kural kodları terminal çıktısında anomali olarak ayrı gösterilir
VALIDATOR_ANOMALY_RULES = {
    "VAL-01_EXPIRED_CARD_HIGH",
    "VAL-02_RETAP_RATE_HIGH",
    "VAL-03_MISSING_COORD_HIGH",
    "VAL-04_DUPLICATE_BOARDING",
    "VAL-05_CHARGED_SUBSCRIPTION",
    "VAL-06_VOLUME_ANOMALY",
    "VAL-07_RISK_SCORE",
}


def run_validator_checks(ctx: RuleContext) -> list[Issue]:
    """
    Validatör cihazı (kart okuyucu) bazında anomali tespiti.

    Kural kodları:
      VAL-01  Süresi geçmiş kart oranı yüksek validatörler
      VAL-02  Tekrar okutma oranı yüksek validatörler
      VAL-03  Eksik koordinat oranı yüksek validatörler
      VAL-04  Çakışan normal biniş tespiti (aynı kart + aynı sefer)
      VAL-05  Ücret alınan abonman anomalisi
      VAL-06  Anormal işlem hacmi (istatistiksel eşik: ort ± 3σ)
      VAL-07  Validatör risk skoru özeti (0–100)

    CSV sütun eşlemeleri (esnek arama):
      validatorNo / validator_no / validatorno / validator_id
      transactionType / transaction_type / islem_tipi / islemtipi
      latitude / lat / enlem
      longitude / lon / boylam
      mifareId / card_id / kart_id
      tripId   / trip_id / sefer_id
    """
    issues: list[Issue] = []
    G = RuleGroup.VALIDATOR
    rows = ctx.smartcard_rows
    if not rows:
        return issues

    first = rows[0]

    # ── Esnek sütun tespiti ──────────────────────────────────────────────────
    def _col(*candidates):
        for c in candidates:
            if c in first:
                return c
        return None

    val_col  = _col("validatorNo", "validator_no", "validatorno", "validator_id", "validatorid")
    txn_col  = _col("transactionType", "transaction_type", "islem_tipi", "islemtipi")
    lat_col  = _col("latitude", "lat", "enlem")
    lon_col  = _col("longitude", "lon", "boylam")
    card_col = _col("mifareId", "card_id", "kart_id", "cardid", "masked_card_id")
    trip_col = _col("tripId", "trip_id", "sefer_id", "tripid")

    if not val_col:
        issues.append(_warn(G, "smartcard", "VAL-00_NO_VALIDATOR_COLUMN",
            "Akıllı kart verisinde validatör kimliği sütunu bulunamadı "
            "(beklenen: validatorNo, validator_no, validator_id). "
            "VAL-01–VAL-07 kuralları atlanıyor."))
        return issues

    # ── Validatör bazında ham istatistik toplama ──────────────────────────────
    from collections import defaultdict, Counter

    # Her validatör için sayaçlar
    v_total:     Counter = Counter()   # toplam işlem
    v_expired:   Counter = Counter()   # süresi geçmiş
    v_retap:     Counter = Counter()   # tekrar okutulan
    v_no_coord:  Counter = Counter()   # eksik koordinat
    v_charged_sub: Counter = Counter() # ücret alınan abonman
    # kart+sefer çiftleri → normal biniş deduplicate için
    v_dup_pairs: dict[str, Counter] = defaultdict(Counter)

    EXPIRED_KEYS  = "Süresi Geçmiş"
    RETAP_KEYS    = "Tekrar Okutulan"
    CHARGED_KEYS  = "Ücret Alınan Abonman"

    for row in rows:
        vid = str(row.get(val_col, "")).strip()
        if not vid:
            continue

        v_total[vid] += 1

        txn = str(row.get(txn_col, "")).strip() if txn_col else ""

        if EXPIRED_KEYS in txn:
            v_expired[vid] += 1

        if RETAP_KEYS in txn:
            v_retap[vid] += 1

        if CHARGED_KEYS in txn:
            v_charged_sub[vid] += 1

        # Eksik koordinat: boş, "nan", veya gerçekten NaN
        lat_val = str(row.get(lat_col, "")).strip() if lat_col else ""
        lon_val = str(row.get(lon_col, "")).strip() if lon_col else ""
        if (not lat_val or lat_val.lower() in ("nan", "none", "null", "")) \
                or (not lon_val or lon_val.lower() in ("nan", "none", "null", "")):
            v_no_coord[vid] += 1

        # Çakışan normal biniş: aynı kart + aynı trip
        if "Normal Biniş - Normal Biniş" in txn and card_col and trip_col:
            card = str(row.get(card_col, "")).strip()
            trip = str(row.get(trip_col, "")).strip()
            if card and trip:
                v_dup_pairs[vid][(card, trip)] += 1

    if not v_total:
        return issues

    total_validators = len(v_total)
    all_counts       = list(v_total.values())
    vol_mean = sum(all_counts) / len(all_counts)
    vol_var  = sum((x - vol_mean) ** 2 for x in all_counts) / len(all_counts)
    vol_std  = vol_var ** 0.5
    vol_hi_thresh = vol_mean + 3 * vol_std   # aşırı yüksek
    vol_lo_thresh = max(1, vol_mean - 3 * vol_std)  # aşırı düşük

    # Risk puanı birikimi: {validator_id: puan}
    risk_scores: dict[str, int] = defaultdict(int)

    # ── VAL-01: Süresi Geçmiş Kart Oranı ─────────────────────────────────────
    for vid, total in v_total.items():
        exp   = v_expired.get(vid, 0)
        if exp == 0:
            continue
        pct   = exp / total * 100
        if pct >= 25:
            issues.append(_err(G, "smartcard", "VAL-01_EXPIRED_CARD_HIGH",
                f"Validatör {vid}: {exp}/{total} işlem süresi geçmiş kart "
                f"(%{pct:.1f}) — KRİTİK eşik aşıldı (>%25).",
                eid=vid))
            risk_scores[vid] += 30
        elif pct >= 10:
            issues.append(_warn(G, "smartcard", "VAL-01_EXPIRED_CARD_HIGH",
                f"Validatör {vid}: {exp}/{total} işlem süresi geçmiş kart "
                f"(%{pct:.1f}) — eşik aşıldı (>%10).",
                eid=vid))
            risk_scores[vid] += 15

    # ── VAL-02: Tekrar Okutma Oranı ──────────────────────────────────────────
    for vid, total in v_total.items():
        ret  = v_retap.get(vid, 0)
        if ret == 0:
            continue
        pct  = ret / total * 100
        if pct >= 30:
            issues.append(_err(G, "smartcard", "VAL-02_RETAP_RATE_HIGH",
                f"Validatör {vid}: {ret}/{total} tekrar okutma "
                f"(%{pct:.1f}) — KRİTİK (>%30). Cihaz arızalı olabilir.",
                eid=vid))
            risk_scores[vid] += 30
        elif pct >= 15:
            issues.append(_warn(G, "smartcard", "VAL-02_RETAP_RATE_HIGH",
                f"Validatör {vid}: {ret}/{total} tekrar okutma "
                f"(%{pct:.1f}) — yüksek (>%15).",
                eid=vid))
            risk_scores[vid] += 15

    # ── VAL-03: Eksik Koordinat Oranı ────────────────────────────────────────
    for vid, total in v_total.items():
        nc   = v_no_coord.get(vid, 0)
        if nc == 0:
            continue
        pct  = nc / total * 100
        if pct >= 50:
            issues.append(_err(G, "smartcard", "VAL-03_MISSING_COORD_HIGH",
                f"Validatör {vid}: {nc}/{total} kayıtta koordinat eksik "
                f"(%{pct:.1f}) — KRİTİK (>%50). GPS modülü sorunlu olabilir.",
                eid=vid))
            risk_scores[vid] += 30
        elif pct >= 20:
            issues.append(_warn(G, "smartcard", "VAL-03_MISSING_COORD_HIGH",
                f"Validatör {vid}: {nc}/{total} kayıtta koordinat eksik "
                f"(%{pct:.1f}) — yüksek (>%20).",
                eid=vid))
            risk_scores[vid] += 15

    # ── VAL-04: Çakışan Normal Biniş ────────────────────────────────────────
    for vid, pair_counts in v_dup_pairs.items():
        dup_count = sum(cnt - 1 for cnt in pair_counts.values() if cnt > 1)
        if dup_count == 0:
            continue
        total = v_total[vid]
        if dup_count >= 20:
            issues.append(_err(G, "smartcard", "VAL-04_DUPLICATE_BOARDING",
                f"Validatör {vid}: {dup_count} çakışan Normal Biniş "
                f"(aynı kart + aynı sefer) — KRİTİK (≥20).",
                eid=vid))
            risk_scores[vid] += 30
        elif dup_count >= 5:
            issues.append(_warn(G, "smartcard", "VAL-04_DUPLICATE_BOARDING",
                f"Validatör {vid}: {dup_count} çakışan Normal Biniş "
                f"(aynı kart + aynı sefer) — kontrol gerekli.",
                eid=vid))
            risk_scores[vid] += 15

    # ── VAL-05: Ücret Alınan Abonman Anomalisi ───────────────────────────────
    for vid, cnt in v_charged_sub.items():
        if cnt >= 5:
            issues.append(_err(G, "smartcard", "VAL-05_CHARGED_SUBSCRIPTION",
                f"Validatör {vid}: {cnt} 'Ücret Alınan Abonman' işlemi — "
                f"KRİTİK (≥5). İndirimli/ücretsiz kart sahiplerinden hatalı ücret alınıyor.",
                eid=vid))
            risk_scores[vid] += 30
        elif cnt >= 1:
            issues.append(_warn(G, "smartcard", "VAL-05_CHARGED_SUBSCRIPTION",
                f"Validatör {vid}: {cnt} 'Ücret Alınan Abonman' işlemi — "
                f"abonman kart sahibinden ücret tahsil edilmiş.",
                eid=vid))
            risk_scores[vid] += 15

    # ── VAL-06: Anormal İşlem Hacmi ──────────────────────────────────────────
    for vid, cnt in v_total.items():
        if cnt > vol_hi_thresh and vol_std > 0:
            issues.append(_warn(G, "smartcard", "VAL-06_VOLUME_ANOMALY",
                f"Validatör {vid}: {cnt:,} işlem — istatistiksel üst eşiğin "
                f"üzerinde (ort={vol_mean:.0f}, eşik={vol_hi_thresh:.0f}).",
                eid=vid))
            risk_scores[vid] += 10
        elif cnt < vol_lo_thresh and vol_std > 0 and cnt < 10:
            issues.append(_info(G, "smartcard", "VAL-06_VOLUME_ANOMALY",
                f"Validatör {vid}: {cnt} işlem — aşırı düşük hacim "
                f"(ort={vol_mean:.0f}, alt eşik={vol_lo_thresh:.0f}). "
                f"Cihaz kapanmış veya yeni devreye girmiş olabilir.",
                eid=vid))
            risk_scores[vid] += 5

    # ── VAL-07: Risk Skoru Özeti ─────────────────────────────────────────────
    RISK_LABELS = {
        (0,  30):  ("DÜŞÜK",    "INFO"),
        (30, 60):  ("ORTA",     "WARNING"),
        (60, 80):  ("YÜKSEK",   "WARNING"),
        (80, 999): ("KRİTİK",   "ERROR"),
    }

    high_risk = [(vid, score) for vid, score in risk_scores.items() if score >= 30]
    high_risk.sort(key=lambda x: x[1], reverse=True)

    if high_risk:
        top_str = ", ".join(
            f"[{vid}]={score}p" for vid, score in high_risk[:10]
        )
        more = f" ... ve {len(high_risk) - 10} validatör daha" if len(high_risk) > 10 else ""
        issues.append(_warn(G, "smartcard", "VAL-07_RISK_SCORE",
            f"{len(high_risk)}/{total_validators} validatörde risk skoru ≥30. "
            f"En yüksekler: {top_str}{more}"))

        for vid, score in high_risk[:20]:
            sev_label, sev = next(
                (lbl, sv) for (lo, hi), (lbl, sv) in RISK_LABELS.items()
                if lo <= score < hi
            )
            issues.append(_issue(sev, G, "smartcard", "VAL-07_RISK_SCORE",
                f"Validatör {vid} risk skoru: {score}/100 — {sev_label}. "
                f"İşlem:{v_total[vid]:,} | "
                f"SüresiGeçmiş:{v_expired.get(vid,0)} | "
                f"Tekrar:{v_retap.get(vid,0)} | "
                f"KoordEksik:{v_no_coord.get(vid,0)} | "
                f"UcretAbonman:{v_charged_sub.get(vid,0)}",
                eid=vid))
    else:
        issues.append(_info(G, "smartcard", "VAL-07_RISK_SCORE",
            f"Tüm {total_validators} validatörde risk skoru düşük — "
            f"ciddi anomali tespit edilmedi. ✓"))

    return issues 

# ══════════════════════════════════════════════════════════════
# GRUP 7 — OCCUPANCY  (trip bazlı doluluk verisi)
# ══════════════════════════════════════════════════════════════
#
# Beklenen kolonlar (trip_occupancy_with_trip_ids.csv):
#   trip_id, route_id, direction_id, date, trip_start_time,
#   max_onboard, ridership, is_gtfs_trip, trip_start_source
#
# Kural kodları:
#   OCC-01_OVER_CAPACITY            max_onboard >> kapasite (varsayılan eşik 100)
#   OCC-02_ZERO_RIDERSHIP_GTFS      is_gtfs_trip=True olup ridership=0 olan trip oranı yüksek
#   OCC-03_SYNTHETIC_TRIP_RATE      tap_time_unmatched (GTFS dışı sentetik) trip oranı yüksek
#   OCC-04_GTFS_UNMATCHED_RATE      gtfs_unmatched (GTFS planlı ama tap'siz) trip oranı yüksek
#   OCC-05_RIDERSHIP_LT_ONBOARD     max_onboard > ridership (mantıksız: peak load toplam binişten büyük)
#   OCC-06_TRIP_NOT_IN_GTFS         is_gtfs_trip=True iddiası ama trip_id GTFS'te yok
#   OCC-00_SUMMARY                  genel özet (INFO)
# ══════════════════════════════════════════════════════════════

OCCUPANCY_OVER_CAPACITY_THRESHOLD = 100   # tek otobüs için makul üst sınır
OCCUPANCY_ZERO_RIDERSHIP_PCT      = 15.0  # GTFS trip'lerinin %15'inden fazlası 0 ridership ise
OCCUPANCY_SYNTHETIC_TRIP_PCT      = 5.0   # tap_time_unmatched %5'i geçerse uyar


def run_occupancy_checks(ctx: "RuleContext") -> list[Issue]:
    issues: list[Issue] = []
    G = RuleGroup.OCCUPANCY
    rows = ctx.occupancy_rows or []
    if not rows:
        return issues

    n = len(rows)
    src_cnt: Counter = Counter()
    cap_violations: list[dict] = []
    inverted_rows:  list[dict] = []
    zero_gtfs_trips = 0
    gtfs_trip_total = 0
    not_in_gtfs     = 0

    def _flt(v, default=0.0):
        try: return float(str(v).strip())
        except: return default
    def _bool(v):
        return str(v).strip().lower() in ("true","1","yes","y","t")

    for r in rows:
        src = (r.get("trip_start_source") or "").strip().lower()
        src_cnt[src or "unknown"] += 1
        mx  = _flt(r.get("max_onboard"))
        rd  = _flt(r.get("ridership"))
        is_gtfs = _bool(r.get("is_gtfs_trip"))
        tid = (r.get("trip_id") or "").strip()

        if mx > OCCUPANCY_OVER_CAPACITY_THRESHOLD:
            cap_violations.append(r)
        if rd > 0 and mx > rd:
            inverted_rows.append(r)
        if is_gtfs:
            gtfs_trip_total += 1
            if rd == 0:
                zero_gtfs_trips += 1
            if ctx.trip_ids and tid and tid not in ctx.trip_ids:
                not_in_gtfs += 1

    # OCC-00 özet
    issues.append(_info(G, "trip_occupancy", "OCC-00_SUMMARY",
        f"Doluluk verisi — {n} satır, {len({(r.get('trip_id') or '').strip() for r in rows if (r.get('trip_id') or '').strip()})} unique trip, "
        f"GTFS-eşleşen:{src_cnt.get('gtfs_trip',0)}, GTFS-eşleşmeyen:{src_cnt.get('gtfs_unmatched',0)}, "
        f"Sentetik(tap_time_unmatched):{src_cnt.get('tap_time_unmatched',0)}"))

    # OCC-01 kapasite üstü
    if cap_violations:
        sample = cap_violations[:5]
        for s in sample:
            issues.append(_warn(G, "trip_occupancy", "OCC-01_OVER_CAPACITY",
                f"Yüksek max_onboard={s.get('max_onboard')} (kapasite eşiği {OCCUPANCY_OVER_CAPACITY_THRESHOLD}) "
                f"— hat {s.get('route_id')}, başlangıç {s.get('trip_start_time')}",
                eid=str(s.get("trip_id") or "")))
        if len(cap_violations) > len(sample):
            issues.append(_warn(G, "trip_occupancy", "OCC-01_OVER_CAPACITY",
                f"Toplam {len(cap_violations)} trip'te max_onboard > {OCCUPANCY_OVER_CAPACITY_THRESHOLD}. "
                f"Olası sebep: iniş tahmini eksik (onboard counter düşmüyor)."))

    # OCC-02 GTFS trip ridership=0
    if gtfs_trip_total:
        pct = zero_gtfs_trips / gtfs_trip_total * 100
        msg = (f"GTFS trip'lerinin %{pct:.1f}'i ({zero_gtfs_trips}/{gtfs_trip_total}) için ridership=0. "
               f"GTFS planı bu seferleri içeriyor ama hiç biniş kaydı yok.")
        if pct >= OCCUPANCY_ZERO_RIDERSHIP_PCT:
            issues.append(_warn(G, "trip_occupancy", "OCC-02_ZERO_RIDERSHIP_GTFS", msg))
        else:
            issues.append(_info(G, "trip_occupancy", "OCC-02_ZERO_RIDERSHIP_GTFS", msg))

    # OCC-03 sentetik trip oranı
    synth = src_cnt.get("tap_time_unmatched", 0)
    if n:
        pct = synth / n * 100
        msg = (f"tap_time_unmatched (GTFS'te olmayan sentetik) trip oranı %{pct:.1f} ({synth}/{n}). "
               f"GTFS feed'de eksik seferler olabilir.")
        if pct >= OCCUPANCY_SYNTHETIC_TRIP_PCT:
            issues.append(_warn(G, "trip_occupancy", "OCC-03_SYNTHETIC_TRIP_RATE", msg))
        else:
            issues.append(_info(G, "trip_occupancy", "OCC-03_SYNTHETIC_TRIP_RATE", msg))

    # OCC-04 gtfs_unmatched oranı (info)
    gu = src_cnt.get("gtfs_unmatched", 0)
    if n:
        issues.append(_info(G, "trip_occupancy", "OCC-04_GTFS_UNMATCHED_RATE",
            f"gtfs_unmatched (planda var, tap yok) trip oranı %{gu/n*100:.1f} ({gu}/{n})."))

    # OCC-05 mantıksal tutarsızlık: max_onboard > ridership
    if inverted_rows:
        for s in inverted_rows[:3]:
            issues.append(_err(G, "trip_occupancy", "OCC-05_RIDERSHIP_LT_ONBOARD",
                f"max_onboard ({s.get('max_onboard')}) > ridership ({s.get('ridership')}) — mantıksız.",
                eid=str(s.get("trip_id") or "")))
        if len(inverted_rows) > 3:
            issues.append(_err(G, "trip_occupancy", "OCC-05_RIDERSHIP_LT_ONBOARD",
                f"Toplam {len(inverted_rows)} trip'te max_onboard > ridership."))

    # OCC-06 GTFS iddiası ama trip GTFS'te yok
    if not_in_gtfs:
        issues.append(_warn(G, "trip_occupancy", "OCC-06_TRIP_NOT_IN_GTFS",
            f"is_gtfs_trip=True işaretli {not_in_gtfs} trip GTFS trips.txt içinde bulunamadı."))

    return issues


# ══════════════════════════════════════════════════════════════
# GRUP 8 — ALIGHTING  (kart verisinde iniş tahmini kalitesi)
# ══════════════════════════════════════════════════════════════
#
# Beklenen kolonlar (alighting_predictions.csv) — smartcard_rows içinde:
#   alighting_stop_id, alighting_time, alighting_source, boarding_stop_id,
#   matched_stop_id, route_id, trip_id, ...
#
# alighting_source değerleri:
#   OBSERVED                — gerçek (sonraki biniş gözlenmiş)
#   PROBABILISTIC           — olasılıksal tahmin
#   TERMINAL_NO_DOWNSTREAM  — terminal-fallback (sonraki biniş yok)
#
# Kural kodları:
#   ALI-00_SUMMARY                 dağılım özeti
#   ALI-01_OBSERVED_MISSING        OBSERVED iniş hiç gelmiyor (pipeline bug)
#   ALI-02_ALIGHTING_TIME_MISSING  alighting_time her satırda boş
#   ALI-03_PROB_RATIO_HIGH         PROBABILISTIC oranı çok yüksek
#   ALI-04_TERMINAL_FALLBACK_HIGH  TERMINAL_NO_DOWNSTREAM oranı yüksek
#   ALI-05_ALIGHTING_NOT_IN_GTFS   alighting_stop_id GTFS stops.txt'te yok
# ══════════════════════════════════════════════════════════════

ALIGHTING_PROB_RATIO_PCT     = 30.0
ALIGHTING_TERMINAL_RATIO_PCT = 5.0


def run_alighting_checks(ctx: "RuleContext") -> list[Issue]:
    issues: list[Issue] = []
    G = RuleGroup.ALIGHTING
    rows = ctx.smartcard_rows or []
    if not rows:
        return issues

    # alighting_source sütunu hiç yoksa kart verisinde iniş tahmini yapılmamış
    has_col = any("alighting_source" in r for r in rows[:5])
    if not has_col:
        return issues

    src_cnt: Counter = Counter()
    time_filled = 0
    stop_filled = 0
    has_matched = 0
    not_in_gtfs_stops: set[str] = set()
    n = len(rows)

    for r in rows:
        src = (r.get("alighting_source") or "").strip().upper()
        src_cnt[src or "NONE"] += 1
        if (r.get("alighting_time") or "").strip():
            time_filled += 1
        st = (r.get("alighting_stop_id") or "").strip()
        if st:
            stop_filled += 1
            # GTFS kontrol
            # CSV'de stop_id genelde "1391.0" gibi gelebilir → normalize
            sid = st.split(".")[0] if st.endswith(".0") else st
            if ctx.stop_ids and sid not in ctx.stop_ids:
                not_in_gtfs_stops.add(sid)
        if (r.get("matched_stop_id") or "").strip():
            has_matched += 1

    observed = src_cnt.get("OBSERVED", 0)
    prob     = src_cnt.get("PROBABILISTIC", 0)
    term     = src_cnt.get("TERMINAL_NO_DOWNSTREAM", 0)
    none_    = src_cnt.get("NONE", 0) + src_cnt.get("", 0)
    total_predicted = observed + prob + term

    # ALI-00 özet
    issues.append(_info(G, "smartcard", "ALI-00_SUMMARY",
        f"İniş tahmini — {total_predicted}/{n} satırda tahmin var "
        f"(OBSERVED:{observed}, PROBABILISTIC:{prob}, TERMINAL:{term}, NONE:{none_}). "
        f"GTFS otobüs eşleşmesi: {has_matched}/{n} (%{has_matched/n*100:.1f})."))

    # ALI-01 OBSERVED hiç yok → Yağmur'un dediği bug
    if total_predicted > 0 and observed == 0:
        issues.append(_err(G, "smartcard", "ALI-01_OBSERVED_MISSING",
            f"Pipeline bug: {total_predicted} iniş tahmini üretilmiş ama OBSERVED=0. "
            f"Tüm tahminler olasılıksal/terminal-fallback. Gerçek iniş gözlemi alınamıyor."))

    # ALI-02 alighting_time her satırda boş
    if total_predicted > 0 and time_filled == 0:
        issues.append(_err(G, "smartcard", "ALI-02_ALIGHTING_TIME_MISSING",
            f"alighting_time {total_predicted} tahmin satırının hepsinde boş — "
            f"iniş zamanı pipeline'da yazılmamış."))

    # ALI-03 PROBABILISTIC oranı yüksek
    if total_predicted > 0:
        prob_pct = prob / total_predicted * 100
        msg = f"İniş tahminlerinin %{prob_pct:.1f}'i PROBABILISTIC ({prob}/{total_predicted})."
        if prob_pct >= ALIGHTING_PROB_RATIO_PCT:
            issues.append(_warn(G, "smartcard", "ALI-03_PROB_RATIO_HIGH",
                msg + f" Eşik %{ALIGHTING_PROB_RATIO_PCT}. Veri kalitesi düşük."))
        else:
            issues.append(_info(G, "smartcard", "ALI-03_PROB_RATIO_HIGH", msg))

    # ALI-04 TERMINAL fallback oranı yüksek
    if total_predicted > 0:
        term_pct = term / total_predicted * 100
        if term_pct >= ALIGHTING_TERMINAL_RATIO_PCT:
            issues.append(_warn(G, "smartcard", "ALI-04_TERMINAL_FALLBACK_HIGH",
                f"İniş tahminlerinin %{term_pct:.1f}'i TERMINAL_NO_DOWNSTREAM ({term}/{total_predicted}). "
                f"Trip sonu / shape eksikliği şüphesi."))

    # ALI-05 GTFS stops.txt'te olmayan alighting_stop_id
    if not_in_gtfs_stops:
        sample = ", ".join(list(not_in_gtfs_stops)[:5])
        issues.append(_warn(G, "smartcard", "ALI-05_ALIGHTING_NOT_IN_GTFS",
            f"{len(not_in_gtfs_stops)} alighting_stop_id GTFS stops.txt'te yok. Örnek: {sample}"))

    return issues
