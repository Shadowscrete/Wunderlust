import csv

from django.contrib import messages
from django.http import Http404, HttpResponse
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from accounts.models import User

from .decorators import role_required
from .balances import trip_balances
from .expense_forms import ExpenseForm, SettlementForm
from .models import Trip, trip_travelers
from .views import _accessible_trips, _notify_group


def _expense_redirect(trip):
    return redirect(f"{reverse('trip_detail', args=[trip.pk])}?tab=expenses#panel-expenses")


def _ledger_trip(request, trip_id, *, lock=None):
    trips = _accessible_trips(request.user).values('pk')
    queryset = Trip.objects.filter(pk__in=trips)
    if lock is None:
        lock = request.method == 'POST'
    if lock:
        queryset = queryset.select_for_update()
    return get_object_or_404(queryset, pk=trip_id)


def _editable_expense(trip, user, expense_id):
    allowed = trip.expenses.all()
    if trip.owner_id != user.pk:
        allowed = allowed.filter(Q(paid_by=user) | Q(created_by=user))
    return get_object_or_404(allowed, pk=expense_id)


@role_required(User.Role.TRAVELER)
def expense_save(request, trip_id, expense_id=None):
    trip = _ledger_trip(request, trip_id, lock=False)
    expense = None
    if expense_id is not None:
        expense = _editable_expense(trip, request.user, expense_id)
    form = ExpenseForm(trip, request.POST if request.method == 'POST' else None, viewer=request.user, instance=expense)
    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            locked_trip = _ledger_trip(request, trip_id, lock=True)
            if expense_id is not None:
                current = _editable_expense(locked_trip, request.user, expense_id)
                form.instance.created_by_id = current.created_by_id
            if locked_trip.currency == trip.currency:
                form.trip = locked_trip
                expense = form.save_for(request.user)
                verb = 'edited' if expense_id else 'added'
                _notify_group(locked_trip, 'Trip expenses updated', f'{request.user.username} {verb} the expense {expense.title}.', request.user.pk)
                return _expense_redirect(locked_trip)
        form.add_error('currency', 'The trip currency changed. Review the expense and try again.')
    return render(request, 'dashboard/expense_form.html', {'trip': trip, 'form': form, 'expense': expense})


@role_required(User.Role.TRAVELER)
@require_POST
@transaction.atomic
def expense_delete(request, trip_id, expense_id):
    trip = _ledger_trip(request, trip_id)
    expense = _editable_expense(trip, request.user, expense_id)
    expense.delete()
    _notify_group(trip, 'Trip expenses updated', f'{request.user.username} deleted the expense {expense.title}.', request.user.pk)
    return _expense_redirect(trip)


@role_required(User.Role.TRAVELER)
@require_POST
@transaction.atomic
def settlement_add(request, trip_id):
    trip = _ledger_trip(request, trip_id)
    form = SettlementForm(request.POST)
    if not form.is_valid():
        for errors in form.errors.values():
            for error in errors:
                messages.error(request, error)
        return _expense_redirect(trip)
    data = form.cleaned_data
    sender, recipient = data['from_user'], data['to_user']
    if request.user.pk not in (trip.owner_id, sender, recipient):
        raise Http404
    balances = trip_balances([trip.pk])[trip.pk]
    people = set(balances)
    people.update(user.pk for user, _ in trip_travelers(trip))
    if not {sender, recipient} <= people:
        raise Http404
    if data['amount'] > min(-balances[sender], balances[recipient]):
        messages.error(request, 'The outstanding balance changed. Review the current amounts before recording a payment.')
        return _expense_redirect(trip)
    trip.settlements.create(from_user_id=sender, to_user_id=recipient, amount=data['amount'], created_by=request.user)
    _notify_group(trip, 'Trip expenses updated', f'{request.user.username} recorded a settlement.', request.user.pk)
    return _expense_redirect(trip)


@role_required(User.Role.TRAVELER)
@require_POST
@transaction.atomic
def settlement_delete(request, trip_id, settlement_id):
    trip = _ledger_trip(request, trip_id)
    settlements = trip.settlements.all()
    if request.user.pk != trip.owner_id:
        settlements = settlements.filter(Q(from_user=request.user) | Q(to_user=request.user))
    settlement = get_object_or_404(settlements, pk=settlement_id)
    settlement.delete()
    _notify_group(trip, 'Trip expenses updated', f'{request.user.username} removed a settlement.', request.user.pk)
    return _expense_redirect(trip)


def _csv_text(value):
    if value[:1] in ('\t', '\r', '\n') or value.lstrip()[:1] in ('=', '+', '-', '@'):
        return "'" + value
    return value


@role_required(User.Role.TRAVELER)
def expense_csv(request, trip_id):
    trip = _ledger_trip(request, trip_id)
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="trip-{trip.pk}-expenses.csv"'
    response['Cache-Control'] = 'private, no-store'
    writer = csv.writer(response)
    writer.writerow(['Date', 'Title', 'Paid by', 'Amount', 'Currency', 'Rate', 'Total in trip currency', 'Trip currency', 'Notes'])
    for expense in trip.expenses.select_related('paid_by').iterator():
        writer.writerow([
            expense.spent_on.isoformat(), _csv_text(expense.title),
            _csv_text(expense.paid_by.username if expense.paid_by else 'Deleted traveler'),
            expense.amount, expense.currency, expense.rate_to_trip, expense.amount_in_trip_currency,
            trip.currency, _csv_text(expense.notes),
        ])
    return response
