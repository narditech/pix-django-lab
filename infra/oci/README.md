# Infrastructure (Oracle Cloud, Terraform)

`main.tf` provisions the same lab as [`../main.bicep`](../main.bicep), on Oracle
Cloud Infrastructure (OCI). The Azure template and its code path are untouched.
It was deployed to a real account on December 27, 2026, tested end to end and
deleted the same day. See the
[logs and screenshots](../../docs/oci-validation-2026-12-27/README.md).

| Azure | Oracle Cloud | Why this one |
|---|---|---|
| Azure SQL | Autonomous Transaction Processing, Always Free | Django ships an Oracle backend, and the driver's thin mode needs no Oracle client in the image |
| Service Bus queue, duplicate detection | Queue, FIFO type | The only queue type that deduplicates: `messageDeduplicationId` = outbox event id |
| Container Apps `*-api` and `*-publisher` | Two container instances, same image | One container each and nothing to operate. There is no autoscaling |
| Container Apps ingress | API Gateway | HTTPS with a host name, and the containers keep private addresses only |
| Managed identity | Dynamic group + policy | The containers pull the image and push to the queue with no key or token |
| Container Registry | Container Registry | |
| Key Vault | Not used | See "deliberately skips" |

Everything runs from [Cloud Shell](https://docs.oracle.com/en-us/iaas/Content/API/Concepts/cloudshellintro.htm),
which is already signed in and has Terraform, Podman and the OCI CLI.

## Deploy

Use the home region of the tenancy, because Always Free databases only exist
there. Use a compartment that holds nothing else, because the access policy
covers every container instance in it.

```bash
git clone https://github.com/narditech/pix-django-lab && cd pix-django-lab/infra/oci

export TF_VAR_tenancy_ocid=$OCI_TENANCY TF_VAR_region=$OCI_REGION
export TF_VAR_compartment_ocid=$(oci iam compartment create -c $OCI_TENANCY --name pix-lab \
  --description 'pix-django-lab' --wait-for-state ACTIVE --query data.id --raw-output)
export TF_VAR_db_admin_password='<12 to 30 characters: upper case, lower case and a digit>'

# 1) Network, database, queue, registry and access policy.
terraform init
terraform apply

# 2) Build the image and push it. The registry takes a short-lived token.
REPO=$(terraform output -raw image_repository)
oci raw-request --http-method GET --target-uri https://${REPO%%/*}/20180419/docker/token \
  | jq -r .data.token | docker login ${REPO%%/*} -u BEARER_TOKEN --password-stdin
docker build -t $REPO:v1 ../../backend && docker push $REPO:v1

# 3) The api, the publisher and the gateway. run_tests adds a third container
#    that runs the test suite, as its own user in the same database. Its logs can
#    only be read while it is up, which is 20 minutes after the last test.
terraform apply -var image_tag=v1 -var run_tests=true
oci container-instances container retrieve-logs --file - \
  --container-id $(terraform output -json containers | jq -r .tests)
./end-to-end.sh

# When you are done, delete everything.
terraform destroy
oci iam compartment delete -c $TF_VAR_compartment_ocid
```

The image and the containers must have the same architecture. The template asks
for `CI.Standard.E4.Flex`, which is amd64. Cloud Shell may open on an arm64
machine: either switch it (Actions > Architecture) or keep it and pass
`-var container_shape=CI.Standard.A1.Flex`. A1 is the cheaper one, and Vinhedo
had none left on the day of the validation (`OutOfCapacity`).

## What it costs

The prices are the ones on the rate card of the account used for the validation,
in BRL, read on December 27, 2026.

| Resource | Price |
|---|---|
| Autonomous Database, network, policies | Always Free |
| Container instances, E4: 1 OCPU and 2 GB each | R$ 0.1467 per hour each (0.1309 per OCPU + 0.0079 per GB) |
| Queue, FIFO | R$ 2.6178 per million requests |
| API Gateway | R$ 15.7071 per million calls |

The api and the publisher together cost about R$ 0.29 per hour. An idle publisher
sends nothing to the queue, because it polls the database.

## Production hardening this lab deliberately skips

- **Database password**: it is an environment variable of the containers, so
  whoever can read the container instance in the Console can read it, and it is
  in the Terraform state. Production would keep it in Vault and have the
  container read it with the identity it already has.
- **Database login**: the apps connect as `ADMIN`. Production would give them a
  user that owns only its schema.
- **Scaling and restarts**: a container instance is one machine. There are no
  replicas and no rolling update. A team that needs them would use Kubernetes
  Engine with the same image.
- **Gateway**: no rate limit, no authentication and no custom domain.
- **Ordering**: every event goes to one FIFO channel, and a channel has one batch
  in flight at a time. More throughput means hashing the account into a few
  channels (a queue has at most 256).
