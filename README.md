# OpenIMIS Backend DCI API Module

## Overview

This module provides a REST API for OpenIMIS following the **DCI (Digital Convergence Initiative)** standard for social protection data exchange. It enables interoperability between OpenIMIS and other systems that implement the DCI specification.

## DCI Standard

The DCI (Digital Convergence Initiative) is a standard for sharing information in the context of social protection. It defines:

- Data object schemas (Person, Household, etc.)
- API endpoints for synchronization
- Message formats for request/response

### References

- DCI Registry Core API: https://api.spdci.org/release/html/registry_core_api_v1.0.0.html
- DCI Person Schema: https://schema.spdci.org/core/v1/data/Person.jsonld

## Features

### Supported SPDCI Standards

This module implements the following SPDCI (Social Protection Digital Convergence Initiative) registry standards:

- ✅ **FR (Farmer Registry)** - SPDCI FR v1.0.0 compliant (**Tested & Certified**)
- ✅ **IBR (Integrated Beneficiary Registry)** - Person registry following SPDCI DO.IBR.01 specification
- 🔄 **SR (Social Registry)** - Social registry format (Ready, pending testing)

### Implemented Endpoints

#### Person Registry (IBR)
- `POST /api/api_dci/registry/sync/search` - Synchronous search for Person records
- `GET /api/api_dci/registry/person/{id}` - Retrieve a single Person by ID
- `POST /api/api_dci/login/` - JWT authentication endpoint. The username and password of the body decide: a token or Basic credentials sent along are not read

#### Planned Endpoints
- `POST /api/api_dci/registry/search` - Asynchronous search (FR standard)
- `POST /api/api_dci/registry/subscribe` - Event subscription
- `POST /api/api_dci/registry/notify` - Event notifications
- `POST /api/dci/reg/sync/search` - Synchronous search for Person records following DCI standard
- `POST /api/dci/reg/search` - Asynchronous search for Person records following DCI standard

## Installation

### Requirements

- Python 3.6+
- Django 2.1+
- Django REST Framework
- drf-spectacular (for OpenAPI documentation)
- openimis-be-core
- openimis-be-individual

### Setup

1. Install the module:
```bash
pip install openimis-be-api_dci
```

2. Add to your OpenIMIS configuration (`openimis.json`):
```json
{
  "modules": [
    {
      "name": "api_dci",
      "pip": "openimis-be-api_dci"
    }
  ]
}
```

3. **Configure the SPDCI registry type** (choose one):
```bash
# Option 1: Environment variable (recommended)
export SPDCI_REGISTRY_TYPE=fr  # or 'sr', 'ibr'

# Option 2: Add to your .env file
SPDCI_REGISTRY_TYPE=fr

# Option 3: Docker environment in docker-compose.yml
environment:
  - SPDCI_REGISTRY_TYPE=fr
```

**Available registry types:**
- `fr` - Farmer Registry (SPDCI FR v1.0.0) - **Default**
- `sr` - Social Registry (SPDCI SR v1.0.0)
- `ibr` - Integrated Beneficiary Registry (SPDCI IBR v1.0.0)

**Important:** One OpenIMIS instance = one registry type. To test different registry types, change the `SPDCI_REGISTRY_TYPE` environment variable and restart the backend.

4. The module will be automatically loaded by OpenIMIS.

## API Documentation

Once installed, access the API documentation at:

- OpenAPI Schema: `/api/dci/docs/`
- Swagger UI: `/api/dci/docs/swagger/`
- ReDoc: `/api/dci/docs/redoc/`

## SPDCI Compliance

### Person Data Object (DO.IBR.01)

The module implements strict SPDCI DO.IBR.01 Person Data Object specification:

