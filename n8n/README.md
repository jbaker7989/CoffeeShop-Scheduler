# Scheduled weather ingestion

Import [weather_ingest.json](weather_ingest.json) with **Import from File** in a
self-hosted n8n instance. Enable the Execute Command node on the instance that
runs the workflow. In Docker or queue mode, provide the repository and Python
dependencies inside the container or worker that executes the command.
[Execute Command setup](https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.executecommand/)

**Activation is blocked by the ETL interface.** The current ETL CLI treats the
workbooks as a full tenant snapshot and prunes rows outside that snapshot. The
workflow requires a `--weather-only` mode that loads `weather_codes`,
`weather_hourly`, and `weather_daily` without pruning. The existing CLI rejects
that flag and exits before opening a database connection.

Set these values in the execution environment:

| Variable | Value |
| --- | --- |
| `COFFEE_SCHEDULER_REPO_DIR` | Absolute checkout path containing `data/` and `scripts/`. |
| `DATABASE_URL` | Secret PostgreSQL connection URL for the migrated database and its weather loader. Inject it from the deployment's secret store. |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Optional Collector gRPC endpoint for traces and metrics. Use the [shared SDK TLS settings](../coffee-scheduler/otel/README.md) for remote endpoints. |
| `WEATHER_INGEST_LOG_FILE` | Optional writable worker log file. Configure your log forwarder to send it to the Collector's OTLP logs receiver for Loki. |

Install Python with `pandas`, `openpyxl`, `requests`, and `psycopg`. Install the
[shared OTel dependencies](../coffee-scheduler/otel/requirements.txt) to enable
traces and metrics. The command also exposes builder logs in n8n's execution
output. The builder's `weather.rows_upserted` counter counts rows published in
the workbook. Check the ETL exit status for confirmation of the database load.
The historical API currently used by the builder requires no API key
for non-commercial use. See the [data attribution](../coffee-scheduler/ATTRIBUTION.md).

The cron runs Mondays at 06:00 America/New_York. It builds seven inclusive
dates ending six calendar days before the run, allowing five full days for
ERA5 archive publication. The workbook lives in a per-execution temporary
directory so overlapping runs each load their own output. A non-zero exit from
either command fails the workflow.
[Historical Weather API availability](https://open-meteo.com/en/docs/historical-weather-api)

Once the weather-only ETL mode is available, test the command on a disposable
database and publish the workflow to start its schedule.
[Schedule Trigger setup](https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.scheduletrigger/)
