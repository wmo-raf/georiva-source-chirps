from __future__ import annotations

import gzip
import shutil
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator, Optional, Tuple

import rasterio
import requests

from georiva.sources.fetch import FetchResult, FileRequest, HTTPFetchStrategy, NotPublished
from georiva.sources.source import BaseDataSource, DataSourceType

from georiva.geoprocessing import slots

CHIRPS_NODATA = -9999.0

# CHC publishes a month's final data, monthly, pentadal and dekadal alike, about
# this many days after the month ends: November's is due by 25 December.
DEFAULT_RELEASE_LAG_DAYS = 25


# -----------------------------------------------------------------------------
# Helpers for advancing from latest stored date (avoid refetching same period)
# -----------------------------------------------------------------------------

def _as_utc(dt: datetime) -> datetime:
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _next_month_start(dt: datetime) -> datetime:
    dt = _as_utc(dt)
    y, m = dt.year, dt.month
    if m == 12:
        return datetime(y + 1, 1, 1, tzinfo=timezone.utc)
    return datetime(y, m + 1, 1, tzinfo=timezone.utc)


def _next_pentad_start(dt: datetime) -> datetime:
    """
    Pentads start on day 1, 6, 11, 16, 21, 26.
    If latest is within a pentad, jump to the NEXT pentad start.
    """
    dt = _as_utc(dt)
    starts = [1, 6, 11, 16, 21, 26]
    current_start = max(d for d in starts if d <= dt.day)
    if current_start == 26:
        # next pentad begins next month, day 1
        return _next_month_start(dt)
    return datetime(dt.year, dt.month, current_start + 5, tzinfo=timezone.utc)


def _next_dekad_start(dt: datetime) -> datetime:
    """
    Dekads start on day 1, 11, 21.
    If latest is in dekad 1 (days 1-10), next starts day 11.
    If latest is in dekad 2 (days 11-20), next starts day 21.
    If latest is in dekad 3 (days 21+), next starts day 1 of next month.
    """
    dt = _as_utc(dt)
    if dt.day < 11:
        return datetime(dt.year, dt.month, 11, tzinfo=timezone.utc)
    if dt.day < 21:
        return datetime(dt.year, dt.month, 21, tzinfo=timezone.utc)
    return _next_month_start(dt)


# -----------------------------------------------------------------------------
# CHIRPS spec
# -----------------------------------------------------------------------------

@dataclass(frozen=True)
class ChirpsPeriodSpec:
    slug: str  # "monthly" | "pentadal" | "dekadal"
    label: str
    file_template: str  # "/africa_monthly/tifs/chirps-v2.0.{YYYY}.{MM}.tif.gz", etc.