**Specification**: [SPDCI DO.IBR.01 Person](https://standards.spdci.org/standards/wip-integrated-beneficiary-registry-v1.0.0/ibr/1.-crvs/data/data-objects/do.ibr.01-person)

| SPDCI Field | Type | OpenIMIS Field | Notes |
|------------|------|----------------|-------|
| `identifier` | array | `uuid`, `id` | Array of {type, value, system} objects |
| `name` | object | `first_name`, `last_name` | Object with given_name, family_name, full_name |
| `birth_date` | datetime | `dob` | ISO 8601 datetime format (YYYY-MM-DDTHH:MM:SSZ) |
| `sex` | enum | `gender.code` | Values: "male", "female", "others", "unknown" |
| `phone_number` | array | `phone`, `json_ext` | Array of phone numbers (E.164 recommended) |
| `email` | array | `email`, `json_ext` | Array of email addresses |
| `address` | array | `location`, `json_ext` | Array of address objects (DO.COM.03) |
| `registration_date` | datetime | `date_created` | ISO 8601 format |
| `last_updated` | datetime | `date_updated` | ISO 8601 format |

### Multi-Standard Architecture

The module supports multiple SPDCI registry standards through a flexible endpoint structure:

```
/api/api_dci/
├── registry/
│   ├── sync/search     # IBR synchronous search (simple queries)
│   ├── search          # FR asynchronous search (complex queries with expressions)
│   ├── person/{id}     # IBR direct person lookup
│   ├── subscribe       # FR event subscriptions
│   └── notify          # FR event notifications
└── login/              # JWT authentication
```

#### Query Type Support

The API supports multiple SPDCI query types through a unified endpoint:

**✅ SPDCI FR Standard** (Fully Compliant):
- `idtype-value` - Search by identifier (FARMER_ID, UIN, NIN, etc.)
- `expression` - Free-form expression queries (implementation-specific)
- `predicate` - Structured predicate queries with operators (eq, gt, lt, ge, le, in)

**✅ Legacy OpenIMIS**:
- `sync` - Backward compatible synchronous queries
- `async` - Backward compatible asynchronous queries

**Query Examples:**

1. **ID Type-Value Query (SPDCI FR)**
```json
{
  "query_type": "idtype-value",
  "query": {
    "type": "FARMER_ID",
    "value": "FARMER-TEST-001"
  }
}
```

2. **Predicate Query (SPDCI FR)**
```json
{
  "query_type": "predicate",
  "query": [{
    "seq_num": 1,
    "expression1": {
      "attribute_name": "first_name",
      "operator": "eq",
      "attribute_value": "John"
    }
  }]
}
```

A predicate `attribute_name` is one of the DCI search attributes, each reading one field of the
person: `first_name`/`firstName`, `last_name`/`lastName`, `dob`, `gender` (the `sex` key of
`json_ext`, `male`, `female`, `others` or `unknown`), `phone` and `email` (the `phone` and `email`
keys of `json_ext`). Any other attribute, a relation path or a lookup suffix included, is refused
(HTTP 400, naming the attribute) to every caller. The field filters `phone` and `email` match
part of the `json_ext` key; `gender` takes `Male`, `Female` or `Other`.

3. **Expression Query (SPDCI FR)**
```json
{
  "query_type": "expression",
  "query": {
    "type": "ns:org:QueryType:expression",
    "value": {
      "expression": {
        "firstName": "John",
        "lastName": "Doe"
      }
    }
  }
}
```

All query types share the same Person data object schema for consistency.

## Example Usage

### Search Request

```bash
POST /api/dci/reg/sync/search
Content-Type: application/json
Authorization: Bearer <token>

{
  "signature": "Signature: namespace=\"spdci\", kidId=\"...\", algorithm=\"ed25519\", headers=\"...\", signature=\"...\"",
  "header": {
    "version": "1.0.0",
    "message_id": "uuid-1234",
    "message_ts": "2026-02-20T23:54:00Z",
    "action": "search",
    "sender_id": "external-system",
    "receiver_id": "openimis",
    "sender_uri": "https://callback.example.com",
    "is_msg_encrypted": false
  },
  "message": {
    "transaction_id": "tx-5678",
    "search_request": [
      {
        "reference_id": "ref-111",
        "timestamp": "2026-02-20T23:54:00Z",
        "search_criteria": {
          "reg_type": "person",
          "query_type": "sync",
          "query": {
            "type": "ns:org:QueryType:expression",
            "value": {
              "expression": {
                "query": {
                  "$and": [
                    {"firstName": {"$eq": "John"}},
                    {"lastName": {"$eq": "Doe"}}
                  ]
                }
              }
            }
          }
        }
      }
    ]
  }
}
```

### Search Response (SPDCI DO.IBR.01 Format)

```json
{
  "signature": "Signature: namespace=\"spdci\", kidId=\"...\", algorithm=\"ed25519\", headers=\"...\", signature=\"...\"",
  "header": {
    "version": "1.0.0",
    "message_id": "response-uuid-1234",
    "message_ts": "2026-02-20T23:54:01.123456Z",
    "action": "on-search",
    "status": "success",
    "sender_id": "openimis",
    "receiver_id": "external-system",
    "sender_uri": "https://callback.example.com",
    "total_count": 1,
    "is_msg_encrypted": false,
    "meta": {}
  },
  "message": {
    "transaction_id": "tx-5678",
    "search_response": [
      {
        "reference_id": "ref-111",
        "timestamp": "2026-02-20T23:54:01Z",
        "status": "succ",
        "status_reason_code": "succ",
        "status_reason_message": "Success",
        "registry_data": {
          "data": [
            {
              "@type": "Person",
              "id": "openimis:individual:12345",
              "firstName": "John",
              "lastName": "Doe",
              "dob": "1990-01-15",
              "gender": "Male"
            }
          ]
        }
      }
    ]
  }
}
```

## Permissions

The module declares its openIMIS rights in `api_dci/apps.py` (`DJANGO_PERMS`, `_PERM_CFG`), block
195700-195799. A role grants them; a superuser holds them all. Each `gql_*_perms` attribute of
`ApiDciConfig` holds the right code as a decimal string in a list. Rights are not configurable:
`ModuleConfiguration` ignores any `*_perms` key in a stored config.

| Right | Name | Config key | Opens |
| --- | --- | --- | --- |
| 195701 | `api_dci.view_dci_person` | `gql_dci_person_search_perms` | Person detail, sync and async search, notify, the callbacks, transaction status |
| 195702 | `api_dci.add_dci_person` | `gql_dci_person_create_perms` | `POST registry/person` |
| 195703 | `api_dci.change_dci_person` | `gql_dci_person_update_perms` | `PUT registry/person/{id}/update` |
| 195711 | `api_dci.add_dcisubscription` | `gql_dci_subscription_create_perms` | `POST registry/subscribe`, `POST registry/unsubscribe` |

Core maps each name to its right code at startup and after `migrate` (`core.rights_sync`).
`api_dci.add_dcisubscription` is Django's model permission of `DCISubscription`, so the
subscription right needs no migration.

### Subscriptions

Subscribing has its own right, 195711; the person query right does not open subscribe or
unsubscribe, and 195711 opens no person endpoint. Each subscription is saved with the
caller as `user_created`. Unsubscribe applies to the caller's subscriptions: a code the
caller did not create is answered as an unknown code is, and the subscription is left as
it is. A superuser unsubscribes any code.

With `DCI_SUBSCRIBE_INDIVIDUAL_SIGNAL=True`, a person created, updated, deleted or restored
through `individual`'s service or by a save of the `Individual` model notifies the subscriptions once the change
commits; bulk inserts and SQL, which file uploads use, notify nobody;
`api_dci/subscriptions/README.md` lists what notifies, what does not, the filters, the volume and what to set up
before turning it on.
A person notification reaches a subscription only when the account that created it may read
the person through the DCI API at the time it is sent: the account is active, holds the
person query right (195701) and has the person among the persons of its locations. The
record is the SPDCI Person record the Person search returns, masked for that account unless
it holds the masked-data right. The subscription's `sender_uri` must pass the allowed
callback hosts (`callback_allowed_hosts`), and a redirect answer is not followed.

Sync and async search of a record provider type require the provider's right instead
(see Record Providers).

### Locations

Person detail and update, sync search and the async search callback read and write only the
persons of the caller's locations (its districts and the locations under them): a person whose
own location is one of them, or a person with a location whose household's location is one of
them. A person without a location, and a household without a location, belong to no caller's
locations. A person outside them is not found (HTTP 404) by detail or update and is left out of a
search. A superuser, a deployment without row security or with location's `no_location_check`
reads and writes every person. An async search run without a user reads no person.

A module can narrow these persons further for a caller (see Person Filters).

`POST registry/person` creates the person at the location its addresses name by
`location_code`: exactly one valid location, one of the caller's locations (any location for a
superuser); otherwise it is refused (HTTP 400). The person is saved with the caller as its
creator. `sex`, the first `phone_number` and the first `email` are stored under the `json_ext`
keys `sex`, `phone` and `email`; further numbers and emails are not kept. `PersonConverter`
creates no person without a location.

