# Validation on Oracle Cloud, December 27, 2026

This lab was deployed to a real Oracle Cloud Infrastructure (OCI) account, put through the same checks as [on Azure two days before](../azure-validation-2026-12-25/README.md), and deleted the same day. It is not online on purpose: this is a proof of concept, and keeping it running would cost money without proving anything new.

- **Code:** the commit that adds this folder, with [infra/oci/main.tf](../../infra/oci/main.tf) as it stands there
- **Region:** Brazil Southeast (Vinhedo)
- **Account:** Free Tier, during its trial period
- **Database:** Autonomous Transaction Processing, Always Free, reported by the service as version 23ai

## What was validated

| Check | Result | Evidence |
|---|---|---|
| `main.tf`, without and then with the containers | both applied | [01](01-terraform-apply.png), [05](05-resources.png) |
| The test suite against Autonomous Database, from a container in the same network | 37 passed, 2 skipped | [02](02-test-suite-and-concurrency-runs.png) |
| The three concurrency tests, ten runs in a row against Autonomous Database | 10 of 10 passed | [02](02-test-suite-and-concurrency-runs.png) |
| First start: the api migrates, the publisher waits for it | the publisher started one second after the api | [03](03-first-start-and-health.png) |
| One payment through the public API, then the same request again | `201`, then `200`; money moved once | [04](04-end-to-end-queue-and-restart.png) |
| Same key with another amount, and a payment above the balance | `422` for both | [04](04-end-to-end-queue-and-restart.png) |
| Eight copies of one payment at the same time | one `201`, seven `200` | [04](04-end-to-end-queue-and-restart.png) |
| Balances after the two payments | 60.00 and 40.00, from 100.00 and 0.00 | [04](04-end-to-end-queue-and-restart.png) |
| Outbox and queue | two events published, two messages in the queue | [04](04-end-to-end-queue-and-restart.png) |
| An event sent to the queue a second time | accepted, not stored again: still two messages, 778 bytes | [04](04-end-to-end-queue-and-restart.png) |
| API container restarted, first payment sent again | `200`, same balances | [04](04-end-to-end-queue-and-restart.png) |
| `terraform destroy`, then a search of the compartment, then the compartment itself | 19 resources destroyed, nothing left | [06](06-destroy.png) |

The two skipped tests compare the templates in `infra/` with the settings. `infra/` is not copied into the image, so they run in CI and on a developer's machine only.

The end-to-end output is also in text: [end-to-end.txt](end-to-end.txt). The script is [infra/oci/end-to-end.sh](../../infra/oci/end-to-end.sh).

## What Oracle needed in the code

- **The outbox claim.** Django does not support a row limit together with `SELECT ... FOR UPDATE` on Oracle, so the publisher failed on its first pass. On Oracle it now picks the oldest rows first and locks them after, checking again under the lock that nobody else took them. The path for the other databases did not change.
- **Migrations.** Oracle commits every DDL statement as it runs, so two containers migrating at the same instant could leave half a migration behind. `RUN_MIGRATIONS=0` makes the publisher wait for the api.

Models, services and the API did not change.

## What did not go as planned

- **No Arm capacity.** The first image was arm64, and Vinhedo had no `CI.Standard.A1.Flex` left (`OutOfCapacity`). It was built again for amd64, on the E4 shape.
- **An old provider.** Version 9.15.0 of the Terraform provider cannot create a FIFO queue. Version 10.1.0 can, and the template asks for it.
- **Lost logs.** The logs of a container can only be read while it is running. The first test run passed and its full log was gone, so the suite ran again in a container that stays up for a while.

## What was not tested

Load, a Queue outage, several publisher containers (two publishers in parallel are covered by a test, not by a deployment), the dead letter queue, and the front-end.
