"""Shared CHIRPS derivation constants.

``CHIRPS_BASELINE`` is the baseline the normal templates suggest — the WMO
standard normal — and ``climatology_slug`` / ``anomaly_slug`` the address names
the templates suggest for the normal's and the anomaly's collections.
"""
from __future__ import annotations

# The WMO standard normal. (year_start, year_end), inclusive.
CHIRPS_BASELINE = (1991, 2020)

# A normal built from too few years is a weak reference everything downstream
# subtracts against, so a place with fewer years than this has no normal.
# What the normal templates suggest for slot_normal's min_count.
DEFAULT_MIN_COUNT = 25

# CHIRPS resolutions, as the trailing token of a source collection slug.
RESOLUTIONS = ("monthly", "dekadal", "pentadal")


def resolution_from_slug(slug: str) -> str:
    """Derive the CHIRPS resolution from a ``chirps-{resolution}`` slug."""
    res = slug.rsplit("-", 1)[-1]
    if res not in RESOLUTIONS:
        raise ValueError(
            f"cannot derive CHIRPS resolution from collection slug {slug!r}"
        )
    return res


# ---------------------------------------------------------------------------
# Collection-slug scheme — the single source of truth for every CHIRPS slug:
# the feed's collections, and the address names the templates suggest.
# ---------------------------------------------------------------------------

def source_slug(resolution: str) -> str:
    """The raw CHIRPS collection slug for a resolution, e.g. ``chirps-monthly``."""
    return f"chirps-{resolution}"


def climatology_slug(resolution: str) -> str:
    """The address name of the per-slot normal's collection, e.g.
    ``chirps-monthly-climatology``: what the normal template suggests."""
    return f"chirps-{resolution}-climatology"


def anomaly_slug(resolution: str) -> str:
    """The address name the anomaly template suggests, e.g. ``chirps-monthly-anomaly``. Its relative
    anomaly is the collection beside it, ``chirps-monthly-anomaly-relative``."""
    return f"chirps-{resolution}-anomaly"


def rolling_total_slug(dekads: int) -> str:
    """The address name the rolling total template suggests, e.g. ``chirps-3-dekad-total``."""
    return f"chirps-{dekads}-dekad-total"


def spi_slug(resolution: str, scale: int) -> str:
    """The address name the SPI template suggests, e.g. ``chirps-monthly-spi-3``."""
    return f"chirps-{resolution}-spi-{scale}"


def spi_fit_slug(resolution: str, scale: int) -> str:
    """The address name the SPI fit template suggests, e.g. ``chirps-monthly-spi-3-fit``."""
    return f"{spi_slug(resolution, scale)}-fit"
