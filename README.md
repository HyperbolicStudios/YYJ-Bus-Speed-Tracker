# Vancouver vehicle position collector

This Python Azure Function fetches the [TransLink GTFS Realtime vehicle position feed](https://www.translink.ca/about-us/doing-business-with-translink/app-developer-resources/gtfs/gtfs-realtime). It writes one compact MongoDB document for each vehicle-position entity.

Vehicle documents store `vehicle_id`, `trip_id`, `route_id`, `service_date`, `trip_start_time`, `vehicle_timestamp`, `latitude`, and `longitude` when supplied. Use the raw trip ID and service date for the static GTFS join. Use the vehicle timestamp for movement and schedule comparisons.

The companion collection, `vehicle_positions_snapshots` by default, stores the full feed hash, feed timestamp, fetch time, and vehicle count once per snapshot. A new vehicle document's binary `_id` begins with the 16-byte snapshot ID and ends with the 4-byte entity index. Retrying an identical feed reuses the same IDs. The collector marks the snapshot `complete` after MongoDB confirms the vehicle writes. Compacted historical vehicle rows keep their original string IDs, whose prefix is the full feed hash. Their snapshot counts reflect the rows present at migration. The standalone scraper still returns the decoded feed for local inspection.

## Run locally

The [Route 240 figure index](figures/route-240/index.html) opens standalone charts and maps from the checkout. Interactive maps use online Leaflet and Mapbox resources.

To rebuild the Route 240 gate-to-gate chart, run `python analysis/gate_to_gate.py <observations.ndjson> <static-gtfs.zip> --output figures/route-240/route-240-gate-travel-times-preview.html`. Use a MongoDB export with vehicle timestamps and the matching TransLink static schedule. [AGENTS.md](AGENTS.md#gate-to-gate-study) documents the gate locations, crossing rules, and chart aggregation.

For a practice run against BC Transit, run `python scraper.py --bct` after installing the dependencies. This uses the BC Transit operator 48 feed without an API key and prints the rows without writing to MongoDB.

Use Python 3.12 and install the dependencies with `python -m pip install -r requirements.txt`. Set `TRANSLINK_API_KEY` in your shell and run `python scraper.py`. This fetches once at any time and prints the per-vehicle documents as JSON. You can also import `scrape_vehicle_positions(api_key)` from `scraper.py` to get the documents as Python dictionaries. The standalone scraper requires only the TransLink key.

To test the timer and MongoDB writes locally, use Azure Functions Core Tools v4 and Azurite. Copy `local.settings.example.json` to `local.settings.json`, fill in `TRANSLINK_API_KEY` and `MONGO_URL`, start Azurite, and run `func start`. The timer in `function_app.py` calls the same scraper during the configured peak windows.

## Deploy

The GitHub Actions workflow deploys pushes to `codex/vancouverr` to the Linux Flex Consumption app `van-bsr-x`. It stages the two Python files, `host.json`, and `requirements.txt`, then uses Azure remote build to install Python dependencies. It reuses the GitHub OIDC secrets created by Azure Deployment Center.

Set the runtime values below in the Azure Function App settings. The timer uses the app's configured host storage connection. After deployment, check for `collect_vehicle_positions` under **Functions** in the Azure portal.

[Microsoft's GitHub Actions setup guide](https://learn.microsoft.com/azure/azure-functions/functions-how-to-github-actions?pivots=method-manual&tabs=linux%2Cpython)

The local `.env` only lists the two required application settings for reference. For local runs, set them in your shell or in `local.settings.json` when using the Functions host.

| Setting | Value |
| --- | --- |
| `TRANSLINK_API_KEY` | TransLink developer API key |
| `MONGO_URL` | MongoDB connection string with acknowledged writes |
| `MONGO_DATABASE` | Optional, defaults to `vancouver_transit` |
| `MONGO_COLLECTION` | Optional, defaults to `vehicle_positions` |

The timer fires every 15 seconds. During the study window, it polls from 3:00 p.m. inclusive to 7:00 p.m. exclusive daily in Vancouver local time. Outside that window the invocation returns before contacting TransLink or MongoDB. The window accounts for 960 scheduled requests per day, within the [published limit of 1,000 requests per key per day](https://www.translink.ca/about-us/doing-business-with-translink/app-developer-resources/terms-of-use). Azure still counts timer invocations outside the window.
