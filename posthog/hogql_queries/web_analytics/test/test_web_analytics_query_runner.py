from datetime import datetime
from typing import Union

from freezegun import freeze_time
from posthog.test.base import (
    APIBaseTest,
    ClickhouseTestMixin,
    _create_event,
    _create_person,
    snapshot_clickhouse_queries,
)
from unittest.mock import patch

from posthog.schema import (
    DateRange,
    EventPropertyFilter,
    HogQLQueryModifiers,
    PersonPropertyFilter,
    PropertyOperator,
    SamplingRate,
    WebOverviewQuery,
    WebStatsBreakdown,
    WebStatsTableQuery,
)

from posthog.hogql_queries.web_analytics.stats_table import WebStatsTableQueryRunner
from posthog.hogql_queries.web_analytics.web_analytics_query_runner import _sample_rate_from_count
from posthog.hogql_queries.web_analytics.web_overview import WebOverviewQueryRunner


@snapshot_clickhouse_queries
class TestWebStatsTableQueryRunner(ClickhouseTestMixin, APIBaseTest):
    def _create_events(self, data, event="$pageview"):
        for id, timestamps in data:
            with freeze_time(timestamps[0][0]):
                _create_person(
                    team_id=self.team.pk,
                    distinct_ids=[id],
                    properties={
                        "name": id,
                        **({"email": "test@posthog.com"} if id == "test" else {}),
                    },
                )
            for timestamp, *rest in timestamps:
                properties = rest[0] if rest else {}
                _create_event(
                    team=self.team,
                    event=event,
                    distinct_id=id,
                    timestamp=timestamp,
                    properties={
                        **properties,
                    },
                )

    def _create_web_stats_table_query(self, date_from, date_to, properties, breakdown_by=WebStatsBreakdown.PAGE):
        query = WebStatsTableQuery(
            dateRange=DateRange(date_from=date_from, date_to=date_to), properties=properties, breakdownBy=breakdown_by
        )
        return WebStatsTableQueryRunner(team=self.team, query=query)

    def _create__web_overview_query(self, date_from, date_to, properties):
        query = WebOverviewQuery(
            dateRange=DateRange(date_from=date_from, date_to=date_to),
            properties=properties,
        )
        return WebOverviewQueryRunner(team=self.team, query=query)

    def test_sample_rate_cache_key_is_same_across_subclasses(self):
        properties: list[Union[EventPropertyFilter, PersonPropertyFilter]] = [
            EventPropertyFilter(key="$current_url", value="/a", operator=PropertyOperator.IS_NOT),
            PersonPropertyFilter(key="$initial_utm_source", value="google", operator=PropertyOperator.IS_NOT),
        ]
        date_from = "2023-12-08"
        date_to = "2023-12-15"

        stats_key = self._create_web_stats_table_query(date_from, date_to, properties)._sample_rate_cache_key()
        overview_key = self._create__web_overview_query(date_from, date_to, properties)._sample_rate_cache_key()

        self.assertEqual(stats_key, overview_key)

    def test_sample_rate_cache_key_is_same_with_different_properties(self):
        properties_a: list[Union[EventPropertyFilter, PersonPropertyFilter]] = [
            EventPropertyFilter(key="$current_url", value="/a", operator=PropertyOperator.IS_NOT),
        ]
        properties_b: list[Union[EventPropertyFilter, PersonPropertyFilter]] = [
            EventPropertyFilter(key="$current_url", value="/b", operator=PropertyOperator.IS_NOT),
        ]
        date_from = "2023-12-08"
        date_to = "2023-12-15"

        key_a = self._create_web_stats_table_query(date_from, date_to, properties_a)._sample_rate_cache_key()
        key_b = self._create_web_stats_table_query(date_from, date_to, properties_b)._sample_rate_cache_key()

        self.assertEqual(key_a, key_b)

    def test_sample_rate_cache_key_changes_with_date_range(self):
        properties: list[Union[EventPropertyFilter, PersonPropertyFilter]] = [
            EventPropertyFilter(key="$current_url", value="/a", operator=PropertyOperator.IS_NOT),
        ]
        date_from_a = "2023-12-08"
        date_from_b = "2023-12-09"
        date_to = "2023-12-15"

        key_a = self._create_web_stats_table_query(date_from_a, date_to, properties)._sample_rate_cache_key()
        key_b = self._create_web_stats_table_query(date_from_b, date_to, properties)._sample_rate_cache_key()

        self.assertNotEqual(key_a, key_b)

    def test_sample_rate_from_count(self):
        self.assertEqual(SamplingRate(numerator=1), _sample_rate_from_count(0))
        self.assertEqual(SamplingRate(numerator=1), _sample_rate_from_count(1_000))
        self.assertEqual(SamplingRate(numerator=1), _sample_rate_from_count(10_000))
        self.assertEqual(SamplingRate(numerator=1, denominator=10), _sample_rate_from_count(100_000))
        self.assertEqual(SamplingRate(numerator=1, denominator=10), _sample_rate_from_count(999_999))
        self.assertEqual(SamplingRate(numerator=1, denominator=100), _sample_rate_from_count(1_000_000))
        self.assertEqual(SamplingRate(numerator=1, denominator=100), _sample_rate_from_count(9_999_999))
        self.assertEqual(SamplingRate(numerator=1, denominator=1000), _sample_rate_from_count(10_000_000))
        self.assertEqual(SamplingRate(numerator=1, denominator=1000), _sample_rate_from_count(99_999_999))