class CHIRPSDataSource(BaseDataSource):
    """
    CHIRPS v2.0 rainfall GeoTIFF (gz) source.

    Responsibilities:
      - Generate FileRequests (URLs + timestamps + metadata).
      - (Optional) post_process_fetched_file(): gunzip .tif.gz -> .tif.

    Notes:
      - CHIRPS is DERIVED, not a forecast, so reference_time is None.
      - Filenames include a timestamp that GeoTIFFFormatPlugin can parse.
    """
    
    type = "chirps"
    label = "CHIRPS v2.0"

    # data.chc.ucsb.edu answers a burst of downloads with 429s: ask about once a second.
    request_interval = 1.0
    
    BASE_URL = "https://data.chc.ucsb.edu/products/CHIRPS/v2.0"
    
    PERIODS: dict[str, ChirpsPeriodSpec] = {
        "monthly": ChirpsPeriodSpec(
            slug="monthly",
            label="Monthly",
            file_template="/africa_monthly/tifs/chirps-v2.0.{YYYY}.{MM}.tif.gz",
        ),
        "pentadal": ChirpsPeriodSpec(
            slug="pentadal",
            label="Pentadal",
            file_template="/africa_pentad/tifs/chirps-v2.0.{YYYY}.{MM}.{P}.tif.gz",
        ),
        "dekadal": ChirpsPeriodSpec(
            slug="dekadal",
            label="Dekadal",
            file_template="/africa_dekad/tifs/chirps-v2.0.{YYYY}.{MM}.{D}.tif.gz",
        ),
    }
    
    # For “latest available” probing, how far back to try before giving up
    LATEST_LOOKBACK_DAYS = 120
    
    def __init__(self, config: dict, fetch_strategy=HTTPFetchStrategy):
        super().__init__(config, fetch_strategy)
        
        # Which period to request
        self.enabled_period: str = config.get("period")
        
        # Variables (CHIRPS GeoTIFF is precip totals)
        self.requested_variables = config.get("variables", ["precip"])
        
        self.default_start_date = config.get("default_start_date")
        
        self.head_timeout = int(config.get("head_timeout", 20))
        self.release_lag_days = int(config.get("release_lag_days") or DEFAULT_RELEASE_LAG_DAYS)
        self._http = requests.Session()
    
    @property
    def name(self) -> str:
        return "CHIRPS v2.0"
    
    @property
    def source_type(self) -> DataSourceType:
        return DataSourceType.DERIVED
    
    # -------------------------------------------------------------------------
    # Time window behavior: avoid refetching same period when using db latest
    # -------------------------------------------------------------------------
    
    def advance_start_from_latest(self, latest: datetime, *, collection=None) -> datetime:
        """
        Called by BaseDataSource.get_time_window() (if you adopted that pattern).
        Uses collection.time_resolution to move to the NEXT period.
        """
        latest = _as_utc(latest)
        
        res = getattr(collection, "time_resolution", None)
        if res == "monthly":
            return _next_month_start(latest)
        if res == "pentadal":
            return _next_pentad_start(latest)
        if res == "dekadal":
            return _next_dekad_start(latest)
        return latest
    
    # -------------------------------------------------------------------------
    # Filename timestamp helper (matches GeoTIFFFormatPlugin patterns)
    # -------------------------------------------------------------------------
    
    @staticmethod
    def _ts_for_filename(dt: datetime) -> str:
        # Your GeoTIFFFormatPlugin parses "YYYY-MM-DDTHH:MM:SS" (no trailing Z)
        dt = _as_utc(dt)
        return dt.strftime("%Y-%m-%dT%H:%M:%S")
    
    # -------------------------------------------------------------------------
    # URL helpers
    # -------------------------------------------------------------------------
    
    def _url_exists(self, url: str) -> bool:
        try:
            r = self._http.head(url, allow_redirects=True, timeout=self.head_timeout)
            return r.status_code == 200
        except requests.RequestException:
            return False
    
    def _monthly_url(self, dt: datetime) -> str:
        spec = self.PERIODS["monthly"]
        mm = f"{dt.month:02d}"
        path = spec.file_template.replace("{YYYY}", f"{dt.year}").replace("{MM}", mm)
        return f"{self.BASE_URL}{path}"
    
    def _pentad_num(self, dt: datetime) -> int:
        # Within-month pentad (1-6): GeoRiva's calendar slots, one definition for every reader.
        return slots.within_month(dt, "pentad")

    def _dekad_num(self, dt: datetime) -> int:
        # Within-month dekad (1-3).
        return slots.within_month(dt, "dekad")
    
    def _pentadal_url(self, dt: datetime) -> str:
        spec = self.PERIODS["pentadal"]
        mm = f"{dt.month:02d}"
        p = self._pentad_num(dt)
        path = (
            spec.file_template
            .replace("{YYYY}", f"{dt.year}")
            .replace("{MM}", mm)
            .replace("{P}", f"{p}")
        )
        return f"{self.BASE_URL}{path}"
    
    def _dekadal_url(self, dt: datetime) -> str:
        spec = self.PERIODS["dekadal"]
        mm = f"{dt.month:02d}"
        d = self._dekad_num(dt)
        path = (
            spec.file_template
            .replace("{YYYY}", f"{dt.year}")
            .replace("{MM}", mm)
            .replace("{D}", f"{d}")
        )
        return f"{self.BASE_URL}{path}"
    
    def _month_start(self, dt: datetime) -> datetime:
        dt = _as_utc(dt)
        return dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    
    # -------------------------------------------------------------------------
    # Iterators over periods
    # -------------------------------------------------------------------------
    
    def _iter_months(self, start: datetime, end: datetime) -> Iterator[datetime]:
        cur = self._month_start(start)
        end_m = self._month_start(end)
        while cur <= end_m:
            yield cur
            y, m = cur.year, cur.month
            cur = cur.replace(year=y + 1, month=1) if m == 12 else cur.replace(month=m + 1)
    
    def _iter_pentads(self, start: datetime, end: datetime) -> Iterator[datetime]:
        # Step day-by-day but only yield when pentad boundary changes
        start = _as_utc(start).replace(hour=0, minute=0, second=0, microsecond=0)
        end = _as_utc(end).replace(hour=0, minute=0, second=0, microsecond=0)
        
        cur = start
        last_key = None
        while cur <= end:
            key = (cur.year, cur.month, self._pentad_num(cur))
            if key != last_key:
                pentad_start_day = (key[2] - 1) * 5 + 1
                yield cur.replace(day=pentad_start_day)
                last_key = key
            cur += timedelta(days=1)
    
    def _iter_dekads(self, start: datetime, end: datetime) -> Iterator[datetime]:
        # Step day-by-day but only yield when dekad boundary changes
        start = _as_utc(start).replace(hour=0, minute=0, second=0, microsecond=0)
        end = _as_utc(end).replace(hour=0, minute=0, second=0, microsecond=0)
        
        cur = start
        last_key = None
        while cur <= end:
            key = (cur.year, cur.month, self._dekad_num(cur))
            if key != last_key:
                dekad_start_day = (key[2] - 1) * 10 + 1
                yield cur.replace(day=dekad_start_day)
                last_key = key
            cur += timedelta(days=1)
    
    # -------------------------------------------------------------------------
    # Latest available (remote probing)
    # -------------------------------------------------------------------------
    
    def get_latest_available(self) -> Optional[datetime]:
        """
        Try to discover latest CHIRPS file by probing backwards.
        Prefer pentadal if enabled, fall back to monthly.
        """
        now = datetime.now(timezone.utc)
        
        probes: list[tuple[str, callable]] = []
        if self.enabled_period == "pentadal":
            probes.append(("pentadal", self._pentadal_url))
        if self.enabled_period == "dekadal":
            probes.append(("dekadal", self._dekadal_url))
        if self.enabled_period == "monthly":
            probes.append(("monthly", self._monthly_url))
        
        for period, url_fn in probes:
            for i in range(self.LATEST_LOOKBACK_DAYS):
                dt = now - timedelta(days=i)
                url = url_fn(dt)
                if self._url_exists(url):
                    if period == "monthly":
                        return self._month_start(dt)
                    # pentadal and dekadal: return the start-of-period day
                    return _as_utc(dt).replace(hour=0, minute=0, second=0, microsecond=0)
        
        return None
    
    def get_default_start_date(self, *, collection=None) -> datetime:
        default_start_date = self.default_start_date
        
        if default_start_date:
            return datetime.combine(default_start_date, datetime.min.time(), tzinfo=timezone.utc)
        
        # 2 months before today
        now = datetime.now(timezone.utc)
        default_start_date = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=60)
        
        return default_start_date
    
    # -------------------------------------------------------------------------
    # Not published yet (GeoRiva ADR 0070)
    # -------------------------------------------------------------------------

    def release_date(self, valid_time: datetime) -> date:
        """When CHC is due to have published the period starting at `valid_time`:
        `release_lag_days` after the end of its month, whatever the period."""
        month_end = _next_month_start(valid_time).date() - timedelta(days=1)
        return month_end + timedelta(days=self.release_lag_days)

    def today(self) -> date:
        """Today, in UTC. A seam for tests."""
        return datetime.now(timezone.utc).date()

    def not_published(self, request: FileRequest, fetch_result: FetchResult) -> NotPublished | None:
        """A file CHC has not published yet, while it is not yet due: up to and
        including its release date. After that, a 404 is a failure: CHC is late,
        or its files have moved."""
        if request.valid_time is None:
            return None
        due = self.release_date(request.valid_time)
        return NotPublished(due_by=due) if self.today() <= due else None

    # -------------------------------------------------------------------------
    # Planning from what is held
    # -------------------------------------------------------------------------

    _NEXT_PERIOD = {
        "monthly": _next_month_start,
        "pentadal": _next_pentad_start,
        "dekadal": _next_dekad_start,
    }

    def held_period_starts(self, collection, since: datetime) -> set[datetime]:
        """The periods from `since` on that `collection` already holds an Item for."""
        times = collection.items.filter(time__gte=since).values_list("time", flat=True)
        return {_as_utc(t) for t in times}

    def generate_requests_for_collection(self, collection, **kwargs) -> Iterator[FileRequest]:
        """Every period from the link's start date that is over and not yet held.

        Planned from what the collection holds rather than from its latest Item, so
        a gap left by an earlier run is filled, and moving the start date earlier
        or later takes effect. Files already fetched but not yet ingested are
        skipped by the loader, which finds them in the sources bucket.
        """
        start = _as_utc(self.get_default_start_date(collection=collection))
        end = _as_utc(self.get_default_end_date(collection=collection))
        held = self.held_period_starts(collection, start)
        next_period = self._NEXT_PERIOD.get(self.enabled_period)
        requests = self.generate_requests(
            start_time=start,
            end_time=end,
            variables=collection.source_variables_list(),
            collection=collection,
            **kwargs,
        )
        for request in requests:
            if request.valid_time in held:
                continue
            if next_period and next_period(request.valid_time) > end:
                continue  # the period is not over yet: there is nothing to fetch
            yield request

    # -------------------------------------------------------------------------
    # Request generation (core)
    # -------------------------------------------------------------------------
    
    def generate_requests(
            self,
            start_time: datetime,
            end_time: datetime,
            variables: Optional[list[str]] = None,
            **kwargs,
    ) -> Iterator[FileRequest]:
        variables = variables or self.requested_variables
        
        start_time = _as_utc(start_time)
        end_time = _as_utc(end_time)
        
        if self.enabled_period == "monthly":
            for dt in self._iter_months(start_time, end_time):
                url = self._monthly_url(dt)
                ts = self._ts_for_filename(dt)
                ident = f"chirps-monthly-{dt.year}{dt.month:02d}"
                
                # Timestamp embedded for GeoTIFFFormatPlugin.get_timestamps()
                # Named as it is stored (gunzipped), so the loader finds a file it already holds.
                filename = f"chirps_monthly_precip_{ts}.tif"
                
                yield FileRequest(
                    identifier=ident,
                    filename=filename,
                    valid_time=dt,  # period start
                    reference_time=None,  # CHIRPS is not a forecast
                    params={
                        "url": url,
                        "period": "monthly",
                        "source": "CHIRPS-2.0",
                        "year": dt.year,
                        "month": dt.month,
                        "variables": variables,
                    },
                    expected_format="tif.gz",
                    variables=variables,
                )
        
        if self.enabled_period == "pentadal":
            for dt in self._iter_pentads(start_time, end_time):
                p = self._pentad_num(dt)
                url = self._pentadal_url(dt)
                ts = self._ts_for_filename(dt)
                ident = f"chirps-pentadal-{dt.year}{dt.month:02d}p{p}"
                
                # Named as it is stored (gunzipped), so the loader finds a file it already holds.
                filename = f"chirps_pentadal_precip_{ts}.tif"
                
                yield FileRequest(
                    identifier=ident,
                    filename=filename,
                    valid_time=dt,  # pentad start
                    reference_time=None,  # CHIRPS is not a forecast
                    params={
                        "url": url,
                        "period": "pentadal",
                        "source": "CHIRPS-2.0",
                        "year": dt.year,
                        "month": dt.month,
                        "pentad": p,
                        "variables": variables,
                    },
                    expected_format="tif.gz",
                    variables=variables,
                )
        
        if self.enabled_period == "dekadal":
            for dt in self._iter_dekads(start_time, end_time):
                d = self._dekad_num(dt)
                url = self._dekadal_url(dt)
                ts = self._ts_for_filename(dt)
                ident = f"chirps-dekadal-{dt.year}{dt.month:02d}d{d}"
                
                # Named as it is stored (gunzipped), so the loader finds a file it already holds.
                filename = f"chirps_dekadal_precip_{ts}.tif"
                
                yield FileRequest(
                    identifier=ident,
                    filename=filename,
                    valid_time=dt,  # dekad start
                    reference_time=None,  # CHIRPS is not a forecast
                    params={
                        "url": url,
                        "period": "dekadal",
                        "source": "CHIRPS-2.0",
                        "year": dt.year,
                        "month": dt.month,
                        "dekad": d,
                        "variables": variables,
                    },
                    expected_format="tif.gz",
                    variables=variables,
                )
    
    # -------------------------------------------------------------------------
    # Post-fetch hook: gunzip *.tif.gz -> *.tif so GeoTIFFFormatPlugin can read it
    # -------------------------------------------------------------------------
    
    def post_process_fetched_file(self, request, local_path: Path) -> Tuple[Path, Optional[str]]:
        if request.expected_format != "tif.gz":
            return local_path, None
        
        # The download keeps the stored name (.tif) while still gzipped; gunzip beside it.
        out_path = local_path.with_name(f"gunzipped-{local_path.name}")
        
        # Decompress
        with gzip.open(local_path, "rb") as f_in:
            with open(out_path, "wb") as f_out:
                shutil.copyfileobj(f_in, f_out)
        
        # Validate output file
        if not out_path.exists() or out_path.stat().st_size == 0:
            raise RuntimeError(f"Decompressed file is empty: {out_path}")
        
        # Optional but VERY useful: validate with rasterio
        try:
            with rasterio.open(out_path, "r+") as src:
                _ = src.count  # basic validation
                if src.nodata != CHIRPS_NODATA:
                    src.nodata = CHIRPS_NODATA
        
        except Exception as e:
            raise RuntimeError(f"Decompressed file is not a valid GeoTIFF: {e}")
        # A request planned before the stored name was used carries ".tif.gz".
        new_filename = request.filename[:-3] if request.filename.endswith(".gz") else None
        return out_path, new_filename