Core row security shows a person without a location to every user. The management command
`clean_dci_persons` reports the persons the DCI API wrote (`json_ext.registry_metadata`) that need
one of the corrections below, and makes them with `--apply --username <user>`
(the user the changes are saved as). `--apply` is refused unless that user holds the individual
update right (`gql_individual_update_perms`, 159003), and with `--retire-unplaced` also the
individual delete right (`gql_individual_delete_perms`, 159004):

- a person without a location, not soft-deleted, is placed at the one address `location_code` its `json_ext`
  names (`address`, or `spdci_data.address`), when that location is valid and one its creator may
  write; otherwise it is reported `not placed`, with the reason, and stays without a location;
- a `json_ext.spdci_data` holding more than the registry-specific data of its registry type (a
  copy of the request person) is cut to that data; `sex`, the first `phone_number` and `email`, and
  `address` of the copy go to their `json_ext` keys unless the person already has them;
- each row of the person's individual history (`individual_historicalindividual`) whose
  `json_ext.spdci_data` holds such a copy has it cut the same way, in place; the history rows are
  kept and nothing else in them changes. This also covers a person whose current row is already
  clean, a soft-deleted person (whose current row is cut too, and which is reported `deleted`), and
  the history rows the DCI API wrote (`registry_metadata` and `spdci_data`) for a person whose current
  row no longer holds `registry_metadata`;
