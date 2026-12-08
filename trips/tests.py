from datetime import datetime, timedelta, timezone as dt_timezone
from http.client import IncompleteRead
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Report
from .models import Notification, Trip

User = get_user_model()


class AdminPanelTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_user('boss', 'boss@example.com', 'Fjord!52Maple', role=User.Role.ADMINISTRATOR)
        self.alice = User.objects.create_user('alice', 'alice@example.com', 'Fjord!52Maple')
        self.bob = User.objects.create_user('bob', 'bob@example.com', 'Fjord!52Maple')
        today = timezone.localdate()
        self.trip = Trip.objects.create(owner=self.alice, destination='Lisbon', country='Portugal',
                                        start_date=today + timedelta(days=10), end_date=today + timedelta(days=14))

    def login(self, user):
        self.client.force_login(user)

    def test_every_admin_page_renders(self):
        self.login(self.admin)
        Report.objects.create(reporter=self.bob, reported_user=self.alice, reason=Report.Reason.SPAM)
        for name, args in [('admin_dashboard', []), ('admin_users', []), ('admin_user_detail', [self.alice.pk]),
                           ('admin_trips', []), ('admin_trip_detail', [self.trip.pk]), ('admin_reports', []),
                           ('admin_travel_info', []), ('admin_notices', []), ('admin_inbox', []),
                           ('account_settings', []), ('public_profile', ['alice'])]:
            response = self.client.get(reverse(name, args=args))
            self.assertEqual(response.status_code, 200, name)

    def test_travelers_are_blocked_from_admin_pages(self):
        self.login(self.alice)
        for name in ('admin_users', 'admin_reports', 'admin_notices'):
            self.assertEqual(self.client.get(reverse(name)).status_code, 403)
        self.assertEqual(self.client.post(reverse('admin_user_action', args=[self.bob.pk]), {'action': 'deactivate'}).status_code, 403)
        self.bob.refresh_from_db()
        self.assertTrue(self.bob.is_active)

    def test_admin_has_no_profile_and_trimmed_settings(self):
        self.login(self.admin)
        self.assertRedirects(self.client.get(reverse('profile')), reverse('admin_dashboard'))
        page = self.client.get(reverse('account_settings')).content.decode()
        self.assertIn('Appearance', page)
        self.assertIn('Change password', page)
        self.assertNotIn('Delete account', page)
        self.assertNotIn('id="notifications"', page)
        self.client.post(reverse('account_settings'), {'action': 'delete'})
        self.assertTrue(User.objects.filter(pk=self.admin.pk).exists())

    def test_account_deletion_transfers_shared_trip(self):
        from .models import GroupTrip

        group = GroupTrip.objects.create(trip=self.trip, created_by=self.alice)
        member = group.members.create(user=self.bob)
        self.login(self.alice)
        self.assertContains(self.client.get(reverse('account_settings')), 'bob will organize Lisbon')
        self.client.post(reverse('account_settings'), {'action': 'delete', 'password': 'Fjord!52Maple'})
        for obj in (self.trip, group, member):
            obj.refresh_from_db()
        self.assertEqual((self.trip.owner, group.created_by, member.membership), (self.bob, self.bob, 'ORGANIZER'))
        self.assertTrue(Notification.objects.filter(user=self.bob, message__contains='bob is now the organizer').exists())

    def test_edit_profile_and_verify_changed_email(self):
        from accounts.forms import AboutMeForm
        from accounts.models import Profile

        profile, _ = Profile.objects.get_or_create(user=self.alice)
        self.alice.first_name = 'Alice'
        self.alice.save()
        data = {'email': 'new@example.com', 'username': 'changed', 'first_name': ''}
        form = AboutMeForm(data, user=self.alice, profile=profile)
        self.assertIn('current_password', form.errors)
        form = AboutMeForm(dict(data, current_password='Fjord!52Maple'), user=self.alice, profile=profile)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.alice.refresh_from_db()
        self.assertEqual((self.alice.username, self.alice.email, self.alice.first_name), ('alice', data['email'], ''))

    def test_edit_suggested_activity_as_member(self):
        from .models import GroupTrip

        GroupTrip.objects.create(trip=self.trip, created_by=self.alice).members.create(user=self.bob)
        day = self.trip.itinerary_days.create(date=self.trip.start_date)
        activity = day.activities.create(title='Walk', is_recommended=True)
        self.login(self.bob)
        response = self.client.post(reverse('trip_detail', args=[self.trip.pk]), {
            'action': 'edit_activity', 'activity_id': activity.pk, f'activity-{activity.pk}-title': 'Museum',
        })
        self.assertEqual(response.status_code, 302)
        activity.refresh_from_db()
        self.assertEqual(activity.title, 'Museum')
        self.assertFalse(activity.is_recommended)
        self.assertTrue(Notification.objects.filter(user=self.alice, title='Itinerary updated').exists())

    def test_delete_itinerary_day_cascades_and_notifies(self):
        from .models import Activity, GroupTrip

        GroupTrip.objects.create(trip=self.trip, created_by=self.alice).members.create(user=self.bob)
        day = self.trip.itinerary_days.create(date=self.trip.start_date)
        activity = day.activities.create(title='Walk')
        self.login(self.bob)
        url = reverse('trip_detail', args=[self.trip.pk])
        self.assertContains(self.client.get(url), 'Delete this day and its 1 activity?')
        self.assertEqual(self.client.post(url, {'action': 'delete_itinerary_day', 'day_id': day.pk}).status_code, 302)
        self.assertFalse(self.trip.itinerary_days.exists())
        self.assertFalse(Activity.objects.filter(pk=activity.pk).exists())
        self.assertTrue(Notification.objects.filter(user=self.alice, title='Itinerary updated').exists())

    def test_edit_day_keeps_original_date(self):
        day = self.trip.itinerary_days.create(date=self.trip.start_date)
        self.login(self.alice)
        url = reverse('trip_detail', args=[self.trip.pk])
        response = self.client.post(url, {'action': 'edit_itinerary_day', 'day_id': day.pk,
                                          f'day-{day.pk}-title': 'Arrival', f'day-{day.pk}-notes': 'Pack light',
                                          f'day-{day.pk}-date': self.trip.end_date})
        self.assertEqual(response.status_code, 302)
        day.refresh_from_db()
        self.assertEqual((day.title, day.notes, day.date), ('Arrival', 'Pack light', self.trip.start_date))

    def test_only_custom_nonmandatory_items_can_be_renamed(self):
        custom = self.trip.checklist_items.create(title='Camera', is_custom=True)
        required = self.trip.checklist_items.create(title='Passport', is_mandatory=True, is_document=True)
        self.login(self.alice)
        url = reverse('trip_detail', args=[self.trip.pk])
        for item, status in ((custom, 302), (required, 404)):
            response = self.client.post(url, {'action': 'rename_checklist_item', 'item_id': item.pk,
                                              f'checklist-{item.pk}-title': 'New name'})
            self.assertEqual(response.status_code, status)
        custom.refresh_from_db()
        required.refresh_from_db()
        self.assertEqual((custom.title, required.title), ('New name', 'Passport'))

    def test_member_can_edit_and_delete_trip_note(self):
        from .models import GroupTrip

        GroupTrip.objects.create(trip=self.trip, created_by=self.alice).members.create(user=self.bob)
        note = self.trip.travel_info.create(title='Transit', details='Take the bus')
        self.login(self.bob)
        url = reverse('trip_detail', args=[self.trip.pk])
        response = self.client.post(url, {'action': 'edit_travel_info', 'info_id': note.pk,
                                          f'note-{note.pk}-title': 'Metro', f'note-{note.pk}-category': note.category,
                                          f'note-{note.pk}-details': 'Take the train'})
        self.assertEqual(response.status_code, 302)
        note.refresh_from_db()
        self.assertEqual(note.title, 'Metro')
        self.client.post(url, {'action': 'delete_travel_info', 'info_id': note.pk})
        self.assertFalse(self.trip.travel_info.exists())
        self.assertTrue(Notification.objects.filter(user=self.alice, message__contains='removed Metro').exists())

    def test_invite_reset_retries_and_sharing_off_requires_no_other_members(self):
        from unittest.mock import patch

        from .models import GroupTrip

        group = GroupTrip.objects.create(trip=self.trip, created_by=self.alice)
        group.members.create(user=self.alice, membership='ORGANIZER')
        member = group.members.create(user=self.bob)
        other_trip = Trip.objects.create(owner=self.bob, destination='Oslo', start_date=self.trip.start_date, end_date=self.trip.end_date)
        collision = GroupTrip.objects.create(trip=other_trip, created_by=self.bob)
        old_code = group.invite_code
        url = reverse('trip_invite_reset', args=[self.trip.pk])
        self.login(self.bob)
        self.assertEqual(self.client.post(url).status_code, 404)
        self.login(self.alice)
        with patch('trips.views.create_trip_code', side_effect=[collision.invite_code, 'NEWCODE123']):
            self.assertEqual(self.client.post(url).status_code, 302)
        group.refresh_from_db()
        self.assertEqual(group.invite_code, 'NEWCODE123')
        self.assertEqual(self.client.get(reverse('trip_join', args=[old_code])).status_code, 404)
        self.client.post(url, {'action': 'off'})
        self.assertTrue(GroupTrip.objects.filter(pk=group.pk).exists())
        self.login(self.bob)
        self.assertEqual(self.client.get(reverse('trip_detail', args=[self.trip.pk])).status_code, 200)
        member.delete()
        self.login(self.alice)
        self.client.post(url, {'action': 'off'})
        self.assertFalse(GroupTrip.objects.filter(pk=group.pk).exists())

    def test_member_can_leave_and_rejoin(self):
        from .models import ChecklistCheck, GroupTrip

        group = GroupTrip.objects.create(trip=self.trip, created_by=self.alice)
        group.members.create(user=self.bob)
        item = self.trip.checklist_items.create(title='Passport')
        ChecklistCheck.objects.create(item=item, user=self.bob)
        self.login(self.bob)
        url = reverse('trip_leave', args=[self.trip.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertRedirects(self.client.post(url), reverse('trip_list'))
        self.assertFalse(group.members.filter(user=self.bob).exists())
        self.assertFalse(ChecklistCheck.objects.filter(item=item, user=self.bob).exists())
        self.assertTrue(Notification.objects.filter(user=self.alice, message='bob left the trip to Lisbon.').exists())
        self.client.post(reverse('trip_join', args=[group.invite_code]))
        self.assertTrue(group.members.filter(user=self.bob).exists())

    def test_member_removal_notifies_owner(self):
        from .models import GroupTrip

        GroupTrip.objects.create(trip=self.trip, created_by=self.alice).members.create(user=self.bob)
        item = self.trip.checklist_items.create(title='Camera', is_custom=True)
        self.login(self.bob)
        self.client.post(reverse('checklist_remove', args=[item.pk]))
        self.assertTrue(Notification.objects.filter(user=self.alice, message='bob removed Camera from the checklist.').exists())

    def test_admin_trip_notices_reach_members(self):
        from .models import GroupTrip

        GroupTrip.objects.create(trip=self.trip, created_by=self.alice).members.create(user=self.bob)
        self.login(self.admin)
        url = reverse('admin_trip_action', args=[self.trip.pk])
        for action in ('cancel', 'delete'):
            self.client.post(url, {'action': action})
            notices = Notification.objects.filter(trip=self.trip if action == 'cancel' else None)
            self.assertCountEqual(notices.values_list('user_id', flat=True), [self.alice.pk, self.bob.pk])

    def test_completion_rate_counts_each_traveler(self):
        from .admin_views import _analytics
        from .models import ChecklistCheck, GroupTrip

        group = GroupTrip.objects.create(trip=self.trip, created_by=self.alice)
        group.members.create(user=self.alice)
        group.members.create(user=self.bob)
        item = self.trip.checklist_items.create(title='Passport')
        ChecklistCheck.objects.create(item=item, user=self.bob)
        self.assertEqual(_analytics()['completion_rate'], 50)

    def test_activity_errors_and_ids_belong_to_one_day(self):
        first = self.trip.itinerary_days.create(date=self.trip.start_date)
        second = self.trip.itinerary_days.create(date=self.trip.end_date)
        self.login(self.alice)
        page = self.client.post(reverse('trip_detail', args=[self.trip.pk]), {'action': 'add_activity', 'day_id': first.pk})
        for day in (first, second):
            self.assertContains(page, f'id="id_day{day.pk}_title"', count=1)
        self.assertContains(page, 'This field is required.', count=1)

    def test_flight_limit_exempts_cached_misses(self):
        from django.test import override_settings
        from unittest.mock import patch

        today = timezone.localdate()
        flight = self.trip.flights.create(carrier_code='SQ', number='123', flight_date=today)
        self.login(self.alice)
        url = reverse('flight_status', args=[self.trip.pk, flight.pk])
        with override_settings(FLIGHT_API_KEY='test'), patch('trips.views.rate_limited', return_value=True) as limit:
            self.assertEqual(self.client.get(url).status_code, 429)
            cache.set(f'flight-status:v3:SQ123:{today.isoformat()}', {})
            self.assertFalse(self.client.get(url).json()['found'])
            self.assertEqual(limit.call_count, 1)

    def _flight_payload(self, flight_date, *records):
        import json
        from io import BytesIO

        data = [{'flight_date': flight_date, 'flight_status': 'active', 'flight': flight,
                 'airline': {'name': airline}, 'departure': {}, 'arrival': {}} for flight, airline in records]
        return BytesIO(json.dumps({'data': data}).encode())

    def test_flight_status_prefers_operating_flight_over_codeshares(self):
        from django.test import override_settings
        from unittest.mock import patch
        from .flight_status import get_flight_status

        today = timezone.localdate()
        flight = self.trip.flights.create(carrier_code='AA', number='100', flight_date=today)
        payload = self._flight_payload(
            today.isoformat(),
            ({'iata': 'UL2026', 'codeshared': {'flight_iata': 'aa100'}}, 'SriLankan Airlines'),
            ({'iata': 'BA1511', 'codeshared': {'flight_iata': 'aa100'}}, 'British Airways'),
            ({'iata': 'AA100', 'codeshared': None}, 'American Airlines'),
        )
        with override_settings(FLIGHT_API_KEY='test'), patch('trips.flight_status.urlopen', return_value=payload):
            self.assertEqual(get_flight_status(flight)['airline'], 'American Airlines')

    def test_flight_status_falls_back_to_non_codeshare_record(self):
        from django.test import override_settings
        from unittest.mock import patch
        from .flight_status import get_flight_status

        today = timezone.localdate()
        flight = self.trip.flights.create(carrier_code='QF', number='1', flight_date=today)
        payload = self._flight_payload(
            today.isoformat(),
            ({'iata': 'EK5001', 'codeshared': {'flight_iata': 'qf1'}}, 'Emirates'),
            ({'iata': 'QF0001', 'codeshared': None}, 'Qantas'),
        )
        with override_settings(FLIGHT_API_KEY='test'), patch('trips.flight_status.urlopen', return_value=payload):
            self.assertEqual(get_flight_status(flight)['airline'], 'Qantas')

    def test_flight_status_misses_use_short_cache(self):
        from django.test import override_settings
        from unittest.mock import patch
        from . import flight_status

        today = timezone.localdate()
        flight = self.trip.flights.create(carrier_code='SQ', number='321', flight_date=today)
        payload = self._flight_payload((today - timedelta(days=1)).isoformat(), ({'iata': 'SQ321'}, 'Singapore Airlines'))
        with override_settings(FLIGHT_API_KEY='test'), patch('trips.flight_status.urlopen', return_value=payload), \
                patch.object(flight_status.cache, 'set', wraps=flight_status.cache.set) as cache_set:
            self.assertIsNone(flight_status.get_flight_status(flight))
        cache_set.assert_any_call(flight_status.cache_key_for(flight), {}, flight_status.MISS_CACHE_SECONDS)

    def test_report_notifies_admin_and_counts_show(self):
        self.login(self.bob)
        self.client.post(reverse('report_user', args=['alice']), {'reason': Report.Reason.HARASSMENT, 'details': 'rude'})
        self.assertTrue(Notification.objects.filter(user=self.admin, title__contains='@alice').exists())
        self.login(self.admin)
        data = self.client.get(reverse('live_notification_count')).json()
        self.assertEqual(data['count'], 1)
        page = self.client.get(reverse('admin_users') + '?status=reported').content.decode()
        self.assertIn('1×', page)

    def test_deactivate_and_resolve_report(self):
        report = Report.objects.create(reporter=self.bob, reported_user=self.alice, reason=Report.Reason.SPAM)
        self.login(self.admin)
        self.client.post(reverse('admin_report_action', args=[report.pk]), {'action': 'deactivate_user'})
        self.alice.refresh_from_db()
        report.refresh_from_db()
        self.assertFalse(self.alice.is_active)
        self.assertEqual(report.status, Report.Status.REVIEWED)

    def test_admin_cannot_change_self(self):
        self.login(self.admin)
        self.client.post(reverse('admin_user_action', args=[self.admin.pk]), {'action': 'set_role', 'role': User.Role.TRAVELER})
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.role, User.Role.ADMINISTRATOR)

    def test_broadcast_notice_can_be_marked_read_per_traveler(self):
        self.login(self.admin)
        self.client.post(reverse('admin_notices'), {'notice-audience': 'all', 'notice-title': 'Maintenance tonight', 'notice-message': ''})
        notice = Notification.objects.get(title='Maintenance tonight')
        self.assertIsNone(notice.user_id)
        # The admin does not receive traveler broadcasts.
        self.assertEqual(self.client.get(reverse('live_notification_count')).json()['count'], 0)
        self.login(self.alice)
        self.assertEqual(self.client.get(reverse('live_notification_count')).json()['count'], 1)
        self.client.post(reverse('notification_mark_read', args=[notice.pk]), HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(self.client.get(reverse('live_notification_count')).json()['count'], 0)
        self.login(self.bob)
        self.assertEqual(self.client.get(reverse('live_notification_count')).json()['count'], 1)

    def test_opening_inbox_reads_personal_and_shared_notifications(self):
        endpoint = reverse('live_notification_count')
        Notification.objects.bulk_create([Notification(user=self.alice, title='Trip update') for _ in range(31)])
        Notification.objects.create(title='System notice')
        self.login(self.alice)
        self.assertEqual(self.client.get(endpoint).json()['count'], 32)
        for _ in range(2):
            result = self.client.post(endpoint).json()
            self.assertEqual(result['count'], 0)
            self.assertTrue(all(item['is_read'] for item in result['notifications']))
        Notification.objects.create(user=self.alice, title='Later update')
        self.assertEqual(self.client.get(endpoint).json()['count'], 1)
        self.login(self.bob)
        self.assertEqual(self.client.get(endpoint).json()['count'], 1)

    def test_opening_admin_inbox_reads_admin_alerts(self):
        notice = Notification.objects.create(user=self.admin, title='Report received')
        self.login(self.admin)
        self.client.get(reverse('admin_inbox'))
        notice.refresh_from_db()
        self.assertTrue(notice.is_read)

    def test_direct_notice_requires_active_traveler(self):
        self.login(self.admin)
        self.client.post(reverse('admin_notices'), {'notice-audience': 'one', 'notice-recipient': 'boss', 'notice-title': 'Hi'})
        self.assertFalse(Notification.objects.filter(title='Hi').exists())
        self.client.post(reverse('admin_notices'), {'notice-audience': 'one', 'notice-recipient': '@bob', 'notice-title': 'Hi'})
        self.assertEqual(Notification.objects.get(title='Hi').user, self.bob)

    def test_trip_cancel_notifies_owner(self):
        self.login(self.admin)
        self.client.post(reverse('admin_trip_action', args=[self.trip.pk]), {'action': 'cancel'})
        self.trip.refresh_from_db()
        self.assertEqual(self.trip.status, Trip.Status.CANCELLED)
        self.assertTrue(Notification.objects.filter(user=self.alice, trip=self.trip).exists())


class PreparationAndItineraryTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user('planner')
        self.client.force_login(self.owner)
        self.start = timezone.localdate() + timedelta(days=1)

    def test_past_itinerary_survives_activity_feed_and_cleanup(self):
        from django.core.management import call_command

        past = timezone.localdate() - timedelta(days=40)
        trip = Trip.objects.create(owner=self.owner, destination='Kyoto', start_date=past, end_date=past)
        day = trip.itinerary_days.create(date=past)
        activity = day.activities.create(title='Historical walk')
        cache.clear()
        self.assertNotContains(self.client.get(reverse('activity_list')), activity.title)
        call_command('cleanup_activities')
        self.assertTrue(day.activities.filter(pk=activity.pk).exists())

    def create_trip(self, city, country):
        response = self.client.post(reverse('trip_create'), {
            'destination': city, 'country': country, 'start_date': self.start,
            'end_date': self.start + timedelta(days=14), 'has_ticket': 'no',
            'generate_itinerary': 'on', 'places': 'Nishiki Market\nnishiki  market',
        })
        self.assertEqual(response.status_code, 302)
        return Trip.objects.get(owner=self.owner)

    def test_removing_unchecked_item_restores_ready_status(self):
        from .models import ChecklistCheck

        trip = self.create_trip('Kyoto', 'Japan')
        for item in trip.checklist_items.all():
            ChecklistCheck.objects.create(item=item, user=self.owner)
        extra = trip.checklist_items.create(title='Camera', is_custom=True)
        self.client.post(reverse('checklist_remove', args=[extra.pk]))
        trip.refresh_from_db()
        self.assertEqual(trip.status, Trip.Status.READY)

    def test_edit_extends_existing_itinerary(self):
        trip = self.create_trip('Kyoto', 'Japan')
        end = trip.end_date + timedelta(days=2)
        response = self.client.post(reverse('trip_edit', args=[trip.pk]), {
            'destination': trip.destination, 'country': trip.country, 'start_date': trip.start_date,
            'end_date': end, 'status': trip.status,
        })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(trip.itinerary_days.filter(date=end, title='', notes='').exists())

    def test_active_flight_label(self):
        from .flight_status import STATUS_LABELS

        self.assertEqual(STATUS_LABELS['active'], 'Active — phase unconfirmed')

    def test_private_avatars_and_bytecode_are_untracked(self):
        import shutil
        import subprocess
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        if not (root / '.git').exists() or not shutil.which('git'):
            self.skipTest('Requires a Git checkout')
        tracked = subprocess.check_output(['git', 'ls-files', '*.pyc', 'media/avatars/4/*.jpg'], cwd=root)
        self.assertEqual(tracked, b'')

    def test_optional_items_can_be_removed_only_by_trip_travelers(self):
        trip = self.create_trip('Kyoto', 'Japan')
        mandatory = trip.checklist_items.filter(is_mandatory=True).first()
        self.assertEqual(self.client.post(reverse('checklist_remove', args=[mandatory.pk])).status_code, 404)
        custom = trip.checklist_items.create(title='Camera', is_custom=True)
        url = reverse('checklist_remove', args=[custom.pk])
        self.client.force_login(User.objects.create_user('outsider'))
        self.assertEqual(self.client.post(url).status_code, 404)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(url).status_code, 405)
        for item in [custom, trip.checklist_items.filter(is_custom=False, is_mandatory=False).first()]:
            self.assertRedirects(self.client.post(reverse('checklist_remove', args=[item.pk])),
                                 reverse('trip_detail', args=[trip.pk]) + '#preparation', fetch_redirect_response=False)
            self.assertFalse(trip.checklist_items.filter(pk=item.pk).exists())
        self.assertTrue(trip.checklist_items.filter(pk=mandatory.pk).exists())

    def test_named_places_do_not_repeat_across_days(self):
        trip = self.create_trip('Kyoto', 'Japan')
        from .models import Activity
        activities = Activity.objects.filter(day__trip=trip)
        locations = list(activities.values_list('location', flat=True))
        self.assertEqual(len(locations), len(set(locations)))
        self.assertEqual(activities.filter(title__icontains='Nishiki').count(), 1)
        self.assertEqual(trip.itinerary_days.count(), 15)
        self.assertTrue(trip.itinerary_days.filter(activities__isnull=True).exists())

    def test_country_suggestions_are_used_once(self):
        trip = self.create_trip('Osaka', 'Japan')
        from .models import Activity
        titles = list(Activity.objects.filter(day__trip=trip).values_list('title', flat=True))
        self.assertEqual(len(titles), 4)
        self.assertEqual(len(titles), len(set(titles)))

    def test_join_from_my_trips_with_code(self):
        from .models import GroupTrip, RemovedMember

        trip = self.create_trip('Kyoto', 'Japan')
        group = GroupTrip.objects.create(trip=trip, created_by=self.owner)
        guest = User.objects.create_user('guest')
        self.client.force_login(guest)
        listing = reverse('trip_list')
        invite = reverse('trip_join', args=[group.invite_code])
        self.assertContains(self.client.post(listing, {'invite_code': 'unknown'}), 'Trip code not found')
        self.assertRedirects(self.client.post(listing, {'invite_code': ' ' + group.invite_code.lower() + ' '}), invite)
        self.assertFalse(group.members.filter(user=guest).exists())
        self.assertRedirects(self.client.post(invite), reverse('trip_detail', args=[trip.pk]))
        self.assertContains(self.client.get(listing), trip.destination)
        group.members.filter(user=guest).delete()
        RemovedMember.objects.create(group_trip=group, user=guest)
        self.assertRedirects(self.client.post(invite), listing)
        self.assertFalse(group.members.filter(user=guest).exists())


class TravelerFlowTests(TestCase):
    """The traveler side: creating trips, access control, groups, checklist and itinerary edits."""

    def setUp(self):
        cache.clear()
        self.owner = User.objects.create_user('olivia', 'olivia@example.com', 'Fjord!52Maple')
        self.friend = User.objects.create_user('felix', 'felix@example.com', 'Fjord!52Maple')
        self.stranger = User.objects.create_user('sam', 'sam@example.com', 'Fjord!52Maple')
        self.client.force_login(self.owner)
        today = timezone.localdate()
        self.client.post(reverse('trip_create'), {
            'destination': 'Kyoto', 'country': 'Japan',
            'start_date': (today + timedelta(days=20)).isoformat(), 'end_date': (today + timedelta(days=22)).isoformat(),
            'has_ticket': 'no', 'places': '', 'generate_itinerary': 'on',
        })
        self.trip = Trip.objects.get(destination='Kyoto')

    def test_trip_creation_sets_up_checklist_and_itinerary(self):
        self.assertEqual(self.trip.owner, self.owner)
        self.assertEqual(self.trip.itinerary_days.count(), 3)
        self.assertTrue(self.trip.checklist_items.filter(is_document=True, title='Passport').exists())

    def test_strangers_cannot_see_or_change_a_trip(self):
        self.client.force_login(self.stranger)
        self.assertEqual(self.client.get(reverse('trip_detail', args=[self.trip.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse('trip_delete', args=[self.trip.pk])).status_code, 404)
        item = self.trip.checklist_items.first()
        self.assertEqual(self.client.post(reverse('checklist_toggle', args=[item.pk])).status_code, 404)
        self.assertTrue(Trip.objects.filter(pk=self.trip.pk).exists())

    def test_invite_join_and_member_permissions(self):
        self.client.post(reverse('trip_invite', args=[self.trip.pk]))
        code = self.trip.__class__.objects.get(pk=self.trip.pk).group_trip.invite_code
        self.client.force_login(self.friend)
        self.client.post(reverse('trip_join', args=[code]))
        self.assertEqual(self.client.get(reverse('trip_detail', args=[self.trip.pk])).status_code, 200)
        # Members can view, but only the owner can delete.
        self.assertEqual(self.client.post(reverse('trip_delete', args=[self.trip.pk])).status_code, 404)

    def test_suggested_activity_can_be_kept_or_removed(self):
        from .models import Activity
        suggested = list(Activity.objects.filter(day__trip=self.trip, is_recommended=True)[:2])
        url = reverse('trip_detail', args=[self.trip.pk])
        self.client.post(url, {'action': 'keep_activity', 'activity_id': suggested[0].pk})
        self.client.post(url, {'action': 'remove_activity', 'activity_id': suggested[1].pk})
        suggested[0].refresh_from_db()
        self.assertFalse(suggested[0].is_recommended)
        self.assertFalse(Activity.objects.filter(pk=suggested[1].pk).exists())

    def test_cannot_remove_activity_from_someone_elses_trip(self):
        from .models import Activity
        activity = Activity.objects.filter(day__trip=self.trip).first()
        self.client.force_login(self.stranger)
        self.client.post(reverse('trip_detail', args=[self.trip.pk]), {'action': 'remove_activity', 'activity_id': activity.pk})
        self.assertTrue(Activity.objects.filter(pk=activity.pk).exists())


class PlatformTests(TestCase):
    def test_manifest_and_service_worker(self):
        manifest = self.client.get('/manifest.webmanifest')
        self.assertEqual(manifest['Content-Type'], 'application/manifest+json')
        self.assertEqual(manifest.json()['display'], 'standalone')
        worker = self.client.get('/sw.js')
        self.assertEqual(worker.status_code, 200)
        self.assertIn('javascript', worker['Content-Type'])
        self.assertIn('/offline/', worker.content.decode())
        self.assertEqual(self.client.get('/offline/').status_code, 200)

    def test_content_security_policy_and_nonce(self):
        user = User.objects.create_user('nonce', password='Fjord!52Maple')
        self.client.force_login(user)
        response = self.client.get(reverse('traveler_dashboard'))
        policy = response['Content-Security-Policy']
        self.assertIn("frame-ancestors 'none'", policy)
        nonce = policy.split("'nonce-")[1].split("'")[0]
        self.assertIn(f'nonce="{nonce}"', response.content.decode())

    def test_user_timezone_decides_today(self):
        import zoneinfo
        user = User.objects.create_user('tz', password='Fjord!52Maple')
        self.client.force_login(user)
        self.assertEqual(self.client.post(reverse('update_timezone'), {'timezone': 'Not/AZone'}).status_code, 400)
        self.client.post(reverse('update_timezone'), {'timezone': 'Asia/Manila'})
        from accounts.models import Profile
        self.assertEqual(Profile.objects.get(user=user).timezone, 'Asia/Manila')
        from accounts.middleware import UserTimezoneMiddleware
        seen = {}
        def capture(request):
            seen['tz'] = timezone.get_current_timezone()
            return None
        request = self.client.get('/').wsgi_request
        request.user = user
        UserTimezoneMiddleware(capture)(request)
        self.assertEqual(seen['tz'], zoneinfo.ZoneInfo('Asia/Manila'))

    def test_public_pages_render(self):
        for url in ('/', reverse('login'), reverse('register'), reverse('password_reset'), reverse('password_reset_done')):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200, url)
        home = self.client.get('/').content.decode()
        self.assertIn('Get the group', home)
        self.assertIn('rel="manifest"', home)
        self.assertIn('Forgot password?', self.client.get(reverse('login')).content.decode())


class ExpenseModelTests(TestCase):
    def test_trip_currency_defaults_to_usd_and_is_editable(self):
        owner = User.objects.create_user('expense-owner')
        date = timezone.localdate() + timedelta(days=3)
        trip = Trip.objects.create(owner=owner, destination='Oslo', start_date=date, end_date=date)
        self.assertEqual(trip.currency, 'USD')
        self.client.force_login(owner)
        url = reverse('trip_edit', args=[trip.pk])
        data = {'destination': trip.destination, 'country': 'Norway', 'start_date': date, 'end_date': date, 'status': trip.status}
        self.assertContains(self.client.post(url, dict(data, currency='12')), 'three-letter currency code')
        self.assertEqual(self.client.post(url, dict(data, currency='NOK')).status_code, 302)
        trip.refresh_from_db()
        self.assertEqual(trip.currency, 'NOK')


class ExchangeRateTests(TestCase):
    def test_currency_and_rate_requests_are_cached_and_same_currency_is_offline(self):
        from decimal import Decimal
        from io import BytesIO
        from unittest.mock import patch

        from .fx import exchange_rate, supported_currencies

        cache.clear()
        with patch('trips.fx.urlopen', side_effect=[BytesIO(b'{"USD":"US Dollar"}'), BytesIO(b'{"rate":1.25}')]) as fetch:
            for _ in range(2):
                self.assertIn('USD', supported_currencies())
                self.assertEqual(exchange_rate('EUR', 'USD'), Decimal('1.25'))
                self.assertEqual(exchange_rate('USD', 'USD'), 1)
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(fetch.call_args.kwargs['timeout'], 5)


class ExpenseFlowTests(TestCase):
    def setUp(self):
        from .models import GroupTrip

        self.owner = User.objects.create_user('payer')
        self.member = User.objects.create_user('companion')
        self.outsider = User.objects.create_user('outsider')
        today = timezone.localdate()
        self.trip = Trip.objects.create(owner=self.owner, destination='Oslo', start_date=today, end_date=today)
        self.group = GroupTrip.objects.create(trip=self.trip, created_by=self.owner)
        self.group.members.create(user=self.member)
        self.data = {'paid_by': self.owner.pk, 'title': 'Lunch', 'amount': '10.01',
                     'currency': 'USD', 'spent_on': today, 'split': 'equal',
                     'travelers': [self.member.pk, self.owner.pk]}

    def test_expense_permissions_and_splits(self):
        from decimal import Decimal

        url = reverse('expense_add', args=[self.trip.pk])
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.post(url, self.data).status_code, 404)
        self.client.force_login(self.member)
        self.assertContains(self.client.post(url, dict(self.data, split='exact')), 'Exact shares must add up')
        self.assertEqual(self.client.post(url, self.data).status_code, 302)
        expense = self.trip.expenses.get()
        self.assertEqual(dict(expense.shares.values_list('user_id', 'amount_in_trip_currency')),
                         {self.owner.pk: Decimal('5.01'), self.member.pk: Decimal('5.00')})
        edit = reverse('expense_edit', args=[self.trip.pk, expense.pk])
        self.assertEqual(self.client.post(edit, self.data).status_code, 302)
        unrelated = User.objects.create_user('unrelated')
        self.group.members.create(user=unrelated)
        delete = reverse('expense_delete', args=[self.trip.pk, expense.pk])
        self.client.force_login(unrelated)
        self.assertEqual(self.client.post(edit, self.data).status_code, 404)
        self.assertEqual(self.client.post(delete).status_code, 404)
        self.client.force_login(self.owner)
        exact = dict(self.data, split='exact', **{f'exact_{self.member.pk}': '10.01'})
        self.assertEqual(self.client.post(edit, exact).status_code, 302)
        self.assertEqual(expense.shares.get().user, self.member)
        self.client.force_login(self.member)
        self.assertEqual(self.client.post(delete).status_code, 302)
        self.assertFalse(self.trip.expenses.exists())

    def test_automatic_rate_failure_and_saved_rate(self):
        from unittest.mock import patch

        cache.clear()
        self.client.force_login(self.owner)
        url = reverse('expense_add', args=[self.trip.pk])
        data = dict(self.data, currency='EUR')
        from io import BytesIO

        with patch('trips.fx.urlopen', side_effect=[TimeoutError, BytesIO(b'{"rate":2}')]) as fetch:
            self.assertContains(self.client.post(url, data), 'An automatic rate is unavailable')
            self.assertFalse(self.trip.expenses.exists())
            self.assertEqual(self.client.post(url, data).status_code, 302)
            expense = self.trip.expenses.get()
            edit = reverse('expense_edit', args=[self.trip.pk, expense.pk])
            self.assertEqual(self.client.post(edit, dict(data, amount='15')).status_code, 302)
            self.assertEqual(fetch.call_count, 2)
        expense.refresh_from_db()
        self.assertEqual(expense.amount_in_trip_currency, 30)

    def test_expense_fetches_rate_before_locking_trip(self):
        from decimal import Decimal

        from django.db.models import QuerySet

        self.client.force_login(self.owner)
        original_lock = QuerySet.select_for_update
        calls = []

        def lock(queryset, *args, **kwargs):
            if queryset.model is Trip:
                calls.append('lock')
            return original_lock(queryset, *args, **kwargs)

        def exchange_rate(*args):
            calls.append('rate')
            return Decimal('2')

        with patch.object(QuerySet, 'select_for_update', lock), \
                patch('trips.expense_forms.exchange_rate', side_effect=exchange_rate):
            url = reverse('expense_add', args=[self.trip.pk])
            self.assertEqual(self.client.post(url, dict(self.data, currency='EUR')).status_code, 302)
        self.assertEqual(calls, ['rate', 'lock'])


    def test_settlements_and_departed_travelers(self):
        from .balances import suggested_transfers, trip_balances

        self.client.force_login(self.owner)
        self.client.post(reverse('expense_add', args=[self.trip.pk]), self.data)
        balances = trip_balances([self.trip.pk])[self.trip.pk]
        self.assertEqual(list(suggested_transfers(balances)), [(self.member.pk, self.owner.pk, 5)])
        url = reverse('settlement_add', args=[self.trip.pk])
        data = {'from_user': self.member.pk, 'to_user': self.owner.pk, 'amount': '5'}
        self.assertEqual(self.client.post(url, dict(data, from_user=self.outsider.pk)).status_code, 404)
        self.client.force_login(self.member)
        detail = reverse('trip_detail', args=[self.trip.pk])
        self.assertContains(self.client.get(detail), 'Your unsettled balance is -5.00 USD')
        self.client.post(url, dict(data, amount='0'))
        self.assertFalse(self.trip.settlements.exists())
        self.client.post(url, data)
        self.client.post(url, data)
        settlement = self.trip.settlements.get()
        self.assertEqual(trip_balances([self.trip.pk])[self.trip.pk][self.member.pk], 0)
        self.client.post(reverse('trip_leave', args=[self.trip.pk]))
        self.assertEqual(self.client.post(reverse('settlement_delete', args=[self.trip.pk, settlement.pk])).status_code, 404)
        self.client.force_login(self.owner)
        self.client.post(reverse('settlement_delete', args=[self.trip.pk, settlement.pk]))
        self.assertEqual(trip_balances([self.trip.pk])[self.trip.pk][self.member.pk], -5)


    def test_expenses_tab_pagination_dashboard_and_csv(self):
        self.client.force_login(self.member)
        add = reverse('expense_add', args=[self.trip.pk])
        self.client.post(add, dict(self.data, title='=Formula'))
        original = self.trip.expenses.get()
        original.pk = None
        for index in range(25):
            original.pk = None
            original.title = f'Expense {index}'
            original.save()
        detail = reverse('trip_detail', args=[self.trip.pk])
        first = self.client.get(detail + '?tab=expenses')
        self.assertEqual(len(first.context['expense_page']), 25)
        self.assertNotContains(first, '=Formula')
        self.assertContains(first, 'data-expense-split="equal"')
        self.assertContains(first, 'data-expense-split="exact"')
        self.assertContains(first, 'You owe')
        self.assertContains(first, 'Who owes whom')
        second = self.client.get(detail + '?tab=expenses&expense_page=2')
        self.assertContains(second, '=Formula')
        self.assertContains(second, 'aria-label="Expense split"')
        self.assertContains(second, '5.01 USD')
        self.assertContains(self.client.get(reverse('traveler_dashboard')), '-5.00 USD')
        export = reverse('expense_csv', args=[self.trip.pk])
        self.assertContains(self.client.get(export), "'=Formula")
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(export).status_code, 404)

class CoreHardeningTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = User.objects.create_user('hardening-owner')
        self.client.force_login(self.owner)
        self.today = timezone.localdate()

    def trip(self, start=None, end=None, **kwargs):
        return Trip.objects.create(
            owner=self.owner, destination='Kyoto', country='Japan',
            start_date=start or self.today, end_date=end or self.today, **kwargs,
        )

    def test_trip_places_are_cleaned_and_bounded(self):
        from .forms import TripForm

        longest = 'x' * 172
        data = {'destination': 'Kyoto', 'country': 'Japan', 'start_date': self.today,
                'end_date': self.today + timedelta(days=1), 'has_ticket': 'no',
                'generate_itinerary': 'on'}
        for places, error in (
            ('x' * 173, 'Each place can be up to 172 characters.'),
            ('\n'.join(f'Place {i}' for i in range(31)), 'Add up to 30 places.'),
        ):
            with self.subTest(error=error):
                form = TripForm(dict(data, places=places))
                self.assertFalse(form.is_valid())
                self.assertEqual(form.errors['places'], [error])
        response = self.client.post(reverse('trip_create'), dict(data, places=f'  {longest}\n\nMarket\n market '))
        self.assertEqual(response.status_code, 302)
        trip = Trip.objects.get(owner=self.owner)
        self.assertEqual(list(trip.places.values_list('name', flat=True)), [longest, 'Market'])
        self.assertTrue(trip.itinerary_days.filter(activities__title=f'Explore {longest}').exists())

    def test_utc_sync_and_viewer_local_completion(self):
        from accounts.models import Profile

        now = datetime(2026, 6, 15, 12, tzinfo=dt_timezone.utc)
        Profile.objects.update_or_create(user=self.owner, defaults={'timezone': 'Pacific/Kiritimati'})
        trip = self.trip(start=now.date() - timedelta(days=1), end=now.date())
        with patch('trips.decorators._synced_on', None), patch('trips.decorators.datetime') as decorator_clock, \
                patch('trips.models.datetime') as model_clock, patch('django.utils.timezone.now', return_value=now):
            decorator_clock.now.return_value = model_clock.now.return_value = now
            self.client.get(reverse('live_notification_count'))
            self.assertTrue(cache.get(f'trip-status-sync-{now.date()}'))
            trip.refresh_from_db()
            self.assertEqual(trip.status, Trip.Status.IN_PROGRESS)
            response = self.client.get(reverse('trip_detail', args=[trip.pk]))
            self.assertEqual(response.context['trip'].status, Trip.Status.COMPLETED)
            self.assertContains(response, 'Completed')
            trip.refresh_from_db()
            self.assertEqual(trip.status, Trip.Status.COMPLETED)

    def test_ready_notice_is_sent_once_to_each_other_member(self):
        from .models import GroupTrip

        trip = self.trip()
        group = GroupTrip.objects.create(trip=trip, created_by=self.owner)
        members = [User.objects.create_user(name) for name in ('ready-a', 'ready-b')]
        for member in members:
            group.members.create(user=member)
        item = trip.checklist_items.create(title='Passport', is_mandatory=True)
        for _ in range(3):
            self.assertEqual(self.client.post(reverse('checklist_toggle', args=[item.pk])).status_code, 302)
        self.assertCountEqual(
            Notification.objects.filter(trip=trip, title='A traveler is ready').values_list('user_id', flat=True),
            [member.pk for member in members],
        )

    def test_custom_checklist_amount_bounds(self):
        from .forms import CustomChecklistForm

        for quantity in (0, 1000):
            with self.subTest(quantity=quantity):
                form = CustomChecklistForm({'title': 'Camera', 'quantity': quantity})
                self.assertFalse(form.is_valid())
                self.assertIn('quantity', form.errors)

    @override_settings(FLIGHT_API_KEY='test')
    def test_incomplete_flight_status_response_returns_502(self):
        trip = self.trip()
        flight = trip.flights.create(carrier_code='PR', number='102', flight_date=self.today)
        with patch('trips.flight_status.urlopen', side_effect=IncompleteRead(b'partial')):
            response = self.client.get(reverse('flight_status', args=[trip.pk, flight.pk]))
        self.assertEqual(response.status_code, 502)
        self.assertFalse(response.json()['ok'])

    def test_trip_edit_warns_about_flights_and_keeps_them(self):
        trip = self.trip(end=self.today + timedelta(days=3))
        flight = trip.flights.create(carrier_code='PR', number='102', flight_date=trip.end_date)
        trip.flights.create(carrier_code='PR', number='103', flight_date=self.today + timedelta(days=1))
        response = self.client.post(reverse('trip_edit', args=[trip.pk]), {
            'destination': trip.destination, 'country': trip.country, 'start_date': self.today,
            'end_date': self.today, 'status': Trip.Status.PLANNING,
        }, follow=True)
        self.assertContains(response, '1 flight(s) are outside the new trip dates')
        self.assertTrue(trip.flights.filter(pk=flight.pk).exists())

    def test_dashboard_and_detail_query_counts(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        from .models import GroupTrip

        future = self.today + timedelta(days=3)
        trips = [self.trip(start=future, end=future) for _ in range(5)]
        for index, trip in enumerate(trips):
            trip.itinerary_days.create(date=future).activities.create(title='Walk')
            trip.checklist_items.create(title='Passport', is_document=True)
            if index < 3:
                group = GroupTrip.objects.create(trip=trip, created_by=self.owner)
                group.members.create(user=self.owner)
        for index in range(8):
            trips[index % 5].travel_info.create(title=f'Note {index}', details='Station directions')

        with patch('trips.decorators._synced_on', None):
            with CaptureQueriesContext(connection) as dashboard:
                response = self.client.get(reverse('traveler_dashboard'))
            self.assertContains(response, 'Note 7')
            with CaptureQueriesContext(connection) as detail:
                response = self.client.get(reverse('trip_detail', args=[trips[0].pk]))
            self.assertContains(response, 'Walk')
        self.assertLessEqual(len(dashboard), 18)
        self.assertLessEqual(len(detail), 24)

    def test_trip_list_advances_in_one_update_and_preserves_terminal_statuses(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        yesterday = self.today - timedelta(days=1)
        future = self.today + timedelta(days=3)
        ended = self.trip(start=yesterday, end=yesterday)
        started = self.trip(status=Trip.Status.READY)
        cancelled = self.trip(start=yesterday, end=yesterday, status=Trip.Status.CANCELLED)
        completed = self.trip(start=future, end=future, status=Trip.Status.COMPLETED)
        with patch('trips.models.sync_trip_statuses'):
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(reverse('trip_list'))
        actual = {trip.pk: trip.status for trip in response.context['trips']}
        self.assertEqual(actual, {
            ended.pk: Trip.Status.COMPLETED, started.pk: Trip.Status.IN_PROGRESS,
            cancelled.pk: Trip.Status.CANCELLED, completed.pk: Trip.Status.COMPLETED,
        })
        self.assertEqual(sum(query['sql'].startswith('UPDATE "trips_trip"') for query in queries), 1)

    def test_trip_sync_checks_shared_cache_once_per_utc_day(self):
        now = datetime(2026, 6, 15, 23, 59, tzinfo=dt_timezone.utc)
        tomorrow = now + timedelta(minutes=1)
        with patch('trips.decorators._synced_on', None), patch('trips.decorators.datetime') as clock, \
                patch('trips.decorators.cache.add', side_effect=[False, True]) as add, \
                patch('trips.models.sync_trip_statuses') as sync:
            url = reverse('trip_list')
            clock.now.return_value = now
            self.client.get(url)
            self.client.get(url)
            clock.now.return_value = tomorrow
            self.client.get(url)
            self.client.get(url)
        self.assertEqual([call.args for call in add.call_args_list], [
            (f'trip-status-sync-{now.date()}', True, 86400),
            (f'trip-status-sync-{tomorrow.date()}', True, 86400),
        ])
        sync.assert_called_once_with()

    @override_settings(FLIGHT_API_KEY='test', FLIGHT_API_MONTHLY_LIMIT=1)
    def test_flight_quota_uses_utc_month_and_counts_failed_requests(self):
        from accounts.models import Profile

        now = datetime(2026, 6, 30, 12, tzinfo=dt_timezone.utc)
        Profile.objects.update_or_create(user=self.owner, defaults={'timezone': 'Pacific/Kiritimati'})
        trip = self.trip()
        flight = trip.flights.create(carrier_code='PR', number='102', flight_date=now.date())
        url = reverse('flight_status', args=[trip.pk, flight.pk])
        with patch('django.utils.timezone.now', return_value=now), \
                patch('trips.flight_status.urlopen', side_effect=IncompleteRead(b'partial')) as fetch:
            self.assertEqual(self.client.get(url).status_code, 502)
            self.assertIn('used up', self.client.get(url).json()['message'])
        fetch.assert_called_once()
        self.assertEqual(cache.get('flight-status-usage:2026-06'), 2)

    def test_activity_feed_caps_each_source_and_excludes_out_of_range_activities(self):
        from .models import Activity

        trip = self.trip()
        cutoff = self.today - timedelta(days=30)
        first_day = trip.itinerary_days.create(date=cutoff)
        last_day = trip.itinerary_days.create(date=self.today + timedelta(days=30))
        too_new = trip.itinerary_days.create(date=last_day.date + timedelta(days=1))
        too_old = trip.itinerary_days.create(date=cutoff - timedelta(days=1))
        url = reverse('activity_list')
        Activity.objects.bulk_create([
            Activity(day=first_day, title='At cutoff'),
            Activity(day=too_new, title='Beyond future limit'),
            Activity(day=too_old, title='Beyond past limit'),
        ])
        page = self.client.get(url, {'type': 'log'}).context['page_obj']
        self.assertEqual([entry['item'].title for entry in page.object_list], ['At cutoff'])
        Activity.objects.bulk_create([
            Activity(day=last_day, title=f'Upcoming walk {i}') for i in range(300)
        ])
        notices = Notification.objects.bulk_create([
            Notification(user=self.owner, trip=trip, title=f'Notice {i}') for i in range(301)
        ])
        Notification.objects.filter(pk__in=[notice.pk for notice in notices]).update(
            created_at=timezone.now() - timedelta(days=1),
        )
        page = self.client.get(url).context['page_obj']
        self.assertEqual(page.paginator.count, 600)
        self.assertEqual({entry['item'].day.date for entry in page.object_list}, {last_day.date})
        notices_page = self.client.get(url, {'type': 'notification', 'page': 20}).context['page_obj']
        self.assertEqual(notices_page.paginator.count, 300)
        self.assertEqual(notices_page.object_list[-1]['item'].pk, notices[1].pk)


class SeedDemoTests(TestCase):
    def test_seed_demo_creates_accounts_and_trips_once(self):
        from io import StringIO

        from django.core.management import call_command

        traveler = User.objects.create_user('test123', 'test123@example.com', 'Testing1!')
        for _ in range(2):
            call_command('seed_demo', stdout=StringIO())

        admin = User.objects.get(username='admindemo')
        buddy = User.objects.get(username='travelbuddy')
        self.assertEqual(admin.role, User.Role.ADMINISTRATOR)
        self.assertEqual(buddy.role, User.Role.TRAVELER)
        traveler.refresh_from_db()
        self.assertTrue(traveler.check_password('Testing1!'))
        trips = Trip.objects.filter(owner=traveler).order_by('start_date')
        self.assertEqual([trip.destination for trip in trips], ['Kyoto', 'Lisbon'])
        kyoto, lisbon = trips
        self.assertEqual(set(kyoto.group_trip.members.values_list('user__username', flat=True)), {'test123', 'travelbuddy'})
        self.assertEqual(kyoto.expenses.count(), 3)
        self.assertEqual(lisbon.expenses.count(), 1)
        self.assertTrue(kyoto.itinerary_days.exists())
        self.assertEqual(kyoto.checklist_items.filter(is_document=True).count(), 4)
        for expense in kyoto.expenses.all():
            self.assertEqual(sum(s.amount_in_trip_currency for s in expense.shares.all()), expense.amount_in_trip_currency)

        self.client.force_login(buddy)
        self.assertEqual(self.client.get(reverse('trip_detail', args=[kyoto.pk])).status_code, 200)
        self.client.force_login(admin)
        self.assertEqual(self.client.get(reverse('admin_users')).status_code, 200)