class TestWebAnalyticsDateRange(ClickhouseTestMixin, APIBaseTest):
    def _create_web_overview_query_runner(self, modifiers=None, use_v2_tables=False):
        query = WebOverviewQuery(
            dateRange=DateRange(date_from="2023-12-01", date_to="2023-12-31"),
        )
        runner = WebOverviewQueryRunner(team=self.team, query=query, modifiers=modifiers, use_v2_tables=use_v2_tables)
        return runner

    def test_web_analytics_date_range_returns_none_when_disabled(self):
        runner = self._create_web_overview_query_runner()
        result = runner.web_analytics_date_range
        self.assertIsNone(result)

    def test_web_analytics_date_range_returns_none_when_tables_not_enabled(self):
        modifiers = HogQLQueryModifiers(useWebAnalyticsPreAggregatedTables=True)
        runner = self._create_web_overview_query_runner(modifiers=modifiers)

        # Ensure team doesn't have pre-aggregated tables enabled
        self.team.web_analytics_pre_aggregated_tables_enabled = False
        self.team.save()

        result = runner.web_analytics_date_range
        self.assertIsNone(result)

    def test_web_analytics_date_range_cache_key_differs_by_team(self):
        modifiers = HogQLQueryModifiers(useWebAnalyticsPreAggregatedTables=True)

        # Create first runner
        runner1 = self._create_web_overview_query_runner(modifiers=modifiers)
        key1 = runner1._web_analytics_date_range_cache_key()

        # Create second team and runner
        from posthog.models import Team
        team2 = Team.objects.create(organization=self.organization)
        query = WebOverviewQuery(
            dateRange=DateRange(date_from="2023-12-01", date_to="2023-12-31"),
        )
        runner2 = WebOverviewQueryRunner(team=team2, query=query, modifiers=modifiers)
        key2 = runner2._web_analytics_date_range_cache_key()

        self.assertNotEqual(key1, key2)

    def test_web_analytics_date_range_cache_key_differs_by_v2_tables(self):
        modifiers = HogQLQueryModifiers(useWebAnalyticsPreAggregatedTables=True)

        # Create runners with different table versions
        runner_v1 = self._create_web_overview_query_runner(modifiers=modifiers, use_v2_tables=False)
        runner_v2 = self._create_web_overview_query_runner(modifiers=modifiers, use_v2_tables=True)

        key1 = runner_v1._web_analytics_date_range_cache_key()
        key2 = runner_v2._web_analytics_date_range_cache_key()

        self.assertNotEqual(key1, key2)

    def test_web_analytics_date_range_cache_key_differs_by_timezone(self):
        modifiers = HogQLQueryModifiers(useWebAnalyticsPreAggregatedTables=True)

        # Create runner with default timezone
        runner1 = self._create_web_overview_query_runner(modifiers=modifiers)
        key1 = runner1._web_analytics_date_range_cache_key()

        # Change team timezone and create another runner
        self.team.timezone = "America/New_York"
        self.team.save()
        runner2 = self._create_web_overview_query_runner(modifiers=modifiers)
        key2 = runner2._web_analytics_date_range_cache_key()

        self.assertNotEqual(key1, key2)

    @patch('posthog.hogql_queries.web_analytics.web_analytics_query_runner.execute_hogql_query')
    @patch('posthog.hogql_queries.web_analytics.web_analytics_query_runner.get_safe_cache')
    @patch('posthog.hogql_queries.web_analytics.web_analytics_query_runner.cache.set')
    def test_web_analytics_date_range_queries_and_caches(self, mock_cache_set, mock_get_cache, mock_execute_query):
        # Setup
        modifiers = HogQLQueryModifiers(useWebAnalyticsPreAggregatedTables=True)
        self.team.web_analytics_pre_aggregated_tables_enabled = True
        self.team.save()

        # Mock cache miss
        mock_get_cache.return_value = None

        # Mock query response
        min_date = datetime(2023, 11, 1)
        max_date = datetime(2023, 12, 31)

        class MockResponse:
            results = [[min_date, max_date]]

        mock_execute_query.return_value = MockResponse()

        # Execute
        runner = self._create_web_overview_query_runner(modifiers=modifiers)
        result = runner.web_analytics_date_range

        # Assertions
        self.assertIsNotNone(result)
        self.assertEqual(result, (min_date, max_date))
        mock_execute_query.assert_called_once()
        mock_cache_set.assert_called_once()

        # Verify cache was set with correct data
        cache_call = mock_cache_set.call_args
        self.assertEqual(cache_call[0][1]["min_date"], min_date.isoformat())
        self.assertEqual(cache_call[0][1]["max_date"], max_date.isoformat())
        self.assertEqual(cache_call[0][2], 3600)  # 1 hour cache

    @patch('posthog.hogql_queries.web_analytics.web_analytics_query_runner.get_safe_cache')
    def test_web_analytics_date_range_uses_cache_when_available(self, mock_get_cache):
        # Setup
        modifiers = HogQLQueryModifiers(useWebAnalyticsPreAggregatedTables=True)
        self.team.web_analytics_pre_aggregated_tables_enabled = True
        self.team.save()

        # Mock cache hit
        cached_data = {
            "min_date": "2023-11-01T00:00:00",
            "max_date": "2023-12-31T23:59:59",
        }
        mock_get_cache.return_value = cached_data

        # Execute
        runner = self._create_web_overview_query_runner(modifiers=modifiers)
        result = runner.web_analytics_date_range

        # Assertions
        self.assertIsNotNone(result)
        self.assertEqual(result[0], datetime.fromisoformat(cached_data["min_date"]))
        self.assertEqual(result[1], datetime.fromisoformat(cached_data["max_date"]))

    @patch('posthog.hogql_queries.web_analytics.web_analytics_query_runner.execute_hogql_query')
    def test_web_analytics_date_range_handles_query_errors(self, mock_execute_query):
        # Setup
        modifiers = HogQLQueryModifiers(useWebAnalyticsPreAggregatedTables=True)
        self.team.web_analytics_pre_aggregated_tables_enabled = True
        self.team.save()

        # Mock query error
        mock_execute_query.side_effect = Exception("Database error")

        # Execute
        runner = self._create_web_overview_query_runner(modifiers=modifiers)
        result = runner.web_analytics_date_range

        # Should return None and not raise exception
        self.assertIsNone(result)

    @patch('posthog.hogql_queries.web_analytics.web_analytics_query_runner.execute_hogql_query')
    def test_web_analytics_date_range_handles_empty_results(self, mock_execute_query):
        # Setup
        modifiers = HogQLQueryModifiers(useWebAnalyticsPreAggregatedTables=True)
        self.team.web_analytics_pre_aggregated_tables_enabled = True
        self.team.save()

        # Mock empty response
        class MockResponse:
            results = []

        mock_execute_query.return_value = MockResponse()

        # Execute
        runner = self._create_web_overview_query_runner(modifiers=modifiers)
        result = runner.web_analytics_date_range

        # Should return None
        self.assertIsNone(result)
