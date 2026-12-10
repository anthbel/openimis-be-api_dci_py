"""
DCI Signal Handlers

Binds Individual model events to SPDCI subscription notifications.
"""
import logging

from core.service_signals import ServiceSignalBindType
from core.signals import bind_service_signal
from openIMIS.openimisapps import openimis_apps

from .subscriptions import DCINotificationManager, DCISubscriptionFilter
from .configurations import DCIConfig
from .utils.log_safety import exception_trace

logger = logging.getLogger(__name__)
imis_modules = openimis_apps()


def bind_service_signals():
    """
    Bind service signals for Individual model events.

    Listens to individual_service create/update signals and notifies subscribers.
    """
    if "individual" not in imis_modules:
        logger.info("Individual module not available, skipping DCI signal binding")
        return

    if not DCIConfig.get_subscribe_individual_signal():
        logger.info("DCI Individual subscription signals disabled via config")
        return

    logger.info("Binding DCI subscription signals for Individual module")

    def on_individual_update(**kwargs):
        """Handle Individual create or update event (UPDATE)"""
        notify_person_event('UPDATE', kwargs.get("result", None))

    def on_individual_delete(**kwargs):
        """Handle Individual deletion event (DEREGISTER)"""
        notify_person_event('DEREGISTER', kwargs.get("result", None))

    # Bind signals
    # Note: Individual service uses 'create_or_update' for both create and update
    # We'll treat first save as REGISTER and subsequent as UPDATE
    bind_service_signal(
        'individual_service.create_or_update',
        on_individual_update,  # Handles both create and update
        bind_type=ServiceSignalBindType.AFTER
    )

    bind_service_signal(
        'individual_service.delete',
        on_individual_delete,
        bind_type=ServiceSignalBindType.AFTER
    )

    logger.info("DCI subscription signals bound successfully")


def notify_person_event(event_type, individual):
    """Sends ``event_type`` on ``individual`` to each active subscription of the event, each with the record
    ``subscriber_person_record`` gives it; a subscription it gives none is sent nothing. A subscription's filter
    criteria are matched against that record. A failure on one subscription sends it nothing."""
    person_id = getattr(individual, "id", None)
    if person_id is None:
        logger.warning("Individual result has no ID, skipping notification")
        return
    include_deleted = event_type == 'DEREGISTER'
    subscription_filter = DCISubscriptionFilter(event_type=event_type, resource_type='Person')
    notification_manager = None
    notified = 0
    try:
        subscriptions = subscription_filter.get_filtered_subscriptions()
    except Exception as e:
        logger.error(f"Error processing Individual {event_type} notification: {exception_trace(e)}")
        return
    for subscription in subscriptions:
        try:
            record = subscriber_person_record(subscription, person_id, include_deleted=include_deleted)
            if record is None or not subscription_filter.matches(subscription, record):
                continue
            notification_manager = notification_manager or DCINotificationManager()
            notification_manager.notify_subscribers(
                event_type=event_type,
                resource_type='Person',
                resource_record=record,
                subscriptions=[subscription],
            )
            notified += 1
        except Exception as e:
            logger.error(
                f"Error processing Individual {event_type} notification for subscription "
                f"{subscription.subscription_code}: {exception_trace(e)}"
            )
    logger.info(f"{notified} subscriptions given the {event_type} record of Individual {person_id}")


def subscriber_person_record(subscription, person_id, include_deleted=False):
    """The record of person ``person_id`` for ``subscription``, as the account that created the subscription
    reads it through the DCI API: None unless that account is active, holds the DCI person query right and has
    the person among its ``visible_persons`` (deleted persons included with ``include_deleted``). The fields
    are masked unless the account holds the masked-data right. The person is read afresh for each call."""
    from .masking import mask_person
    from .permissions import holds_person_query_right
    from .person_search import visible_persons

    account = subscription.user_created
    if account is None or account.is_active is not True or not holds_person_query_right(account):
        return None
    person = visible_persons(account, include_deleted=include_deleted).filter(id=person_id).first()
    if person is None:
        return None
    return _individual_to_dict(mask_person(account, person))


def _individual_to_dict(individual) -> dict:
    """
    Convert Individual model to SPDCI Person/Farmer record dict.

    Args:
        individual: Individual model instance

    Returns:
        Dict representation for SPDCI notify
    """
    try:
        # Basic fields
        record = {
            'id': str(individual.id),
            'first_name': individual.first_name,
            'last_name': individual.last_name,
            # A masked dob holds the string mask.
            'dob': individual.dob.isoformat() if hasattr(individual.dob, 'isoformat') else individual.dob,
        }

        # Add JSON extension data if available
        if hasattr(individual, 'json_ext') and individual.json_ext:
            record['json_ext'] = individual.json_ext

        # Add identifiers if available
        # Note: This depends on Individual model structure
        # Adjust based on actual model fields

        return record

    except Exception as e:
        logger.error(f"Error converting Individual to dict: {exception_trace(e)}")
        return {
            'id': str(getattr(individual, 'id', 'unknown')),
            'error': 'Failed to serialize Individual'
        }