- with `--retire-unplaced`, a person still without a location after the placement is soft-deleted
  through the individual service (`IndividualService.delete`, directly, not through a delete task),
  as the `--username` user. Without it, the report ends by saying how many persons stay without a
  location, visible to every user.

Each person is corrected in one transaction. It names persons by uuid only. Without `--apply` it
changes nothing and reports what it would do.

### Masked person fields

`GET registry/person/{id}`, sync search and the async search callback give each Person
through `individual`'s person mask, with the fields other modules register, unless the
caller holds the masked-data right (core `gql_query_enable_viewing_masked_data_perms`,
900101). A masked field gives the string mask, a masked `dob` included as `birth_date`.
`PUT registry/person/{id}/update` refuses (HTTP 400) a field given the string mask in place of
a masked value it does not hold.

A search filter reading a masked field (a field filter such as `firstName` or `dob`, or a
predicate on any lookup reaching one) is refused (HTTP 403, naming the lookup) to a caller
without the masked-data right: its results would tell the masked value. An async search is
refused before it is queued.

## Error Responses

A request that fails on an unexpected error, or on invalid data found while it is processed,
gets a generic message with an error id (`Internal server error; error id <id>`), never the
exception's text, which can quote stored values. The server log holds the error id with the
exception's class and stack frames. Refusals of the request itself (serializer validation,
record provider request errors, authentication) keep their own messages.

## Async Search Callbacks

