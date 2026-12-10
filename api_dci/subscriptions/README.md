# DCI Subscription Notification System

SPDCI-compliant notification system for registry change events.

## Architecture

The notification system follows the SPDCI FR (Farmer Registry) specification for subscribe/unsubscribe/notify operations.

### Components

```
┌─────────────────────────────────────────────────────────────┐
│                     Individual Model                         │
│              (Create/Update/Delete events)                   │
└──────────────────────────┬──────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                   Django Service Signals                     │
│            (individual_service.create_or_update)             │
└──────────────────────────┬──────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────┐
│               DCISubscriptionFilter                          │
│   (Find matching active subscriptions by event_type)        │
└──────────────────────────┬──────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────┐
│            DCINotificationManager                            │
│     (Build SPDCI notify payload for each subscriber)        │
└──────────────────────────┬──────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────┐
│             DCINotificationClient                            │
│    (Send async HTTP POST to subscriber endpoints)           │
└──────────────────────────┬──────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────┐
│              DCINotificationLog                              │
│         (Record success/failure in database)                 │
└─────────────────────────────────────────────────────────────┘
```

## SPDCI Notify Format

When an Individual is created/updated/deleted, subscribers receive a POST request:

```json
POST {subscriber.sender_uri}
Content-Type: application/json

{
  "signature": "",
  "header": {
    "version": "1.0.0",
    "message_id": "msg-notify-abc123",
    "message_ts": "2026-03-17T10:00:00Z",
    "action": "notify",
    "sender_id": "openimis",
    "receiver_id": "subscriber-system-id",
    "is_msg_encrypted": false
  },
  "message": {
    "transaction_id": "txn-notify-xyz789",
    "correlation_id": "original-subscription-txn-id",
    "notify_request": [
      {
        "reference_id": "ref-abc123",
        "timestamp": "2026-03-17T10:00:00Z",
        "subscription_id": "sub-16hexchars",
        "data": {
          "version": "1.0.0",
          "reg_type": "FR",
          "reg_record_type": "Person",
          "event_type": "REGISTER",
          "reg_record": {
            "identifier": [
              {"type": "openimis_uuid", "value": "uuid", "system": "openimis"},
              {"type": "openimis_id", "value": "uuid", "system": "openimis"}
            ],
            "name": {"given_name": "John", "family_name": "Doe", "full_name": "John Doe"},
            "birth_date": "1990-01-15T00:00:00Z",
            ...
          }
        }
      }
    ]
  }
}
```

## Event Types

- **REGISTER**: New Individual created
- **UPDATE**: Existing Individual updated
- **DEREGISTER**: Individual deleted/deactivated
- **ALL**: Subscription receives all event types

## Configuration

Control notification behavior via environment variables:

```bash
# Enable/disable Individual notifications (default: False)
# When True, api_dci binds handlers after the service signals
# 'individual_service.create_or_update' (UPDATE event) and
# 'individual_service.delete' (DEREGISTER event). A handler notifies only
# when the signal's result has an id; it then sends the SPDCI Person record
# the Person search returns (PersonConverter) to each active
# subscription whose event type matches, whose account may read the person
# (see Security) and whose filter matches the record that account reads.
DCI_SUBSCRIBE_INDIVIDUAL_SIGNAL=False

# HTTP timeout for notifications in seconds (default: 30)
DCI_NOTIFICATION_TIMEOUT=30

# Registry ID in notification headers (default: openimis)
DCI_REGISTRY_ID=openimis

# Registry type: FR (Farmer), SR (Social), IBR (Identity)
SPDCI_REGISTRY_TYPE=FR
```

## Subscription Workflow

1. **Subscribe**: External system calls `POST /api/api_dci/registry/subscribe`
   - Receives ACK response immediately
   - Subscription stored in `tblDCISubscription`
   - Must provide `sender_uri` for callbacks

2. **Event occurs**: Individual is created/updated/deleted
   - Django service signal fired
   - `DCISubscriptionFilter` finds matching subscriptions
   - `DCINotificationManager` builds SPDCI notify payload
   - `DCINotificationClient` sends async HTTP POST to each subscriber

3. **Logging**: All notification attempts logged in `tblDCINotificationLog`
   - Success/failure status
   - HTTP status code
   - Error message if failed
   - Correlation ID for tracking

4. **Unsubscribe**: External system calls `POST /api/api_dci/registry/unsubscribe`
   - Subscription status changed to INACTIVE
   - No more notifications sent

## Filter Criteria (Future Enhancement)

Subscriptions can include optional `filter_criteria` to receive only matching events:

```json
{
  "filter": {
    "idtype-value": {
      "id_type": "NATIONAL_ID",
      "id_value": "123456"
    }
  }
}
```

Currently, filter evaluation is basic. Full implementation planned for:
- `expression`: JSONPath-like expressions
- `predicate`: Complex filter predicates

## Database Tables

### tblDCISubscription
Stores active and inactive subscriptions with:
- `subscription_code`: Unique identifier
- `sender_id`: Subscriber system ID
- `sender_uri`: Callback URL
- `event_type`: REGISTER/UPDATE/DEREGISTER/ALL
- `filter_criteria`: Optional JSON filter
- `status`: ACTIVE/INACTIVE/SUSPENDED
- `expiring`: Optional expiration date

### tblDCINotificationLog
Audit log of all notification attempts:
- `subscription`: Foreign key to subscription
- `event_type`: Event that triggered notification
- `resource_type`: Person/Farmer/Member
- `resource_id`: ID of changed resource
- `notified_successfully`: Boolean success flag
- `http_status_code`: HTTP response code
- `error`: Error message if failed
- `correlation_id`: Tracking identifier

## Error Handling

- **No sender_uri**: Notification skipped, logged as failure
- **HTTP 3xx/4xx/5xx**: Logged as failure with status code; a redirect is not followed
- **Timeout**: Logged as failure with timeout message
- **Network error**: Logged as failure with exception
- **Invalid headers**: Logged as failure

Notifications are fire-and-forget with no automatic retry. Subscribers should implement idempotency and handle duplicate notifications.

## Testing

See test files in `tests/` directory for:
- Unit tests for filter logic
- Integration tests for notification flow
- Mock subscriber endpoints

## Security

- Subscribe and unsubscribe require the subscription right 195711 (DCISubscriptionPermissions)
- Unsubscribe applies to the caller's subscriptions; a code the caller did not create is answered as an unknown code
- A person notification reaches a subscription only when the account that created it (`user_created`) may read
  the person through the DCI API when the event occurs: the account is active, holds the person query right 195701
  and has the person among its `visible_persons` (deleted persons included for DEREGISTER). Any other subscription
  is sent nothing.
- The record is the SPDCI Person record the Person search returns (`PersonConverter`): it holds no `json_ext`
  key other than sex, phone, email and address.
- The record each subscription receives is masked for its account (`mask_person`) unless that account holds the
  masked-data right; each subscription receives its own copy of the person.
- A notification is posted only to a `sender_uri` that passes `callback_allowed` (https, a host listed in
  `callback_allowed_hosts`); a redirect answer is not followed
- Optional callback_headers for custom auth (encrypted in DB)
- Signature field reserved for future message signing
