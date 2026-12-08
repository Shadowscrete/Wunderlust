"""Live flight status from AviationStack (https://aviationstack.com/documentation).

The free plan allows ~100 requests a month, serves only plain HTTP and only returns
recent/live flights (no future schedules), so results are cached and lookups are only
made for flights departing within a day of today.
"""
import json
import logging
from datetime import timedelta, timezone as dt_timezone
from http.client import HTTPException
from urllib.parse import urlencode
from urllib.request import urlopen

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

logger = logging.getLogger(__name__)

CACHE_SECONDS = 30 * 60
# Misses expire sooner: the free plan only lists a flight once it's close to departure.
MISS_CACHE_SECONDS = 10 * 60
DEFAULT_MONTHLY_LIMIT = 90  # leave headroom under the free plan's 100 requests
TIMEOUT_SECONDS = 8
LIVE_WINDOW = timedelta(days=1)

STATUS_LABELS = {
    'scheduled': 'Scheduled',
    'active': 'Active — phase unconfirmed',
    'departing': 'Departing',
    'boarding': 'Boarding',
    'taxiing': 'Taxiing',
    'airborne': 'In the air',
    'unknown': 'Status unavailable',
    'landed': 'Landed',
    'cancelled': 'Cancelled',
    'incident': 'Incident',
    'diverted': 'Diverted',
}


class FlightStatusError(Exception):
    """A lookup failed; the message is safe to show to travelers."""


def is_trackable(flight, today=None):
    today = today or timezone.localdate()
    return abs(flight.flight_date - today) <= LIVE_WINDOW


def _endpoint_side(side):
    side = side or {}
    return {
        'airport': side.get('airport') or '',
        'iata': side.get('iata') or '',
        'terminal': side.get('terminal') or '',
        'gate': side.get('gate') or '',
        'scheduled': side.get('scheduled') or '',
        'estimated': side.get('estimated') or '',
        'actual': side.get('actual') or '',
        'delay': side.get('delay'),
    }


def _summarise(record):
    status = (record.get('flight_status') or 'unknown').strip().lower()
    departure = record.get('departure') or {}
    arrival = record.get('arrival') or {}
    live = record.get('live') or {}
    if status in ('active', 'scheduled', 'unknown'):
        if arrival.get('actual') or arrival.get('actual_runway'):
            status = 'landed'
        elif live.get('is_ground') is False:
            status = 'airborne'
        elif live.get('is_ground') is True and 0 < (live.get('speed_horizontal') or 0) <= 40:
            status = 'taxiing'
        elif departure.get('actual_runway') and live.get('is_ground') is not True:
            status = 'airborne'
        elif departure.get('actual'):
            status = 'departing'
    return {
        'status': status,
        'checked_at': timezone.now().isoformat(),
        'status_label': STATUS_LABELS.get(status, status.title()),
        'departure': _endpoint_side(record.get('departure')),
        'arrival': _endpoint_side(record.get('arrival')),
        'airline': (record.get('airline') or {}).get('name') or '',
    }


class FlightLookupLimited(FlightStatusError):
    pass


def cache_key_for(flight):
    return f'flight-status:v3:{flight.flight_number}:{flight.flight_date.isoformat()}'


def _normalise_code(code):
    return (code or '').replace(' ', '').upper()


def _pick_record(records, flight):
    """Pick the operating flight among same-day results, which also include codeshares."""
    wanted = flight.flight_date.isoformat()
    same_day = [r for r in records if r.get('flight_date') == wanted]
    number = _normalise_code(flight.flight_number)
    exact = next((r for r in same_day if _normalise_code((r.get('flight') or {}).get('iata')) == number), None)
    if exact:
        return exact
    operating = next((r for r in same_day if not (r.get('flight') or {}).get('codeshared')), None)
    return operating or (same_day[0] if same_day else None)


def get_flight_status(flight, *, rate_limit=None):
    """Return a status dict for a trips.Flight, or None if no matching flight was found."""
    api_key = getattr(settings, 'FLIGHT_API_KEY', '')
    if not api_key:
        raise FlightStatusError('Live flight status is not configured.')

    cache_key = cache_key_for(flight)
    cached = cache.get(cache_key)
    if cached is not None:
        return cached or None  # {} caches "not found"

    if rate_limit and rate_limit():
        raise FlightLookupLimited('You have used your 20 live flight checks for today. Try again tomorrow.')

    month_key = f'flight-status-usage:{timezone.now().astimezone(dt_timezone.utc):%Y-%m}'
    limit = int(getattr(settings, 'FLIGHT_API_MONTHLY_LIMIT', DEFAULT_MONTHLY_LIMIT))
    cache.add(month_key, 0, 32 * 24 * 3600)
    if cache.incr(month_key) > limit:
        raise FlightStatusError('Live status checks for this month have been used up.')

    base_url = getattr(settings, 'FLIGHT_API_BASE_URL', 'http://api.aviationstack.com/v1')
    query = urlencode({'access_key': api_key, 'flight_iata': flight.flight_number})
    try:
        with urlopen(f'{base_url}/flights?{query}', timeout=TIMEOUT_SECONDS) as response:
            payload = json.load(response)
    except (OSError, HTTPException, ValueError) as exc:
        logger.warning('AviationStack request failed for %s: %s', flight, exc)
        raise FlightStatusError('Could not reach the flight status service. Try again shortly.')

    if 'error' in payload:
        error = payload['error'] or {}
        logger.warning('AviationStack error for %s: %s %s', flight, error.get('code'), error.get('message'))
        if error.get('code') in ('usage_limit_reached', 'rate_limit_reached'):
            raise FlightStatusError('The flight status limit has been reached for now.')
        raise FlightStatusError('The flight status service returned an error.')

    match = _pick_record(payload.get('data') or [], flight)
    result = _summarise(match) if match else {}
    cache.set(cache_key, result, CACHE_SECONDS if result else MISS_CACHE_SECONDS)
    return result or None
