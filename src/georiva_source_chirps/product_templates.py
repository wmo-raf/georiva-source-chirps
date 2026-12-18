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

**SPI-3**, monthly and dekadal, as two templates. The fit is made once: for every
calendar slot, the distribution of each place's 3-period totals over the
calibration years (1991–2020 by default), kept as three fields — a gamma
distribution's shape and scale, and the share of dry totals. The index reads each
period as it arrives with the two before it and turns its total into how unusual it
is for its slot, in standard deviations, from that fit: each update is cheap, and
every one is measured against the same calibration. Accepting the index offers the
organisation's fit of that resolution, or makes one first.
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
    spi_fit_slug,
    spi_slug,
)

WORKFLOW = workflow_file(__file__, "workflows/slot_normal.json")
ANOMALY_WORKFLOW = workflow_file(__file__, "workflows/slot_anomaly.json")
ROLLING_TOTAL_WORKFLOW = workflow_file(__file__, "workflows/rolling_total.json")
SPI_FIT_WORKFLOW = workflow_file(__file__, "workflows/spi_fit.json")
SPI_WORKFLOW = workflow_file(__file__, "workflows/spi.json")
#: The resolutions SPI is offered at, and its time scale: how many periods a total is over.
SPI_RESOLUTIONS = ("monthly", "dekadal")
SPI_SCALE = 3
#: The fewest wet totals of a calendar slot a place's distribution is fitted to (GeoRiva's ``spi_fit``).
SPI_MIN_WET = 10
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


def spi_fit_template(resolution: str) -> ProductTemplate:
    """The distribution of CHIRPS ``resolution`` 3-period totals per calendar slot, fitted once."""
    slot = slots.of_time_resolution(resolution)
    return ProductTemplate(
        id=f"chirps:{resolution}-spi-{SPI_SCALE}-fit",
        name=f"CHIRPS {resolution} SPI-{SPI_SCALE} fit",
        summary=(
            f"How the rain of {SPI_SCALE} {slot}s is spread out for each {slot} of the year over the calibration "
            f"years, for each place: fitted once, what every SPI-{SPI_SCALE} update is measured against."
        ),
        workflow=SPI_FIT_WORKFLOW,
        inputs=[
            TemplateInput(
                "load",
                f"CHIRPS {resolution} rainfall",
                help=f"The {resolution} rainfall of the calibration years: CHIRPS {resolution.title()}.",
                match=_rainfall(resolution),
            )
        ],
        arguments={
            "range": BASELINE_RANGE,
            "slot": slots.every(slot),
            "lookback": SPI_SCALE,
            "method": "ML",
            # A place wet in fewer calibration years than this has no distribution, and no SPI.
            "min_wet": SPI_MIN_WET,
        },
        run_mode="fixed",
        variants={"slot": "items"},
        display={"output_variable": "spi-fit", "slug": spi_fit_slug(resolution, SPI_SCALE)},
    )


def spi_template(resolution: str) -> ProductTemplate:
    """Each arriving period of CHIRPS ``resolution`` rainfall's SPI-3, from the fit of its slot."""
    slot = slots.of_time_resolution(resolution)
    return ProductTemplate(
        id=f"chirps:{resolution}-spi-{SPI_SCALE}",
        name=f"CHIRPS {resolution} SPI-{SPI_SCALE}",
        summary=(
            f"How unusually wet or dry the last {SPI_SCALE} {slot}s have been, as each new {slot} arrives, in "
            "standard deviations: below -1.5 is a severe drought."
        ),
        workflow=SPI_WORKFLOW,
        inputs=[
            TemplateInput(
                "value",
                f"CHIRPS {resolution} rainfall",
                help=f"The {resolution} rainfall whose every new period is measured: CHIRPS {resolution.title()}.",
                match=_rainfall(resolution),
            ),
            TemplateInput(
                "alpha",
                f"CHIRPS {resolution} SPI-{SPI_SCALE} fit",
                help=f"The distribution each total is measured against, per {slot} of the year.",
                made_by=f"chirps:{resolution}-spi-{SPI_SCALE}-fit",
                # The fit's other two fields are read from the same product.
                also=("beta", "prob_zero"),
            ),
        ],
        arguments={"lookback": SPI_SCALE},
        run_mode="per_arrival",
        display={"output_variable": "spi", "slug": spi_slug(resolution, SPI_SCALE)},
    )


TEMPLATES = [
    *(normal_template(resolution) for resolution in RESOLUTIONS),
    *(anomaly_template(resolution) for resolution in RESOLUTIONS),
    rolling_total_template(),
    *(spi_fit_template(resolution) for resolution in SPI_RESOLUTIONS),
    *(spi_template(resolution) for resolution in SPI_RESOLUTIONS),
]
