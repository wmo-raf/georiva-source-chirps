"""Behavioural tests for the ChirpsAnomalyRecipe (Stage 2).

Run via ``make dev-test TEST_ARGS=georiva_source_chirps``.
"""
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import numpy as np
from django.test import TestCase as DjangoTestCase

from georiva.organisations.testing import make_organisation
from georiva.core.models import Asset, Catalog, Collection, Item, Unit, Variable
from georiva.processing.engine import run_unit
from georiva.processing.models import DerivationLink
from georiva_source_chirps.recipes.anomaly import ChirpsAnomalyRecipe

UTC = timezone.utc

# The normal's collection: a product made from the plugin's normal template.
CLIMO_SLUG = "chirps-monthly-climatology"
ANOMALY_SLUG = "chirps-monthly-anomaly"
RELATIVE_SLUG = "chirps-monthly-relative-anomaly"


def _selector(source="chirps-monthly", climo=CLIMO_SLUG,
              anomaly=ANOMALY_SLUG, relative=RELATIVE_SLUG, **extra):
    """An anomaly selector in the injected-declaration shape (ADR-0008): the
    product's (empty) config plus the binding the invocation layer merges in."""
    sel = {
        "normal": climo,
        "inputs": [
            {"role": "value", "collection": source},
        ],
        "outputs": [
            {"role": "anomaly", "collection": anomaly},
            {"role": "relative-anomaly", "collection": relative},
        ],
    }
    sel.update(extra)
    return sel


def _mock_writer():
    w = MagicMock()
    w.write_cog.side_effect = lambda arr, path, *a, **k: (path, None)
    w.bucket.save.side_effect = lambda path, data: path
    return w


class _AnomalyFixture(DjangoTestCase):
    SOURCE = "chirps-monthly"

    def setUp(self):
        self.catalog = Catalog.objects.create(
            organisation=make_organisation(), name="CHIRPS", slug="chirps", file_format="geotiff"
        )
        self.unit_mm, _ = Unit.objects.get_or_create(
            symbol="mm", defaults={"name": "millimetre"}
        )
        # The raw rainfall is published as it arrives, into its own collection.
        self.src_col = Collection.objects.create(
            catalog=self.catalog, slug=self.SOURCE, name=self.SOURCE
        )
        self.src_var = Variable.objects.create(
            collection=self.src_col, slug="precip", name="Precipitation",
            source_unit=self.unit_mm, unit=self.unit_mm, value_min=0, value_max=1000,
        )

    def _publish_raw(self, dt):
        """One published raw rainfall slice valid at ``dt`` and its COG."""
        item = Item.objects.create(
            collection=self.src_col, time=dt,
            bounds=[0, 0, 1, 1], crs="EPSG:4326", width=2, height=3,
        )
        Asset.objects.create(
            item=item, variable=self.src_var, format="cog", href=f"chirps/{dt:%Y%m}.tif",
            roles=["data"], checksum=f"sum-{dt:%Y%m}",
        )
        return item

    def _publish_normal(self, month=6, time=None, checksum="normal-jun", slug=CLIMO_SLUG):
        """A published normal of one calendar month over 1991–2020 + its COG: an Item
        whose ``georiva:slot`` says the month, stored at it in 1991 unless ``time`` says otherwise."""
        col, _ = Collection.objects.get_or_create(
            catalog=self.catalog, slug=slug, defaults={"name": slug}
        )
        var, _ = Variable.objects.get_or_create(
            collection=col, slug="precip",
            defaults={"name": "Precipitation", "source_unit": self.unit_mm, "unit": self.unit_mm,
                      "value_min": 0, "value_max": 1000},
        )
        item = Item.objects.create(
            collection=col, time=time or datetime(1991, month, 1, tzinfo=UTC),
            bounds=[0, 0, 1, 1], crs="EPSG:4326", width=2, height=3,
            properties={
                "georiva:slot": {"resolution": "month", "index": month},
                "georiva:baseline": [1991, 2020],
            },
        )
        Asset.objects.create(
            item=item, variable=var, format="cog", href=f"{CLIMO_SLUG}.tif",
            roles=["data"], checksum=checksum,
        )
        return item

    def _unit(self, si, quantity="anomaly", valid=datetime(2024, 6, 15, tzinfo=UTC)):
        out = RELATIVE_SLUG if quantity == "relative_anomaly" else ANOMALY_SLUG
        return {
            "value_item_id": si.pk, "source_collection": self.SOURCE,
            "baseline_collection": CLIMO_SLUG, "output_collection": out,
            "resolution": "monthly",
            "valid_time": valid.isoformat(), "quantity": quantity,
        }


