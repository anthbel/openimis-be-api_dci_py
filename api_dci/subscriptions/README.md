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
│   (individual_service.create/update/delete/undo_delete)      │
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

- **REGISTER**: New Individual created, or a deleted one restored
- **UPDATE**: Existing Individual updated
- **DEREGISTER**: Individual deleted/deactivated
- **ALL**: Subscription receives all event types

## What Notifies

A successful call of `IndividualService.create`, `update`, `delete` or `undo_delete` notifies its person once, after
the transaction commits. A call that fails, a transaction rolled back and a change waiting for an approval task
notify nobody; the approved task calls the service, which then notifies.

What saves a person without calling the service notifies nobody: a file upload (creation and update), the location a
person takes from its household, a duplicate merge, and the Person create and update endpoints of this module.
Neither does a change of household membership.

The record is read when the notification is sent, so each subscription receives the person as it is then. An update
after which the subscription's account may no longer read the person sends it nothing: the account is not given a
record it may not read, and the registry does not keep who could read the person before. Its next search no longer
returns the person.

The notifications are sent outside the saving request: by the Celery task `api_dci.notify_person` when core's
`async_mutations` is on (the order of delivery is then not guaranteed), otherwise by one thread per process, in the
order saved, with a queue in memory that is lost when the process is killed. Each person is one POST per subscription,
one after the other: 10,000 persons created through the service are 10,000 POSTs to each subscription that may read
them, and a file upload of 10,000 persons is none.

When a notification times out, its `sender_uri` is sent no person notification for 5 minutes, whichever subscription it
is for; those of that time are not sent later. Each one is a warning in the application log: the event, the person's id
and the subscription, whether or not its account may read the person. Any other failure (connection refused or closed,
error status) pauses nothing: it is a row of `tblDCINotificationLog`, and the next person is sent.

### Before turning it on

The Celery task shares the default queue with the users' own changes, which wait behind it when a subscriber is slow.
Before setting `DCI_SUBSCRIBE_INDIVIDUAL_SIGNAL=True` with `async_mutations` on:

- route the task `api_dci.notify_person` to a queue of its own, with a worker that serves only that queue;
- set `DCI_NOTIFICATION_TIMEOUT` lower than its default of 30 seconds: it bounds how long one notification holds the
  worker. Keep it above the time the subscribers take to answer, since a later answer counts as a timeout.

## Configuration

Control notification behavior via environment variables:

```bash
# Enable/disable Individual notifications (default: False)
# When True, api_dci binds handlers after the service signals
# 'individual_service.create' and 'individual_service.undo_delete' (REGISTER
# event), 'individual_service.update' (UPDATE event) and
# 'individual_service.delete' (DEREGISTER event). A handler sends the SPDCI
# Person record the Person search returns (PersonConverter) to each active
# subscription whose event type matches, whose account may read the person
# (see Security) and whose filter matches the person.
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
   - Django service signal fired, notification queued once the transaction commits
   - `DCISubscriptionFilter` finds matching subscriptions
   - `DCINotificationManager` builds SPDCI notify payload
   - `DCINotificationClient` sends async HTTP POST to each subscriber

3. **Logging**: All notification attempts logged in `tblDCINotificationLog`
   - Success/failure status
   - HTTP status code
   - Status or exception class if failed
   - Correlation ID for tracking

4. **Unsubscribe**: External system calls `POST /api/api_dci/registry/unsubscribe`
   - Subscription status changed to INACTIVE
   - No more notifications sent

## Filter Criteria

The optional `filter` of a subscription narrows the persons it is notified of:

```json
{
  "filter": {
    "reg_record_type": "Person",
    "idtype-value": {
      "id_type": "openimis_id",
      "id_value": "<person uuid>"
    }
  }
}
```

- `reg_record_type`: the record type the subscription is for. One for another type than `Person` receives no person;
  without it the subscription receives persons.
- `idtype-value`: an identifier of the record, its type and value as the record's `identifier` list gives them
  (`openimis_id`, `openimis_uuid`).

A filter with any other key, `expression` and `predicate` included, or that cannot be read, matches no person: the
subscription is sent nothing and a warning is logged.

## Database Tables

### tblDCISubscription
Stores active and inactive subscriptions with:
- `subscription_code`: Unique identifier
- `sender_id`: Subscriber system ID
- `sender_uri`: Callback URL
- `event_type`: REGISTER/UPDATE/DEREGISTER/ALL
- `filter_criteria`: Optional JSON filter (see Filter Criteria)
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
- `error`: Why it failed: the HTTP status, a timeout or the exception's class; never the subscriber's answer
- `correlation_id`: Tracking identifier

## Error Handling

- **No sender_uri**: Notification skipped, logged as failure
- **HTTP 3xx/4xx/5xx**: Logged as failure with status code; a redirect is not followed
- **Timeout**: Logged as failure with timeout message; its `sender_uri` is then paused (see What Notifies)
- **Network error**: Logged as failure with the exception's class; the next person is sent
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
  the person through the DCI API when it is sent: the account is active, holds the person query right 195701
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
