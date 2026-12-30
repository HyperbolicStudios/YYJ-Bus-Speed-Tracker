# Vancouver bus performance

[Open the Victoria Bus Tracker](https://hyperbolicstudios.github.io/YYJ-Bus-Speed-Tracker/) · Search by route, destination or bus number. Select a bus to see its reported speed in km/h and GPS time.

The GitHub Pages home page (`docs/index.html`) uses Leaflet, the existing Mapbox dark style, and a read-only `GET /api/victoria/positions` on the collector app. It refreshes every 15 seconds while visible. Only recent Victoria coordinates, reported speed, GPS time, route and vehicle ID are public. The API reads the newest archived poll within five minutes and returns HTTP 503 when unavailable. The map flags delays after one minute and clears stale positions after five. No TransLink key, SAS or archive access is required to view the map. Route names in `docs/routes.json` come from the [BC Transit route directory](https://www.bctransit.com/victoria/schedules-and-maps/).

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

Open `analysis.ipynb` and select **Run All** to regenerate the PNGs in `figures/` and interactive pages in `docs/`. Each notebook figure links to its published version. The maps need internet access for Leaflet and Mapbox.

For a fresh query, copy `.env.example` to `.env` and set `POSITIONS_CONTAINER_URL` to the private container URL including a read/list SAS. Keep this URL in the ignored `.env` file. In the first code cell, set `USE_SAMPLE_DATA = False` and choose the dates. For dates outside the current feed, set `GTFS_ARCHIVE` to a matching schedule ZIP. The gates and map view are specific to Route 240.

## Vehicle position collector

The same Function App runs two independent fleet-wide collectors. Both use local Pacific dates (UTC−07:00), 15-second polling and the same archive layout. Static schedules belong to the analysis notebook.

| Region | Feed | Private container | Local window | Daily merge |
| --- | --- | --- | --- | --- |
| Vancouver | TransLink | `vehicle-positions-van` | 15:00–19:00, 960 polls | 00:15 |
| Greater Victoria | [BC Transit operator 48](https://bct.tmix.se/gtfs-realtime/vehicleupdates.pb?operatorIds=48) | `vehicle-positions-vic` | 24 hours, 5,760 polls | 00:30 |

Victoria adds nullable `speed_mps` to each poll and daily file. This is the vehicle's [reported GTFS speed](https://gtfs.org/documentation/realtime/reference/#message-position). Multiply by 3.6 for km/h. Zero means stopped. Missing speed stays null. Changes in speed survive deduplication even if the GPS timestamp and coordinates match. Vancouver keeps its existing schema.

To download Victoria data, set `VICTORIA_POSITIONS_CONTAINER_URL` in your ignored `.env` to a read/list container SAS URL and call `download_positions("95-VIC", "20261230", "20261230", victoria=True)` from `download.py`. Use the feed's raw route ID. Dates select local collection days, including after-midnight observations for the previous service date. The bundled Route 240 notebook remains Vancouver-specific.

Each private Azure Blob container uses the Pacific **fetch date** for each partition. For example, a poll at 18:00 on December 8 is already December 9 UTC.

| Path | Contents |
| --- | --- |
| `polls/date=2026-12-08/010000000000Z_<hash>.parquet` | One complete decoded poll. The filename uses UTC time including microseconds and the SHA-256 feed hash. |
| `daily/date=2026-12-08/positions.parquet` | One row per distinct observation across that Vancouver day. |
| `snapshots/date=2026-12-08/polls.parquet` | One row per poll with source filename, ETag, feed hash, feed timestamp, fetch time and original vehicle count, including empty feeds. |

Each position contains vehicle, route and trip IDs as strings, service date, trip start time, vehicle timestamp, latitude, longitude, feed hash, feed timestamp and fetch time. Missing values are null. All timestamps are UTC. Use vehicle time for movement. Poll files preserve repeated observations. The archive keeps the earliest copy of identical vehicle, trip, route, service date, trip start time, GPS timestamp and coordinate values. Changes of timestamp or coordinates survive, as do all rows missing GPS time. After cleanup, the poll log describes coverage. It cannot reproduce every original snapshot.

At 00:15 Vancouver time (07:15 UTC), `merge_vehicle_positions` processes all unfinished prior dates. It verifies the poll counts, writes and reads back the poll log and daily Parquet, then deletes only the matching source versions. Failed runs retry three times at ten-minute intervals. The next night also picks up unfinished dates. Check Application Insights for errors if poll files remain. An unexpected replacement or a late poll after publication stops cleanup for that day.

For immediate analysis, `download.download_positions(route_id, start, end)` takes a GTFS route ID and inclusive YYYYMMDD dates. It prefers daily files and otherwise reads individual polls, applying the same deduplication. Dates are collection days and the query filters matching service dates for the afternoon study. Historical MongoDB data remains separate.

## Azure setup

Use the existing Linux Flex Consumption app and its private host storage account. Create both private containers listed above. `VICTORIA_POSITIONS_CONTAINER` overrides the Victoria destination only. Keep the two names distinct. Use `POSITIONS_CONTAINER` to override the Vancouver destination only. Use a separate container URL for each notebook. The app reads the existing `AzureWebJobsStorage` connection string and `TRANSLINK_API_KEY`. The connection must allow listing, reading, creating and deleting blobs. Keep the connection string in Azure. A notebook only needs a container SAS with read and list permissions.

The GitHub workflow stages `host.json`, `function_app.py`, `scraper.py`, `positions.py` and the requirements above the notebook marker. Pushing to `codex/vancouverr` deploys via remote build. Verify both polling timers and both daily merge timers under **Functions**, check the first poll log and open a poll Parquet. After the first merge, check the daily positions and snapshot log for the same date. Retire the MongoDB settings once the new deployment is verified.

## Local checks

Install `python -m pip install -r requirements.txt` with Python 3.12. Run `python scraper.py` with the API key in your environment for a single read-only poll. Use the BC Transit switch shown by `python scraper.py --help` for a keyless test.

Start Azurite Blob on its default loopback port and run `python -m unittest test_positions`. The tests use unique disposable emulator containers and synthetic observations. To run the timers with Azure Functions Core Tools, start all Azurite services, create both private containers in Azurite, copy `local.settings.example.json` to `local.settings.json`, supply the API key and run `func start`. The Vancouver peak-window gate applies locally too. Victoria polls BC Transit without a key, including outside Vancouver hours.