class CandidateUnitsTests(_AnomalyFixture):
    def test_raw_arrival_yields_one_unit_per_quantity(self):
        si = self._publish_raw(datetime(2024, 6, 15, tzinfo=UTC))
        trigger = {"published_item_id": si.pk, "collection_id": self.src_col.pk,
                   "collection_slug": self.SOURCE, **_selector()}

        units = list(ChirpsAnomalyRecipe().candidate_units(trigger))

        self.assertEqual(
            {u["quantity"] for u in units}, {"anomaly", "relative_anomaly"}
        )
        for u in units:
            self.assertEqual(u["value_item_id"], si.pk)
            self.assertEqual(u["resolution"], "monthly")
            # Baseline + output collections come from the injected declaration,
            # with no baseline years in the slugs.
            self.assertEqual(u["baseline_collection"], CLIMO_SLUG)
            self.assertNotIn("baseline", u)
        by_q = {u["quantity"]: u["output_collection"] for u in units}
        self.assertEqual(by_q["anomaly"], ANOMALY_SLUG)
        self.assertEqual(by_q["relative_anomaly"], RELATIVE_SLUG)

    def test_an_item_outside_the_value_collection_is_ignored(self):
        # Climatology normals and its own outputs arrive as published triggers
        # too; the anomaly consumes raw rainfall arrivals only.
        normal = self._publish_normal()
        trigger = {"published_item_id": normal.pk, "collection_id": normal.collection_id,
                   "collection_slug": CLIMO_SLUG, **_selector()}
        self.assertEqual(list(ChirpsAnomalyRecipe().candidate_units(trigger)), [])

    def test_an_arrival_sent_with_no_binding_is_not_this_products(self):
        # Another product's output is sent to every recipe, with no anomaly binding.
        si = self._publish_raw(datetime(2024, 6, 15, tzinfo=UTC))
        trigger = {"published_item_id": si.pk, "collection_id": self.src_col.pk, "collection_slug": self.SOURCE}
        self.assertEqual(list(ChirpsAnomalyRecipe().candidate_units(trigger)), [])

    def test_the_value_collection_is_matched_by_its_pinned_identity(self):
        # A pinned value binding is matched by id, so an arrival in another
        # collection that happens to share the declared slug is not taken.
        si = self._publish_raw(datetime(2024, 6, 15, tzinfo=UTC))
        selector = _selector()
        selector["inputs"][0]["collection_id"] = self.src_col.pk + 1000
        trigger = {"published_item_id": si.pk, "collection_id": self.src_col.pk,
                   "collection_slug": self.SOURCE, **selector}
        self.assertEqual(list(ChirpsAnomalyRecipe().candidate_units(trigger)), [])


class EnumerateUnitsTests(_AnomalyFixture):
    def test_backfill_enumerates_every_published_slice_times_quantities(self):
        self._publish_raw(datetime(2022, 6, 15, tzinfo=UTC))
        self._publish_raw(datetime(2023, 7, 10, tzinfo=UTC))

        units = list(ChirpsAnomalyRecipe().enumerate_units(_selector()))

        # 2 published slices × 2 quantities.
        self.assertEqual(len(units), 4)
        self.assertEqual({u["quantity"] for u in units}, {"anomaly", "relative_anomaly"})
        self.assertTrue(all(u["resolution"] == "monthly" for u in units))

    def test_backfill_respects_a_year_range(self):
        self._publish_raw(datetime(2022, 6, 15, tzinfo=UTC))
        self._publish_raw(datetime(2030, 6, 15, tzinfo=UTC))

        units = list(ChirpsAnomalyRecipe().enumerate_units(
            _selector(year_range=[2000, 2025])
        ))

        # Only the 2022 slice is in range → × 2 quantities.
        self.assertEqual(len(units), 2)


class ResolveInputsTests(_AnomalyFixture):
    def test_resolves_value_slice_and_the_matching_published_normal(self):
        si = self._publish_raw(datetime(2024, 6, 15, tzinfo=UTC))
        self._publish_normal(month=7)
        normal = self._publish_normal(month=6)

        resolved = ChirpsAnomalyRecipe().resolve_inputs(self._unit(si))

        self.assertEqual([i.pk for i in resolved["value"].items], [si.pk])
        self.assertEqual([i.pk for i in resolved["baseline"].items], [normal.pk])

    def test_baseline_absent_when_the_normal_is_not_built_yet(self):
        si = self._publish_raw(datetime(2024, 6, 15, tzinfo=UTC))  # no normal published

        resolved = ChirpsAnomalyRecipe().resolve_inputs(self._unit(si))

        # Required-but-absent → engine readiness skips the unit cleanly.
        self.assertFalse(resolved["baseline"].present)
        self.assertFalse(
            ChirpsAnomalyRecipe().readiness(self._unit(si), resolved)
        )


