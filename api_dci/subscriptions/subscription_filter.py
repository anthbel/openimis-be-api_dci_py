"""
DCI Subscription Filter

Filters active subscriptions based on event type and filter criteria.
"""
import logging
from typing import List

from ..models import DCISubscription
from ..utils.log_safety import exception_trace

logger = logging.getLogger(__name__)


class DCISubscriptionFilter:
    """
    Filters subscriptions based on event type and filter criteria.

    SPDCI FR subscriptions can specify:
    - event_type: REGISTER, UPDATE, DEREGISTER, or ALL
    - filter_criteria: Optional record type and identifier (``_matches_filter_criteria``)
    """

    def __init__(self, event_type: str, resource_type: str = 'Person'):
        """
        Args:
            event_type: Event type (REGISTER, UPDATE, DEREGISTER)
            resource_type: Resource type being modified (Person, Farmer, Member)
        """
        self.event_type = event_type
        self.resource_type = resource_type

    def get_filtered_subscriptions(self, resource_data: dict = None) -> List[DCISubscription]:
        """
        Get all active subscriptions matching this event.

        Args:
            resource_data: Optional dict of the resource data for filter matching

        Returns:
            List of matching active subscriptions
        """
        # Get all active, non-expired subscriptions
        base_queryset = DCISubscription.objects.filter(
            is_deleted=False,
            status=DCISubscription.SubscriptionStatus.ACTIVE
        )

        # Filter by event type
        # Subscriptions with event_type=ALL should receive all events
        matching_subscriptions = base_queryset.filter(
            event_type__in=[self.event_type, DCISubscription.EventType.ALL]
        )

        # Filter out expired subscriptions
        from core.datetimes import ad_datetime
        now = ad_datetime.AdDatetime.now()
        valid_subscriptions = [
            sub for sub in matching_subscriptions
            if not sub.expiring or sub.expiring > now
        ]

        # Apply filter criteria if resource_data provided
        if resource_data:
            filtered = []
            for subscription in valid_subscriptions:
                if self._matches_filter_criteria(subscription, resource_data):
                    filtered.append(subscription)
            return filtered

        logger.info(
            f"Found {len(valid_subscriptions)} active subscriptions "
            f"for event_type={self.event_type}"
        )

        return valid_subscriptions

    def matches(self, subscription: DCISubscription, resource_data: dict) -> bool:
        """Whether ``resource_data`` matches the filter criteria of ``subscription``."""
        return self._matches_filter_criteria(subscription, resource_data)

    def _matches_filter_criteria(
        self,
        subscription: DCISubscription,
        resource_data: dict
    ) -> bool:
        """
        Whether ``resource_data`` matches the filter of ``subscription``; without a filter, everything does.

        A filter holds ``reg_record_type``, the record type it is for (any when absent), and ``idtype-value``, the
        identifier the record must hold. One with any other key (``expression`` and ``predicate`` included), or that
        cannot be read, matches nothing.
        """
        criteria = subscription.filter_criteria
        if not criteria:
            return True

        try:
            if criteria.get('reg_record_type', self.resource_type) != self.resource_type:
                return False
            if set(criteria) - {'reg_record_type', 'idtype-value'}:
                logger.warning(
                    f"Subscription {subscription.subscription_code} has a filter that is not supported: "
                    f"it matches nothing"
                )
                return False
            return 'idtype-value' not in criteria or self._match_idtype_value(criteria['idtype-value'], resource_data)

        except Exception as e:
            logger.error(
                f"Error matching filter for subscription {subscription.subscription_code}: "
                f"{exception_trace(e)}"
            )
            return False

    def _match_idtype_value(self, filter_spec: dict, resource_data: dict) -> bool:
        """Whether the record holds the identifier of ``filter_spec``, for instance
        ``{"id_type": "openimis_id", "id_value": "<uuid>"}``; a filter without a type or a value matches nothing."""
        id_type = filter_spec.get('id_type')
        id_value = filter_spec.get('id_value')
        return bool(id_type and id_value) and any(
            identifier.get('type') == id_type and identifier.get('value') == id_value
            for identifier in resource_data.get('identifier', [])
        )
