# Infrastructure (Azure, Bicep)

`main.bicep` provisions the production shape of this lab. It compiles with
`bicep build infra/main.bicep` (validated locally, Bicep CLI 0.50); it has
**not** been deployed against a live subscription from this lab.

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

## Deploy sketch

```powershell
az group create -n rg-pix-lab -l brazilsouth

# 1) First pass with the placeholder image creates the ACR etc.
az deployment group create -g rg-pix-lab -f infra/main.bicep `
  -p sqlAdminPassword='<strong-password>'

# 2) Build and push the real image (ACR name is in the deployment outputs).
az acr build -r <acrName> -t pix-api:latest ./backend

# 3) Redeploy pointing at the real image.
az deployment group create -g rg-pix-lab -f infra/main.bicep `
  -p sqlAdminPassword='<strong-password>' apiImage='<acrLoginServer>/pix-api:latest'
```

## Production hardening this lab deliberately skips

- **Database login**: the apps connect as the SQL admin, with the password in
  Key Vault. Production would give them a login that owns only the `pix`
  database, or better, Microsoft Entra authentication with the managed identity.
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
- Terraform was not included: one IaC tool, done properly, beats two done
  halfway. The resource graph maps 1:1 if a team standardizes on Terraform.
