"""
ChirpsAnomalyRecipe — the rolling per-calendar-slot anomaly (Stage 2).

Event-driven: each arriving CHIRPS slice yields one anomaly per quantity
(absolute mm and relative percent-of-normal) against the normal for its calendar
slot. The slice is the ``value`` input (a published raw rainfall Item); the
normal is the ``baseline`` input: the Item of the normal's collection — a product
made from the plugin's normal template — whose ``georiva:slot`` is the slice's
slot, whatever its year (GeoRiva ADR 0066 §17). The normal's collection is named
by the product's ``normal`` setting, in the raw collection's catalog.

See docs/adr/0007-chirps-rolling-anomaly-product-structure.md and issue #2.
"""
from __future__ import annotations

from typing import Iterable

import numpy as np

from georiva.core.unit_utils import difference_unit
from georiva.geoprocessing import slots
from georiva.processing.recipe import (
    SOURCE_UNIT,
    BaseRecipe,
    OutputAsset,
    OutputItem,
    ProductionUnit,
    ResolvedInput,
)
from georiva.processing.registry import RecipeRegistry

from georiva_source_chirps.constants import climatology_slug, resolution_of
from georiva_source_chirps.recipes.stats import array_stats

# The two quantities every arriving slice produces, mapped to the output role
# each is published under in the product declaration.
QUANTITY_OUTPUT_ROLE = {
    "anomaly": "anomaly",
    "relative_anomaly": "relative-anomaly",
}
QUANTITIES = tuple(QUANTITY_OUTPUT_ROLE)


def _input_collection(selector: dict, role: str) -> str:
    """The collection slug of the declared input with ``role``."""
    for ref in selector.get("inputs", []):
        if ref.get("role") == role:
            return ref["collection"]
    raise ValueError(
        f"ChirpsAnomalyRecipe: selector has no '{role}' input collection "
        "(expected the injected product declaration, ADR-0008)"
    )


def _value_collection(selector: dict) -> str:
    """The raw rainfall collection slug from the product's declared inputs."""
    return _input_collection(selector, "value")


def _baseline_collection(selector: dict, resolution: str) -> str:
    """The address name of the normal's collection: the product's ``normal`` setting."""
    return selector.get("normal") or climatology_slug(resolution)


def _slot_of(moment, resolution: str) -> dict:
    """The calendar slot of a CHIRPS slice, as a normal's ``georiva:slot`` says it."""
    kind = slots.of_time_resolution(resolution)
    return {"resolution": kind, "index": slots.index(moment, kind)}


def _output_for_quantity(selector: dict, quantity: str) -> str:
    """The output collection slug for a quantity, by its declared output role."""
    role = QUANTITY_OUTPUT_ROLE[quantity]
    for ref in selector.get("outputs", []):
        if ref.get("role") == role:
            return ref["collection"]
    raise ValueError(
        f"ChirpsAnomalyRecipe: selector has no output for role '{role}' "
        "(expected the injected product declaration, ADR-0008)"
    )


