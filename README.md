# Vancouver vehicle position collector

This Python Azure Function fetches the [TransLink GTFS Realtime vehicle position feed](https://www.translink.ca/about-us/doing-business-with-translink/app-developer-resources/gtfs/gtfs-realtime). Each vehicle-position entity becomes its own MongoDB document. A feed with 500 vehicle positions can add 500 documents in one bulk write. The document ID combines the feed hash and the entity's position in the feed, so reprocessing an identical response preserves existing observations.

Each document retains the supplied GTFS fields, including `vehicle.id`, `trip.trip_id`, `trip.route_id`, and `position.latitude` and `position.longitude` when present. For a later static data join, use `trip.trip_id` and the UTC `feed_timestamp`, falling back to `fetched_at` if the feed omits its timestamp. The vehicle's own reported time is available as `vehicle_timestamp` when supplied.

## Run locally

For a practice run against BC Transit, run `python scraper.py --bct` after installing the dependencies. This uses the BC Transit operator 48 feed without an API key and prints the rows without writing to MongoDB.

Use Python 3.12 and install the dependencies with `python -m pip install -r requirements.txt`. Set `TRANSLINK_API_KEY` in your shell and run `python scraper.py`. This fetches once at any time and prints the per-vehicle documents as JSON. You can also import `scrape_vehicle_positions(api_key)` from `scraper.py` to get the documents as Python dictionaries. The standalone scraper requires only the TransLink key.

To test the timer and MongoDB writes locally, use Azure Functions Core Tools v4 and Azurite. Copy `local.settings.example.json` to `local.settings.json`, fill in `TRANSLINK_API_KEY` and `MONGO_URL`, start Azurite, and run `func start`. The timer in `function_app.py` calls the same scraper during the configured peak windows.

## Deploy

The manual **Deploy Azure Function** GitHub Actions workflow publishes to an existing Python 3.12 Azure Functions v4 app on Linux Flex Consumption. It packages the two Python files, `host.json`, and `requirements.txt`, then asks Azure to build the dependencies on Linux.

1. Configure an Azure identity with GitHub OIDC federation for the deployment branch and grant it the Website Contributor role on the Function App.
2. In GitHub Actions repository variables, set `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`, and `AZURE_FUNCTION_APP_NAME`.
3. Set the runtime values below in the Azure Function App settings. The timer uses the app's configured host storage connection.
4. Once the workflow file is on the repository's default branch, select **Deploy Azure Function** in GitHub Actions, choose the deployment branch, and run the workflow.

[Microsoft's GitHub Actions setup guide](https://learn.microsoft.com/azure/azure-functions/functions-how-to-github-actions?pivots=method-manual&tabs=linux%2Cpython)

The local `.env` only lists the two required application settings for reference. For local runs, set them in your shell or in `local.settings.json` when using the Functions host.

| Setting | Value |
| --- | --- |
| `TRANSLINK_API_KEY` | TransLink developer API key |
| `MONGO_URL` | MongoDB connection string with acknowledged writes |
| `MONGO_DATABASE` | Optional, defaults to `vancouver_transit` |
| `MONGO_COLLECTION` | Optional, defaults to `vehicle_positions` |

The timer fires every 10 seconds. For testing, it polls from 4:00 p.m. inclusive to 5:00 p.m. exclusive daily in Vancouver local time. Outside that window the invocation returns before contacting TransLink or MongoDB. The window accounts for 360 scheduled requests per day, within the [published limit of 1,000 requests per key per day](https://www.translink.ca/about-us/doing-business-with-translink/app-developer-resources/terms-of-use). Azure still counts timer invocations outside the window.
