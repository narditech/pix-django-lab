# Pix Django lab -- Oracle Cloud Infrastructure shape (Terraform).
#
#   terraform init
#   terraform apply                                  # everything but the containers
#   (build backend/ and push it, see README.md)
#   terraform apply -var image_tag=<tag>             # plus the api and the publisher
#   terraform destroy
#
# The same lab as infra/main.bicep, service by service:
#   Container Instances (api + publisher, same image, different command)
#   Autonomous Transaction Processing, Always Free
#   Queue, FIFO, with deduplication (deduplication id = outbox event id)
#   API Gateway in front of the api: the only public endpoint, HTTPS
#   Container Registry repository
#
# Honest limits: the database password is a container environment variable
# (production: Vault), and the apps connect as ADMIN. See README.md.

terraform {
  required_version = ">= 1.5"
  required_providers {
    oci = {
      source  = "oracle/oci"
      version = ">= 10.1" # FIFO queues are missing in 9.15
    }
  }
}

provider "oci" {
  region = var.region
}

variable "region" {
  type        = string
  description = "Home region of the tenancy: Always Free databases and IAM resources only exist there."
}

variable "tenancy_ocid" {
  type        = string
  description = "Dynamic groups belong to the tenancy, not to a compartment."
}

variable "compartment_ocid" {
  type        = string
  description = "A compartment for this lab alone. The policy below covers every container instance in it."
}

variable "container_shape" {
  type        = string
  default     = "CI.Standard.E4.Flex"
  description = "E4 for an amd64 image, CI.Standard.A1.Flex for an arm64 one."
}

variable "prefix" {
  type    = string
  default = "pixlab"
}

variable "db_admin_password" {
  type        = string
  sensitive   = true
  description = "12 to 30 characters with upper case, lower case and a digit; no double quote, no 'admin'."
}

variable "image_tag" {
  type        = string
  default     = ""
  description = "Tag pushed to the repository. Empty: create no container yet."
}

variable "run_tests" {
  type        = bool
  default     = false
  description = "Also run the test suite once, in a container next to the api, against the same database."
}

locals {
  deploy = var.image_tag != ""
  image  = "${local.registry}/${data.oci_objectstorage_namespace.this.namespace}/${oci_artifacts_container_repository.api.display_name}:${var.image_tag}"
  # ocir.<region>.oci.oraclecloud.com is the region-name form of <key>.ocir.io.
  registry = "ocir.${var.region}.oci.oraclecloud.com"

  # One-way TLS: no wallet in the container. "tp" is the service for
  # transactions; "low", "medium" and "high" are the ones for reports.
  db_dsn = one([
    for p in oci_database_autonomous_database.pix.connection_strings[0].profiles : p.value
    if p.consumer_group == "TP" && p.tls_authentication == "SERVER"
  ])

  # The logs can only be read while the container runs, hence the sleep.
  test_script = <<-EOT
    python -m pytest -v
    for run in 1 2 3 4 5 6 7 8 9 10; do
      python -m pytest -q -k "concurrent or parallel" | tail -n 1
    done
    sleep 1200
  EOT

  # backend/config/settings.py reads these; ORACLE_DSN is what selects Oracle.
  shared_env = {
    OUTBOX_TRANSPORT       = "oci_queue"
    OCI_QUEUE_ID           = oci_queue_queue.events.id
    OCI_QUEUE_ENDPOINT     = oci_queue_queue.events.messages_endpoint
    DEMO_ENDPOINTS_ENABLED = "0"
    ORACLE_DSN             = local.db_dsn
    ORACLE_USER            = "ADMIN"
    ORACLE_PASSWORD        = var.db_admin_password
  }
}

data "oci_objectstorage_namespace" "this" {
  compartment_id = var.tenancy_ocid
}

data "oci_identity_availability_domains" "this" {
  compartment_id = var.tenancy_ocid
}

data "oci_core_services" "all" {
  filter {
    name   = "name"
    values = ["All .* Services In Oracle Services Network"]
    regex  = true
  }
}

