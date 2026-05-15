from __future__ import annotations

import html as html_lib
import json
import os
import warnings
from itertools import combinations

import folium
import numpy as np
import pandas as pd
from folium.plugins import HeatMap

from rules_engine import RuleContext, build_trip_time_alignment

warnings.filterwarnings("ignore", category=UserWarning, module="folium")


def _haversine_vec(lat, lon, clat, clon):
    """lat/lon ile merkez nokta arasindaki km cinsinden Haversine mesafesi."""
    R = 6371.0
    lat = np.asarray(lat, dtype=float)
    lon = np.asarray(lon, dtype=float)
    clat = float(clat)
    clon = float(clon)

    dlat = np.radians(lat - clat)
    dlon = np.radians(lon - clon)
    a = (
        np.sin(dlat / 2) ** 2
        + np.cos(np.radians(clat))
        * np.cos(np.radians(lat))
        * np.sin(dlon / 2) ** 2
    )
    return R * 2 * np.arcsin(np.sqrt(a))


def _clean_id(value) -> str:
    """Normalize ids that arrive from CSV as 123.0 while keeping alphanumeric ids intact."""
    if value is None:
        return ""
    s = str(value).strip()
    if s.endswith(".0") and s[:-2].isdigit():
        return s[:-2]
    return s


def _sort_mixed_key(value):
    s = _clean_id(value)
    return (not s.isdigit(), int(s) if s.isdigit() else s)


def _direction_label(value) -> str:
    s = _clean_id(value)
    if s == "0":
        return "Gidis"
    if s == "1":
        return "Donus"
    if s == "2":
        return "Yon 2 / Ring"
    return f"Yon {s or '-'}"


