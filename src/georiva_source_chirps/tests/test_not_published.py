"""A CHIRPS file missing before its release date is not published yet, not a failure
(GeoRiva ADR 0070); after it, the same 404 is a failure."""

from datetime import date, datetime, timezone
from unittest.mock import patch

from django.test import SimpleTestCase

from georiva.sources.fetch import FailureScope, FetchResult, NotPublished
from georiva_source_chirps.source import CHIRPSDataSource


def _not_found(source, valid_time):
    (request,) = source.generate_requests(valid_time, valid_time)
    return request, FetchResult(request=request).fail("HTTP 404 (Not Found)", FailureScope.FILE)


def _answer(period, valid_time, today, **config):
    source = CHIRPSDataSource({"period": period, **config})
    request, result = _not_found(source, valid_time)
    with patch.object(source, "today", return_value=today):
        return source.not_published(request, result)


NOVEMBER = datetime(2026, 11, 1, tzinfo=timezone.utc)


class NotPublishedTests(SimpleTestCase):
    def test_a_month_is_due_25_days_after_it_ends(self):
        source = CHIRPSDataSource({"period": "monthly"})

        self.assertEqual(source.release_date(NOVEMBER), date(2026, 12, 25))
        self.assertEqual(source.release_date(datetime(2026, 2, 1, tzinfo=timezone.utc)), date(2026, 3, 25))

    def test_a_month_missing_before_its_release_date_is_not_published_yet(self):
        self.assertEqual(_answer("monthly", NOVEMBER, date(2026, 12, 3)), NotPublished(due_by=date(2026, 12, 25)))

    def test_on_its_release_date_it_is_still_waited_for(self):
        self.assertEqual(_answer("monthly", NOVEMBER, date(2026, 12, 25)), NotPublished(due_by=date(2026, 12, 25)))

    def test_after_its_release_date_a_404_is_a_failure(self):
        self.assertIsNone(_answer("monthly", NOVEMBER, date(2026, 12, 26)))

    def test_pentads_and_dekads_are_due_with_their_month(self):
        for period, start in (("pentadal", 26), ("dekadal", 21)):
            with self.subTest(period):
                valid_time = datetime(2026, 11, start, tzinfo=timezone.utc)
                self.assertEqual(
                    _answer(period, valid_time, date(2026, 12, 10)), NotPublished(due_by=date(2026, 12, 25))
                )
                self.assertIsNone(_answer(period, valid_time, date(2026, 12, 26)))

    def test_a_feed_can_wait_longer(self):
        answer = _answer("monthly", NOVEMBER, date(2027, 1, 5), release_lag_days=40)

        self.assertEqual(answer, NotPublished(due_by=date(2027, 1, 9)))

    def test_the_feed_passes_its_release_lag_to_the_source(self):
        from georiva_source_chirps.models import CHIRPSDataFeed

        self.assertEqual(CHIRPSDataFeed(release_lag_days=40).get_loader_config()["release_lag_days"], 40)
        self.assertEqual(CHIRPSDataFeed().get_loader_config()["release_lag_days"], 25)