# --- Network ------------------------------------------------------------------
# The containers sit in a private subnet. Everything they call (database, queue,
# registry) is an Oracle service, so a service gateway is enough and there is no
# route to the internet. Only the API gateway is public.
resource "oci_core_vcn" "this" {
  compartment_id = var.compartment_ocid
  display_name   = "${var.prefix}-vcn"
  cidr_blocks    = ["10.20.0.0/16"]
  dns_label      = "pixlab"
}

resource "oci_core_internet_gateway" "this" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.this.id
  display_name   = "${var.prefix}-igw"
}

resource "oci_core_service_gateway" "this" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.this.id
  display_name   = "${var.prefix}-sgw"
  services {
    service_id = data.oci_core_services.all.services[0].id
  }
}

resource "oci_core_route_table" "public" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.this.id
  display_name   = "${var.prefix}-public"
  route_rules {
    destination       = "0.0.0.0/0"
    destination_type  = "CIDR_BLOCK"
    network_entity_id = oci_core_internet_gateway.this.id
  }
}

resource "oci_core_route_table" "private" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.this.id
  display_name   = "${var.prefix}-private"
  route_rules {
    destination       = data.oci_core_services.all.services[0].cidr_block
    destination_type  = "SERVICE_CIDR_BLOCK"
    network_entity_id = oci_core_service_gateway.this.id
  }
}

resource "oci_core_security_list" "public" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.this.id
  display_name   = "${var.prefix}-public"
  ingress_security_rules {
    protocol = "6"
    source   = "0.0.0.0/0"
    tcp_options {
      min = 443
      max = 443
    }
  }
  egress_security_rules {
    protocol    = "6"
    destination = "10.20.1.0/24"
    tcp_options {
      min = 8000
      max = 8000
    }
  }
}

resource "oci_core_security_list" "private" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.this.id
  display_name   = "${var.prefix}-private"
  ingress_security_rules {
    protocol = "6"
    source   = "10.20.0.0/24"
    tcp_options {
      min = 8000
      max = 8000
    }
  }
  egress_security_rules {
    protocol         = "6"
    destination      = data.oci_core_services.all.services[0].cidr_block
    destination_type = "SERVICE_CIDR_BLOCK"
  }
}

resource "oci_core_subnet" "public" {
  compartment_id    = var.compartment_ocid
  vcn_id            = oci_core_vcn.this.id
  display_name      = "${var.prefix}-public"
  cidr_block        = "10.20.0.0/24"
  dns_label         = "public"
  route_table_id    = oci_core_route_table.public.id
  security_list_ids = [oci_core_security_list.public.id]
}

resource "oci_core_subnet" "private" {
  compartment_id             = var.compartment_ocid
  vcn_id                     = oci_core_vcn.this.id
  display_name               = "${var.prefix}-private"
  cidr_block                 = "10.20.1.0/24"
  dns_label                  = "private"
  prohibit_public_ip_on_vnic = true
  route_table_id             = oci_core_route_table.private.id
  security_list_ids          = [oci_core_security_list.private.id]
}

# --- Autonomous Database --------------------------------------------------------
resource "oci_database_autonomous_database" "pix" {
  compartment_id = var.compartment_ocid
  display_name   = "${var.prefix}-db"
  db_name        = "PIXLAB"
  db_workload    = "OLTP"
  is_free_tier   = true
  admin_password = var.db_admin_password
  # Connections without a client wallet are only allowed together with an access
  # list. This one has a single entry, the lab's own network.
  is_mtls_connection_required = false
  whitelisted_ips             = [oci_core_vcn.this.id]
}

# --- Queue ----------------------------------------------------------------------
resource "oci_queue_queue" "events" {
  compartment_id = var.compartment_ocid
  display_name   = "pix-payment-events"
  # Deduplication exists on FIFO queues only, and is fixed at creation.
  queue_type = "FIFO"
  fifo_config {
    is_content_based_dedup_enabled = "FALSE"
    deduplication_window_seconds   = 600
  }
  retention_in_seconds             = 86400
  visibility_in_seconds            = 60
  dead_letter_queue_delivery_count = 10
}

