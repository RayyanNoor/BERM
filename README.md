# BERM

A small systematic-literature-review tool for a university assignment. It follows the Rayyan workflow (review, import, screen, extract, summarise) with a simple Django implementation.

Use Python 3.11 or newer and Django 5.2. The steps below use Python 3.12. If your Python is installed without the Windows launcher, use `python -m venv .venv`.

The app includes its stylesheet. Once Python dependencies are installed, the local demo works without an internet connection.

## Setup

From this folder (the one that contains `manage.py`):

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python manage.py migrate
python manage.py seed_demo
python manage.py runserver
```

If PowerShell blocks activation, call the venv Python directly:

```powershell
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python manage.py migrate
.\.venv\Scripts\python manage.py seed_demo
.\.venv\Scripts\python manage.py runserver
```

Optional, for `/admin/`:

```powershell
python manage.py createsuperuser
```

Then open http://127.0.0.1:8000/ and log in as **demo** / **demo12345**.

Running `seed_demo` again resets that password and does not duplicate the sample studies. To start over, stop the server, delete `db.sqlite3`, then run `migrate` and `seed_demo` again.

## Presentation walkthrough

1. Open the landing page and sign in as **demo** / **demo12345**.
2. Open **Screen time and adolescent sleep**. Show the imported sample studies, screen the pending smartphone study, and open **Data extraction** to save an included study's details.
3. Open **Summary** to show the updated counts, then **Comments** to show the seeded supervisor feedback.
4. Log out and sign in as **supervisor** / **super12345**. Open the same review from the supervisor dashboard and leave a comment.

## URLs

| URL | What it is |
| --- | --- |
| `/` | Dashboard of your reviews, plus students who added you as supervisor |
| `/supervisors/` | Add or remove your supervisor |
| `/accounts/register/` | Create an account |
| `/accounts/login/` | Log in |
| `/accounts/logout/` | Log out (POST) |
| `/admin/` | Django admin |
| `/reviews/new/` | Create a review |
| `/reviews/<id>/` | Studies tab |
| `/reviews/<id>/edit/` | Edit review (owner) |
| `/reviews/<id>/delete/` | Delete a review (owner, POST) |
| `/reviews/<id>/studies/add/` | Add a study manually |
| `/reviews/<id>/studies/import/` | Import studies from an uploaded CSV, BibTeX, or RIS file |
| `/reviews/<id>/search/` | Live literature search via OpenAlex |
| `/reviews/<id>/search/add/` | Add a search result directly into the review (POST) |
| `/reviews/<id>/studies/delete-selected/` | Bulk delete selected studies (owner, POST) |
| `/reviews/<id>/studies/<study_id>/delete/` | Delete study (owner, POST) |
| `/reviews/<id>/studies/<study_id>/edit/` | Correct a study's details |
| `/reviews/<id>/screening/` | Include / exclude / maybe |
| `/reviews/<id>/extraction/` | Included studies |
| `/reviews/<id>/extraction/<study_id>/` | Extraction form |
| `/reviews/<id>/summary/` | PRISMA overview, counts, and extracted data |
| `/reviews/<id>/summary/export/` | Export filtered studies and extraction data as CSV |
| `/reviews/<id>/evidence/` | Per-reviewer quality appraisals and disagreement flags |
| `/reviews/<id>/evidence/<study_id>/appraise/` | Submit or edit quality appraisal |
| `/reviews/<id>/oversight/` | Supervisor oversight queue and team responses |
| `/reviews/<id>/members/` | Add or remove members (owner) |
| `/reviews/<id>/members/<membership_id>/remove/` | Remove member (owner, POST) |
| `/reviews/<id>/comments/` | Comments on the review or on one study |

## Feature checklist

- [x] Register, log in, and log out
- [x] Dashboard lists reviews you own or are a member of
- [x] Create, edit, and delete a review (owner), including inclusion and exclusion criteria
- [x] Add a study manually, and correct its details later
- [x] Open any study from the list to screen or change its decision
- [x] Upload a CSV file to import studies (`title,authors,year,abstract,source`)
- [x] Screen one study at a time: Include, Exclude (reason required), Maybe
- [x] Progress counter: X of Y screened
- [x] Study decision history with reviewer, timestamp, status changes, and exclusion reasons
- [x] Data extraction for included studies (sample size, methodology, key findings, notes)
- [x] Summary counts and a table of included studies
- [x] Review progress and filtered CSV export with decisions and extraction data
- [x] Per-reviewer quality appraisals for included studies and an Evidence view that flags rating disagreements
- [x] Owner can add or remove members by username or email
- [x] Members can view, add and correct studies, screen, and extract; only the owner can edit or delete the review, delete studies, and manage members
- [x] Logged-in non-members get 403
- [x] A student can add a supervisor by username or email
- [x] Supervisors can comment, endorse included studies, and request changes. Owners and screeners can respond through Oversight.
- [x] `python manage.py seed_demo` creates demo / demo12345, supervisor / super12345, and five sample studies

## CSV import

Save your studies as a UTF-8 `.csv` file (up to 5 MB). In the review, select **Import CSV**, choose the file, and click **Import**. Use one CSV record per study. The header must be `title,authors,year,abstract,source` in that order. Each study must have all five columns and a non-empty title. Leave unknown values blank while keeping their commas. Wrap fields that contain commas or line breaks in double quotes. If a record is invalid, the import saves zero studies.

```text
title,authors,year,abstract,source
"Evening smartphone use","Hale L, Guan S",2018,"Abstract text, with a comma.","10.1000/demo.sleep.1"
```

## Access

- Anonymous visitors are sent to the login page.
- The review owner can edit and delete the review, delete studies, and add or remove members.
- A member can view the review, add and import studies, correct study details, screen, and save extractions.
- Only the student who owns a review can delete it. A delete button is on the dashboard card and on the review page. Screeners and supervisors cannot delete it.
- A supervisor chosen by a member can open the review and comment. When working outside the review team, they can record oversight feedback. The owner and screeners keep control of studies and screening decisions, and the owner manages membership.
- In Oversight, each supervisor has a personal queue. The team sees which assigned supervisors still owe feedback. A supervisor linked through more than one team member counts once. Feedback from people outside the current oversight group stays visible for reference.
- Each change request has one team response. A contributor can post it, and its author or the owner can edit it. The requesting supervisor sees the response in their follow-up queue.
- Anyone else who is logged in receives 403 on that review.

People can optionally supply an email when they register. Owners can look up an existing account by username or by its saved email. For accounts with a shared email, use the exact username.

The seed also creates **supervisor** / **super12345**, already linked to the demo student, with one comment on the excluded study.

Notes typed on the extraction form are stored on the study. Sample size is text so values like `n=320` are allowed.
