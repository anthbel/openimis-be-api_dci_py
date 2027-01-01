"""
DCI Signal Handlers

Binds the service signals of a saved person to SPDCI subscription notifications.
"""
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import core
from core.service_signals import ServiceSignalBindType
from core.signals import bind_service_signal
from django.db import connection, transaction
from openIMIS.openimisapps import openimis_apps

from .models import DCINotificationLog
from .subscriptions import DCINotificationManager, DCISubscriptionFilter
from .subscriptions.notification_client import TIMEOUT_REASON
from .configurations import DCIConfig
from .utils.log_safety import exception_trace

logger = logging.getLogger(__name__)
imis_modules = openimis_apps()

# How long an address is sent no person notification after a notification to it timed out.
NO_ANSWER_PAUSE = timedelta(minutes=5)

# The process's one notify thread, used without async mutations: persons are notified one at a time, in the order
# saved. Its queue is in memory: what is still queued when the process is killed is not sent.
_sender = ThreadPoolExecutor(max_workers=1, thread_name_prefix="api_dci_notify")


def on_person_created(**kwargs):
    """After a service creates a person, or restores a deleted one (REGISTER)."""
    _notify_after_commit('REGISTER', **kwargs)


def on_person_updated(**kwargs):
    """After a service updates a person (UPDATE)."""
    _notify_after_commit('UPDATE', **kwargs)


def on_person_deleted(**kwargs):
    """After a service deletes a person (DEREGISTER)."""
    _notify_after_commit('DEREGISTER', **kwargs)


# The service signals bound, each with its handler. The handlers are module functions: a signal connects the same
# function once, so binding twice notifies once.
PERSON_SIGNALS = {
    'individual_service.create': on_person_created,
    'individual_service.update': on_person_updated,
    'individual_service.delete': on_person_deleted,
    'individual_service.undo_delete': on_person_created,
}


def bind_service_signals():
    """Binds ``PERSON_SIGNALS`` when the individual module is installed and DCI_SUBSCRIBE_INDIVIDUAL_SIGNAL is on."""
    if "individual" not in imis_modules:
        logger.info("Individual module not available, skipping DCI signal binding")
        return

    if not DCIConfig.get_subscribe_individual_signal():
        logger.info("DCI Individual subscription signals disabled via config")
        return

    for signal_name, handler in PERSON_SIGNALS.items():
        bind_service_signal(signal_name, handler, bind_type=ServiceSignalBindType.AFTER)

    logger.info("DCI subscription signals bound successfully")


def _notify_after_commit(event_type, result=None, data=None, **kwargs):
    """Notifies ``event_type`` on the person a service call saved once the transaction commits, outside the saving
    request: in a Celery task when core's async mutations are on, otherwise on the notify thread. Nothing for a call
    that failed or a transaction rolled back. A notification that cannot be queued is logged."""
    from .tasks import notify_person

    person_id = _saved_person_id(result, data)
    if person_id is None:
        return
    if core.async_mutations:
        transaction.on_commit(lambda: notify_person.delay(event_type, person_id), robust=True)
    else:
        transaction.on_commit(lambda: _sender.submit(_notify_on_thread, event_type, person_id), robust=True)


def _saved_person_id(result, data):
    """The id, as text, of the person a successful service call saved: the one its result gives, else the one its
    ``obj_data`` names (a deletion's result gives none). None for a failed call."""
    if not isinstance(result, dict) or not result.get("success"):
        return None
    args, named = data or ((), {})
    obj_data = args[0] if args else named.get("obj_data")
    person_id = (result.get("data") or {}).get("id") or (obj_data or {}).get("id")
    return str(person_id) if person_id else None


def _notify_on_thread(event_type, person_id):
    """Notifies the event, then closes the thread's database connection."""
    try:
        notify_person_event(event_type, person_id)
    finally:
        connection.close()


def notify_person_event(event_type, person_id):
    """Sends ``event_type`` on person ``person_id`` to each active subscription of the event whose filter the person
    matches, each with the record ``subscriber_person_record`` gives it; a subscription it gives none is sent
    nothing. A failure on one subscription sends it nothing. One whose address timed out within ``NO_ANSWER_PAUSE``
    is left out before its account's rights are read, with a warning that names the person's id."""
    from individual.models import Individual

    from .converters.person_converter import PersonConverter

    include_deleted = event_type == 'DEREGISTER'
    subscription_filter = DCISubscriptionFilter(event_type=event_type, resource_type='Person')
    notification_manager = None
    notified = 0
    try:
        subscriptions = subscription_filter.get_filtered_subscriptions(
            {'identifier': PersonConverter.identifiers(Individual(id=person_id))})
    except Exception as e:
        logger.error(f"Error processing Individual {event_type} notification: {exception_trace(e)}")
        return
    for subscription in subscriptions:
        try:
            if _timed_out(subscription.sender_uri):
                logger.warning(
                    f"{event_type} of Individual {person_id} not notified to subscription "
                    f"{subscription.subscription_code}: the last notification to its address timed out"
                )
                continue
            record = subscriber_person_record(subscription, person_id, include_deleted=include_deleted)
            if record is None:
                continue
            notification_manager = notification_manager or DCINotificationManager()
            notification_manager.notify_subscribers(
                event_type=event_type,
                resource_type='Person',
                resource_record=record,
                subscriptions=[subscription],
                resource_id=str(person_id),
            )
            notified += 1
        except Exception as e:
            logger.error(
                f"Error processing Individual {event_type} notification for subscription "
                f"{subscription.subscription_code}: {exception_trace(e)}"
            )
    logger.info(f"{notified} subscriptions given the {event_type} record of Individual {person_id}")


def _timed_out(sender_uri):
    """Whether the last notification to ``sender_uri`` within ``NO_ANSWER_PAUSE``, of any subscription, timed out. No
    other failure counts: an error status, a refused or a closed connection is not silence."""
    last_error = DCINotificationLog.objects.filter(
        subscription__sender_uri=sender_uri, notification_time__gte=datetime.now() - NO_ANSWER_PAUSE,
    ).order_by("-notification_time").values_list("error", flat=True).first()
    return (last_error or "").startswith(TIMEOUT_REASON)


def subscriber_person_record(subscription, person_id, include_deleted=False):
    """The SPDCI Person record of person ``person_id`` for ``subscription``, built by ``PersonConverter`` as the
    Person search and detail endpoints build it, for the account that created the subscription. None unless that
    account is active, holds the DCI person query right and has the person among its ``visible_persons`` (deleted
    persons included with ``include_deleted``). The fields are masked unless the account holds the masked-data
    right. The person is read afresh for each call."""
    from .converters.person_converter import PersonConverter
    from .masking import mask_person
    from .permissions import holds_person_query_right
    from .person_search import visible_persons

    account = subscription.user_created
    if account is None or account.is_active is not True or not holds_person_query_right(account):
        return None
    person = visible_persons(account, include_deleted=include_deleted).filter(id=person_id).first()
    if person is None:
        return None
    return PersonConverter.individual_to_dci_person(mask_person(account, person))