# --- Identity: no key or token in the containers ----------------------------------
resource "oci_identity_dynamic_group" "containers" {
  compartment_id = var.tenancy_ocid
  name           = "${var.prefix}-containers"
  description    = "Container instances of the pix-django-lab compartment"
  matching_rule  = "ALL {resource.type = 'computecontainerinstance', resource.compartment.id = '${var.compartment_ocid}'}"
}

resource "oci_identity_policy" "containers" {
  compartment_id = var.compartment_ocid
  name           = "${var.prefix}-containers"
  description    = "Pull the lab image and push to the lab queue"
  statements = [
    "Allow dynamic-group ${oci_identity_dynamic_group.containers.name} to read repos in compartment id ${var.compartment_ocid}",
    "Allow dynamic-group ${oci_identity_dynamic_group.containers.name} to use queue-push in compartment id ${var.compartment_ocid} where target.queue.id = '${oci_queue_queue.events.id}'",
  ]
}

# --- Container registry -----------------------------------------------------------
resource "oci_artifacts_container_repository" "api" {
  compartment_id = var.compartment_ocid
  display_name   = "${var.prefix}/pix-api"
  is_public      = false
}

# --- Containers -------------------------------------------------------------------
resource "oci_container_instances_container_instance" "app" {
  for_each = local.deploy ? merge(
    {
      api = { args = ["api"], restart = "ALWAYS", env = {} }
      # The api migrates; the publisher waits for it (backend/entrypoint.py).
      publisher = { args = ["publisher"], restart = "ALWAYS", env = { RUN_MIGRATIONS = "0" } }
    },
    var.run_tests ? {
      tests = { args = ["sh", "-c", local.test_script], restart = "NEVER", env = {} }
    } : {}
  ) : {}

  compartment_id           = var.compartment_ocid
  availability_domain      = data.oci_identity_availability_domains.this.availability_domains[0].name
  display_name             = "${var.prefix}-${each.key}"
  container_restart_policy = each.value.restart
  shape                    = var.container_shape
  shape_config {
    ocpus         = 1
    memory_in_gbs = 2
  }
  containers {
    display_name          = each.key
    image_url             = local.image
    arguments             = each.value.args
    environment_variables = merge(local.shared_env, each.value.env)
  }
  vnics {
    subnet_id             = oci_core_subnet.private.id
    is_public_ip_assigned = false
  }

  depends_on = [oci_identity_policy.containers]
}

# --- Public endpoint ----------------------------------------------------------------
resource "oci_apigateway_gateway" "this" {
  count          = local.deploy ? 1 : 0
  compartment_id = var.compartment_ocid
  display_name   = "${var.prefix}-gateway"
  endpoint_type  = "PUBLIC"
  subnet_id      = oci_core_subnet.public.id
}

resource "oci_apigateway_deployment" "api" {
  count          = local.deploy ? 1 : 0
  compartment_id = var.compartment_ocid
  gateway_id     = oci_apigateway_gateway.this[0].id
  display_name   = "${var.prefix}-api"
  path_prefix    = "/api"
  specification {
    routes {
      path    = "/{path*}"
      methods = ["GET", "POST"]
      backend {
        type = "HTTP_BACKEND"
        url  = "http://${oci_container_instances_container_instance.app["api"].vnics[0].private_ip}:8000/api/$${request.path[path]}"
      }
    }
  }
}

output "api_url" {
  value = local.deploy ? "https://${oci_apigateway_gateway.this[0].hostname}/api" : null
}

output "image_repository" {
  value = "${local.registry}/${data.oci_objectstorage_namespace.this.namespace}/${oci_artifacts_container_repository.api.display_name}"
}

output "queue_api" {
  value = "${oci_queue_queue.events.messages_endpoint}/20210201/queues/${oci_queue_queue.events.id}"
}

output "containers" {
  value = { for name, instance in oci_container_instances_container_instance.app : name => instance.containers[0].container_id }
}