@RecipeRegistry.register
class ChirpsAnomalyRecipe(BaseRecipe):
    type = "chirps-anomaly"
    version = "1"
    
    #: Both read as held (ADR 0046 §13): a difference and a ratio of two
    #: rainfalls hold in any one unit, and the output is written down in it.
    input_units = {"value": SOURCE_UNIT, "baseline": SOURCE_UNIT}

    def candidate_units(self, trigger) -> Iterable[ProductionUnit]:
        """Raw rainfall arrivals only: a published item in the ``value`` input's
        collection. A published item anywhere else (a climatology normal, our own
        outputs) is ignored so the anomaly never double-fires or mis-reads a
        non-value input. Source, baseline and output collections are read from
        the injected product declaration in the selector (ADR-0008), never
        reconstructed."""
        selector = trigger or {}
        if "published_item_id" in selector:
            if not self._is_value_arrival(selector):
                return []
            return list(self._units_for_item(selector, selector["published_item_id"]))
        return self.enumerate_units(selector)

    @staticmethod
    def _is_value_arrival(selector) -> bool:
        from georiva.processing.recipe import binding_input_collection_id

        if not any(ref.get("role") == "value" for ref in selector.get("inputs", [])):
            # Another product's output, sent to every recipe with no binding of this one's.
            return False
        value_id = binding_input_collection_id(selector, "value")
        if value_id is not None and selector.get("collection_id") is not None:
            return selector["collection_id"] == value_id
        return selector.get("collection_slug") == _value_collection(selector)

    def _units_for_item(self, selector, item_id) -> Iterable[ProductionUnit]:
        from georiva.core.models import Item

        item = Item.objects.select_related("collection").filter(pk=item_id).first()
        if item is None:
            return
        for unit in self._units_for_slice(selector, item):
            yield unit

    def _units_for_slice(self, selector, item) -> Iterable[ProductionUnit]:
        from georiva.processing.recipe import (
            binding_input_collection_id,
            binding_output_collection_id,
        )

        source = _value_collection(selector)
        source_id = binding_input_collection_id(selector, "value")
        resolution = resolution_of(source_id, source)
        baseline_collection = _baseline_collection(selector, resolution)
        for quantity in QUANTITIES:
            role = QUANTITY_OUTPUT_ROLE[quantity]
            yield {
                "value_item_id": item.pk,
                "source_collection": source,
                "source_collection_id": source_id,
                "baseline_collection": baseline_collection,
                "output_collection": _output_for_quantity(selector, quantity),
                "output_collection_id": binding_output_collection_id(selector, role),
                "resolution": resolution,
                "valid_time": item.time.isoformat(),
                "quantity": quantity,
            }

    def enumerate_units(self, selector) -> Iterable[ProductionUnit]:
        """Manual backfill: anomalies for every published raw slice in range.

        Needed because the engine's staleness sweep only re-runs units with an
        existing run record; it cannot resurrect the units that were *skipped*
        for un-readiness while their normals were still being built. Documented
        order: build climatology, then run this backfill, then steady-state
        events flow through ``candidate_units``.
        """
        from georiva.core.models import Item
        from georiva.processing.recipe import binding_input_collection_id

        selector = selector or {}
        source = _value_collection(selector)
        source_id = binding_input_collection_id(selector, "value")
        year_range = selector.get("year_range")

        base_qs = Item.objects.select_related("collection")
        if source_id is not None:
            base_qs = base_qs.filter(collection_id=source_id)
        else:
            base_qs = base_qs.filter(collection__slug=source)
        for item in base_qs:
            if year_range and not (year_range[0] <= item.time.year <= year_range[1]):
                continue
            for unit in self._units_for_slice(selector, item):
                yield unit
    
    def resolve_inputs(self, unit: ProductionUnit) -> "dict[str, ResolvedInput]":
        value_items, value_assets = self._value(unit)
        base_items, base_assets = self._baseline(unit)
        return {
            "value": ResolvedInput(
                "value", required=True, items=value_items, assets=value_assets
            ),
            "baseline": ResolvedInput(
                "baseline", required=True, items=base_items, assets=base_assets
            ),
        }
    
    @staticmethod
    def _value(unit):
        """The arriving raw slice (a published Item) and its assets."""
        from georiva.core.models import Item

        item = (
            Item.objects
            .select_related("collection__catalog")
            .prefetch_related("assets")
            .filter(pk=unit["value_item_id"])
            .first()
        )
        if item is None:
            return [], []
        return [item], list(item.assets.all())
    
    def _baseline(self, unit):
        """The published normal for this slice's calendar slot: the Item of the
        normal's collection, in the slice's catalog, whose ``georiva:slot`` is the
        slice's. Matched on the slot, never on the year."""
        from datetime import datetime

        from georiva.core.models import Item

        value_items, _ = self._value(unit)
        if not value_items:
            return [], []
        slot = _slot_of(datetime.fromisoformat(unit["valid_time"]), unit["resolution"])
        item = (
            Item.objects.prefetch_related("assets")
            .filter(
                collection__catalog_id=value_items[0].collection.catalog_id,
                collection__slug=unit["baseline_collection"],
                **{"properties__georiva:slot": slot},
            )
            .order_by("-time")
            .first()
        )
        if item is None:
            return [], []
        return [item], list(item.assets.all())

    def outputs(self, unit: ProductionUnit) -> OutputItem:
        from datetime import datetime

        value_items, _ = self._value(unit)
        first = value_items[0]
        collection = self._published_collection(unit, first.collection.catalog)
        valid = datetime.fromisoformat(unit["valid_time"])
        return OutputItem(
            collection=collection,
            time=valid,
            bounds=first.bounds, crs=first.crs, width=first.width, height=first.height,
            properties={"anomaly": {
                "resolution": unit["resolution"], "quantity": unit["quantity"],
                "valid_time": unit["valid_time"],
                "slot": _slot_of(valid, unit["resolution"])["index"],
            }},
        )
    
    def transform(self, unit: ProductionUnit, resolved) -> "list[OutputAsset]":
        from georiva.geoprocessing import anomaly
        
        value = self.read_value(resolved["value"])
        normal = self.read_normal(resolved["baseline"])
        relative = unit["quantity"] == "relative_anomaly"
        result = anomaly(value, normal, relative=relative)
        array = np.asarray(result, dtype="float32")
        
        first = resolved["value"].items[0]
        out_var = self._output_variable(unit, resolved)
        return [OutputAsset(
            variable=out_var, roles=["data"], format="cog",
            array=array, bounds=first.bounds, crs=first.crs,
            width=first.width, height=first.height,
            stats=array_stats(array),
        )]
    
    # ---- I/O seams (mocked in tests) ---------------------------------------
    
    def read_value(self, value: ResolvedInput):
        """The arriving raw slice as a 2D array, in its declared unit."""
        return value.field(value.assets[0]).data

    def read_normal(self, baseline: ResolvedInput):
        """The published normal as a 2D array, in its declared unit."""
        return baseline.field(baseline.assets[0]).data

    def output_unit(self, unit: ProductionUnit, resolved) -> str:
        """An absolute anomaly is a difference, declared in the source's
        difference unit (mm stays mm; ADR 0046 §7); a relative one is
        ``dimensionless``."""
        if unit["quantity"] == "relative_anomaly":
            return "dimensionless"
        return difference_unit(self._source_variable(unit, resolved).source_unit.symbol)
    
    # ---- helpers ------------------------------------------------------------
    
    def _published_collection(self, unit, catalog):
        # The output collection comes from the injected product declaration (one
        # per quantity; no baseline years in the slug). The recipe builds no slug
        # of its own (ADR-0008).
        from georiva.core.models import Collection

        output_id = unit.get("output_collection_id")
        if output_id is not None:
            existing = Collection.objects.filter(id=output_id).first()
            if existing is not None:
                return existing
        slug = unit["output_collection"]
        collection, _ = Collection.objects.get_or_create(
            catalog=catalog, slug=slug, defaults={"name": slug, "derived_by_recipe": self.type},
        )
        return collection
    
    def _source_variable(self, unit, resolved):
        """The raw rainfall collection's Variable."""
        from georiva.core.models import Variable

        first = resolved["value"].items[0]
        catalog = first.collection.catalog
        source_id = unit.get("source_collection_id")
        if source_id is not None:
            src = Variable.objects.filter(collection_id=source_id).first()
        else:
            src = Variable.objects.filter(
                collection__catalog=catalog,
                collection__slug=unit["source_collection"],
            ).first()
        if src is None:
            raise ValueError(
                "ChirpsAnomalyRecipe: no source Variable in raw collection "
                f"'{unit['source_collection']}'"
            )
        return src

    def _output_variable(self, unit, resolved):
        """Quantity-specific output Variable: absolute anomaly in the source's
        difference unit on a symmetric range; relative anomaly dimensionless on
        [-1, 1]. Its source unit — and initial served unit — is the recipe's
        declared output unit (ADR 0046 §13)."""
        from georiva.core.models import Variable

        src = self._source_variable(unit, resolved)
        collection = self._published_collection(unit, resolved["value"].items[0].collection.catalog)
        spec = self._variable_spec(src, unit["quantity"])
        spec["source_unit"] = spec["unit"] = self.output_source_unit(unit, resolved)
        out_var, _ = Variable.objects.get_or_create(
            collection=collection, slug=src.slug, defaults=spec,
        )
        return out_var
    
    @staticmethod
    def _variable_spec(src, quantity: str) -> dict:
        # The range is held in the source unit; a span of source-unit numbers
        # is a difference in that unit, as the anomaly is.
        span = (src.value_max - src.value_min) / 2.0
        if quantity == "relative_anomaly":
            return {"name": f"{src.name} relative anomaly", "value_min": -1.0, "value_max": 1.0}
        return {"name": f"{src.name} anomaly", "value_min": -span, "value_max": span}