class GTFSVisualizer:
    def __init__(self, data_pool: dict):
        self.data = data_pool
        self._sc: pd.DataFrame | None = data_pool.get("_smartcard")

    def _ensure_reports_dir(self):
        os.makedirs("reports", exist_ok=True)

    def _write_html(self, filename: str, html: str):
        self._ensure_reports_dir()
        path = os.path.join("reports", filename)
        with open(path, "w", encoding="utf-8") as f:
            f.write(html)
        print(f"  OK  {filename}")

    def _center(self, df: pd.DataFrame) -> tuple[float, float]:
        return float(df["stop_lat"].mean()), float(df["stop_lon"].mean())

    def _col(self, df: pd.DataFrame, *cands: str) -> str | None:
        for c in cands:
            if c in df.columns:
                return c
        return None

    def _stops_clean(self) -> pd.DataFrame | None:
        if "stops.txt" not in self.data:
            return None
        s = self.data["stops.txt"].copy()
        if "stop_id" in s.columns:
            s["stop_id"] = s["stop_id"].map(_clean_id)
        s = s.dropna(subset=["stop_lat", "stop_lon"])
        s[["stop_lat", "stop_lon"]] = s[["stop_lat", "stop_lon"]].apply(pd.to_numeric, errors="coerce")
        s = s.dropna(subset=["stop_lat", "stop_lon"])
        return s

    def create_pressure_heatmap(self):
        if "stop_times.txt" not in self.data or "stops.txt" not in self.data:
            return
        stops = self._stops_clean()
        if stops is None or stops.empty:
            return
        sc = self.data["stop_times.txt"]["stop_id"].value_counts().reset_index()
        sc.columns = ["stop_id", "count"]
        merged = pd.merge(sc, stops, on="stop_id", how="left").dropna(subset=["stop_lat", "stop_lon"])
        if merged.empty:
            return
        m = folium.Map(location=self._center(merged), zoom_start=12, tiles="CartoDB dark_matter")
        HeatMap(merged[["stop_lat", "stop_lon", "count"]].values.tolist(), radius=15).add_to(m)
        self._ensure_reports_dir()
        m.save("reports/pressure_heatmap.html")
        print("  OK  pressure_heatmap.html")

    def create_anomaly_analysis_map(self):
        if "stop_times.txt" not in self.data or "stops.txt" not in self.data:
            return
        stops = self._stops_clean()
        if stops is None or stops.empty:
            return
        sc = self.data["stop_times.txt"]["stop_id"].value_counts().reset_index()
        sc.columns = ["stop_id", "count"]
        merged = pd.merge(sc, stops, on="stop_id", how="left").dropna(subset=["stop_lat", "stop_lon"])
        if merged.empty:
            return
        thresh = merged["count"].mean() + 2 * merged["count"].std()
        anomalies = merged[merged["count"] > thresh]
        m = folium.Map(location=self._center(merged), zoom_start=12, tiles="CartoDB dark_matter")
        for _, row in anomalies.iterrows():
            folium.CircleMarker(
                [row["stop_lat"], row["stop_lon"]],
                radius=10,
                color="red",
                fill=True,
                fill_color="red",
                fill_opacity=0.7,
                popup=f"{row.get('stop_name', row['stop_id'])} - {row['count']} gecis",
            ).add_to(m)
        self._ensure_reports_dir()
        m.save("reports/anomaly_analysis_map.html")
        print("  OK  anomaly_analysis_map.html")

    def create_route_flow_map(self):
        if not all(k in self.data for k in ["trips.txt", "stop_times.txt", "stops.txt"]):
            return
        trips = self.data["trips.txt"]
        st = self.data["stop_times.txt"]
        stops = self._stops_clean()
        if stops is None or stops.empty:
            return
        merged = pd.merge(st, trips, on="trip_id", how="left")
        merged = pd.merge(merged, stops, on="stop_id", how="left").dropna(subset=["stop_lat", "stop_lon"])
        if merged.empty:
            return
        merged[["stop_lat", "stop_lon"]] = merged[["stop_lat", "stop_lon"]].astype(float)
        rf = merged.groupby(["route_id", "stop_id"]).size().reset_index(name="count")
        rf = pd.merge(rf, stops, on="stop_id", how="left").dropna(subset=["stop_lat", "stop_lon"])
        if rf.empty:
            return
        rf[["stop_lat", "stop_lon"]] = rf[["stop_lat", "stop_lon"]].astype(float)
        m = folium.Map(location=self._center(rf), zoom_start=12, tiles="CartoDB dark_matter")
        for _, row in rf.iterrows():
            folium.CircleMarker(
                [row["stop_lat"], row["stop_lon"]],
                radius=min(5 + row["count"] * 0.5, 30),
                color="#3b82f6",
                fill=True,
                fill_color="#3b82f6",
                fill_opacity=0.6,
                popup=f"Hat: {row['route_id']} - {row.get('stop_name', row['stop_id'])} - {row['count']} gecis",
            ).add_to(m)
        self._ensure_reports_dir()
        m.save("reports/route_flow_map.html")
        print("  OK  route_flow_map.html")

    def create_transfer_analysis_map(self):
        if "stop_times.txt" not in self.data or "stops.txt" not in self.data:
            return
        stops = self._stops_clean()
        if stops is None or stops.empty:
            return
        tc = self.data["stop_times.txt"].groupby("stop_id").size().reset_index(name="count")
        tc = pd.merge(tc, stops, on="stop_id", how="left").dropna(subset=["stop_lat", "stop_lon"])
        if tc.empty:
            return
        tc[["stop_lat", "stop_lon"]] = tc[["stop_lat", "stop_lon"]].astype(float)
        m = folium.Map(location=self._center(tc), zoom_start=12, tiles="CartoDB dark_matter")
        for _, row in tc.iterrows():
            folium.CircleMarker(
                [row["stop_lat"], row["stop_lon"]],
                radius=min(5 + row["count"] * 0.5, 30),
                color="#22c55e",
                fill=True,
                fill_color="#22c55e",
                fill_opacity=0.6,
                popup=f"{row.get('stop_name', row['stop_id'])} - {row['count']} aktarma",
            ).add_to(m)
        self._ensure_reports_dir()
        m.save("reports/transfer_analysis_map.html")
        print("  OK  transfer_analysis_map.html")

    def create_network_stops_map(self):
        stops = self._stops_clean()
        if stops is None or stops.empty:
            return
        m = folium.Map(location=self._center(stops), zoom_start=12, tiles="CartoDB dark_matter")
        for _, row in stops.iterrows():
            folium.CircleMarker(
                [row["stop_lat"], row["stop_lon"]],
                radius=3,
                color="#a855f7",
                fill=True,
                fill_color="#a855f7",
                fill_opacity=0.5,
                popup=f"{row.get('stop_name', '')} (ID: {row['stop_id']})",
            ).add_to(m)
        self._ensure_reports_dir()
        m.save("reports/network_stops_map.html")
        print("  OK  network_stops_map.html")

    def create_route_lines_map(self):
        required = ["routes.txt", "trips.txt", "stops.txt", "stop_times.txt"]
        if not all(k in self.data for k in required):
            print("  WARN route_lines_map: gerekli dosyalar eksik")
            return

        routes = self.data["routes.txt"].copy()
        trips = self.data["trips.txt"].copy()
        stops = self._stops_clean()
        stop_times = self.data["stop_times.txt"].copy()
        shapes_df = self.data.get("shapes.txt")

        if stops is None or stops.empty:
            print("  WARN route_lines_map: stops verisi yok")
            return

        for df, cols in (
            (routes, ["route_id"]),
            (trips, ["route_id", "trip_id", "direction_id", "shape_id"]),
            (stop_times, ["trip_id", "stop_id"]),
        ):
            for col in cols:
                if col in df.columns:
                    df[col] = df[col].map(_clean_id)
        if shapes_df is not None:
            shapes_df = shapes_df.copy()
            if "shape_id" in shapes_df.columns:
                shapes_df["shape_id"] = shapes_df["shape_id"].map(_clean_id)

        stop_times["stop_sequence"] = pd.to_numeric(stop_times.get("stop_sequence", 0), errors="coerce").fillna(0).astype(int)

        if "direction_id" not in trips.columns:
            trips["direction_id"] = "0"
        trips["direction_id"] = trips["direction_id"].fillna("0").astype(str)

        ROUTE_TYPE_META = {
            "0": {"label": "Tramvay", "color": "#f59e0b", "icon": "T"},
            "1": {"label": "Metro", "color": "#8b5cf6", "icon": "M"},
            "2": {"label": "Tren", "color": "#10b981", "icon": "R"},
            "3": {"label": "Otobus", "color": "#3b82f6", "icon": "B"},
            "4": {"label": "Feribot", "color": "#06b6d4", "icon": "F"},
            "5": {"label": "Teleferik", "color": "#f97316", "icon": "C"},
            "6": {"label": "Gondol", "color": "#f97316", "icon": "G"},
            "7": {"label": "Funikuler", "color": "#ec4899", "icon": "U"},
            "11": {"label": "Troleybus", "color": "#22c55e", "icon": "P"},
            "12": {"label": "Monoray", "color": "#a855f7", "icon": "Y"},
        }
        DEFAULT_META = {"label": "Hat", "color": "#6b7280", "icon": "B"}

        stop_dict = {row["stop_id"]: row for _, row in stops.iterrows()}
        route_data = {}
        route_list = []

        for _, route_row in routes.iterrows():
            rid = str(route_row.get("route_id", "")).strip()
            rtype = str(route_row.get("route_type", "3")).strip()
            short_name = str(route_row.get("route_short_name", "")).strip()
            long_name = str(route_row.get("route_long_name", "")).strip()
            r_color = str(route_row.get("route_color", "")).strip()
            meta = ROUTE_TYPE_META.get(rtype, DEFAULT_META)
            color = f"#{r_color}" if r_color and len(r_color) == 6 else meta["color"]

            route_trips = trips[trips["route_id"].astype(str) == rid]
            if route_trips.empty:
                continue

            directions_available = sorted(route_trips["direction_id"].unique().tolist(), key=_sort_mixed_key)
            route_data[rid] = {
                "color": color,
                "type_label": meta["label"],
                "type_icon": meta["icon"],
                "short": short_name,
                    "long": long_name,
                    "directions": {},
                    "direction_labels": {},
                }

            for direction in directions_available:
                dir_trips = route_trips[route_trips["direction_id"] == direction]
                if dir_trips.empty:
                    continue
                trip_ids = dir_trips["trip_id"].tolist()
                trip_st = stop_times[stop_times["trip_id"].isin(trip_ids)]
                if trip_st.empty:
                    continue

                best_trip = trip_st.groupby("trip_id")["stop_id"].count().idxmax()
                shape_coords = []

                if shapes_df is not None and "shape_id" in dir_trips.columns and "shape_id" in shapes_df.columns:
                    shape_ids = dir_trips["shape_id"].dropna().astype(str).unique().tolist()
                    if shape_ids:
                        shape_pts = shapes_df[shapes_df["shape_id"].astype(str) == shape_ids[0]].copy()
                        if not shape_pts.empty:
                            shape_pts = shape_pts.dropna(subset=["shape_pt_lat", "shape_pt_lon"])
                            shape_pts[["shape_pt_lat", "shape_pt_lon"]] = shape_pts[["shape_pt_lat", "shape_pt_lon"]].astype(float)
                            shape_pts = shape_pts.sort_values("shape_pt_sequence")
                            shape_coords = shape_pts[["shape_pt_lat", "shape_pt_lon"]].values.tolist()

                ordered_sids = trip_st[trip_st["trip_id"] == best_trip].sort_values("stop_sequence")["stop_id"].tolist()

                if not shape_coords:
                    for sid in ordered_sids:
                        if sid in stop_dict:
                            s = stop_dict[sid]
                            shape_coords.append([float(s["stop_lat"]), float(s["stop_lon"])])

                stop_list = []
                seen = set()
                for sid in ordered_sids:
                    if sid in seen:
                        continue
                    seen.add(sid)
                    if sid in stop_dict:
                        s = stop_dict[sid]
                        stop_list.append(
                            {
                                "lat": float(s["stop_lat"]),
                                "lon": float(s["stop_lon"]),
                                "name": str(s.get("stop_name", sid)),
                                "sid": str(sid),
                                "seq": len(stop_list) + 1,
                                "first": len(stop_list) == 0,
                                "last": False,
                            }
                        )
                if stop_list:
                    stop_list[-1]["last"] = True
                if not stop_list:
                    continue

                route_data[rid]["directions"][direction] = {
                    "shape": shape_coords,
                    "stops": stop_list,
                    "trip_count": int(len(dir_trips)),
                }
                route_data[rid]["direction_labels"][direction] = _direction_label(direction)

            if not route_data[rid]["directions"]:
                del route_data[rid]
                continue

            route_list.append(
                {
                    "id": rid,
                    "short": short_name,
                    "long": long_name,
                    "type": meta["label"],
                    "icon": meta["icon"],
                    "color": color,
                    "directions": list(route_data[rid]["directions"].keys()),
                }
            )

        if not route_data:
            print("  WARN route_lines_map: islenecek hat yok")
            return

        center_lat = stops["stop_lat"].mean()
        center_lon = stops["stop_lon"].mean()
        route_data_json = json.dumps(route_data, ensure_ascii=False)
        route_list_json = json.dumps(route_list, ensure_ascii=False)

        html = self._build_route_lines_html(route_data_json, route_list_json, center_lat, center_lon)
        self._write_html("route_lines_map.html", html)

    def _build_route_lines_html(self, route_data_json, route_list_json, center_lat, center_lon):
        return f"""<!DOCTYPE html>
<html lang="tr"><head><meta charset="UTF-8"><title>Guzergah Hatlari Haritasi</title>
<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.css"/>
<script src="https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.js"></script>
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{font-family:'Segoe UI',system-ui,sans-serif;background:#0d1117;color:#e6edf3;height:100vh;display:flex;flex-direction:column;overflow:hidden}}
#topbar{{padding:10px 16px;background:#161b22;border-bottom:1px solid #30363d;display:flex;align-items:center;gap:10px;flex-wrap:wrap;flex-shrink:0;z-index:1000}}
#topbar h1{{font-size:14px;font-weight:700;color:#79c0ff;white-space:nowrap}}
.search-wrap{{position:relative;flex:1;min-width:160px;max-width:320px}}
#search-input{{width:100%;background:#21262d;border:1px solid #30363d;color:#e6edf3;padding:7px 30px 7px 10px;border-radius:7px;font-size:13px}}
#dropdown{{position:absolute;top:calc(100% + 4px);left:0;right:0;background:#161b22;border:1px solid #30363d;border-radius:8px;max-height:280px;overflow-y:auto;z-index:2000;display:none}}
#dropdown.open{{display:block}}
.dd-item{{padding:8px 12px;cursor:pointer;display:flex;align-items:center;gap:8px;border-bottom:1px solid #21262d}}
.dd-item:hover,.dd-item.active{{background:#21262d}}
.dd-dot{{width:9px;height:9px;border-radius:50%;flex-shrink:0}}
#main{{flex:1;display:flex;position:relative;overflow:hidden}}
#map{{flex:1}}
#side{{width:260px;flex-shrink:0;background:#161b22;border-left:1px solid #30363d;overflow-y:auto;padding:14px;display:none;flex-direction:column;gap:8px}}
#side.open{{display:flex}}
.p-title{{font-size:10px;font-weight:700;color:#8b949e;text-transform:uppercase;letter-spacing:.8px;margin-bottom:5px}}
.p-card{{background:#0d1117;border:1px solid #21262d;border-radius:8px;padding:11px}}
.s-row{{display:flex;justify-content:space-between;font-size:12px;padding:3px 0;border-bottom:1px solid #21262d}}
.s-row:last-child{{border:none}}
.s-lbl{{color:#8b949e}}
.s-val{{font-weight:700;font-size:11px;text-align:right}}
.dir-btn{{background:#21262d;border:1px solid #30363d;color:#8b949e;border-radius:6px;padding:5px 12px;cursor:pointer;font-size:12px}}
.dir-btn.on.fwd{{border-color:#3b82f6;color:#3b82f6;background:rgba(59,130,246,.12)}}
.dir-btn.on.bwd{{border-color:#ef4444;color:#ef4444;background:rgba(239,68,68,.12)}}
.dir-btn.off{{opacity:.45}}
#hint{{position:absolute;bottom:20px;left:50%;transform:translateX(-50%);background:#161b22;border:1px solid #30363d;border-radius:10px;padding:12px 20px;font-size:13px;color:#8b949e;pointer-events:none;z-index:500}}
</style></head><body>
<div id="topbar"><h1>Guzergah Haritasi</h1>
<div class="search-wrap"><input id="search-input" type="text" placeholder="Hat ara..." autocomplete="off" oninput="onSearch(this.value)" onfocus="openDd()" onkeydown="onKey(event)"><div id="dropdown"></div></div>
<div id="dir-wrap" style="display:none;align-items:center;gap:6px"></div>
</div>
<div id="main"><div id="map"></div><div id="side"><div class="p-title">Hat Bilgisi</div><div class="p-card" id="info-card"></div><div class="p-title" style="margin-top:4px">Duraklar</div><div id="stop-list"></div></div><div id="hint">Hat aramak icin yukaridaki kutuya yazin</div></div>
<script>
const RD={route_data_json};
const RL={route_list_json};
const map=L.map('map').setView([{center_lat:.4f},{center_lon:.4f}],12);
L.tileLayer('https://{{s}}.basemaps.cartocdn.com/dark_all/{{z}}/{{x}}/{{y}}{{r}}.png',{{maxZoom:19}}).addTo(map);
let currentRid=null,dirLayers={{}},visibleDirs={{}},ddIdx=-1,filtered=[...RL];
const DIR_PALETTE=['#3b82f6','#ef4444','#22c55e','#f59e0b','#a855f7','#06b6d4','#f97316','#14b8a6'];
function dirSort(a,b){{const na=/^\\d+$/.test(a),nb=/^\\d+$/.test(b);if(na&&nb)return Number(a)-Number(b);if(na!==nb)return na?-1:1;return String(a).localeCompare(String(b));}}
function dirColor(dir){{if(dir==='0')return '#3b82f6';if(dir==='1')return '#ef4444';let h=0;String(dir).split('').forEach(c=>h=(h*31+c.charCodeAt(0))|0);return DIR_PALETTE[Math.abs(h)%DIR_PALETTE.length];}}
function dirLabel(rid,dir){{const d=RD[rid];return (d&&d.direction_labels&&d.direction_labels[dir])||(dir==='0'?'Gidis':dir==='1'?'Donus':'Yon '+dir);}}
function removeLayers(arr){{arr.forEach(l=>map.removeLayer(l));arr.length=0;}}
function clearRouteLayers(){{Object.values(dirLayers).forEach(removeLayers);dirLayers={{}};}}
function drawDir(rid,dir){{const d=RD[rid];const dd=d.directions[dir];if(!dd)return;const color=dirColor(dir);const layers=dirLayers[dir]||[];dirLayers[dir]=layers;const coords=dd.shape&&dd.shape.length>1?dd.shape:null;if(coords)layers.push(L.polyline(coords,{{color,weight:4,opacity:0.9}}).addTo(map));dd.stops.forEach(s=>{{const isEnd=s.first||s.last;const mc=s.first?'#22c55e':color;const r=isEnd?8:5;const circle=L.circleMarker([s.lat,s.lon],{{radius:r,color:'#0d1117',weight:1.5,fillColor:mc,fillOpacity:1}}).bindPopup('<b>'+s.seq+'. '+s.name+'</b><br>ID: '+s.sid+'<br>'+dirLabel(rid,dir)).addTo(map);layers.push(circle);}});}}
function redrawAll(){{const d=currentRid?RD[currentRid]:null;if(!d)return;clearRouteLayers();Object.keys(d.directions).sort(dirSort).forEach(dir=>{{if(visibleDirs[dir])drawDir(currentRid,dir);}});const all=Object.values(dirLayers).flat();if(all.length)map.fitBounds(L.featureGroup(all).getBounds().pad(0.1));}}
function selectRoute(rid){{closeDd();const d=RD[rid];if(!d)return;currentRid=rid;visibleDirs={{}};Object.keys(d.directions).forEach(dir=>visibleDirs[dir]=true);document.getElementById('hint').style.display='none';document.getElementById('search-input').value='';renderDirButtons(rid);redrawAll();renderSide(rid);}}
function renderDirButtons(rid){{const d=RD[rid];const wrap=document.getElementById('dir-wrap');wrap.style.display='flex';wrap.innerHTML='<span style="font-size:12px;color:#8b949e">Yon:</span>';Object.keys(d.directions).sort(dirSort).forEach(dir=>{{const btn=document.createElement('button');btn.className='dir-btn on';btn.style.borderColor=dirColor(dir);btn.style.color=dirColor(dir);btn.textContent=dirLabel(rid,dir);btn.onclick=()=>toggleDir(dir);btn.dataset.dir=dir;wrap.appendChild(btn);}});}}
function toggleDir(dir){{if(!currentRid)return;const d=RD[currentRid];if(!d.directions[dir])return;visibleDirs[dir]=!visibleDirs[dir];if(!Object.values(visibleDirs).some(Boolean))visibleDirs[dir]=true;updateDirButtons();redrawAll();}}
function updateDirButtons(){{document.querySelectorAll('#dir-wrap .dir-btn').forEach(btn=>{{const on=!!visibleDirs[btn.dataset.dir];btn.classList.toggle('on',on);btn.classList.toggle('off',!on);btn.style.background=on?dirColor(btn.dataset.dir)+'20':'';}});}}
function renderSide(rid){{const d=RD[rid];document.getElementById('side').classList.add('open');let h='<div class="s-row"><span class="s-lbl">Hat ID</span><span class="s-val">'+rid+'</span></div><div class="s-row"><span class="s-lbl">Kisa</span><span class="s-val">'+(d.short||'-')+'</span></div><div class="s-row"><span class="s-lbl">Tur</span><span class="s-val">'+d.type_label+'</span></div>';document.getElementById('info-card').innerHTML=h;let sH='';Object.keys(d.directions).sort(dirSort).forEach(function(dir){{const dd=d.directions[dir];const color=dirColor(dir);sH+='<div style="font-size:10px;font-weight:700;background:'+color+'20;color:'+color+';padding:4px 8px;border-radius:4px;margin:6px 0 4px;display:inline-block">'+dirLabel(rid,dir)+'</div>';dd.stops.forEach(function(s){{sH+='<div style="font-size:11px;padding:3px 0;border-bottom:1px solid #21262d;cursor:pointer" onclick="map.setView(['+s.lat+','+s.lon+'],16)">'+s.seq+'. '+s.name+'</div>';}});}});document.getElementById('stop-list').innerHTML=sH;}}
function onSearch(q){{ddIdx=-1;const lq=q.toLowerCase();filtered=RL.filter(r=>(r.short||'').toLowerCase().includes(lq)||(r.long||'').toLowerCase().includes(lq)||(r.id||'').toLowerCase().includes(lq));renderDd(filtered);openDd();}}
function renderDd(list){{const dd=document.getElementById('dropdown');if(!list.length){{dd.innerHTML='<div style="padding:14px;color:#8b949e;text-align:center">Sonuc yok</div>';return;}}dd.innerHTML=list.slice(0,80).map((r,i)=>'<div class="dd-item" onclick="selectRoute('+JSON.stringify(r.id)+')"><div style="flex:1"><div style="font-size:13px;font-weight:600">'+(r.short||r.id)+(r.long?': '+r.long:'')+'</div><div style="font-size:11px;color:#8b949e">'+r.type+'</div></div><div class="dd-dot" style="background:'+r.color+'"></div></div>').join('');}}
function openDd(){{if(!filtered.length)filtered=[...RL];renderDd(filtered);document.getElementById('dropdown').classList.add('open');}}
function closeDd(){{setTimeout(()=>document.getElementById('dropdown').classList.remove('open'),150);}}
function onKey(e){{if(e.key==='Escape')closeDd();}}
document.addEventListener('click',e=>{{if(!e.target.closest('.search-wrap'))closeDd();}});
</script></body></html>"""

    def create_gidis_donus_map(self):
        required = ["trips.txt", "stop_times.txt", "stops.txt"]
        if not all(k in self.data for k in required):
            print("  WARN gidis_donus_map: gerekli dosyalar eksik")
            return

        trips = self.data["trips.txt"].copy()
        stop_times = self.data["stop_times.txt"].copy()
        stops = self._stops_clean()
        if stops is None or stops.empty:
            return

        for df, cols in (
            (trips, ["trip_id", "route_id", "direction_id"]),
            (stop_times, ["trip_id", "stop_id"]),
        ):
            for col in cols:
                if col in df.columns:
                    df[col] = df[col].map(_clean_id)

        if "direction_id" not in trips.columns:
            trips["direction_id"] = 0
        trips["direction_id"] = trips["direction_id"].fillna(0).astype(str)

        merged = pd.merge(stop_times, trips[["trip_id", "route_id", "direction_id"]], on="trip_id", how="left")
        merged = pd.merge(merged, stops[["stop_id", "stop_name", "stop_lat", "stop_lon"]], on="stop_id", how="left")
        merged = merged.dropna(subset=["stop_lat", "stop_lon"])
        if merged.empty:
            return
        merged[["stop_lat", "stop_lon"]] = merged[["stop_lat", "stop_lon"]].astype(float)

        route_ids = sorted(merged["route_id"].dropna().astype(str).unique().tolist(), key=_sort_mixed_key)
        route_data = {}
        route_info = {}

        stop_times_sorted = stop_times.copy()
        stop_times_sorted["stop_sequence"] = pd.to_numeric(stop_times_sorted.get("stop_sequence", 0), errors="coerce")

        for route_id in route_ids:
            rid_str = str(route_id)
            route_data[rid_str] = {}

            route_trips = trips[trips["route_id"].astype(str) == rid_str]
            dir_vc = route_trips["direction_id"].value_counts()
            dir_counts = {str(k): int(dir_vc[k]) for k in sorted(dir_vc.index.astype(str).tolist(), key=_sort_mixed_key)}
            fwd_count = int(dir_counts.get("0", 0))
            bwd_count = int(dir_counts.get("1", 0))
            total_count = len(route_trips)

            all_trip_ids = route_trips["trip_id"].tolist()
            trip_st = stop_times_sorted[stop_times_sorted["trip_id"].isin(all_trip_ids)]

            first_dep, last_dep = "-", "-"
            if not trip_st.empty and "departure_time" in trip_st.columns and trip_st["stop_sequence"].notna().any():
                idx = trip_st.groupby("trip_id")["stop_sequence"].idxmin()
                first_stops = trip_st.loc[idx]
                # bos string'leri filtrele
                dep_times = first_stops["departure_time"].dropna().astype(str).str.strip()
                dep_times = dep_times[dep_times != ""].sort_values().tolist()
                if dep_times:
                    first_dep = dep_times[0][:5]
                    last_dep = dep_times[-1][:5]

            sc_cards = 0
            if self._sc is not None:
                sc_col = self._col(self._sc, "route_id", "hat_id", "route_no", "routeid")
                card_col = self._col(self._sc, "card_id", "masked_card_id", "kart_id")
                if sc_col and card_col:
                    sc_sub = self._sc[self._sc[sc_col].astype(str) == rid_str]
                    sc_cards = int(sc_sub[card_col].nunique())

            route_info[rid_str] = {
                "route_id": rid_str,
                "fwd": fwd_count,
                "bwd": bwd_count,
                "total": total_count,
                "first_dep": first_dep,
                "last_dep": last_dep,
                "sc_cards": sc_cards,
                "dir_counts": dir_counts,
                "dir_labels": {d: _direction_label(d) for d in dir_counts},
            }

            for direction in sorted(route_trips["direction_id"].dropna().astype(str).unique().tolist(), key=_sort_mixed_key):
                subset = merged[(merged["route_id"].astype(str) == rid_str) & (merged["direction_id"] == direction)]
                if subset.empty:
                    continue
                counts = subset.groupby("stop_id").size().reset_index(name="count")
                subset_stops = pd.merge(counts, stops, on="stop_id", how="left").dropna(subset=["stop_lat", "stop_lon"])
                subset_stops[["stop_lat", "stop_lon"]] = subset_stops[["stop_lat", "stop_lon"]].astype(float)
                route_data[rid_str][direction] = [
                    {
                        "lat": float(row["stop_lat"]),
                        "lon": float(row["stop_lon"]),
                        "name": str(row.get("stop_name", row["stop_id"])),
                        "count": int(row["count"]),
                        "sid": str(row["stop_id"]),
                    }
                    for _, row in subset_stops.iterrows()
                ]

        route_data_json = json.dumps(route_data, ensure_ascii=False)
        route_info_json = json.dumps(route_info, ensure_ascii=False)
        route_options = "".join(f'<option value="{html_lib.escape(r, quote=True)}">{html_lib.escape(r)}</option>' for r in route_ids)
        center_lat = merged["stop_lat"].mean()
        center_lon = merged["stop_lon"].mean()

        html = f"""<!DOCTYPE html>
<html lang="tr"><head><meta charset="UTF-8"><title>Gidis-Donus Haritasi</title>
<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.css"/>
<script src="https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.js"></script>
<style>*{{box-sizing:border-box;margin:0;padding:0}}body{{font-family:'Segoe UI',system-ui,sans-serif;background:#0d1117;color:#e6edf3;height:100vh;display:flex;flex-direction:column}}#topbar{{padding:10px 18px;background:#161b22;border-bottom:1px solid #30363d;display:flex;gap:12px;align-items:center;flex-wrap:wrap;flex-shrink:0}}#topbar h1{{font-size:15px;color:#79c0ff}}select{{background:#21262d;border:1px solid #30363d;color:#e6edf3;padding:5px 10px;border-radius:6px}}#main{{display:flex;flex:1;overflow:hidden}}#map{{flex:1}}#info-panel{{width:280px;background:#161b22;border-left:1px solid #30363d;overflow-y:auto;padding:16px}}.panel-section{{background:#0d1117;border:1px solid #21262d;border-radius:8px;padding:12px;margin-bottom:12px}}.stat-row{{display:flex;justify-content:space-between;padding:4px 0;border-bottom:1px solid #21262d;font-size:12px}}.stat-row:last-child{{border:none}}.stat-label{{color:#8b949e}}.stat-val{{font-weight:700}}.empty-panel{{color:#8b949e;text-align:center;padding:24px 0}}</style>
</head><body>
<div id="topbar"><h1>Gidis-Donus Haritasi</h1><label>Hat:</label><select id="routeSelect" onchange="updateMap()"><option value="">- Hat seciniz -</option>{route_options}</select></div>
<div id="main"><div id="map"></div><div id="info-panel"><div class="empty-panel">Hat secildiginde detaylar burada gorunecek</div></div></div>
<script>
const ROUTE_DATA={route_data_json};
const ROUTE_INFO={route_info_json};
const map=L.map('map').setView([{center_lat:.4f},{center_lon:.4f}],12);
L.tileLayer('https://{{s}}.basemaps.cartocdn.com/dark_all/{{z}}/{{x}}/{{y}}{{r}}.png',{{maxZoom:19}}).addTo(map);
let layers=[];
const DIR_PALETTE=['#3b82f6','#ef4444','#22c55e','#f59e0b','#a855f7','#06b6d4','#f97316','#14b8a6'];
function dirColor(dir){{if(dir==='0')return '#3b82f6';if(dir==='1')return '#ef4444';let h=0;String(dir).split('').forEach(c=>h=(h*31+c.charCodeAt(0))|0);return DIR_PALETTE[Math.abs(h)%DIR_PALETTE.length];}}
function dirLabel(rid,dir){{const info=ROUTE_INFO[rid];return (info&&info.dir_labels&&info.dir_labels[dir])||(dir==='0'?'Gidis':dir==='1'?'Donus':'Yon '+dir);}}
function clearLayers(){{layers.forEach(l=>map.removeLayer(l));layers=[];}}
function updateMap(){{clearLayers();const rid=document.getElementById('routeSelect').value;if(!rid){{renderPanel(null);return;}}const dirs=ROUTE_DATA[rid]||{{}};Object.entries(dirs).forEach(([dir,stops])=>{{const color=dirColor(dir);stops.forEach(s=>{{const r=Math.min(6+s.count*0.3,22);const circle=L.circleMarker([s.lat,s.lon],{{radius:r,color:color,fillColor:color,fillOpacity:0.75,weight:1.5}}).bindPopup('<b>'+s.name+'</b><br>ID: '+s.sid+'<br>Yon: '+dirLabel(rid,dir)+'<br>Gecis: '+s.count);circle.addTo(map);layers.push(circle);}});}});if(layers.length)map.fitBounds(L.featureGroup(layers).getBounds().pad(0.1));renderPanel(rid);}}
function renderPanel(rid){{const panel=document.getElementById('info-panel');if(!rid||!ROUTE_INFO[rid]){{panel.innerHTML='<div class="empty-panel">Hat secildiginde detaylar burada gorunecek</div>';return;}}const info=ROUTE_INFO[rid];const total=info.total||1;let dirRows='';Object.entries(info.dir_counts||{{}}).forEach(([dir,count])=>{{const pct=(count/total*100).toFixed(0);dirRows+='<div class="stat-row"><span class="stat-label">'+dirLabel(rid,dir)+'</span><span class="stat-val" style="color:'+dirColor(dir)+'">'+count+' (%'+pct+')</span></div>';}});panel.innerHTML='<div class="panel-section"><div class="stat-row"><span class="stat-label">Hat ID</span><span class="stat-val">'+info.route_id+'</span></div><div class="stat-row"><span class="stat-label">Toplam Sefer</span><span class="stat-val">'+info.total+'</span></div>'+dirRows+'<div class="stat-row"><span class="stat-label">Ilk Kalkis</span><span class="stat-val">'+info.first_dep+'</span></div><div class="stat-row"><span class="stat-label">Son Kalkis</span><span class="stat-val">'+info.last_dep+'</span></div></div>'+(info.sc_cards>0?'<div class="panel-section"><div class="stat-row"><span class="stat-label">Benzersiz Kart</span><span class="stat-val" style="color:#f97316">'+info.sc_cards+'</span></div></div>':'');}}
</script></body></html>"""
        self._write_html("gidis_donus_map.html", html)

    def create_sefer_kart_grafik(self):
        required = ["stop_times.txt", "trips.txt"]
        if not all(k in self.data for k in required):
            print("  WARN sefer_kart_grafik: stop_times.txt veya trips.txt eksik")
            return

        stop_times = self.data["stop_times.txt"].copy()
        trips = self.data["trips.txt"].copy()
        for df, cols in ((trips, ["trip_id", "route_id"]), (stop_times, ["trip_id"])):
            for col in cols:
                if col in df.columns:
                    df[col] = df[col].map(_clean_id)
        if "departure_time" not in stop_times.columns:
            print("  WARN sefer_kart_grafik: departure_time kolonu yok")
            return

        stop_times["stop_sequence"] = pd.to_numeric(stop_times.get("stop_sequence", 0), errors="coerce").fillna(0)
        first_stops = stop_times.loc[
            stop_times.groupby("trip_id")["stop_sequence"].idxmin(),
            ["trip_id", "departure_time"],
        ].copy()
        # bos string'leri filtrele
        first_stops["departure_time"] = first_stops["departure_time"].astype(str).str.strip()
        first_stops = first_stops[first_stops["departure_time"] != ""]
        first_stops["hour"] = first_stops["departure_time"].str[:2].str.zfill(2)
        merged = pd.merge(first_stops, trips[["trip_id", "route_id"]], on="trip_id", how="left")

        grouped = merged.groupby(["route_id", "hour"]).size().reset_index(name="deger")
        y_label = "Sefer Sayisi"
        subtitle = "Saate gore sefer sayisi dagilimi"

        if self._sc is not None:
            sc = self._sc.copy()
            route_col = self._col(sc, "route_id", "hat_id", "route_no", "routeid")
            card_col = self._col(sc, "card_id", "masked_card_id", "kart_id")
            ts_col = self._col(sc, "timestamp", "islem_tarihi", "datetime", "transaction_time")
            if route_col and card_col and ts_col:
                sc[ts_col] = pd.to_datetime(sc[ts_col], errors="coerce")
                sc = sc.dropna(subset=[ts_col])
                if not sc.empty:
                    sc["hour"] = sc[ts_col].dt.hour.astype(int).astype(str).str.zfill(2)
                    grouped = sc.groupby([route_col, "hour"])[card_col].nunique().reset_index(name="deger")
                    grouped.columns = ["route_id", "hour", "deger"]
                    y_label = "Benzersiz Kart Sayisi"
                    subtitle = "Saate gore benzersiz akilli kart basim sayisi"

        route_ids = sorted(grouped["route_id"].dropna().astype(str).unique().tolist(), key=_sort_mixed_key)
        route_options = "".join(f'<option value="{html_lib.escape(r, quote=True)}">{html_lib.escape(r)}</option>' for r in route_ids)
        chart_data = {}
        for route_id in route_ids:
            sub = grouped[grouped["route_id"].astype(str) == str(route_id)].sort_values("hour")
            hour_map = dict(zip(sub["hour"].astype(str).tolist(), sub["deger"].tolist()))
            all_h = [str(h).zfill(2) for h in range(29)]
            vals = [int(hour_map.get(h, 0)) for h in all_h]
            nz = [i for i, v in enumerate(vals) if v > 0]
            if nz:
                first_nz = nz[0]
                last_nz = nz[-1] + 1
            else:
                first_nz = 0
                last_nz = len(vals)
            th = all_h[first_nz:last_nz]
            tv = vals[first_nz:last_nz]
            chart_data[str(route_id)] = {
                "labels": [h + ":00" for h in th],
                "values": tv,
                "peak": max(tv) if tv else 0,
                "total": sum(tv),
            }

        chart_data_json = json.dumps(chart_data, ensure_ascii=False)
        html = f"""<!DOCTYPE html>
<html lang="tr"><head><meta charset="UTF-8"><title>Sefer Bazli Grafik</title>
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js"></script>
<style>*{{box-sizing:border-box;margin:0;padding:0}}body{{font-family:'Segoe UI',system-ui,sans-serif;background:#0d1117;color:#e6edf3;padding:24px}}h2{{color:#79c0ff;margin-bottom:4px}}.subtitle{{font-size:12px;color:#8b949e;margin-bottom:20px}}select{{background:#21262d;border:1px solid #30363d;color:#e6edf3;padding:6px 10px;border-radius:6px}}.stats-row{{display:flex;gap:10px;margin-bottom:16px;flex-wrap:wrap}}.mini-card{{background:#161b22;border:1px solid #30363d;border-radius:8px;padding:10px 16px;flex:1;min-width:100px}}.mini-label{{font-size:10px;color:#8b949e;text-transform:uppercase}}.mini-val{{font-size:20px;font-weight:700;margin-top:2px}}#chartWrap{{background:#161b22;border:1px solid #30363d;border-radius:10px;padding:20px}}#nodata{{color:#8b949e;display:none;text-align:center;padding:20px}}</style>
</head><body>
<h2>{y_label}</h2><p class="subtitle">{subtitle}</p>
<div style="margin-bottom:20px"><label style="color:#8b949e">Hat:</label> <select id="routeSelect" onchange="updateChart()"><option value="">- Seciniz -</option>{route_options}</select></div>
<div class="stats-row" id="stats-row" style="display:none"><div class="mini-card"><div class="mini-label">Toplam</div><div class="mini-val" id="stat-total" style="color:#79c0ff">-</div></div><div class="mini-card"><div class="mini-label">Zirve Saat</div><div class="mini-val" id="stat-peak-hour" style="color:#f59e0b">-</div></div><div class="mini-card"><div class="mini-label">Zirve Deger</div><div class="mini-val" id="stat-peak" style="color:#22c55e">-</div></div></div>
<div id="chartWrap"><canvas id="myChart"></canvas><div id="nodata">Bu hat icin veri yok.</div></div>
<script>
const CHART_DATA={chart_data_json};
let chartInst=null;
function updateChart(){{
  const rid=document.getElementById('routeSelect').value;
  const nodata=document.getElementById('nodata');
  const statsRow=document.getElementById('stats-row');
  if(!rid||!CHART_DATA[rid]||!CHART_DATA[rid].values.length){{
    if(chartInst){{chartInst.destroy();chartInst=null;}}
    nodata.style.display='block';
    statsRow.style.display='none';
    return;
  }}
  nodata.style.display='none';
  const d=CHART_DATA[rid];
  const peakIdx=d.values.indexOf(Math.max(...d.values));
  document.getElementById('stat-total').textContent=d.total.toLocaleString();
  document.getElementById('stat-peak-hour').textContent=d.labels[peakIdx]||'-';
  document.getElementById('stat-peak').textContent=d.values[peakIdx]||0;
  statsRow.style.display='flex';
  if(chartInst) chartInst.destroy();
  chartInst=new Chart(document.getElementById('myChart'), {{
    type:'bar',
    data:{{
      labels:d.labels,
      datasets:[{{
        label:'{y_label}',
        data:d.values,
        backgroundColor:d.values.map((v,i)=>i===peakIdx?'rgba(245,158,11,0.85)':'rgba(121,192,255,0.65)'),
        borderColor:d.values.map((v,i)=>i===peakIdx?'#f59e0b':'#79c0ff'),
        borderWidth:1,
        borderRadius:4
      }}]
    }},
    options:{{
      responsive:true,
      plugins:{{legend:{{labels:{{color:'#e6edf3'}}}}}},
      scales:{{
        x:{{ticks:{{color:'#8b949e'}},grid:{{color:'#21262d'}}}},
        y:{{ticks:{{color:'#8b949e'}},grid:{{color:'#21262d'}},beginAtZero:true}}
      }}
    }}
  }});
}}
</script></body></html>"""
        self._write_html("sefer_kart_grafik.html", html)

    def create_gidis_donus_pie_chart(self):
        if "trips.txt" not in self.data:
            print("  WARN gidis_donus_pie_chart: trips.txt eksik")
            return

        trips = self.data["trips.txt"].copy()
        for col in ["route_id", "direction_id"]:
            if col in trips.columns:
                trips[col] = trips[col].map(_clean_id)
        if "direction_id" not in trips.columns:
            trips["direction_id"] = "0"
        trips["direction_id"] = trips["direction_id"].fillna("0").astype(str)

        route_ids = sorted(trips["route_id"].dropna().astype(str).unique().tolist(), key=_sort_mixed_key)
        route_options = "".join(f'<option value="{html_lib.escape(r, quote=True)}">{html_lib.escape(r)}</option>' for r in route_ids)
        pie_data = {}
        for rid in route_ids:
            sub = trips[trips["route_id"].astype(str) == str(rid)]
            dir_vc = sub["direction_id"].value_counts()
            dirs = {str(k): int(dir_vc[k]) for k in sorted(dir_vc.index.astype(str).tolist(), key=_sort_mixed_key)}
            pie_data[str(rid)] = {
                "dirs": dirs,
                "labels": {d: _direction_label(d) for d in dirs},
            }

        pie_data_json = json.dumps(pie_data, ensure_ascii=False)
        html = f"""<!DOCTYPE html>
<html lang="tr"><head><meta charset="UTF-8"><title>Gidis-Donus Oranlari</title>
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js"></script>
<style>body{{margin:0;font-family:'Segoe UI',system-ui,sans-serif;background:#0d1117;color:#e6edf3;padding:24px}}h2{{color:#79c0ff;margin-bottom:16px}}select{{background:#21262d;border:1px solid #30363d;color:#e6edf3;padding:6px 10px;border-radius:6px}}#chartWrap{{background:#161b22;border:1px solid #30363d;border-radius:12px;padding:24px;width:400px;margin-top:20px}}#stats{{margin-top:16px;color:#8b949e;line-height:2}}</style>
</head><body>
<h2>Gidis-Donus Oranlari</h2>
<div><label style="color:#8b949e">Hat:</label> <select id="routeSelect" onchange="updatePie()"><option value="">- Seciniz -</option>{route_options}</select></div>
<div id="chartWrap"><canvas id="myPie"></canvas></div>
<div id="stats"></div>
<script>
const PIE_DATA={pie_data_json};
let pieInst=null;
const DIR_PALETTE=['#3b82f6','#ef4444','#22c55e','#f59e0b','#a855f7','#06b6d4','#f97316','#14b8a6'];
function dirColor(dir){{if(dir==='0')return '#3b82f6';if(dir==='1')return '#ef4444';let h=0;String(dir).split('').forEach(c=>h=(h*31+c.charCodeAt(0))|0);return DIR_PALETTE[Math.abs(h)%DIR_PALETTE.length];}}
function updatePie(){{const rid=document.getElementById('routeSelect').value;if(!rid||!PIE_DATA[rid])return;const d=PIE_DATA[rid];const dirs=d.dirs||{{}};const keys=Object.keys(dirs);const labels=keys.map(k=>(d.labels&&d.labels[k])||('Yon '+k));const values=keys.map(k=>dirs[k]);const colors=keys.map(k=>dirColor(k));const total=values.reduce((a,b)=>a+b,0)||1;if(pieInst)pieInst.destroy();pieInst=new Chart(document.getElementById('myPie'),{{type:'doughnut',data:{{labels:labels,datasets:[{{data:values,backgroundColor:colors.map(c=>c+'cc'),borderColor:colors,borderWidth:2}}]}},options:{{responsive:true,plugins:{{legend:{{labels:{{color:'#e6edf3'}}}}}}}}}});document.getElementById('stats').innerHTML='Hat <b>'+rid+'</b> - '+keys.map((k,i)=>labels[i]+': '+dirs[k]+' (%'+(dirs[k]/total*100).toFixed(1)+')').join(' / ');}}
</script></body></html>"""
        self._write_html("gidis_donus_pie_chart.html", html)

    def create_smartcard_match_report(self):
        self._ensure_reports_dir()
        if self._sc is None:
            gtfs_stops = len(self.data.get("stops.txt", pd.DataFrame()))
            gtfs_routes = len(self.data.get("routes.txt", pd.DataFrame()))
            gtfs_trips = len(self.data.get("trips.txt", pd.DataFrame()))
            html = f"""<!DOCTYPE html>
<html lang="tr"><head><meta charset="UTF-8"><title>SC-GTFS Eslesme</title>
<style>body{{margin:0;font-family:'Segoe UI',system-ui,sans-serif;background:#0d1117;color:#e6edf3;padding:40px;text-align:center}}h1{{color:#79c0ff;margin-bottom:8px}}p{{color:#8b949e;margin-bottom:24px}}.gc{{background:#161b22;border:1px solid #30363d;border-radius:10px;padding:14px 22px;display:inline-block;margin:5px}}.glabel{{font-size:11px;color:#8b949e}}.gval{{font-size:28px;font-weight:700;color:#79c0ff}}</style>
</head><body><h1>GTFS - Akilli Kart Eslesme Raporu</h1><p>Akilli kart verisi yuklenmemis.</p><div class="gc"><div class="glabel">Duraklar</div><div class="gval">{gtfs_stops}</div></div><div class="gc"><div class="glabel">Hatlar</div><div class="gval">{gtfs_routes}</div></div><div class="gc"><div class="glabel">Seferler</div><div class="gval">{gtfs_trips}</div></div></body></html>"""
            self._write_html("smartcard_match_report.html", html)
            return

        sc = self._sc.copy()
        INVALID_VALUES = {"unknown", "null", "none", "n/a", "-", "nan", ""}

        def clean_set(series) -> set:
            return {
                _clean_id(v)
                for v in series.dropna().astype(str).str.strip()
                if v.lower() not in INVALID_VALUES and _clean_id(v)
            }

        gtfs_stops = clean_set(self.data.get("stops.txt", pd.DataFrame()).get("stop_id", pd.Series(dtype="object")))
        gtfs_routes = clean_set(self.data.get("routes.txt", pd.DataFrame()).get("route_id", pd.Series(dtype="object")))
        gtfs_trips = clean_set(self.data.get("trips.txt", pd.DataFrame()).get("trip_id", pd.Series(dtype="object")))

        sc_stop_col = self._col(sc, "stop_id", "durak_id", "stopid")
        sc_route_col = self._col(sc, "route_id", "hat_id", "route_no", "routeid")
        sc_trip_col = self._col(sc, "trip_id", "sefer_id", "tripid")

        sc_stops = clean_set(sc[sc_stop_col]) if sc_stop_col else set()
        sc_routes = clean_set(sc[sc_route_col]) if sc_route_col else set()
        sc_trips = clean_set(sc[sc_trip_col]) if sc_trip_col else set()

        def rows_for_ctx(fname: str) -> list[dict]:
            df = self.data.get(fname, pd.DataFrame())
            if df is None or df.empty:
                return []
            return df.fillna("").astype(str).to_dict("records")

        trip_alignment = None
        if {"trips.txt", "stop_times.txt"}.issubset(self.data.keys()) and not sc.empty:
            try:
                ctx = RuleContext(
                    files={
                        "trips.txt": rows_for_ctx("trips.txt"),
                        "stop_times.txt": rows_for_ctx("stop_times.txt"),
                        "calendar.txt": rows_for_ctx("calendar.txt"),
                        "calendar_dates.txt": rows_for_ctx("calendar_dates.txt"),
                    },
                    smartcard_rows=sc.fillna("").astype(str).to_dict("records"),
                )
                trip_alignment = build_trip_time_alignment(ctx)
            except Exception as e:
                print(f"  WARN smartcard_match_report: trip saat eslesmesi hesaplanamadi: {e}")

        def build(gtfs_set, sc_set, entity):
            matched = len(gtfs_set & sc_set)
            return {
                "entity": entity,
                "only_gtfs": sorted(gtfs_set - sc_set, key=_sort_mixed_key),
                "only_sc": sorted(sc_set - gtfs_set, key=_sort_mixed_key),
                "both": sorted(gtfs_set & sc_set, key=_sort_mixed_key),
                "total_gtfs": len(gtfs_set),
                "total_sc": len(sc_set),
                "matched": matched,
            }

        def build_trip_time_table():
            if not trip_alignment or trip_alignment.get("skipped"):
                return build(gtfs_trips, sc_trips, "Sefer (trip_id)")
            matched_rows = trip_alignment.get("matched_rows", [])
            card_only_rows = trip_alignment.get("card_only_rows", [])
            gtfs_only_rows = trip_alignment.get("gtfs_only_rows", [])
            return {
                "entity": "Sefer (başlangıç saati)",
                "mode": "time_match",
                "only_gtfs": [row["id"] for row in gtfs_only_rows],
                "only_sc": [row["id"] for row in card_only_rows],
                "both": [row["id"] for row in matched_rows],
                "total_gtfs": len(matched_rows) + len(gtfs_only_rows),
                "total_sc": len(matched_rows) + len(card_only_rows),
                "matched": len(matched_rows),
                "card_only": len(card_only_rows),
                "gtfs_only": len(gtfs_only_rows),
            }

        tables = [
            build(gtfs_stops, sc_stops, "Durak (stop_id)"),
            build(gtfs_routes, sc_routes, "Hat (route_id)"),
            build_trip_time_table(),
        ]
        tables_json = json.dumps(tables, ensure_ascii=False)
        html = f"""<!DOCTYPE html>
<html lang="tr"><head><meta charset="UTF-8"><title>GTFS - Akilli Kart Eslesme</title>
<style>*{{box-sizing:border-box;margin:0;padding:0}}body{{font-family:'Segoe UI',system-ui,sans-serif;background:#0d1117;color:#e6edf3;padding:28px}}h1{{color:#79c0ff;margin-bottom:6px}}.lead{{color:#8b949e;max-width:980px;line-height:1.6;margin-bottom:18px}}.guide{{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px;margin-bottom:18px}}.guide-card{{background:#161b22;border:1px solid #30363d;border-radius:10px;padding:13px}}.guide-card b{{display:block;margin-bottom:4px}}.guide-card p{{color:#8b949e;font-size:12px;line-height:1.5}}.tabs{{display:flex;gap:2px;border-bottom:1px solid #30363d;margin-top:8px;flex-wrap:wrap}}.tab{{padding:9px 18px;background:#161b22;border:1px solid #30363d;border-bottom:none;cursor:pointer;color:#8b949e;border-radius:8px 8px 0 0}}.tab.active{{background:#21262d;color:#79c0ff}}.tab-content{{display:none;background:#161b22;border:1px solid #30363d;padding:20px;border-radius:0 8px 8px 8px}}.tab-content.active{{display:block}}.summary-bar{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-bottom:14px}}.scard{{background:#0d1117;border:1px solid #21262d;border-radius:8px;padding:12px 16px}}.slabel{{font-size:10px;color:#8b949e;text-transform:uppercase}}.sval{{font-size:24px;font-weight:700}}.plain-box{{background:#0d1117;border:1px solid #30363d;border-radius:10px;padding:14px;margin:12px 0;color:#e6edf3;line-height:1.55}}.plain-box.good{{border-color:rgba(34,197,94,.45);background:rgba(34,197,94,.08)}}.plain-box.warn{{border-color:rgba(249,115,22,.45);background:rgba(249,115,22,.08)}}.plain-box.info{{border-color:rgba(59,130,246,.45);background:rgba(59,130,246,.08)}}.cols{{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px;margin-top:14px}}.col-box{{background:#0d1117;border:1px solid #21262d;border-radius:8px;padding:12px}}.col-title{{font-size:12px;font-weight:700;margin-bottom:5px}}.col-help{{font-size:12px;color:#8b949e;line-height:1.45;margin-bottom:9px}}.id-list{{font-family:monospace;font-size:11px;max-height:240px;overflow-y:auto;border-top:1px solid #21262d;padding-top:7px}}.id-item{{padding:2px 6px;border-radius:4px}}.id-item:hover{{background:#21262d}}.empty{{color:#8b949e;font-style:italic}}.search{{width:100%;background:#21262d;border:1px solid #30363d;color:#e6edf3;border-radius:7px;padding:8px 10px;margin:10px 0 4px}}.pctbar{{height:8px;background:#21262d;border-radius:999px;overflow:hidden;margin-top:8px}}.pctfill{{height:100%;background:#22c55e}}.small-note{{font-size:12px;color:#8b949e;margin-top:8px}}</style>
</head><body><h1>SC - GTFS Eslesme Raporu</h1>
<p class="lead">Bu sayfa cok basit bir soruya cevap verir: <b>Akilli kartta gercek hayatta gorulen durak, hat ve sefer ID'leri GTFS planinda var mi?</b> Eslesme yuksekse plan ve sahadaki veri ayni dili konusuyor demektir. Eslesme dusukse raporlar, haritalar ve doluluk analizleri yanlis gorunebilir.</p>
<div class="guide">
  <div class="guide-card"><b style="color:#3b82f6">GTFS</b><p>Resmi plan verisi. Duraklar, hatlar ve seferler burada tanimli olur.</p></div>
  <div class="guide-card"><b style="color:#f97316">Akilli Kart</b><p>Sahadan gelen gercek biniş verisi. Yolcu kart bastiginda olusan kayitlar.</p></div>
  <div class="guide-card"><b style="color:#22c55e">Eslesen</b><p>Iki tarafta da ayni ID var. Bu iyi: analizler bu ID icin guvenilir calisir.</p></div>
  <div class="guide-card"><b style="color:#ef4444">Eslesmeyen</b><p>Bir tarafta var, diger tarafta yok. Bu ID'ler kontrol edilmeli.</p></div>
</div>
<div class="tabs" id="tabs"></div><div id="contents"></div>
<script>
const TABLES={tables_json};
function esc(v){{return String(v).replace(/[&<>"']/g,m=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[m]));}}
function labelName(t){{return t.entity.split(' ')[0].toLowerCase();}}
function qualityText(pct){{if(pct>=95)return ['good','Cok iyi eslesme. Bu alanda GTFS ve akilli kart verisi buyuk olcude uyumlu.'];if(pct>=75)return ['info','Orta seviye eslesme. Analiz yapilabilir ama eslesmeyen ID listesi kontrol edilmeli.'];return ['warn','Dusuk eslesme. Bu alanda raporlar eksik veya yaniltici olabilir. Once ID uyumu duzeltilmeli.'];}}
function timePct(v,total){{return total?Number((v/total*100).toFixed(1)):0;}}
function list(ids,color,limit=80){{if(!ids.length)return '<div class="empty">Yok - bu iyi.</div>';const shown=ids.slice(0,limit).map(id=>'<div class="id-item" style="color:'+color+'">'+esc(id)+'</div>').join('');const more=ids.length>limit?'<div class="small-note">... '+(ids.length-limit)+' tane daha var</div>':'';return shown+more;}}
function buildTab(t){{if(t.mode==='time_match'){{const total=(t.matched||0)+(t.card_only||0)+(t.gtfs_only||0);const mp=timePct(t.matched,total);const cp=timePct(t.card_only,total);const gp=Number((100-mp-cp).toFixed(1));return '<div class="summary-bar"><div class="scard"><div class="slabel">Eslesenler</div><div class="sval" style="color:#22c55e">'+t.matched+'</div><div class="small-note">%'+mp+'</div></div><div class="scard"><div class="slabel">Kartta var GTFS yok</div><div class="sval" style="color:#f97316">'+t.card_only+'</div><div class="small-note">%'+cp+'</div></div><div class="scard"><div class="slabel">GTFS var kartta yok</div><div class="sval" style="color:#3b82f6">'+t.gtfs_only+'</div><div class="small-note">%'+gp+'</div></div></div><div class="plain-box info"><b>Bu sekme ID kesisimi degil.</b> Seferler route_id + servis tarihi + baslangic saati ile, hafta ici/hafta sonu calendar aktivasyonu dikkate alinarak ±30 dk pencerede 1e1 eslestirilir.</div><input class="search" placeholder="Bu sekmedeki listelerde ara..." oninput="filterIds(this.value,this.parentElement)"><div class="cols"><div class="col-box"><div class="col-title" style="color:#22c55e">Eslesen seferler ('+t.both.length+')</div><div class="col-help">Kart tripi ve aktif GTFS tripi baslangic saatine gore eslesti.</div><div class="id-list">'+list(t.both,'#22c55e')+'</div></div><div class="col-box"><div class="col-title" style="color:#f97316">Kartta var, GTFS planinda yok ('+t.only_sc.length+')</div><div class="col-help">Sahada gorulen trip icin ±30 dk icinde aktif GTFS karsiligi bulunamadi.</div><div class="id-list">'+list(t.only_sc,'#f97316')+'</div></div><div class="col-box"><div class="col-title" style="color:#3b82f6">GTFS planinda var, kartta yok ('+t.only_gtfs.length+')</div><div class="col-help">O servis tarihinde aktif plan tripi var ama kart verisinde eslesen trip yok.</div><div class="id-list">'+list(t.only_gtfs,'#3b82f6')+'</div></div></div>';}}const denom=t.total_sc>0?t.total_sc:1;const pct=Number((t.matched/denom*100).toFixed(1));const q=qualityText(pct);const name=labelName(t);return '<div class="summary-bar"><div class="scard"><div class="slabel">GTFS planinda</div><div class="sval" style="color:#3b82f6">'+t.total_gtfs+'</div></div><div class="scard"><div class="slabel">Kart verisinde</div><div class="sval" style="color:#f97316">'+t.total_sc+'</div></div><div class="scard"><div class="slabel">Eslesen</div><div class="sval" style="color:#22c55e">'+t.matched+'</div></div><div class="scard"><div class="slabel">Eslesme orani</div><div class="sval">'+pct+'%</div><div class="pctbar"><div class="pctfill" style="width:'+Math.min(pct,100)+'%"></div></div></div></div><div class="plain-box '+q[0]+'"><b>Basit yorum:</b> '+q[1]+'</div><input class="search" placeholder="Bu sekmedeki ID listelerinde ara..." oninput="filterIds(this.value,this.parentElement)"><div class="plain-box info"><b>Nasil okunur?</b> Yesil liste iyi haber: iki sistemde de ayni ID var. Turuncu liste sahada gorulmus ama GTFS planinda bulunamamis IDleri gosterir. Mavi liste planda var ama bu kart verisinde hic gorulmemis IDleri gosterir.</div><div class="cols"><div class="col-box"><div class="col-title" style="color:#22c55e">Eslesen '+name+' IDleri ('+t.both.length+')</div><div class="col-help">Iki tarafta da var. Analiz icin guvenli kabul edilir.</div><div class="id-list">'+list(t.both,'#22c55e')+'</div></div><div class="col-box"><div class="col-title" style="color:#f97316">Kartta var, GTFS planinda yok ('+t.only_sc.length+')</div><div class="col-help">Sahada kullanilmis ama planda bulunamamis. Kod farki, eski ID, yanlis eslestirme veya eksik GTFS olabilir.</div><div class="id-list">'+list(t.only_sc,'#f97316')+'</div></div><div class="col-box"><div class="col-title" style="color:#3b82f6">GTFS planinda var, kartta yok ('+t.only_gtfs.length+')</div><div class="col-help">Planda var ama bu kart verisinde gorulmemis. Sefer calismamis olabilir, tarih farkli olabilir veya kart verisinde eksik olabilir.</div><div class="id-list">'+list(t.only_gtfs,'#3b82f6')+'</div></div></div>';}}
function filterIds(q,root){{q=q.toLowerCase().trim();root.querySelectorAll('.id-item').forEach(el=>{{el.style.display=!q||el.textContent.toLowerCase().includes(q)?'':'none';}});}}
function switchTab(idx){{document.querySelectorAll('.tab').forEach((t,i)=>t.classList.toggle('active',i===idx));document.querySelectorAll('.tab-content').forEach((t,i)=>t.classList.toggle('active',i===idx));}}
const tabsEl=document.getElementById('tabs');const contentsEl=document.getElementById('contents');
TABLES.forEach((t,idx)=>{{const tab=document.createElement('button');tab.className='tab'+(idx===0?' active':'');tab.textContent=t.entity;tab.onclick=()=>switchTab(idx);tabsEl.appendChild(tab);const content=document.createElement('div');content.className='tab-content'+(idx===0?' active':'');content.innerHTML=buildTab(t);contentsEl.appendChild(content);}});
</script></body></html>"""
        self._write_html("smartcard_match_report.html", html)

    def _build_gtfs_route_analysis(self, routes: list[str] | None = None) -> dict:
        if "trips.txt" not in self.data:
            return {}

        trips = self.data["trips.txt"].copy()
        stop_times = self.data.get("stop_times.txt", pd.DataFrame()).copy()
        routes_df = self.data.get("routes.txt", pd.DataFrame()).copy()
        stops_df = self.data.get("stops.txt", pd.DataFrame()).copy()

        if "route_id" not in trips.columns:
            return {}

        trips["route_id"] = trips["route_id"].astype(str).str.strip()
        if "direction_id" not in trips.columns:
            trips["direction_id"] = "0"
        trips["direction_id"] = trips["direction_id"].fillna("0").astype(str)

        if routes is None:
            routes = sorted(trips["route_id"].dropna().unique().tolist(), key=_sort_mixed_key)

        route_meta = {}
        if not routes_df.empty and "route_id" in routes_df.columns:
            routes_df["route_id"] = routes_df["route_id"].astype(str).str.strip()
            cols = [c for c in ["route_short_name", "route_long_name"] if c in routes_df.columns]
            if cols:
                route_meta = (
                    routes_df.set_index("route_id")[cols].fillna("-").astype(str).to_dict("index")
                )

        stop_name_map = {}
        if not stops_df.empty and "stop_id" in stops_df.columns:
            tmp = stops_df.copy()
            tmp["stop_id"] = tmp["stop_id"].astype(str).str.strip()
            if "stop_name" in tmp.columns:
                stop_name_map = dict(zip(tmp["stop_id"], tmp["stop_name"].fillna("-").astype(str)))

        results = {}
        has_stop_times = not stop_times.empty and "trip_id" in stop_times.columns
        if has_stop_times:
            stop_times["trip_id"] = stop_times["trip_id"].astype(str).str.strip()
            if "stop_id" in stop_times.columns:
                stop_times["stop_id"] = stop_times["stop_id"].astype(str).str.strip()
            if "stop_sequence" in stop_times.columns:
                stop_times["stop_sequence"] = pd.to_numeric(stop_times["stop_sequence"], errors="coerce")

        for route_id in routes:
            rid = str(route_id)
            route_trips = trips[trips["route_id"] == rid].copy()
            if route_trips.empty:
                continue

            trip_ids = route_trips["trip_id"].astype(str).str.strip().tolist() if "trip_id" in route_trips.columns else []
            trip_st = stop_times[stop_times["trip_id"].isin(trip_ids)].copy() if has_stop_times else pd.DataFrame()

            unique_stops = 0
            top_stop = "-"
            first_dep = "-"
            last_dep = "-"
            peak_hour = None

            if not trip_st.empty and "stop_id" in trip_st.columns:
                unique_stops = int(trip_st["stop_id"].nunique())
                vc = trip_st["stop_id"].value_counts()
                if not vc.empty:
                    top_stop_id = str(vc.idxmax())
                    top_stop = stop_name_map.get(top_stop_id, top_stop_id)

            if (
                not trip_st.empty
                and "departure_time" in trip_st.columns
                and "stop_sequence" in trip_st.columns
                and trip_st["stop_sequence"].notna().any()
            ):
                first_stop_idx = trip_st.groupby("trip_id")["stop_sequence"].idxmin()
                first_trip_rows = trip_st.loc[first_stop_idx].copy()
                dep_series = first_trip_rows["departure_time"].dropna().astype(str).str.strip()
                dep_series = dep_series[dep_series != ""]
                if not dep_series.empty:
                    dep_sorted = dep_series.sort_values().tolist()
                    first_dep = dep_sorted[0][:5]
                    last_dep = dep_sorted[-1][:5]
                    peak_hours = dep_series.str[:2].str.extract(r"(\d{2})")[0].dropna()
                    if not peak_hours.empty:
                        peak_hour = int(peak_hours.value_counts().idxmax())

            meta = route_meta.get(rid, {})
            results[rid] = {
                "toplam_sefer": int(len(route_trips)),
                "gidis_sefer": int((route_trips["direction_id"] == "0").sum()),
                "donus_sefer": int((route_trips["direction_id"] == "1").sum()),
                "benzersiz_durak": unique_stops,
                "ilk_kalkis": first_dep,
                "son_kalkis": last_dep,
                "ilk_kalkis_saati_peak": peak_hour,
                "en_yogun_durak": top_stop,
                "route_short_name": str(meta.get("route_short_name", "-")),
                "route_long_name": str(meta.get("route_long_name", "-")),
            }

        return results

    def _build_route_analysis_html(self, results: dict, subtitle: str = "", badge: str | None = None) -> str:
        css = """body{font-family:'Segoe UI',system-ui,sans-serif;background:#0d1117;color:#e6edf3;padding:24px}h1{color:#79c0ff;margin-bottom:8px}.sub{color:#8b949e;margin-bottom:18px}.toolbar{position:sticky;top:0;z-index:10;background:#0d1117;padding:10px 0 14px;display:flex;gap:8px;flex-wrap:wrap;align-items:center}.search{background:#21262d;border:1px solid #30363d;color:#e6edf3;border-radius:7px;padding:8px 11px;min-width:240px;flex:1;font-size:13px}.btn{background:#21262d;border:1px solid #30363d;color:#79c0ff;border-radius:7px;padding:8px 10px;cursor:pointer;font-size:12px}.btn:hover,.btn.active{background:#30363d}.count{color:#8b949e;font-size:12px}.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:12px}.card{background:#161b22;border:1px solid #30363d;border-radius:10px;padding:16px 20px}.card.hidden{display:none}.card h2{color:#79c0ff;font-size:15px;margin-bottom:10px}.row{display:flex;justify-content:space-between;gap:12px;font-size:13px;padding:4px 0;border-bottom:1px solid #21262d}.row:last-child{border:none}.label{color:#8b949e}.val{font-weight:700;text-align:right}.badge{display:inline-block;background:#1c1007;border:1px solid #f59e0b;color:#f59e0b;border-radius:999px;padding:4px 10px;font-size:11px;margin-bottom:10px}.empty{background:#161b22;border:1px solid #30363d;border-radius:10px;padding:24px;color:#8b949e}.mono{font-family:'Cascadia Code','Fira Code',monospace}"""
        html = f"""<!DOCTYPE html>
<html><head><meta charset="UTF-8"><title>Route Analysis</title>
<style>{css}</style>
</head><body><h1>Route Analysis</h1>
{f'<div class="badge">{html_lib.escape(badge)}</div>' if badge else ''}
{f'<div class="sub">{html_lib.escape(subtitle)}</div>' if subtitle else ''}
<div class="toolbar">
  <input id="routeSearch" class="search" type="text" placeholder="Hat, durak, arac, bilet tipi veya yon ara..." oninput="filterCards()">
  <button class="btn active" onclick="sortCards('route', this)">Hat sirasi</button>
  <button class="btn" onclick="sortCards('volume', this)">En yogun</button>
  <button class="btn" onclick="sortCards('peak', this)">Peak saat</button>
  <button class="btn" onclick="sortCards('cards', this)">Kart sayisi</button>
  <span id="visibleCount" class="count"></span>
</div>
<div id="cards" class="grid">
"""
        if not results:
            html += "<div class='empty'>Analiz edilecek route yok.</div>"
        for route_id, r in results.items():
            is_sc = "toplam_islem" in r
            title = f"Hat {route_id}"
            peak_raw = r.get("peak_hour", r.get("ilk_kalkis_saati_peak"))
            peak = f"{int(peak_raw):02d}:00" if peak_raw is not None else "-"
            volume = int(r.get("toplam_islem", r.get("toplam_sefer", 0)) or 0)
            cards = int(r.get("benzersiz_kart", 0) or 0)
            search_text = " ".join(str(v) for v in [route_id, *r.values()]).lower()
            if is_sc:
                rows = [
                    ("Toplam islem", r["toplam_islem"]),
                    ("Benzersiz kart", r["benzersiz_kart"]),
                    ("Benzersiz arac", r["benzersiz_arac"]),
                    ("Benzersiz durak", r["benzersiz_durak"]),
                    ("Benzersiz sefer", r["benzersiz_sefer"]),
                    ("Peak saat", peak),
                    ("En yogun durak", r["top_stop"]),
                    ("En yogun arac", r["top_vehicle"]),
                    ("Bilet tipi", r["top_ticket"]),
                    ("Yon", r["top_direction"]),
                ]
            else:
                rows = [
                    ("Toplam sefer", r["toplam_sefer"]),
                    ("Gidis", r["gidis_sefer"]),
                    ("Donus", r["donus_sefer"]),
                    ("Benzersiz durak", r["benzersiz_durak"]),
                    ("Ilk kalkis", r["ilk_kalkis"]),
                    ("Son kalkis", r["son_kalkis"]),
                    ("Peak saat", peak),
                    ("En yogun durak", r["en_yogun_durak"]),
                    ("Kisa ad", r["route_short_name"]),
                    ("Uzun ad", r["route_long_name"]),
                ]
            html += (
                f"""<div class="card" data-route="{html_lib.escape(str(route_id), quote=True)}" data-volume="{volume}" data-peak="{peak_raw if peak_raw is not None else -1}" data-cards="{cards}" data-search="{html_lib.escape(search_text, quote=True)}"><h2>{html_lib.escape(title)}</h2>"""
                + "".join(
                    f"""<div class='row'><span class='label'>{html_lib.escape(str(label))}</span><span class='val'>{html_lib.escape(str(value))}</span></div>"""
                    for label, value in rows
                )
                + "</div>"
            )
        html += """
</div>
<script>
let currentSort='route';
function routeKey(v){const s=String(v);return /^\\d+$/.test(s)?Number(s):s.toLowerCase();}
function compareRoute(a,b){const av=routeKey(a.dataset.route),bv=routeKey(b.dataset.route);if(typeof av===typeof bv)return av>bv?1:av<bv?-1:0;return typeof av==='number'?-1:1;}
function setActive(btn){document.querySelectorAll('.btn').forEach(b=>b.classList.remove('active'));btn.classList.add('active');}
function sortCards(mode,btn){currentSort=mode;if(btn)setActive(btn);const wrap=document.getElementById('cards');const cards=[...wrap.querySelectorAll('.card')];cards.sort((a,b)=>{if(mode==='route')return compareRoute(a,b);const key=mode==='volume'?'volume':mode==='peak'?'peak':'cards';return Number(b.dataset[key]||0)-Number(a.dataset[key]||0)||compareRoute(a,b);});cards.forEach(c=>wrap.appendChild(c));filterCards();}
function filterCards(){const q=document.getElementById('routeSearch').value.trim().toLowerCase();let visible=0;document.querySelectorAll('.card').forEach(c=>{const ok=!q||c.dataset.search.includes(q)||c.dataset.route.toLowerCase().includes(q);c.classList.toggle('hidden',!ok);if(ok)visible++;});document.getElementById('visibleCount').textContent=visible+' hat gosteriliyor';}
filterCards();
</script>
</body></html>"""
        return html

    def create_route_analysis_report(self, routes: list[str] | None = None):
        self._ensure_reports_dir()

        if self._sc is None or self._sc.empty:
            gtfs_results = self._build_gtfs_route_analysis(routes)
            with open("reports/route_analysis.json", "w", encoding="utf-8") as f:
                json.dump(
                    {"status": "gtfs_only", "results": gtfs_results},
                    f,
                    ensure_ascii=False,
                    indent=4,
                )
            print("  OK  route_analysis.json (GTFS fallback)")

            html = self._build_route_analysis_html(
                gtfs_results,
                subtitle="Akilli kart verisi yuklu degil. Bu rapor GTFS dosyalarindan uretildi.",
                badge="GTFS fallback",
            )
            self._write_html("route_analysis.html", html)
            return

        df = self._sc.copy()
        ts_col = self._col(df, "timestamp", "islem_tarihi", "datetime", "transaction_time")
        route_col = self._col(df, "route_id", "hat_id", "route_no", "routeid")
        stop_col = self._col(df, "stop_id", "durak_id", "stopid")
        card_col = self._col(df, "masked_card_id", "card_id", "kart_id")
        vehicle_col = self._col(df, "vehicle_plate", "arac_plaka", "vehicle_id")
        trip_col = self._col(df, "trip_id", "sefer_id", "tripid")
        ticket_col = self._col(df, "ticket_type", "bilet_tipi", "ticket")
        direction_col = self._col(df, "direction", "direction_id", "yon")

        if not ts_col or not route_col:
            self._write_html("route_analysis.html", "<html><body style='background:#0d1117;color:#e6edf3;font-family:sans-serif;padding:24px'><h1 style='color:#79c0ff'>Route Analysis</h1><p>Gerekli kolonlar (timestamp, route_id) bulunamadi.</p></body></html>")
            return

        df[ts_col] = pd.to_datetime(df[ts_col], errors="coerce")
        df = df.dropna(subset=[ts_col]).copy()
        if df.empty:
            self._write_html("route_analysis.html", "<html><body style='background:#0d1117;color:#e6edf3'>Gecerli timestamp yok.</body></html>")
            return

        df["route_id"] = df[route_col].astype(str).str.strip()
        df["hour"] = df[ts_col].dt.hour
        if stop_col:
            df["stop_id_norm"] = df[stop_col].astype(str).str.strip()

        if routes is None:
            routes = sorted(df["route_id"].dropna().unique().tolist(), key=_sort_mixed_key)

        results = {}

        def safe_nunique(data, col):
            return int(data[col].nunique()) if col and col in data.columns else 0

        def safe_top(data, col):
            if not col or col not in data.columns:
                return "-"
            s = data[col].dropna().astype(str).str.strip()
            return str(s.value_counts().idxmax()) if not s.empty else "-"

        for route_id in routes:
            dft = df[df["route_id"] == str(route_id)].copy()
            if dft.empty:
                continue
            hourly = dft.groupby("hour").size()
            peak_hour = int(hourly.idxmax()) if not hourly.empty else None
            results[str(route_id)] = {
                "toplam_islem": int(len(dft)),
                "benzersiz_kart": safe_nunique(dft, card_col),
                "benzersiz_arac": safe_nunique(dft, vehicle_col),
                "benzersiz_durak": safe_nunique(dft, "stop_id_norm" if "stop_id_norm" in dft.columns else stop_col),
                "benzersiz_sefer": safe_nunique(dft, trip_col),
                "peak_hour": peak_hour,
                "top_stop": safe_top(dft, "stop_id_norm" if "stop_id_norm" in dft.columns else stop_col),
                "top_vehicle": safe_top(dft, vehicle_col),
                "top_ticket": safe_top(dft, ticket_col),
                "top_direction": safe_top(dft, direction_col),
            }

        with open("reports/route_analysis.json", "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=4)

        html = self._build_route_analysis_html(
            results,
            subtitle="Akilli kart verisine gore hat bazli islem, kart, arac, durak ve peak saat ozeti.",
        )
        self._write_html("route_analysis.html", html)

    def create_kart_basim_uzaklik_grafik(self):
        if self._sc is None:
            print("  WARN kart_basim_uzaklik_grafik: smartcard verisi yok")
            # bos placeholder html olusturalim ki dashboard'da bos link olmasin
            self._write_html(
                "kart_basim_uzaklik_grafik.html",
                "<html><body style='background:#0d1117;color:#e6edf3;font-family:sans-serif;padding:40px;text-align:center'><h1 style='color:#79c0ff'>Kart Basim Uzaklik</h1><p style='color:#8b949e'>Akilli kart verisi yuklenmemis.</p></body></html>",
            )
            return

        sc = self._sc.copy()
        route_col = self._col(sc, "route_no", "route_id", "hat_id", "routeid")
        stop_col = self._col(sc, "stop_id", "durak_id", "stopid")
        lat_col = self._col(sc, "latitude", "lat", "stop_lat")
        lon_col = self._col(sc, "longitude", "lon", "stop_lon")
        ticket_col = self._col(sc, "ticket_type", "bilet_tipi", "ticket")
        trip_col = self._col(sc, "trip_id", "sefer_id", "tripid")

        if not route_col or not lat_col or not lon_col:
            print("  WARN kart_basim_uzaklik_grafik: route/lat/lon kolonu bulunamadi")
            self._write_html(
                "kart_basim_uzaklik_grafik.html",
                "<html><body style='background:#0d1117;color:#e6edf3;font-family:sans-serif;padding:40px'><h1 style='color:#79c0ff'>Kart Basim Uzaklik</h1><p>Gerekli kolonlar (route, latitude, longitude) bulunamadi.</p></body></html>",
            )
            return

        sc[lat_col] = pd.to_numeric(sc[lat_col], errors="coerce")
        sc[lon_col] = pd.to_numeric(sc[lon_col], errors="coerce")
        sc = sc.dropna(subset=[lat_col, lon_col])
        if sc.empty:
            print("  WARN kart_basim_uzaklik_grafik: gecerli koordinat yok")
            return

        center_lat = float(sc[lat_col].median())
        center_lon = float(sc[lon_col].median())
        sc["dist_km"] = _haversine_vec(sc[lat_col].values, sc[lon_col].values, center_lat, center_lon)

        BIN_EDGES = [0, 5, 15, 30, 60, 9999]
        BIN_LABELS = ["0-5 km", "5-15 km", "15-30 km", "30-60 km", "60+ km"]
        BIN_COLORS = ["#22c55e", "#3b82f6", "#f59e0b", "#ef4444", "#a855f7"]

        route_data = {}
        for route_no, grp in sc.groupby(route_col):
            rkey = str(route_no)
            stops = (
                grp.drop_duplicates(subset=[stop_col]).copy()
                if stop_col
                else grp.drop_duplicates(subset=[lat_col, lon_col]).copy()
            )
            stops["dist"] = _haversine_vec(stops[lat_col].values, stops[lon_col].values, center_lat, center_lon)

            lats, lons = stops[lat_col].values, stops[lon_col].values
            approx_km = 0.0
            if len(lats) >= 2:
                # ikili kombinasyonlar cok buyukse vektorize edip max'i alalim
                if len(lats) > 200:
                    approx_km = round(float(stops["dist"].max() * 2), 2)
                else:
                    approx_km = round(
                        max(
                            (
                                float(
                                    _haversine_vec(
                                        np.array([lats[i]]),
                                        np.array([lons[i]]),
                                        float(lats[j]),
                                        float(lons[j]),
                                    )[0]
                                )
                                for i, j in combinations(range(len(lats)), 2)
                            ),
                            default=0.0,
                        ),
                        2,
                    )

            hist = [
                int(((grp["dist_km"] >= lo) & (grp["dist_km"] < hi)).sum())
                for lo, hi in zip(BIN_EDGES[:-1], BIN_EDGES[1:])
            ]
            scatter = sorted(
                [
                    {
                        "sid": str(r[stop_col]) if stop_col else f"{r[lat_col]:.4f}",
                        "dist": round(float(r["dist"]), 2),
                    }
                    for _, r in stops.iterrows()
                ],
                key=lambda x: x["dist"],
            )
            ticket_dist = (
                {str(k): int(v) for k, v in grp[ticket_col].value_counts().head(6).items()}
                if ticket_col
                else {}
            )

            route_data[rkey] = {
                "route_no": rkey,
                "toplam_binis": int(len(grp)),
                "n_stops": int(len(stops)),
                "approx_km": approx_km,
                "dist_mean": round(float(grp["dist_km"].mean()), 2),
                "dist_median": round(float(grp["dist_km"].median()), 2),
                "dist_max": round(float(grp["dist_km"].max()), 2),
                "dist_std": round(float(grp["dist_km"].std()), 2) if len(grp) > 1 else 0.0,
                "hist": hist,
                "scatter": scatter,
                "ticket_types": ticket_dist,
                "sefer_sayisi": int(grp[trip_col].nunique()) if trip_col else 0,
            }

        if not route_data:
            print("  WARN kart_basim_uzaklik_grafik: islenecek hat yok")
            return

        total_binis = int(len(sc))
        total_routes = len(route_data)
        overall_mean = round(float(sc["dist_km"].mean()), 2)
        near_pct = round(float((sc["dist_km"] < 5).sum() / len(sc) * 100), 1)
        far_pct = round(float((sc["dist_km"] >= 60).sum() / len(sc) * 100), 1)
        route_list_sorted = sorted(route_data.keys(), key=_sort_mixed_key)
        route_options = "".join(
            f'<option value="{html_lib.escape(r, quote=True)}">Hat {html_lib.escape(r)}</option>'
            for r in route_list_sorted
        )
        route_data_json = json.dumps(route_data, ensure_ascii=False)
        bin_labels_json = json.dumps(BIN_LABELS)
        bin_colors_json = json.dumps(BIN_COLORS)

        html = f"""<!DOCTYPE html>
<html lang="tr"><head><meta charset="UTF-8"><title>Kart Basim Uzaklik Analizi</title>
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js"></script>
<style>*{{box-sizing:border-box;margin:0;padding:0}}body{{font-family:'Segoe UI',system-ui,sans-serif;background:#0d1117;color:#e6edf3}}#topbar{{background:#161b22;border-bottom:1px solid #30363d;padding:14px 24px}}#topbar h1{{font-size:15px;color:#79c0ff}}#summary-bar{{display:flex;gap:12px;padding:14px 24px;flex-wrap:wrap}}.sum-card{{background:#161b22;border:1px solid #30363d;border-radius:9px;padding:11px 16px;flex:1;min-width:110px}}.sum-label{{font-size:10px;color:#8b949e;text-transform:uppercase}}.sum-val{{font-size:20px;font-weight:700}}#controls{{padding:12px 24px}}select{{background:#21262d;border:1px solid #30363d;color:#e6edf3;padding:7px 14px;border-radius:7px}}#content{{padding:20px 24px}}.chart-card{{background:#161b22;border:1px solid #30363d;border-radius:10px;padding:20px;margin-bottom:14px}}.chart-title{{font-size:11px;font-weight:700;color:#8b949e;text-transform:uppercase;margin-bottom:14px}}#empty-msg{{color:#8b949e;text-align:center;padding:60px;background:#161b22;border-radius:10px}}</style>
</head><body>
<div id="topbar"><h1>Kart Basim Uzaklik Analizi - Merkez {center_lat:.4f}, {center_lon:.4f}</h1></div>
<div id="summary-bar"><div class="sum-card"><div class="sum-label">Toplam Basim</div><div class="sum-val" style="color:#79c0ff">{total_binis}</div></div><div class="sum-card"><div class="sum-label">Hat</div><div class="sum-val" style="color:#a855f7">{total_routes}</div></div><div class="sum-card"><div class="sum-label">Ort. Uzaklik</div><div class="sum-val" style="color:#f59e0b">{overall_mean} km</div></div><div class="sum-card"><div class="sum-label">Yakin %</div><div class="sum-val" style="color:#22c55e">{near_pct}</div></div><div class="sum-card"><div class="sum-label">Uzak %</div><div class="sum-val" style="color:#ef4444">{far_pct}</div></div></div>
<div id="controls"><label style="color:#8b949e">Hat sec:</label> <select id="routeSelect" onchange="selectRoute(this.value)"><option value="">-- seciniz --</option>{route_options}</select></div>
<div id="content"><div id="empty-msg">Hat secildiginde grafikler burada gorunecek</div></div>
<script>
const ROUTE_DATA={route_data_json};const BIN_LABELS={bin_labels_json};const BIN_COLORS={bin_colors_json};
let bC=null;
function selectRoute(rid){{
  const ct=document.getElementById('content');
  if(bC){{bC.destroy();bC=null;}}
  if(!rid||!ROUTE_DATA[rid]){{
    ct.innerHTML='<div id="empty-msg">Hat secildiginde grafikler burada gorunecek</div>';
    return;
  }}
  const d=ROUTE_DATA[rid];
  ct.innerHTML='<div class="chart-card"><div class="chart-title">Uzaklik Dagilimi - Hat '+rid+'</div><canvas id="bC" height="100"></canvas></div><div class="chart-card"><div class="chart-title">Istatistikler</div><div style="color:#8b949e">Ortalama: <b style="color:#e6edf3">'+d.dist_mean+' km</b> | Medyan: <b style="color:#e6edf3">'+d.dist_median+' km</b> | Maks: <b style="color:#e6edf3">'+d.dist_max+' km</b> | Durak: <b style="color:#e6edf3">'+d.n_stops+'</b> | Toplam basim: <b style="color:#e6edf3">'+d.toplam_binis+'</b></div></div>';
  bC=new Chart(document.getElementById('bC'), {{
    type:'bar',
    data:{{
      labels:BIN_LABELS,
      datasets:[{{label:'Basim',data:d.hist,backgroundColor:BIN_COLORS,borderWidth:1,borderRadius:6}}]
    }},
    options:{{
      responsive:true,
      plugins:{{legend:{{display:false}}}},
      scales:{{
        x:{{ticks:{{color:'#8b949e'}}}},
        y:{{ticks:{{color:'#8b949e'}},beginAtZero:true}}
      }}
    }}
  }});
}}
</script></body></html>"""
        self._write_html("kart_basim_uzaklik_grafik.html", html)

    def create_interactive_dashboard(self):
        """Tum gorsel ciktilari uretir."""
        print("Haritalar uretiliyor...")
        self._ensure_reports_dir()
        self.create_pressure_heatmap()
        self.create_anomaly_analysis_map()
        self.create_route_flow_map()
        self.create_transfer_analysis_map()
        self.create_network_stops_map()
        self.create_route_lines_map()
        self.create_gidis_donus_map()
        self.create_sefer_kart_grafik()
        self.create_gidis_donus_pie_chart()
        self.create_smartcard_match_report()
        self.create_kart_basim_uzaklik_grafik()
        # NOT: create_filterable_route_analysis_report fonksiyonu kaldirildi -
        # eski kodda route_analysis.html'in uzerine bos hata sayfasi yaziyordu.
        # En son cagrilarak diger raporlari ezmemesi icin route_analysis.report
        # en sonda tek basina cagriliyor.
        self.create_route_analysis_report()
        print("Tum haritalar reports/ klasorune kaydedildi.") 
