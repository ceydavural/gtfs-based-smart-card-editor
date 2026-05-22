"""
validator.py — GTFS Doğrulama Orkestratörü
"""

from __future__ import annotations
import os
import csv
import zipfile
import tempfile
import shutil
from dataclasses import dataclass, field
from typing import Optional

from rules_engine import (
    Issue, RuleContext, RuleGroup,
    run_structure_checks,
    run_relation_checks,
    run_quality_checks,
    run_smartcard_checks,
    run_stat_checks,
    run_validator_checks,
    run_occupancy_checks,
    run_alighting_checks,
)
from phase1_rules import run_phase1_checks
from phase2_rules import run_phase2_checks
from phase3_rules import run_phase3_checks
from schemas import GTFS_SCHEMA


# ──────────────────────────────────────────────────────────────
# Rapor
# ──────────────────────────────────────────────────────────────

@dataclass
class ValidationReport:
    issues: list[Issue] = field(default_factory=list)

    def extend(self, items: list[Issue]):
        self.issues.extend(items)

    @property
    def errors(self):   return [i for i in self.issues if i.severity == "ERROR"]
    @property
    def warnings(self): return [i for i in self.issues if i.severity == "WARNING"]
    @property
    def infos(self):    return [i for i in self.issues if i.severity == "INFO"]

    def is_valid(self) -> bool:
        return len(self.errors) == 0

    def by_file(self) -> dict[str, list[Issue]]:
        d: dict[str, list[Issue]] = {}
        for i in self.issues:
            d.setdefault(i.file, []).append(i)
        return d

    def by_group(self) -> dict[RuleGroup, list[Issue]]:
        d: dict[RuleGroup, list[Issue]] = {}
        for i in self.issues:
            d.setdefault(i.group, []).append(i)
        return d

    def filter(
        self,
        severity: Optional[str] = None,
        group: Optional[RuleGroup] = None,
        file: Optional[str] = None,
        rule_id: Optional[str] = None,
        entity_id: Optional[str] = None,
    ) -> list[Issue]:
        result = self.issues
        if severity:  result = [i for i in result if i.severity  == severity]
        if group:     result = [i for i in result if i.group     == group]
        if file:      result = [i for i in result if i.file      == file]
        if rule_id:   result = [i for i in result if i.rule_id   == rule_id]
        if entity_id: result = [i for i in result if i.entity_id == entity_id]
        return result

    def to_dict(self) -> list[dict]:
        return [
            {
                "severity":  i.severity,
                "group":     i.group.value,
                "file":      i.file,
                "rule_id":   i.rule_id,
                "message":   i.message,
                "row":       i.row,
                "column":    i.column,
                "entity_id": i.entity_id,
            }
            for i in self.issues
        ]


# ──────────────────────────────────────────────────────────────
# Validator
# ──────────────────────────────────────────────────────────────

class GTFSValidator:
    def __init__(self, path: str):
        self.path     = path
        self._report  = ValidationReport()
        self._tmp_dir: Optional[str] = None
        self._ctx     = RuleContext()

    def validate(
        self,
        smartcard_stop_ids:  Optional[set[str]] = None,
        smartcard_route_ids: Optional[set[str]] = None,
        smartcard_trip_ids:  Optional[set[str]] = None,
        smartcard_rows:      Optional[list[dict]] = None,
        occupancy_rows:      Optional[list[dict]] = None,
    ) -> ValidationReport:
        if smartcard_stop_ids:  self._ctx.smartcard_stop_ids  = smartcard_stop_ids
        if smartcard_route_ids: self._ctx.smartcard_route_ids = smartcard_route_ids
        if smartcard_trip_ids:  self._ctx.smartcard_trip_ids  = smartcard_trip_ids
        if smartcard_rows:      self._ctx.smartcard_rows      = smartcard_rows
        if occupancy_rows:      self._ctx.occupancy_rows      = occupancy_rows

        feed_dir = self._prepare_feed()
        self._load_files(feed_dir)
        self._build_context()

        self._report.extend(run_structure_checks(self._ctx))
        self._report.extend(run_relation_checks(self._ctx))
        self._report.extend(run_quality_checks(self._ctx))
        self._report.extend(run_smartcard_checks(self._ctx))
        self._report.extend(run_phase1_checks(self._ctx))
        self._report.extend(run_phase2_checks(self._ctx))
        self._report.extend(run_phase3_checks(self._ctx))
        self._report.extend(run_validator_checks(self._ctx))
        self._report.extend(run_alighting_checks(self._ctx))
        self._report.extend(run_occupancy_checks(self._ctx))
        self._report.extend(run_stat_checks(self._ctx))

        self._cleanup()
        return self._report

    def _prepare_feed(self) -> str:
        if zipfile.is_zipfile(self.path):
            self._tmp_dir = tempfile.mkdtemp()
            with zipfile.ZipFile(self.path) as z:
                z.extractall(self._tmp_dir)
            return self._tmp_dir
        return self.path

    def _load_files(self, feed_dir: str):
        for fname in GTFS_SCHEMA:
            fpath = os.path.join(feed_dir, fname)
            if os.path.exists(fpath):
                try:
                    with open(fpath, encoding="utf-8-sig", newline="") as f:
                        rows = list(csv.DictReader(f))
                        self._ctx.files[fname] = rows
                except Exception as e:
                    self._report.issues.append(Issue(
                        severity="ERROR", group=RuleGroup.STRUCTURE,
                        file=fname, rule_id="FILE_READ_ERROR",
                        message=f"Dosya okunamadı: {e}"))

    def _build_context(self):
        def ids(fname, fld):
            return {r.get(fld, "").strip() for r in self._ctx.files.get(fname, [])}
        self._ctx.stop_ids    = ids("stops.txt",    "stop_id")
        self._ctx.route_ids   = ids("routes.txt",   "route_id")
        self._ctx.trip_ids    = ids("trips.txt",     "trip_id")
        self._ctx.shape_ids   = ids("shapes.txt",    "shape_id")
        self._ctx.agency_ids  = ids("agency.txt",    "agency_id")
        self._ctx.service_ids = (
            ids("calendar.txt",       "service_id") |
            ids("calendar_dates.txt", "service_id")
        )

    def _cleanup(self):
        if self._tmp_dir:
            shutil.rmtree(self._tmp_dir, ignore_errors=True)

    def create_csv_report(self, path: str = "validation_report.csv"):
        """Validation sonuçlarını CSV dosyasına yazar."""
        if not self._report.issues:
            print("  ✅  CSV raporu: sorun bulunamadı, dosya oluşturulmadı.")
            return

        fieldnames = ["severity", "group", "file", "rule_id",
                      "message", "row", "column", "entity_id"]
        try:
            with open(path, mode="w", encoding="utf-8", newline="") as csvfile:
                writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
                writer.writeheader()
                for issue in self._report.issues:
                    writer.writerow({
                        "severity":  issue.severity,
                        "group":     issue.group.value,
                        "file":      issue.file,
                        "rule_id":   issue.rule_id,
                        "message":   issue.message,
                        "row":       issue.row     if issue.row     is not None else "",
                        "column":    issue.column  if issue.column  is not None else "",
                        "entity_id": issue.entity_id if issue.entity_id is not None else "",
                    })
            print(f"  ✅  CSV raporu oluşturuldu: {path}")
        except OSError as exc:
            print(f"  ⚠️  CSV raporu yazılamadı: {exc}")
