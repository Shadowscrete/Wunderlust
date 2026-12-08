from datetime import datetime, timezone as dt_timezone
from functools import wraps
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core.exceptions import PermissionDenied

_synced_on = None


def role_required(*roles):
    """Require login and one of the given account roles for a dashboard view."""
    def decorator(view_func):
        @login_required
        @wraps(view_func)
        def wrapped(request, *args, **kwargs):
            global _synced_on
            utc_date = datetime.now(dt_timezone.utc).date()
            if _synced_on != utc_date:
                should_sync = cache.add(f'trip-status-sync-{utc_date}', True, 86400)
                _synced_on = utc_date
                if should_sync:
                    from .models import sync_trip_statuses
                    sync_trip_statuses()
            if request.user.role not in roles:
                if request.user.role == request.user.Role.ADMINISTRATOR and request.user.Role.TRAVELER in roles:
                    from django.shortcuts import redirect
                    return redirect('admin_dashboard')
                raise PermissionDenied
            return view_func(request, *args, **kwargs)
        return wrapped
    return decorator
