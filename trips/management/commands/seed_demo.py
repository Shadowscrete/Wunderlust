"""Demo accounts and sample trips for graders and reviewers.

Safe to run more than once: existing accounts keep their passwords and existing demo trips are skipped.

    python manage.py seed_demo
"""
from datetime import time, timedelta

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from trips.expense_forms import ExpenseForm
from trips.models import (
    Activity, Checklist, ChecklistCheck, Flight, GroupMember, GroupTrip, Notification, TravelInfo, Trip, TripPlace,
    refresh_ready_status, trip_travelers,
)
from trips.views import _build_itinerary

User = get_user_model()

# Test accounts only. These credentials are published in README.md on purpose.
ADMIN = {'username': 'admindemo', 'email': 'admin.demo@example.com', 'password': 'AdminDemo2026!'}
BUDDY = {'username': 'travelbuddy', 'email': 'buddy.demo@example.com', 'password': 'BuddyDemo2026!'}
TRAVELER_USERNAME = 'test123'  # existing traveler test account (password unchanged)

DOCUMENTS = ('Passport', 'Visa', 'Identification', 'Flight Documents')
ESSENTIALS = ('Prescription medication', 'Travel adapter', 'Weather-appropriate clothing', 'Toiletries',
              'Reusable water bottle')


class Command(BaseCommand):
    help = 'Create demo test accounts and sample trips (idempotent).'

    @transaction.atomic
    def handle(self, *args, **options):
        admin = self._account(ADMIN, User.Role.ADMINISTRATOR)
        buddy = self._account(BUDDY, User.Role.TRAVELER)
        traveler = User.objects.filter(username=TRAVELER_USERNAME).first()
        if traveler is None:
            self.stderr.write(f'Traveler account "{TRAVELER_USERNAME}" not found; skipping sample trips.')
            return
        today = timezone.localdate()

        kyoto = self._trip(traveler, 'Kyoto', 'Japan', 'JPY', today + timedelta(days=21), 5,
                           ['Fushimi Inari Taisha', 'Arashiyama Bamboo Grove', 'Kinkaku-ji', 'Nishiki Market'])
        if kyoto:
            group = GroupTrip.objects.create(trip=kyoto, created_by=traveler)
            GroupMember.objects.create(group_trip=group, user=traveler, membership=GroupMember.Membership.ORGANIZER)
            GroupMember.objects.create(group_trip=group, user=buddy)
            Flight.objects.create(trip=kyoto, carrier_code='PR', number='412', flight_date=kyoto.start_date,
                                  leg=Flight.Leg.OUTBOUND, airline_name='Philippine Airlines', added_by=traveler)
            TravelInfo.objects.create(trip=kyoto, category=TravelInfo.Category.OTHER, title='Ryokan check-in',
                                      details='Check-in from 3:00 PM. Take the Nara Line to Inari Station; 6-minute walk.')
            first_day = kyoto.itinerary_days.order_by('date').first()
            Activity.objects.create(day=first_day, title='Welcome dinner in Pontocho', start_time=time(19, 0),
                                    location='Pontocho Alley')
            for title in ('Passport', 'Identification', 'Travel adapter'):
                ChecklistCheck.objects.create(item=kyoto.checklist_items.get(title=title), user=traveler)
            ChecklistCheck.objects.create(item=kyoto.checklist_items.get(title='Passport'), user=buddy)
            self._expense(kyoto, traveler, 'Accommodation', '84000', kyoto.start_date)
            self._expense(kyoto, buddy, 'Meals', '12600', kyoto.start_date)
            self._expense(kyoto, traveler, 'Local transport', '3200', kyoto.start_date + timedelta(days=1))
            Notification.objects.create(user=buddy, trip=kyoto, title='You joined a trip',
                                        message=f'You joined {traveler.username}’s trip to Kyoto.')
            refresh_ready_status(kyoto)

        lisbon = self._trip(traveler, 'Lisbon', 'Portugal', 'EUR', today + timedelta(days=60), 4,
                            ['Belém Tower', 'Alfama', 'LX Factory'])
        if lisbon:
            self._expense(lisbon, traveler, 'Accommodation', '420', lisbon.start_date)
            Checklist.objects.create(trip=lisbon, title='Tram 28 day pass', is_custom=True, quantity=2)

        self.stdout.write(self.style.SUCCESS(
            f'Demo data ready. Admin: {admin.username}. Travelers: {traveler.username}, {buddy.username}.'
        ))

    def _account(self, spec, role):
        user = User.objects.filter(username=spec['username']).first()
        if user:
            self.stdout.write(f'Account {user.username} already exists; left unchanged.')
            return user
        user = User.objects.create_user(spec['username'], spec['email'], spec['password'], role=role)
        self.stdout.write(f'Created {role.label.lower()} account {user.username}.')
        return user

    def _trip(self, owner, destination, country, currency, start, days, places):
        """Mirror trip_create: places, default checklist, suggested itinerary and a notification."""
        if Trip.objects.filter(owner=owner, destination=destination, country=country, start_date__gte=start - timedelta(days=365)).exists():
            self.stdout.write(f'{destination} demo trip already exists; skipped.')
            return None
        trip = Trip.objects.create(owner=owner, destination=destination, country=country, currency=currency,
                                   start_date=start, end_date=start + timedelta(days=days - 1))
        TripPlace.objects.bulk_create([TripPlace(trip=trip, name=name, visit_order=i) for i, name in enumerate(places, 1)])
        Checklist.objects.bulk_create(
            [Checklist(trip=trip, title=name, is_document=True, is_mandatory=True) for name in DOCUMENTS]
            + [Checklist(trip=trip, title=name) for name in ESSENTIALS]
        )
        _build_itinerary(trip, places)
        Notification.objects.create(user=owner, trip=trip, title='Trip created',
                                    message=f'{destination} is in your travel space. Start with your documents and itinerary.')
        self.stdout.write(f'Created {destination} demo trip.')
        return trip

    def _expense(self, trip, payer, payment_type, amount, spent_on):
        """Save through ExpenseForm so splits and rates follow the app's own rules (same currency: no API call)."""
        form = ExpenseForm(trip, {
            'payment_type': payment_type, 'paid_by': payer.pk, 'amount': amount, 'currency': trip.currency,
            'spent_on': spent_on.isoformat(), 'split': 'equal',
            'travelers': [user.pk for user, _ in trip_travelers(trip)],
        }, viewer=payer)
        if not form.is_valid():
            raise ValueError(f'Demo expense invalid: {form.errors.as_json()}')
        form.save_for(payer)
