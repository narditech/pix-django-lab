# Validation on Azure, December 25, 2026

This lab was deployed to a real Azure subscription, tested, and deleted the same day. It is not online on purpose: this is a proof of concept, and keeping it running would cost money without proving anything new.

- **Code:** commit `c3f815d`, with no change to `infra/main.bicep`
- **Region:** Belgium Central
- **Subscription:** Azure for Students

## What was validated

| Check | Result | Evidence |
|---|---|---|
| The test suite against Azure SQL (Basic tier) | 33 passed | [01](01-test-suite-on-azure-sql.png), [02](02-database-engine.png) |
| The two concurrency tests, ten runs in a row against Azure SQL | 10 of 10 passed | [06](06-concurrency-runs-and-resources.png) |
| `main.bicep`, with the placeholder image and then with the real one | both deployments succeeded | [06](06-concurrency-runs-and-resources.png) |
| One payment through the public API, then the same request again | `201`, then `200`; money moved once | [04](04-end-to-end.png) |
| Same key with another amount, and a payment above the balance | `422` for both | [04](04-end-to-end.png) |
| Eight copies of one payment at the same time | one `201`, seven `200` | [04](04-end-to-end.png) |
| Balances after the two payments | 60.00 and 40.00, from 100.00 and 0.00 | [04](04-end-to-end.png) |
| Outbox and Service Bus queue | two events published, two messages in the queue | [04](04-end-to-end.png), [05](05-container-logs-and-restart.png) |
| API container restarted, first payment sent again | `200`, same balances | [05](05-container-logs-and-restart.png) |

The end-to-end output is also in text: [end-to-end.txt](end-to-end.txt).

The test suite ran from Azure Cloud Shell against its own database. The end-to-end run used the API, the publisher, the database and the queue that the template created.

## What did not go as planned

- **One failed run.** An earlier batch of concurrency runs had three clean ones, then one with 1 failed and 1 passed, then six clean ones. The failure came right after another run on the same database had been interrupted with Ctrl+C. Rows left behind by the interrupted run are the probable cause. It was not confirmed. The ten runs in the table came after that.
- **`az acr build` was refused.** The image was built another way. See [infra/README.md](../../infra/README.md).
- **Most regions refused Azure SQL.** This subscription could not create a SQL server in Brazil South, Canada Central, North Central US or Germany West Central.

## What was not tested

Load, a Service Bus outage, several publisher replicas, private networking and the front-end.
