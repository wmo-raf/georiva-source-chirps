"""A CHIRPS run plans every period from its link's start date that is over and not
yet held, so gaps are filled and the start date is honoured whatever is held."""

from datetime import date, datetime, timezone
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from georiva_source_chirps.source import CHIRPSDataSource


def _utc(*args):
    return datetime(*args, tzinfo=timezone.utc)


def _collection(held):
    collection = MagicMock()
    collection.items.filter.return_value.values_list.return_value = held
    collection.source_variables_list.return_value = ["precip"]
    return collection


def _plan(period, start, now, held=()):
    source = CHIRPSDataSource({"period": period, "default_start_date": start})
    with patch.object(source, "get_default_end_date", return_value=now):
        return [r.valid_time for r in source.generate_requests_for_collection(_collection(list(held)))]


class PlanningTests(SimpleTestCase):
    def test_the_periods_from_the_start_date_are_planned_whatever_is_held_later(self):
        planned = _plan("dekadal", date(2015, 1, 1), _utc(2015, 2, 5), held=[_utc(2015, 1, 11)])

        self.assertEqual(planned, [_utc(2015, 1, 1), _utc(2015, 1, 21)])

    def test_a_gap_between_held_periods_is_planned(self):
        held = [_utc(1981, 1, 1), _utc(1981, 3, 1)]
        planned = _plan("monthly", date(1981, 1, 1), _utc(1981, 4, 15), held=held)

        self.assertEqual(planned, [_utc(1981, 2, 1)])

    def test_a_period_not_yet_over_is_not_planned(self):
        planned = _plan("pentadal", date(2026, 12, 1), _utc(2026, 12, 10, 12))

        self.assertEqual(planned, [_utc(2026, 12, 1)])

    def test_the_start_date_is_a_utc_datetime(self):
        source = CHIRPSDataSource({"period": "monthly", "default_start_date": date(1991, 1, 1)})

        self.assertEqual(source.get_default_start_date(), _utc(1991, 1, 1))


class StoredNameTests(SimpleTestCase):
    def test_a_request_is_named_as_its_file_is_stored(self):
        source = CHIRPSDataSource({"period": "monthly"})
        (request,) = source.generate_requests(_utc(2020, 1, 1), _utc(2020, 1, 1))

        self.assertEqual(request.filename, "chirps_monthly_precip_2020-01-01T00:00:00.tif")
        self.assertEqual(request.expected_format, "tif.gz")

    def test_the_source_paces_its_requests(self):
        self.assertGreater(CHIRPSDataSource({"period": "monthly"}).request_interval, 0)
