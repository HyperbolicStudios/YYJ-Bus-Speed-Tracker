# Vancouver bus performance

## Route 240 analysis

[Open the executed notebook](analysis.ipynb) · [Schedule adherence](figures/schedule_adherence.png) · [Delay accumulation](figures/delay_accumulation.png) · [Travel times](figures/travel_times.png)

The sample includes 16,121 vehicle records and the matching trips from TransLink schedule `26SEP_20261204`. Browse the CSVs by Vancouver service date. Vehicle timestamps use UTC.

[December 5, 2026](data/positions_2026-12-05.csv) · [December 6, 2026](data/positions_2026-12-06.csv) · [December 7, 2026](data/positions_2026-12-07.csv)

The sample runs without credentials. From the repository root, use Python 3.12 and run

```sh
python -m pip install -r requirements.txt
python -m playwright install chromium
python -m jupyterlab
```

Open `analysis.ipynb` and select **Run All**. Select a dot on the delay map to trace its trip. Expand **Interactive view** below the travel-time chart for tooltips. The maps need internet access for Leaflet and Mapbox.

For a fresh query, copy `.env.example` to `.env` and set `MONGO_URL`. In the first code cell, set `USE_SAMPLE_DATA = False` and choose the dates. For dates outside the current feed, set `GTFS_ARCHIVE` to a matching schedule ZIP. The gates and map view are specific to Route 240.

## Vehicle position collector

This Python Azure Function fetches the [TransLink GTFS Realtime vehicle position feed](https://www.translink.ca/about-us/doing-business-with-translink/app-developer-resources/gtfs/gtfs-realtime). It writes one compact MongoDB document for each vehicle-position entity.

Vehicle documents store `vehicle_id`, `trip_id`, `route_id`, `service_date`, `trip_start_time`, `vehicle_timestamp`, `latitude`, and `longitude` when supplied. Use the raw trip ID and service date for the static GTFS join. Use the vehicle timestamp for movement and schedule comparisons.

The companion collection, `vehicle_positions_snapshots` by default, stores the full feed hash, feed timestamp, fetch time, and vehicle count once per snapshot. A new vehicle document's binary `_id` begins with the 16-byte snapshot ID and ends with the 4-byte entity index. Retrying an identical feed reuses the same IDs. The collector marks the snapshot `complete` after MongoDB confirms the vehicle writes. Compacted historical vehicle rows keep their original string IDs, whose prefix is the full feed hash. Their snapshot counts reflect the rows present at migration. The standalone scraper still returns the decoded feed for local inspection.

## Run locally

To build a standalone chart from a MongoDB NDJSON export and matching schedule, run `python gate_to_gate.py observations.ndjson static-gtfs.zip --output travel-times.html`. See the [gate crossing rules](AGENTS.md#gate-to-gate-study).

For a practice run against BC Transit, run `python scraper.py --bct` after installing the dependencies. This uses the BC Transit operator 48 feed without an API key and prints the rows without writing to MongoDB.

Use Python 3.12 and install the dependencies with `python -m pip install -r requirements.txt`. Set `TRANSLINK_API_KEY` in your shell and run `python scraper.py`. This fetches once at any time and prints the per-vehicle documents as JSON. You can also import `scrape_vehicle_positions(api_key)` from `scraper.py` to get the documents as Python dictionaries. The standalone scraper requires only the TransLink key.

To test the timer and MongoDB writes locally, use Azure Functions Core Tools v4 and Azurite. Copy `local.settings.example.json` to `local.settings.json`, fill in `TRANSLINK_API_KEY` and `MONGO_URL`, start Azurite, and run `func start`. The timer in `function_app.py` calls the same scraper during the configured peak windows.

## Deploy

The GitHub Actions workflow deploys pushes to `codex/vancouverr` to the Linux Flex Consumption app `van-bsr-x`. It stages the collector, `host.json`, and the dependencies above the `# Notebook` line in `requirements.txt`. Azure remote build installs those dependencies using the existing deployment workflow.

Set the runtime values below in the Azure Function App settings. The timer uses the app's configured host storage connection. After deployment, check for `collect_vehicle_positions` under **Functions** in the Azure portal.

[Microsoft's GitHub Actions setup guide](https://learn.microsoft.com/azure/azure-functions/functions-how-to-github-actions?pivots=method-manual&tabs=linux%2Cpython)

| Setting | Value |
| --- | --- |
| `TRANSLINK_API_KEY` | TransLink developer API key |
| `MONGO_URL` | MongoDB connection string with acknowledged writes |
| `MONGO_DATABASE` | Optional, defaults to `vancouver_transit` |
| `MONGO_COLLECTION` | Optional, defaults to `vehicle_positions` |

The timer fires every 15 seconds. During the study window, it polls from 3:00 p.m. inclusive to 7:00 p.m. exclusive daily in Vancouver local time. Outside that window the invocation returns before contacting TransLink or MongoDB. The window accounts for 960 scheduled requests per day, within the [published limit of 1,000 requests per key per day](https://www.translink.ca/about-us/doing-business-with-translink/app-developer-resources/terms-of-use). Azure still counts timer invocations outside the window.