An async search (Person or record provider type) posts its results to `header.sender_uri`
only when it is an `https://` URL whose host name is listed in the `callback_allowed_hosts`
setting of the `api_dci` module configuration (for example `["mis.example.org"]`). The host
is read as `requests` reads it (urllib3's URL parser) and compared case-insensitively and
exactly (no subdomain, no wildcard); the URL may carry any port. A URL with user information
(`user@`), a backslash, whitespace or a control character is refused. While the list is
empty, the default, every async search is refused.

A search whose `sender_uri` is missing or not such a URL is refused before
it is queued: HTTP 400 with `{"header": {"status": "error", "message": ...}}` and no
record. The background task checks the URL again before it posts, so a host removed from
the list after the search was queued gets no callback. The callback does not follow
redirects and times out after 10 seconds.

## Rate Limit

Sync search, async search and `GET registry/person/{id}` share one request budget per
authenticated account: 120 requests per minute by default. A request over the budget gets
HTTP 429 with a `Retry-After` header (seconds) and DRF's `{"detail": "..."}` body, the
same body as a refused (403) search. Requests refused by authentication or permissions do
not count.

The rate is read, in this order, from:

1. the Django setting `API_DCI_SEARCH_THROTTLE_RATE`;
2. the environment variable `API_DCI_SEARCH_THROTTLE_RATE`;
3. the default `120/min`.

It is written `<count>/<period>` with a period of `s`, `min`, `hour` or `day` (DRF reads
the first letter), for example `300/min` or `5000/hour`. `none` or an empty value turns
the limit off. A malformed rate stops startup. The assembly's `REST_FRAMEWORK` setting
needs no change.

The counts live in Django's default cache. With the default `LocMemCache` each worker
process keeps its own counts, so the effective limit is the configured rate per process
(times the number of workers). Configure a shared cache through the `CACHE_BACKEND` and
`CACHE_URL` environment variables (for example Redis) for the limit to hold per account
across workers.

## Record Providers

Other modules can serve record types other than Person through `sync/search` and
`async/search`. A provider implements:

- `required_right() -> str`: the right a caller must hold to search this type;
- `search(user, query, cursor, limit) -> (records, next_cursor)`: one page, with
  `next_cursor` an opaque string, or `None` after the last page.

Register one with the `record_providers` setting of the `api_dci` module configuration
(`{reg_record_type: dotted path}`) or with
`api_dci.record_providers.register_record_provider(reg_record_type, dotted_path)`.
Paths are resolved when registered; a path that does not resolve stops startup.
`Person`, `Farmer` and `Member` cannot be registered: they stay with the Person search.

Search picks its permission from `search_criteria.reg_record_type` before any other check:

| `reg_record_type` | Search | Permission |
| --- | --- | --- |
| registered provider type | the provider | the provider's `required_right()` |
| absent, or any type not registered | Person (Individual) | the DCI person query right (195701) |
| a provider type mixed with another type in one message | none | refused (403) |

A provider page is requested and returned in the SPDCI envelope:

- page size: `search_criteria.pagination.page_size` (1 to 100, default 100);
- cursor: `header.meta.cursor` on the request, `header.meta.next_cursor` on the response
  (`null` after the last page);
- records: `search_response[].data.reg_records`, with `data.reg_record_type`.

The SPDCI `pagination` objects hold only integer `page_size`, `page_number` and
`total_count`, so the cursor travels in `header.meta`, which the standard leaves to the
implementation.

`api_dci.client.DCISearchClient(base_url, credential_env)` pulls these pages from another
registry. It accepts only `https://` URLs, sends the bearer token held in the environment
key `credential_env`, and raises `DCIClientConfigurationError`, `DCITransportError`,
`DCIHTTPError` or `DCIResponseError`.

Receivers pull provider pages on their own schedule; nothing is pushed to them. Person
records are pushed to subscribers only when `DCI_SUBSCRIBE_INDIVIDUAL_SIGNAL=True`, and
it defaults to `False`.

## Person Filters

A module that holds rules on the persons an account may be shown registers a filter from its `ready()` with
`api_dci.person_filters.register_person_filter(dotted_path)`. The path names a callable:

- `(user, persons) -> persons`: given the calling account and an `Individual` queryset, it returns that queryset
  narrowed to the persons the account may be shown.

Every registered filter applies to every caller, a superuser included, after the caller's locations, wherever a
person is read: sync search, the async search callback, detail, update and person notifications. A person a filter
leaves out is answered as one that does not exist: absent from a search and its `total_count`, not found (HTTP 404)
by detail and update, and never notified. The path is resolved when registered; a path that does not resolve to a
callable stops startup. A filter that raises fails the request, and no person is returned.

## Module Structure

```
openimis-be-api_dci_py/
├── api_dci/
│   ├── __init__.py
│   ├── apps.py              # Django app configuration
│   ├── urls.py              # URL routing
│   ├── permissions.py       # Permission classes
│   ├── throttling.py        # Per-account rate limit of search and person reads
│   ├── record_providers.py  # Record provider registry and search dispatch
│   ├── person_filters.py    # Registry of the filters narrowing the persons a caller reads
│   ├── client.py            # Outbound DCI search client
│   ├── serializers/         # DCI serializers
│   │   ├── __init__.py
│   │   └── person_serializer.py
│   ├── views/               # API views
│   │   ├── __init__.py
│   │   └── person_viewset.py
│   ├── converters/          # Data converters
│   │   ├── __init__.py
│   │   └── person_converter.py
│   └── tests/               # Unit tests
│       └── __init__.py
├── setup.py
└── README.md
```

## Development

### Running Tests

```bash
python -m pytest api_dci/tests/
```

### SPDCI Compliance Testing

This module has been **tested and certified** for SPDCI Farmer Registry (FR) v1.0.0 compliance using the official SPDCI compliance test suite.

#### ✅ Certified Compliance

**SPDCI FR v1.0.0** - Sync Search Endpoint
- **Test ID**: `FR-CORE-RG-SYNC-SEARCH-01`
- **Status**: ✅ PASSED (7/7 steps)
- **Validated**: March 2026
- **Test Suite**: OpenSPP SPDCI Compliance Tests

**Compliance Areas:**
- ✅ Message envelope structure (signature, header, message)
- ✅ Query type support (idtype-value, expression, predicate)
- ✅ Response format (correlation_id, search_response, data)
- ✅ Schema validation against OpenAPI FR spec
- ✅ Performance requirements (< 15s response time)
- ✅ Security (JWT Bearer token authentication)
- ✅ Error handling (400/401/500 responses)

#### Setup Compliance Tests

**Documentation**: [Testing Your Registry](https://github.com/OpenSPP/spdci-compliance/blob/fix/align-configs-with-spec/docs/testing-your-registry.md)

1. Clone the SPDCI compliance repository:
```bash
git clone https://github.com/OpenSPP/spdci-compliance.git
cd spdci-compliance
npm install
```

2. **Configure OpenIMIS for the registry type you want to test:**
```bash
# For FR (Farmer Registry) tests
export SPDCI_REGISTRY_TYPE=fr
docker restart openimis-dist_dkr-backend-1

# For SR (Social Registry) tests
export SPDCI_REGISTRY_TYPE=sr
docker restart openimis-dist_dkr-backend-1

# For IBR (Beneficiary Registry) tests
export SPDCI_REGISTRY_TYPE=ibr
docker restart openimis-dist_dkr-backend-1
```

3. Get authentication token:
```bash
TOKEN=$(curl -s -X POST http://localhost/api/api_dci/login/ \
  -H "Content-Type: application/json" \
  -d '{"username":"Admin","password":"admin123"}' \
  | jq -r '.token')
```

4. Run compliance tests:
```bash
# Test FR (Farmer Registry) compliance
export DCI_AUTH_TOKEN="$TOKEN"
export API_BASE_URL=http://localhost/api/api_dci/
npm run test:fr

# Test specific FR sync/search endpoint
npm run test:fr -- --tags '@req=FR-CORE-RG-SYNC-SEARCH-01'

# Run all FR smoke tests
npm run test:fr -- --tags '@smoke'

# Test SR (Social Registry) - after configuring SPDCI_REGISTRY_TYPE=sr
npm run test:social

# Test IBR (Beneficiary Registry) - after configuring SPDCI_REGISTRY_TYPE=ibr
npm run test:ibr
```

**Note:** Each registry type must be tested separately. Change `SPDCI_REGISTRY_TYPE` and restart the backend between test suites.

#### Docker-based Testing

If using the OpenIMIS Docker setup with the SPDCI compliance container:

```bash
# Get fresh token
TOKEN=$(docker exec openimis-dist_dkr-backend-1 python -c "
import requests, json
resp = requests.post('http://localhost:8000/api/api_dci/login/',
                      json={'username': 'Admin', 'password': 'admin123'})
print(json.loads(resp.text)['token'])
")

# Run FR compliance tests
docker exec -e DCI_AUTH_TOKEN="$TOKEN" \
  openimis-dist_dkr-spdci-compliance-1 \
  npm run test:fr -- --tags '@req=FR-CORE-RG-SYNC-SEARCH-01'
```

**Expected Output:**
```
1 scenario (1 passed)
7 steps (7 passed)
0m00.289s
```

### Contributing

1. Fork the repository
2. Create a feature branch
3. Make your changes
4. Run compliance tests to ensure SPDCI standard conformity
5. Submit a pull request

## License

GNU Affero General Public License v3.0

## Links

- [OpenIMIS Website](https://openimis.org/)
- [DCI Specification](https://api.spdci.org/)
- [OpenIMIS GitHub](https://github.com/openimis)