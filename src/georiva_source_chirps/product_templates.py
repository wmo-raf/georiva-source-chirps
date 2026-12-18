"""The CHIRPS product templates (GeoRiva ADR 0066 §1, §5, §6).

**The normal per calendar slot**, one template per CHIRPS resolution: the mean
rainfall of each place for every month, dekad or pentad of the year over a
baseline (the WMO standard normal, 1991–2020, by default). The slot is a variant:
each slot is one Item of the normal's one collection, which says its slot and
baseline in ``georiva:slot`` and ``georiva:baseline``. A place with fewer than
``min_count`` years of data has no normal.

**The anomaly**, one template per resolution, needing a normal product: each
period, as it arrives, against the normal of its calendar slot, as an absolute
anomaly (mm) and a relative one (no unit). ``relative`` is a variant making a
collection per value. Accepting it offers the organisation's normal of that
resolution, or makes one first.

**The 3-dekad total**: each dekad, as it arrives, with the two dekads before it,
added up — the rain of the last month or so, the accumulation a 3-dekad drought
index (SPI-3) is computed from. It reads a lookback window of three dekads: it is
made once all three are there, and made again when any of them is corrected.
"""

from georiva.geoprocessing import slots
from georiva.processing.workflows.templates import Match, ProductTemplate, TemplateInput, workflow_file

from .constants import (
    CHIRPS_BASELINE,
    DEFAULT_MIN_COUNT,
    RESOLUTIONS,
    anomaly_slug,
    climatology_slug,
    rolling_total_slug,
    source_slug,
)

WORKFLOW = workflow_file(__file__, "workflows/slot_normal.json")
ANOMALY_WORKFLOW = workflow_file(__file__, "workflows/slot_anomaly.json")
ROLLING_TOTAL_WORKFLOW = workflow_file(__file__, "workflows/rolling_total.json")
#: How many dekads the rolling total adds up.
ROLLING_DEKADS = 3
#: The baseline as a fixed product's range: from its first year up to the year after its last.
BASELINE_RANGE = [f"{CHIRPS_BASELINE[0]}-01-01T00:00:00Z", f"{CHIRPS_BASELINE[1] + 1}-01-01T00:00:00Z"]


def normal_template(resolution: str) -> ProductTemplate:
    """The normal of CHIRPS ``resolution`` (``dekadal``) rainfall, per calendar slot."""
    slot = slots.of_time_resolution(resolution)
    return ProductTemplate(
        id=f"chirps:{resolution}-normal",
        name=f"CHIRPS {resolution} normal",
        summary=(
            f"The typical rainfall of each {slot} of the year over a baseline of years, for each place: "
            "what a season is compared against, and what the CHIRPS anomaly is computed from."
        ),
        workflow=WORKFLOW,
        inputs=[
            TemplateInput(
                "load",
                f"CHIRPS {resolution} rainfall",
                help=f"The {resolution} rainfall to average over the baseline: CHIRPS {resolution.title()}.",
                # Suggested for the collection a CHIRPS feed makes at this resolution (GeoRiva ADR 0066 §22).
                match=_rainfall(resolution),
            )
        ],
        arguments={"range": BASELINE_RANGE, "slot": slots.every(slot), "min_count": DEFAULT_MIN_COUNT},
        run_mode="fixed",
        variants={"slot": "items"},
        display={"output_variable": "precip", "slug": climatology_slug(resolution)},
    )


def _rainfall(resolution: str) -> Match:
    """The collection a CHIRPS feed makes at ``resolution`` (GeoRiva ADR 0066 §22)."""
    return Match(collections=(f"georiva_source_chirps/{source_slug(resolution)}",))


def anomaly_template(resolution: str) -> ProductTemplate:
    """Each arriving period of CHIRPS ``resolution`` rainfall against the normal of its slot."""
    slot = slots.of_time_resolution(resolution)
    return ProductTemplate(
        id=f"chirps:{resolution}-anomaly",
        name=f"CHIRPS {resolution} anomaly",
        summary=(
            f"How much wetter or drier each new {slot} is than usual for that {slot} of the year, in mm "
            "and as a share of the normal: what a season's progress is read from."
        ),
        workflow=ANOMALY_WORKFLOW,
        inputs=[
            TemplateInput(
                "value",
                f"CHIRPS {resolution} rainfall",
                help=f"The {resolution} rainfall whose every new period is compared: CHIRPS {resolution.title()}.",
                match=_rainfall(resolution),
            ),
            TemplateInput(
                "normal",
                f"CHIRPS {resolution} normal",
                help=f"The normal each period is compared with, per {slot} of the year.",
                made_by=f"chirps:{resolution}-normal",
            ),
        ],
        arguments={"relative": [False, True]},
        run_mode="per_arrival",
        variants={"relative": "collections"},
        display={"output_variable": "precip", "slug": anomaly_slug(resolution)},
    )


def rolling_total_template() -> ProductTemplate:
    """Each arriving dekad of CHIRPS rainfall with the two dekads before it, added up."""
    return ProductTemplate(
        id="chirps:3-dekad-total",
        name="CHIRPS 3-dekad total",
        summary=(
            "The rain of each new dekad and the two before it, for each place: how wet the last month "
            "has been, the accumulation a 3-dekad drought index is computed from."
        ),
        workflow=ROLLING_TOTAL_WORKFLOW,
        inputs=[
            TemplateInput(
                "value",
                "CHIRPS dekadal rainfall",
                help="The dekadal rainfall to add up: CHIRPS Dekadal.",
                match=_rainfall("dekadal"),
            )
        ],
        arguments={"lookback": ROLLING_DEKADS},
        run_mode="per_arrival",
        display={"output_variable": "precip", "slug": rolling_total_slug(ROLLING_DEKADS)},
    )


TEMPLATES = [
    *(normal_template(resolution) for resolution in RESOLUTIONS),
    *(anomaly_template(resolution) for resolution in RESOLUTIONS),
    rolling_total_template(),
]
