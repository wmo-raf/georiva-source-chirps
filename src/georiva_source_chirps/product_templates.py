"""The CHIRPS product templates (GeoRiva ADR 0066 §1, §5, §6).

**The normal per calendar slot**, one template per CHIRPS resolution: the mean
rainfall of each place for every month, dekad or pentad of the year over a
baseline (the WMO standard normal, 1991–2020, by default). The slot is a variant:
each slot is one Item of the normal's one collection, which says its slot and
baseline in ``georiva:slot`` and ``georiva:baseline``. A place with fewer than
``min_count`` years of data has no normal. The anomaly recipe reads it.
"""

from georiva.geoprocessing import slots
from georiva.processing.workflows.templates import Match, ProductTemplate, TemplateInput, workflow_file

from .constants import CHIRPS_BASELINE, DEFAULT_MIN_COUNT, RESOLUTIONS, climatology_slug, source_slug

WORKFLOW = workflow_file(__file__, "workflows/slot_normal.json")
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
                match=Match(collections=(f"georiva_source_chirps/{source_slug(resolution)}",)),
            )
        ],
        arguments={"range": BASELINE_RANGE, "slot": slots.every(slot), "min_count": DEFAULT_MIN_COUNT},
        run_mode="fixed",
        variants={"slot": "items"},
        display={"output_variable": "precip", "slug": climatology_slug(resolution)},
    )


TEMPLATES = [normal_template(resolution) for resolution in RESOLUTIONS]