class SlotMatchTests(_AnomalyFixture):
    """The normal is matched on its calendar slot, never on the year it is stored under
    (GeoRiva ADR 0066 §17), in the collection the product's ``normal`` setting names."""

    def test_a_normal_stored_under_another_year_is_matched_by_its_slot(self):
        si = self._publish_raw(datetime(2024, 6, 15, tzinfo=UTC))
        normal = self._publish_normal(month=6, time=datetime(1981, 6, 1, tzinfo=UTC))

        resolved = ChirpsAnomalyRecipe().resolve_inputs(self._unit(si))

        self.assertEqual([i.pk for i in resolved["baseline"].items], [normal.pk])

    def test_the_normal_is_read_from_the_collection_the_setting_names(self):
        si = self._publish_raw(datetime(2024, 6, 15, tzinfo=UTC))
        self._publish_normal(month=6)
        other = self._publish_normal(month=6, slug="june-normal-1981-2010", checksum="other")
        trigger = {"published_item_id": si.pk, "collection_id": self.src_col.pk,
                   "collection_slug": self.SOURCE, **_selector(climo="june-normal-1981-2010")}

        (unit, _) = ChirpsAnomalyRecipe().candidate_units(trigger)
        resolved = ChirpsAnomalyRecipe().resolve_inputs(unit)

        self.assertEqual([i.pk for i in resolved["baseline"].items], [other.pk])


class RunUnitTests(_AnomalyFixture):
    def _run(self, unit, value_arr, normal_arr):
        recipe = ChirpsAnomalyRecipe()
        self.writer = _mock_writer()
        with patch.object(ChirpsAnomalyRecipe, "read_value", return_value=value_arr), \
                patch.object(ChirpsAnomalyRecipe, "read_normal", return_value=normal_arr):
            return run_unit(recipe, unit, writer=self.writer)

    def test_absolute_anomaly_is_value_minus_normal_with_dual_lineage(self):
        si = self._publish_raw(datetime(2024, 6, 15, tzinfo=UTC))
        normal = self._publish_normal()
        value_arr = np.full((3, 2), 30.0, dtype="float32")
        normal_arr = np.full((3, 2), 20.0, dtype="float32")

        result = self._run(self._unit(si, "anomaly"), value_arr, normal_arr)

        self.assertEqual(result.status, "completed")
        item = Item.objects.get(pk=result.item_id)
        self.assertEqual(item.collection.slug, "chirps-monthly-anomaly")
        # Anomaly Items are keyed on the real valid time, not a sentinel.
        self.assertEqual(item.time, datetime(2024, 6, 15, tzinfo=UTC))

        asset = item.assets.get()
        self.assertAlmostEqual(asset.stats_mean, 10.0)  # 30 - 20

        links = DerivationLink.objects.filter(derived_item=item)
        self.assertEqual(links.filter(source_item=si).count(), 1)
        self.assertEqual(links.filter(source_item=normal).count(), 1)

    def test_relative_anomaly_uses_a_distinct_collection_and_is_a_ratio(self):
        si = self._publish_raw(datetime(2024, 6, 15, tzinfo=UTC))
        self._publish_normal()
        value_arr = np.full((3, 2), 30.0, dtype="float32")
        normal_arr = np.full((3, 2), 20.0, dtype="float32")

        result = self._run(self._unit(si, "relative_anomaly"), value_arr, normal_arr)

        item = Item.objects.get(pk=result.item_id)
        self.assertEqual(item.collection.slug, "chirps-monthly-relative-anomaly")
        asset = item.assets.get()
        self.assertAlmostEqual(asset.stats_mean, 0.5)  # (30-20)/20

    def test_output_variables_hold_the_declared_output_unit(self):
        # ADR 0046 §13: an absolute anomaly is a difference in the rainfall's
        # (difference) unit — mm stays mm; a relative anomaly is dimensionless.
        si = self._publish_raw(datetime(2024, 6, 15, tzinfo=UTC))
        self._publish_normal()
        arr = np.full((3, 2), 30.0, dtype="float32")

        absolute = Item.objects.get(pk=self._run(self._unit(si, "anomaly"), arr, arr).item_id)
        relative = Item.objects.get(pk=self._run(self._unit(si, "relative_anomaly"), arr, arr).item_id)

        for item, symbol in ((absolute, "mm"), (relative, "dimensionless")):
            variable = item.assets.get().variable
            self.assertEqual((variable.source_unit.symbol, variable.unit.symbol), (symbol, symbol))

    def test_relative_anomaly_is_nodata_where_the_normal_is_zero(self):
        si = self._publish_raw(datetime(2024, 6, 15, tzinfo=UTC))
        self._publish_normal()
        value_arr = np.full((3, 2), 5.0, dtype="float32")
        normal_arr = np.zeros((3, 2), dtype="float32")  # arid / dry-season slot

        result = self._run(self._unit(si, "relative_anomaly"), value_arr, normal_arr)

        # safe_divide maps divide-by-zero to NaN, so the whole raster is nodata
        # and carries no finite stats.
        asset = Item.objects.get(pk=result.item_id).assets.get()
        self.assertIsNone(asset.stats_mean)


class DerivationProvenanceTests(_AnomalyFixture):
    """The legacy fallback stamps the collection it creates with derivation
    Provenance, so its sourceless Variables can be edited (georiva #711)."""

    def test_the_fallback_stamps_the_collection_it_creates(self):
        si = self._publish_raw(datetime(2024, 6, 15, tzinfo=UTC))

        collection = ChirpsAnomalyRecipe()._published_collection(self._unit(si), self.catalog)

        self.assertEqual(collection.derived_by_recipe, ChirpsAnomalyRecipe.type)
        self.assertFalse(collection.reads_variables_from_files)
