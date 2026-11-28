from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from fuel_route.preparation import PLACE_FIELDS, STATION_FIELDS, prepare, write_csv


class Command(BaseCommand):
    help = "Build data/stations.csv and data/us_places.csv from the raw fuel CSV and Gazetteer."

    def add_arguments(self, parser):
        raw = settings.DATA_DIR / "raw"
        parser.add_argument(
            "--fuel-csv", type=Path, default=raw / "fuel-prices-for-be-assessment.csv"
        )
        parser.add_argument("--gazetteer", type=Path, default=raw / "2026_Gaz_place_national.zip")
        parser.add_argument("--output-dir", type=Path, default=settings.DATA_DIR)

    def handle(self, *args, fuel_csv, gazetteer, output_dir, **options):
        stations, places, report = prepare(fuel_csv, gazetteer)
        write_csv(output_dir / "stations.csv", STATION_FIELDS, stations)
        write_csv(output_dir / "us_places.csv", PLACE_FIELDS, places)

        non_us = ", ".join(
            f"{state} {count}" for state, count in sorted(report.non_us_states.items())
        )
        lines = [
            f"Rows read:                     {report.rows_read}",
            f"Exact duplicate rows removed:  {report.exact_duplicates_removed}",
            f"Non-US rows removed:           {report.non_us_rows_removed} ({non_us})",
            f"Invalid price rows removed:    {report.invalid_price_rows_removed}",
            f"US stations:                   {report.station_count}",
            f"  with name variants:          {report.stations_with_name_variants}",
            f"  with repeated prices:        {report.stations_with_repeated_prices}",
            f"  matched to a place:          {report.matched_stations} ({report.match_rate:.2%})",
            f"  excluded, unmatched city:    {report.unmatched_stations}",
            f"  excluded, ambiguous city:    {report.ambiguous_stations}",
            f"Places indexed:                {report.place_count}"
            f" ({report.ambiguous_place_keys} ambiguous names skipped)",
        ]
        if options["verbosity"] > 1 and report.unmatched_places:
            lines.append("Unmatched places:")
            lines += [f"  {place} ({n})" for place, n in report.unmatched_places.most_common()]
        self.stdout.write("\n".join(lines))
