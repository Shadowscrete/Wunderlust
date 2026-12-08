# Wunderlust

Wunderlust is a web-based travel planning system built with Django and PostgreSQL. Travelers plan trips, build
day-by-day itineraries, prepare document and packing checklists, travel together in groups and split shared
expenses, all in one place. Administrators manage users, reports and system notices.

| | |
|---|---|
| **Deployment link** | https://wunderlust-six.vercel.app |
| **GitHub repository** | https://github.com/Shadowscrete/Wunderlust-Lara-JohnRain-G6 |
| **Student** | Lara, John Rain · G6 · CSIT327 – Information Management 2 |

## Test accounts

Test passwords only. Sign in with the **username** (not the email address).

| Role | Username | Password | Sample data |
|---|---|---|---|
| Administrator | `admindemo` | `AdminDemo2026!` | Admin dashboard: users, trips, reports, notices |
| Traveler | `test123` | `Testing1!` | Kyoto group trip (upcoming), Lisbon solo trip (upcoming), Tokyo trip (completed) |
| Traveler | `travelbuddy` | `BuddyDemo2026!` | Member of the Kyoto group trip |

## Features

**Standard features (accounts)**
- Registration with a short first-run profile setup, login with lockout after repeated failures, logout
- Password reset by email
- Role-based dashboards for Travelers and Administrators
- Profile view and edit (photo, bio, location, time zone) and account settings

**Core feature: Trip Planning and Management**
- Create, view, edit, cancel and delete trips, with places to visit and an optional suggested itinerary
- Day-by-day itinerary with activities and suggested ideas per destination
- Preparation checklist: required travel documents plus optional and custom essentials, with readiness tracking
- Group trips: invite code, members, organizer controls, per-traveler checklist progress
- Shared expenses: equal or exact splits, currency conversion, settlements, balances and CSV export
- Flights with live status (AviationStack), travel info notes, notifications inbox and activity log
- Trends page with destination ideas

**PD3 hardening** (see `docs/Wunderlust-Lara-JohnRain-G6-PD3.pdf`)
- Server-side validation and business rules on every core form
- Login and role checks on every view; users cannot open other users' trips or expenses
- CSRF on every form, POST-only data changes, delete confirmations, custom 400/403/404/500 pages
- 89 automated tests (`python manage.py test`)

## Tech stack

Django 6.1 · PostgreSQL on Supabase · Supabase Storage (profile pictures) · WhiteNoise (static files) ·
Vercel (hosting) · AviationStack (flight status) · Frankfurter (exchange rates)

## Deployment steps followed

The live site runs on **Vercel** with a **Supabase** PostgreSQL database and deploys from the `main` branch.

1. **Database (Supabase).** Created a Supabase project. Django connects with the PostgreSQL credentials from
   Supabase (Project Settings → Database), using the transaction pooler for Vercel. SSL is required
   (`sslmode=require`).
2. **File storage (Supabase Storage).** Created an `avatars` bucket and an S3 access key (Storage → S3 Connection)
   for profile pictures, because Vercel's file system is not persistent.
3. **Hosting (Vercel).** Imported the GitHub repository into Vercel. Vercel detects the Django project and runs
   `config/wsgi.py` (`application`) as a serverless WSGI function, which is a production server, not
   `python manage.py runserver`. Dependencies install from `requirements.txt`.
4. **Environment variables.** Set in Vercel → Project → Settings → Environment Variables, never in the code
   (see `.env.example` for the full list):
   - `DJANGO_SECRET_KEY`
   - `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`
   - `SUPABASE_PROJECT_REF`, `SUPABASE_STORAGE_BUCKET`, `SUPABASE_STORAGE_REGION`,
     `SUPABASE_STORAGE_ACCESS_KEY_ID`, `SUPABASE_STORAGE_SECRET_ACCESS_KEY`
   - `FLIGHT_API_KEY`, and optionally the `EMAIL_*` settings for password-reset email

   If a required value is missing, the site refuses to start and names the missing variable (`config/wsgi.py`).
5. **Production settings** (`config/settings.py`):
   - `DEBUG` is off on Vercel by default (Vercel sets `VERCEL=1`); `DJANGO_DEBUG` can override it.
   - `ALLOWED_HOSTS` lists `wunderlust-six.vercel.app` plus the hostnames Vercel provides for each deployment;
     `CSRF_TRUSTED_ORIGINS` is built from the same list.
   - HTTPS redirect, HSTS, secure session and CSRF cookies are on when `DEBUG` is off.
   - Static files are served by WhiteNoise. `WHITENOISE_USE_FINDERS = True` serves them straight from `static/`,
     so no separate `collectstatic` build step is needed on Vercel.
   - Sessions and the cache live in the database so every Vercel instance shares them.
6. **Migrations.** Applied to the Supabase database with `python manage.py migrate`, run from a machine whose
   `.env` points at Supabase. All migrations are applied.
7. **Test accounts and sample data.** Created with `python manage.py seed_demo` (safe to run more than once).
8. **Release.** Merging into `main` triggers a new production deployment on Vercel automatically.

## Run locally

```bash
python -m venv venv
venv\Scripts\activate            # Windows (macOS/Linux: source venv/bin/activate)
pip install -r requirements.txt
copy .env.example .env           # then fill in your own database values
python manage.py migrate
python manage.py seed_demo       # optional: test accounts and sample trips
python manage.py runserver
```

Run the tests (they use a throwaway in-memory database, never the real one):

```bash
python manage.py test
```

## Branching strategy

Work branches (`feature/*`, `hardening/*`, `deploy/*`, `fix/*`) → Pull Request into `develop` → Pull Request
from `develop` into `main`. Vercel deploys `main`.

## Documents

Reports and the final SRS are in [`docs/`](docs/).
