# Infrastructure (Azure, Bicep)

`main.bicep` provisions the production shape of this lab. It was deployed to a
real subscription on December 25, 2026, tested end to end and deleted the same
day. See the
[logs and screenshots](../docs/azure-validation-2026-12-25/README.md).

| Resource | Purpose |
|---|---|
| Container Apps environment + `*-api` app | Django/DRF API (gunicorn), external ingress :8000, 1–3 replicas |
| Container Apps `*-publisher` app | Same image, `publisher` entrypoint arg: the outbox drain loop, no ingress |
| Azure SQL server + `pix` database (S0) | Production database (SQL Server), reached through `mssql-django`: the template passes `SQL_HOST`, `SQL_NAME`, `SQL_USER` and `SQL_PASSWORD`, and `backend/config/settings.py` reads them. Local dev uses PostgreSQL; models use only portable features (unique constraints, `Decimal`, `select_for_update`) |
| Service Bus namespace (Standard) + queue `pix-payment-events` | Outbox destination; duplicate detection on (`message_id` = outbox event id), DLQ on expiration |
| Key Vault (RBAC) | Service Bus connection string and SQL password as secrets, referenced by the apps |
| User-assigned managed identity | AcrPull + Key Vault Secrets User + Service Bus Data Sender |
| Container Registry (Basic) | API image |
| Log Analytics | Container Apps logs |

## Deploy

Pick a region where your subscription can create Azure SQL. The student
subscription used for the validation was refused in Brazil South, Canada
Central, North Central US and Germany West Central, and accepted in Belgium
Central.

```powershell
az group create -n rg-pix-lab -l belgiumcentral

# 1) First pass with the placeholder image creates the ACR etc.
az deployment group create -g rg-pix-lab -f infra/main.bicep `
  -p sqlAdminPassword='<strong-password>'

# 2) Build the image from ./backend and push it to the registry as
#    <acrLoginServer>/pix-api:<tag>. See "Building the image" below.

# 3) Redeploy pointing at the real image.
az deployment group create -g rg-pix-lab -f infra/main.bicep `
  -p sqlAdminPassword='<strong-password>' apiImage='<acrLoginServer>/pix-api:<tag>'

# When you are done, delete everything. The resources are billed while they exist.
az group delete -n rg-pix-lab
```

### Building the image

`az acr build` is the short way, and it did not work here. Belgium Central does
not offer ACR Tasks (`NoRegisteredProviderFound`), and in a region that does,
the student subscription is not allowed to use them (`TasksOperationsNotAllowed`).

What worked was [Kaniko](https://github.com/GoogleContainerTools/kaniko)
v1.23.2, which builds an image without a Docker daemon. It ran in a temporary
Azure Container Instance, read `backend/` from this public repository and pushed
the image with a managed identity that had the `AcrPush` role on the registry.

With Docker on your machine, `az acr login`, `docker build` and `docker push`
do the same job. That path was not used in the validation.

## Production hardening this lab deliberately skips

- **Database login**: the apps connect as the SQL admin, with the password in
  Key Vault. Production would give them a login that owns only the `pix`
  database, or better, Microsoft Entra authentication with the managed identity.
- **Migrations**: the API and the publisher both run `migrate` when they start.
  In the validation the publisher ran them first, and ten seconds later the API
  found nothing to do. Two containers starting at the same instant could still
  collide. Production would run migrations as a separate job, before the apps.
- **Networking**: private endpoints for SQL/Key Vault/Service Bus, VNet
  integration for Container Apps, Front Door + WAF in front of the API.
  The template enables public network access and the "allow Azure services"
  SQL firewall rule so the lab deploys without a network design.
- **Service Bus auth**: managed identity (`DefaultAzureCredential`) instead
  of a connection string; the identity already has Data Sender. The lab
  keeps the connection-string path because it is the code path the demo
  exercises via `AZURE_SERVICEBUS_CONNECTION_STRING`.
- **App Service alternative**: the same container runs on App Service for
  Containers; Container Apps was chosen because the publisher is a natural
  second app with no ingress and independent scaling.
- Terraform was not included for Azure: one IaC tool, done properly, beats two
  done halfway. The resource graph maps 1:1 if a team standardizes on Terraform.
  The Oracle Cloud version of this lab, in [`oci/`](oci/README.md), uses it.
