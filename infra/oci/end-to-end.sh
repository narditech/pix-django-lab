#!/usr/bin/env bash
# The checks behind docs/oci-validation-*: run it once, right after the second
# apply, from this folder (Cloud Shell has everything it needs).
set -euo pipefail
url=$(terraform output -raw api_url)
queue=$(terraform output -raw queue_api)

pay() { # key amount -> HTTP status
  curl -s -o /dev/null -w '%{http_code}\n' -X POST "$url/pix/payments/" \
    -H "Idempotency-Key: $1" -H 'Content-Type: application/json' \
    -d "{\"payer\":\"alice\",\"payee\":\"bob\",\"amount\":\"$2\"}"
}
key() { python3 -c 'import uuid; print(uuid.uuid4())'; }
k1=$(key) k2=$(key)

date -u
echo "health: $(curl -s "$url/health/")"
echo "before: $(curl -s "$url/accounts/" | jq -c 'map({slug,balance})')"
echo "1) pay 30.00              -> $(pay "$k1" 30.00)"
echo "2) same key, same body    -> $(pay "$k1" 30.00)"
echo "3) same key, other amount -> $(pay "$k1" 31.00)"
echo "4) more than the balance  -> $(pay "$(key)" 5000.00)"
echo "5) 8 copies of one 10.00 payment at the same time:"
for _ in 1 2 3 4 5 6 7 8; do pay "$k2" 10.00 & done | sort -r | uniq -c
echo "after:  $(curl -s "$url/accounts/" | jq -c 'map({slug,balance})')"
echo "payments stored: $(curl -s "$url/pix/payments/list/" | jq length)"

sleep 6 # the publisher polls every 2 seconds
echo "outbox: $(curl -s "$url/outbox/" | jq -c 'map({published,attempts,last_error})')"
stats() { oci raw-request --http-method GET --target-uri "$queue/stats" | jq -c '.data.queue'; }
echo "queue:  $(stats)"

# A publisher that dies between "published" and "marked as published" sends the
# event again. Do the same by hand with the newest event.
event=$(curl -s "$url/outbox/" | jq -r '.[0].id')
jq -n --arg id "$event" '{messages: [{content: "{}", messageDeduplicationId: $id, metadata: {channelId: "pix-payments"}}]}' > /tmp/again.json
echo "6) the newest event sent to the queue again -> $(oci raw-request --http-method POST \
  --target-uri "$queue/messages" --request-body file:///tmp/again.json | jq -r .status)"
echo "queue:  $(stats)"
