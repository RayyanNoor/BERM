import csv
import io
import json
import urllib.error
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from reviews.models import DataExtraction, Review, ReviewMember, Study, Supervision


class WorkflowTests(TestCase):
    def setUp(self):
        call_command("seed_demo")
        self.review = Review.objects.get(title="Screen time and adolescent sleep")
        self.client.login(username="demo", password="demo12345")

    def test_supervisor_requests_changes_and_screener_responds(self):
        study = self.review.studies.filter(status=Study.Status.INCLUDED).first()
        oversight = reverse("reviews:oversight", args=[self.review.pk])
        edit = reverse("reviews:supervisor_feedback", args=[self.review.pk, study.pk])
        request = {"outcome": "changes_requested", "rationale": "Explain the sample selection."}
        self.assertEqual(self.client.post(edit, request).status_code, 403)

        self.client.login(username="supervisor", password="super12345")
        self.assertRedirects(self.client.post(edit, request), oversight)
        feedback = study.supervisor_feedback.get()
        respond = reverse("reviews:feedback_respond", args=[self.review.pk, feedback.pk])
        self.assertEqual(self.client.post(respond, {"response": "Updated."}).status_code, 403)
        self.assertContains(self.client.get(oversight, {"filter": "outstanding"}), request["rationale"])

        screener = User.objects.create_user(username="feedback-screener")
        ReviewMember.objects.create(review=self.review, user=screener)
        self.client.force_login(screener)
        self.assertRedirects(self.client.post(respond, {"response": "Added sample details."}), oversight)
        feedback.refresh_from_db()
        self.assertEqual(feedback.responded_by, screener)
        self.assertContains(self.client.get(oversight), "Awaiting follow-up from supervisor")

        self.client.login(username="supervisor", password="super12345")
        self.assertRedirects(self.client.post(edit, {"outcome": "endorsed", "rationale": "Details clarified."}), oversight)
        self.assertContains(self.client.get(oversight), "Added sample details.")
        self.assertNotContains(self.client.get(oversight, {"filter": "outstanding"}), study.title)
        self.assertEqual(study.supervisor_feedback.count(), 1)
        study.refresh_from_db()
        self.assertEqual(study.status, Study.Status.INCLUDED)

    def test_oversight_queues_are_personal_and_follow_current_assignments(self):
        study = self.review.studies.filter(status=Study.Status.INCLUDED).first()
        owner = self.review.owner
        first = User.objects.get(username="supervisor")
        second = User.objects.create_user(username="second-supervisor")
        screener = User.objects.create_user(username="team-screener")
        ReviewMember.objects.create(review=self.review, user=screener)
        second_link = Supervision.objects.create(student=screener, supervisor=second)
        Supervision.objects.create(student=owner, supervisor=second)
        Supervision.objects.create(student=owner, supervisor=screener)
        oversight = reverse("reviews:oversight", args=[self.review.pk])
        edit = reverse("reviews:supervisor_feedback", args=[self.review.pk, study.pk])
        self.client.force_login(first)
        self.assertRedirects(self.client.post(edit, {
            "outcome": "changes_requested", "rationale": "Clarify the inclusion rationale.",
        }), oversight)
        self.assertNotContains(self.client.get(oversight, {"filter": "unreviewed"}), study.title)

        self.client.force_login(second)
        self.assertContains(self.client.get(oversight, {"filter": "unreviewed"}), study.title)
        self.assertNotContains(self.client.get(oversight, {"filter": "outstanding"}), study.title)
        self.assertRedirects(self.client.post(edit, {"outcome": "endorsed", "rationale": "Looks good."}), oversight)
        feedback = study.supervisor_feedback.get(supervisor=first)
        respond = reverse("reviews:feedback_respond", args=[self.review.pk, feedback.pk])

        self.client.force_login(owner)
        self.assertContains(self.client.get(oversight), "2 of 2 assigned supervisors")
        self.assertNotContains(self.client.get(oversight, {"filter": "unreviewed"}), study.title)
        self.assertRedirects(self.client.post(respond, {"response": "Updated by the team."}), oversight)
        self.client.force_login(screener)
        self.assertEqual(self.client.post(respond, {"response": "Replace the owner's response."}).status_code, 403)

        self.client.force_login(first)
        self.assertContains(self.client.get(oversight, {"filter": "follow_up"}), study.title)
        self.client.force_login(second)
        self.assertNotContains(self.client.get(oversight, {"filter": "follow_up"}), study.title)

        second_link.delete()
        self.assertEqual(self.client.get(oversight).status_code, 200)
        Supervision.objects.filter(student=owner, supervisor=second).delete()
        self.assertEqual(self.client.get(oversight).status_code, 403)
        self.client.force_login(owner)
        self.assertContains(self.client.get(oversight), "1 of 1 assigned supervisors")
        self.assertContains(self.client.get(oversight), "Previous feedback.")
        Supervision.objects.filter(student=owner, supervisor=first).delete()
        self.assertContains(self.client.get(oversight), "No supervisors are assigned")
        self.assertNotContains(self.client.get(oversight, {"filter": "outstanding"}), study.title)
        self.assertEqual(self.client.post(respond, {"response": "Late response."}).status_code, 404)

    def test_evidence_flags_disagreements_and_keeps_appraisals_per_reviewer(self):
        study = self.review.studies.filter(status=Study.Status.INCLUDED).first()
        matrix = reverse("reviews:evidence", args=[self.review.pk])
        edit = reverse("reviews:appraisal_edit", args=[self.review.pk, study.pk])
        ratings = {"design": "adequate", "bias": "unclear", "reporting": "adequate", "rationale": "Limited detail."}
        self.assertContains(self.client.get(edit), "Your quality appraisal")
        self.assertRedirects(self.client.post(edit, ratings), matrix)
        self.assertContains(self.client.get(matrix, {"filter": "needs_review"}), study.title)

        screener = User.objects.create_user(username="second-reviewer")
        ReviewMember.objects.create(review=self.review, user=screener)
        self.client.force_login(screener)
        self.assertRedirects(self.client.post(edit, {**ratings, "bias": "concern"}), matrix)
        self.assertContains(self.client.get(matrix, {"filter": "disagreements"}), "Reviewers disagree on bias control.")
        self.assertNotContains(self.client.get(matrix, {"filter": "needs_review"}), study.title)

        self.assertRedirects(self.client.post(edit, ratings), matrix)
        self.assertEqual(study.appraisals.count(), 2)
        self.assertNotContains(self.client.get(matrix, {"filter": "disagreements"}), study.title)
        self.client.post(edit, {**ratings, "bias": "invalid"})
        self.assertEqual(study.appraisals.get(reviewer=screener).bias, "unclear")
        excluded = self.review.studies.get(status=Study.Status.EXCLUDED)
        self.assertEqual(self.client.post(
            reverse("reviews:appraisal_edit", args=[self.review.pk, excluded.pk]), ratings,
        ).status_code, 404)

        self.client.login(username="supervisor", password="super12345")
        self.assertContains(self.client.get(matrix), "Limited detail.")
        self.assertEqual(self.client.post(edit, ratings).status_code, 403)

    def test_decision_history_records_changes_and_is_readable_by_supervisor(self):
        study = self.review.studies.get(status=Study.Status.PENDING)
        url = reverse("reviews:screening", args=[self.review.pk])
        self.client.post(url, {"study_id": study.pk, "action": "excluded"})
        self.assertFalse(study.decisions.exists())
        self.client.post(url, {
            "study_id": study.pk, "action": "excluded", "exclusion_reason": "Wrong population",
        })
        self.client.post(url, {"study_id": study.pk, "action": "included"})
        latest, earlier = study.decisions.all()
        self.assertEqual(latest.previous_status, Study.Status.EXCLUDED)
        self.assertEqual(latest.status, Study.Status.INCLUDED)
        self.assertEqual(earlier.previous_status, Study.Status.PENDING)
        self.assertEqual(earlier.exclusion_reason, "Wrong population")
        self.assertEqual(earlier.reviewer.username, "demo")
        study.refresh_from_db()
        self.assertEqual(study.status, Study.Status.INCLUDED)
        self.assertEqual(study.exclusion_reason, "")

        self.client.login(username="supervisor", password="super12345")
        response = self.client.get(url, {"study": study.pk})
        self.assertContains(response, "Decision history")
        self.assertContains(response, "Wrong population")
        self.assertEqual(self.client.post(url, {"study_id": study.pk, "action": "maybe"}).status_code, 403)
        self.assertEqual(study.decisions.count(), 2)

    def test_summary_export_is_filtered_and_review_scoped(self):
        included = self.review.studies.filter(status=Study.Status.INCLUDED).first()
        included.title = "=1+1"
        included.save(update_fields=["title"])
        url = reverse("reviews:summary_export", args=[self.review.pk])
        response = self.client.get(url, {"status": "included"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response["Content-Disposition"])
        rows = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row["Status"] == "Included" for row in rows))
        self.assertEqual(rows[0]["Title"], "'=1+1")
        self.assertTrue(rows[0]["Methodology"])
        self.client.login(username="supervisor", password="super12345")
        self.assertEqual(self.client.get(url).status_code, 200)
        outsider = User.objects.create_user(username="outsider")
        self.client.force_login(outsider)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_seed_and_pages(self):
        response = self.client.get(reverse("reviews:dashboard"))
        self.assertContains(response, "Screen time and adolescent sleep")
        self.assertContains(response, "4 of 5 screened")
        self.assertContains(response, "2 included")

        detail = self.client.get(reverse("reviews:review_detail", args=[self.review.pk]))
        self.assertContains(detail, "Evening smartphone use")
        self.assertContains(detail, "Included")
        self.assertContains(detail, "Excluded")

        screening = self.client.get(reverse("reviews:screening", args=[self.review.pk]))
        self.assertContains(screening, "4 of 5 screened")
        self.assertContains(screening, "Evening smartphone use")
        self.assertContains(screening, "Inclusion criteria")

        extraction = self.client.get(reverse("reviews:extraction", args=[self.review.pk]))
        self.assertContains(extraction, "Social media, arousal")
        self.assertContains(extraction, "Not extracted yet")

        included = Study.objects.get(title__startswith="Digital media use")
        form = self.client.get(reverse("reviews:extraction_form", args=[self.review.pk, included.pk]))
        self.assertContains(form, "Sample size")

        summary = self.client.get(reverse("reviews:summary", args=[self.review.pk]))
        self.assertContains(summary, "Not extracted yet")
        self.assertContains(summary, "320")
        self.assertEqual(summary.context["counts"]["included"], 2)
        self.assertEqual(summary.context["counts"]["pending"], 1)
        self.assertEqual(len(summary.context["rows"]), 5)
        for status in Study.Status.values:
            with self.subTest(status=status):
                filtered = self.client.get(reverse("reviews:summary", args=[self.review.pk]), {"status": status})
                self.assertContains(filtered, 'href="?status=total"')
                self.assertEqual(
                    [row["study"].status for row in filtered.context["rows"]],
                    [status] * summary.context["counts"][status],
                )

        pending = Study.objects.get(status=Study.Status.PENDING)
        blocked = self.client.get(reverse("reviews:extraction_form", args=[self.review.pk, pending.pk]))
        self.assertEqual(blocked.status_code, 404)

    def test_add_import_screen_extract(self):
        add = self.client.post(
            reverse("reviews:study_add", args=[self.review.pk]),
            {
                "title": "Manual study",
                "authors": "Ada Lovelace",
                "year": "2022",
                "abstract": "Added by hand.",
                "source": "https://example.com/manual",
            },
        )
        self.assertRedirects(add, reverse("reviews:review_detail", args=[self.review.pk]))
        manual = Study.objects.get(title="Manual study")
        self.assertEqual(manual.status, Study.Status.PENDING)

        bad = self.client.post(
            reverse("reviews:study_import", args=[self.review.pk]),
            {"csv_file": SimpleUploadedFile("studies.csv", ("only,too,many,columns,here,extra\n").encode("utf-8"))},
        )
        self.assertEqual(bad.status_code, 200)
        self.assertEqual(Study.objects.filter(title="only").count(), 0)

        csv_text = (
            'title,authors,year,abstract,source\n'
            '"Quoted title","Smith, Ada",2021,"An abstract, with comma.","https://example.com/paper"\n'
        )
        imported = self.client.post(
            reverse("reviews:study_import", args=[self.review.pk]),
            {"csv_file": SimpleUploadedFile("studies.csv", (csv_text).encode("utf-8"))},
        )
        self.assertRedirects(imported, reverse("reviews:review_detail", args=[self.review.pk]))
        quoted = Study.objects.get(title="Quoted title")
        self.assertEqual(quoted.authors, "Smith, Ada")
        self.assertEqual(quoted.year, 2021)

        pending = Study.objects.get(title__startswith="Evening smartphone")
        missing_reason = self.client.post(
            reverse("reviews:screening", args=[self.review.pk]),
            {"study_id": pending.pk, "action": "excluded", "exclusion_reason": "   "},
        )
        self.assertEqual(missing_reason.status_code, 200)
        pending.refresh_from_db()
        self.assertEqual(pending.status, Study.Status.PENDING)

        decided = self.client.post(
            reverse("reviews:screening", args=[self.review.pk]),
            {"study_id": pending.pk, "action": "excluded", "exclusion_reason": "Wrong age group"},
        )
        self.assertEqual(decided.status_code, 302)
        pending.refresh_from_db()
        self.assertEqual(pending.status, Study.Status.EXCLUDED)
        self.assertEqual(pending.exclusion_reason, "Wrong age group")

        maybe = self.client.post(
            reverse("reviews:screening", args=[self.review.pk]),
            {"study_id": manual.pk, "action": "maybe", "exclusion_reason": "ignore me"},
        )
        self.assertEqual(maybe.status_code, 302)
        manual.refresh_from_db()
        self.assertEqual(manual.status, Study.Status.MAYBE)
        self.assertEqual(manual.exclusion_reason, "")

        included = self.client.post(
            reverse("reviews:screening", args=[self.review.pk]),
            {"study_id": quoted.pk, "action": "included", "exclusion_reason": ""},
        )
        self.assertEqual(included.status_code, 302)
        quoted.refresh_from_db()
        self.assertEqual(quoted.status, Study.Status.INCLUDED)

        saved = self.client.post(
            reverse("reviews:extraction_form", args=[self.review.pk, quoted.pk]),
            {
                "sample_size": "n=40",
                "methodology": "Pilot",
                "key_findings": "Small effect",
                "notes": "Check later",
            },
        )
        self.assertRedirects(
            saved,
            reverse("reviews:extraction_form", args=[self.review.pk, quoted.pk]),
        )
        extraction = DataExtraction.objects.get(study=quoted)
        self.assertEqual(extraction.sample_size, "n=40")
        self.assertEqual(extraction.extracted_by.username, "demo")
        quoted.refresh_from_db()
        self.assertEqual(quoted.notes, "Check later")

        revised = self.client.post(
            reverse("reviews:extraction_form", args=[self.review.pk, quoted.pk]),
            {"sample_size": "n=45", "methodology": "Pilot", "notes": "Verified"},
        )
        self.assertRedirects(
            revised, reverse("reviews:extraction_form", args=[self.review.pk, quoted.pk])
        )
        extraction.refresh_from_db()
        quoted.refresh_from_db()
        self.assertEqual(extraction.sample_size, "n=45")
        self.assertEqual(extraction.key_findings, "")
        self.assertEqual(quoted.notes, "Verified")

    def test_access_control(self):
        outsider = User.objects.create_user("outsider", "out@example.com", "pass-word-123")
        self.client.logout()
        self.client.login(username="outsider", password="pass-word-123")
        denied = self.client.get(reverse("reviews:review_detail", args=[self.review.pk]))
        self.assertEqual(denied.status_code, 403)
        self.assertContains(denied, "do not have access", status_code=403)

        self.client.logout()
        self.client.login(username="demo", password="demo12345")
        added = self.client.post(
            reverse("reviews:members", args=[self.review.pk]),
            {"identifier": "out@example.com"},
        )
        self.assertRedirects(added, reverse("reviews:members", args=[self.review.pk]))

        self.client.logout()
        self.client.login(username="outsider", password="pass-word-123")
        home = self.client.get(reverse("reviews:dashboard"))
        self.assertContains(home, "Screen time and adolescent sleep")
        self.assertContains(home, "Screener")
        allowed = self.client.get(reverse("reviews:screening", args=[self.review.pk]))
        self.assertEqual(allowed.status_code, 200)

        study = self.review.studies.first()
        cannot_delete = self.client.post(
            reverse("reviews:study_delete", args=[self.review.pk, study.pk])
        )
        self.assertEqual(cannot_delete.status_code, 403)
        self.assertTrue(Study.objects.filter(pk=study.pk).exists())

        cannot_remove_review = self.client.post(
            reverse("reviews:review_delete", args=[self.review.pk])
        )
        self.assertEqual(cannot_remove_review.status_code, 403)
        self.assertTrue(Review.objects.filter(pk=self.review.pk).exists())

        cannot_edit = self.client.post(
            reverse("reviews:review_edit", args=[self.review.pk]),
            {"title": "Hijacked", "description": "", "inclusion_criteria": "", "exclusion_criteria": ""},
        )
        self.assertEqual(cannot_edit.status_code, 403)
        self.review.refresh_from_db()
        self.assertEqual(self.review.title, "Screen time and adolescent sleep")

        self.client.logout()
        anonymous = self.client.get(reverse("reviews:dashboard"))
        self.assertContains(anonymous, "BERM")
        self.assertContains(anonymous, "Get started")
        self.assertContains(anonymous, "Search &amp; Import Papers")
        self.assertNotContains(anonymous, "Evening smartphone use")
        private = self.client.get(reverse("reviews:review_detail", args=[self.review.pk]))
        self.assertRedirects(private, f"{reverse('login')}?next=/reviews/{self.review.pk}/")

    def test_register_and_add_member_by_email(self):
        self.client.logout()
        register_url = reverse("register")
        registration = {
            "username": "reader",
            "email": "reader@example.com",
            "password1": "a-long-unique-password",
            "password2": "a-long-unique-password",
        }
        response = self.client.post(register_url, registration)
        self.assertRedirects(response, reverse("reviews:dashboard"))
        reader = User.objects.get(username="reader", email="reader@example.com")

        self.client.logout()
        response = self.client.post(
            register_url, {**registration, "username": "other", "email": "READER@example.com"}
        )
        self.assertFormError(response.context["form"], "email", "An account already uses this email address.")

        self.client.force_login(self.review.owner)
        members_url = reverse("reviews:members", args=[self.review.pk])
        response = self.client.post(members_url, {"identifier": "READER@example.com"})
        self.assertRedirects(response, members_url)
        membership = self.review.memberships.get(user=reader)
        self.assertEqual(membership.role, ReviewMember.Role.SCREENER)
        self.assertRedirects(
            self.client.post(reverse("reviews:member_remove", args=[self.review.pk, membership.pk])),
            members_url,
        )
        self.client.force_login(reader)
        self.assertEqual(self.client.get(members_url).status_code, 403)

    def test_shared_email_requires_exact_username(self):
        for username in ("first", "second"):
            User.objects.create_user(username, "shared@example.com")
        response = self.client.post(
            reverse("reviews:members", args=[self.review.pk]),
            {"identifier": "shared@example.com"},
        )
        self.assertFormError(
            response.context["form"], "identifier", "More than one account matches. Enter the exact username."
        )
        self.assertEqual(self.review.memberships.count(), 1)

    def test_bulk_delete_is_owner_only_and_scoped_to_review(self):
        url = reverse("reviews:study_bulk_delete", args=[self.review.pk])
        selected = list(self.review.studies.order_by("pk")[:2])
        other = Review.objects.create(owner=self.review.owner, title="Other review")
        outside = Study.objects.create(review=other, title="Keep this study")
        payload = {"study_ids": ",".join(str(study.pk) for study in [*selected, outside])}

        self.client.force_login(User.objects.get(username="supervisor"))
        self.assertEqual(self.client.post(url, payload).status_code, 403)
        self.assertEqual(self.review.studies.count(), 5)

        self.client.force_login(self.review.owner)
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertRedirects(self.client.post(url, payload), reverse("reviews:review_detail", args=[self.review.pk]))
        self.assertFalse(Study.objects.filter(pk__in=[study.pk for study in selected]).exists())
        self.assertEqual(self.review.studies.count(), 3)
        self.assertTrue(Study.objects.filter(pk=outside.pk).exists())

    def test_csv_errors_reject_entire_import(self):
        import_url = reverse("reviews:study_import", args=[self.review.pk])
        valid_record = 'Valid paper,Author,2020,"Two\nlines",journal\n'
        header = "title,authors,year,abstract,source\n"
        for invalid_file in ("Actual,Detected\npumpkin,banana\n", "value\n70\n", valid_record):
            upload = SimpleUploadedFile("unrelated.csv", invalid_file.encode("utf-8"))
            response = self.client.post(import_url, {"csv_file": upload})
            self.assertContains(response, "Line 1: expected CSV header: title,authors,year,abstract,source.")
            self.assertEqual(self.review.studies.count(), 5)
        for invalid_record, error in (
            ("Title", "expected exactly 5 columns."),
            ('"Unclosed', "invalid CSV"),
            ("Bad year,,²,,", "Enter a valid year."),
            ("Bad year,," + "9" * 5000 + ",,", "Enter a year between 1000 and 2100."),
        ):
            with self.subTest(error=error):
                response = self.client.post(import_url, {"csv_file": SimpleUploadedFile("studies.csv", (header + valid_record + invalid_record).encode("utf-8"))})
                self.assertContains(response, f"Line 4: {error}")
                self.assertEqual(self.review.studies.count(), 5)
        response = self.client.post(import_url, {"csv_file": SimpleUploadedFile("studies.csv", ("\ufeff" + header + valid_record + "Title,,,,").encode("utf-8"))})
        self.assertRedirects(response, reverse("reviews:review_detail", args=[self.review.pk]))
        self.assertEqual(self.review.studies.get(title="Valid paper").abstract, "Two\nlines")
        self.assertTrue(self.review.studies.filter(title="Title").exists())

    def test_supervisor_can_comment_and_cannot_change_studies(self):
        from reviews.models import ReviewComment, Supervision

        self.client.logout()
        self.client.login(username="supervisor", password="super12345")
        home = self.client.get(reverse("reviews:dashboard"))
        self.assertContains(home, "Students you supervise")
        self.assertContains(home, "demo")
        self.assertContains(home, "Screen time and adolescent sleep")

        detail = self.client.get(reverse("reviews:review_detail", args=[self.review.pk]))
        self.assertContains(detail, "viewing this review as a supervisor")
        self.assertNotContains(detail, "Add study")

        blocked = self.client.post(
            reverse("reviews:screening", args=[self.review.pk]),
            {"study_id": self.review.studies.first().pk, "action": "included", "exclusion_reason": ""},
        )
        self.assertEqual(blocked.status_code, 403)

        blocked_add = self.client.get(reverse("reviews:study_add", args=[self.review.pk]))
        self.assertEqual(blocked_add.status_code, 403)

        blocked_edit = self.client.get(
            reverse("reviews:study_edit", args=[self.review.pk, self.review.studies.first().pk])
        )
        self.assertEqual(blocked_edit.status_code, 403)

        blocked_delete = self.client.post(reverse("reviews:review_delete", args=[self.review.pk]))
        self.assertEqual(blocked_delete.status_code, 403)
        self.assertTrue(Review.objects.filter(pk=self.review.pk).exists())

        commented = self.client.post(
            reverse("reviews:comment_create", args=[self.review.pk]),
            {"body": "Narrow the maybe study before you include it.", "study": ""},
        )
        self.assertRedirects(commented, reverse("reviews:comments", args=[self.review.pk]))
        self.assertTrue(
            ReviewComment.objects.filter(review=self.review, body__startswith="Narrow the maybe").exists()
        )

        self.client.logout()
        self.client.login(username="demo", password="demo12345")
        visible = self.client.get(reverse("reviews:comments", args=[self.review.pk]))
        self.assertContains(visible, "Narrow the maybe study")

        link = Supervision.objects.get(student__username="demo", supervisor__username="supervisor")
        removed = self.client.post(reverse("reviews:supervisor_remove", args=[link.pk]))
        self.assertRedirects(removed, reverse("reviews:supervisors"))

        self.client.logout()
        self.client.login(username="supervisor", password="super12345")
        denied = self.client.get(reverse("reviews:review_detail", args=[self.review.pk]))
        self.assertEqual(denied.status_code, 403)

        self.client.logout()
        self.client.login(username="demo", password="demo12345")
        own = self.client.post(reverse("reviews:supervisors"), {"identifier": "demo"})
        self.assertEqual(own.status_code, 200)
        self.assertContains(own, "cannot add yourself")

    def test_owner_deletes_review_and_student_can_edit_study(self):
        home = self.client.get(reverse("reviews:dashboard"))
        self.assertContains(home, reverse("reviews:review_delete", args=[self.review.pk]))

        study = self.review.studies.get(status=Study.Status.PENDING)
        edited = self.client.post(
            reverse("reviews:study_edit", args=[self.review.pk, study.pk]),
            {
                "title": "Evening smartphone use, corrected",
                "authors": "Hale L",
                "year": "2018",
                "abstract": study.abstract,
                "source": study.source,
            },
        )
        self.assertRedirects(edited, reverse("reviews:review_detail", args=[self.review.pk]))
        study.refresh_from_db()
        self.assertEqual(study.title, "Evening smartphone use, corrected")
        self.assertEqual(study.status, Study.Status.PENDING)

        extra = Review.objects.create(title="Throwaway review", owner=self.review.owner)
        removed = self.client.post(reverse("reviews:review_delete", args=[extra.pk]))
        self.assertRedirects(removed, reverse("reviews:dashboard"))
        self.assertFalse(Review.objects.filter(pk=extra.pk).exists())


    def test_bibtex_ris_import_and_duplicate_skipping(self):
        bib = SimpleUploadedFile(
            "refs.bib",
            (
                "@article{hale2018,\n"
                "  title={Blue Light and Sleep Quality},\n"
                "  author={Hale, L. and Guan, S.},\n"
                "  year={2018},\n"
                "  doi={10.1000/bib.1}\n"
                "}\n"
                "@article{dup2018,\n"
                "  title={Blue Light and Sleep Quality},\n"
                "  author={Hale, L.},\n"
                "  year={2018}\n"
                "}\n"
            ).encode("utf-8"),
            content_type="text/plain",
        )
        res_bib = self.client.post(
            reverse("reviews:study_import", args=[self.review.pk]),
            {"csv_file": bib, "skip_duplicates": True},
        )
        self.assertRedirects(res_bib, reverse("reviews:review_detail", args=[self.review.pk]))
        self.assertEqual(self.review.studies.filter(title="Blue Light and Sleep Quality").count(), 1)

        ris = SimpleUploadedFile(
            "refs.ris",
            (
                "TY  - JOUR\n"
                "TI  - Circadian Timing in Teens\n"
                "AU  - Doe, J.\n"
                "PY  - 2021\n"
                "DO  - 10.1000/ris.1\n"
                "ER  -\n"
            ).encode("utf-8"),
            content_type="text/plain",
        )
        res_ris = self.client.post(
            reverse("reviews:study_import", args=[self.review.pk]),
            {"csv_file": ris, "skip_duplicates": True},
        )
        self.assertRedirects(res_ris, reverse("reviews:review_detail", args=[self.review.pk]))
        self.assertTrue(self.review.studies.filter(title="Circadian Timing in Teens", year=2021).exists())

    def test_study_search_filter(self):
        filtered = self.client.get(
            reverse("reviews:review_detail", args=[self.review.pk]),
            {"q": "smartphone", "status": Study.Status.PENDING},
        )
        self.assertEqual(filtered.status_code, 200)
        self.assertContains(filtered, "Evening smartphone use")


    def test_literature_search_and_add_from_openalex(self):
        mock_payload = {
            "results": [
                {
                    "display_name": "Screen exposure and circadian rhythm in teens",
                    "authorships": [{"author": {"display_name": "Alice Smith"}}],
                    "publication_year": 2022,
                    "abstract_inverted_index": {"Teen": [0], "sleep": [1], "study.": [2]},
                    "doi": "https://doi.org/10.1000/openalex.1",
                    "cited_by_count": 14,
                    "primary_location": {"source": {"display_name": "Sleep Health"}},
                }
            ]
        }

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(mock_payload).encode("utf-8")

        with patch("urllib.request.urlopen", return_value=FakeResponse()):
            res = self.client.get(
                reverse("reviews:literature_search", args=[self.review.pk]),
                {"q": "circadian teens", "year_from": "2020"},
            )
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Screen exposure and circadian rhythm in teens")
        self.assertContains(res, "Teen sleep study.")

        add_res = self.client.post(
            reverse("reviews:literature_search_add", args=[self.review.pk]),
            {
                "title": "Screen exposure and circadian rhythm in teens",
                "authors": "Alice Smith",
                "year": "2022",
                "abstract": "Teen sleep study.",
                "source": "https://doi.org/10.1000/openalex.1",
                "q": "circadian teens",
            },
        )
        self.assertEqual(add_res.status_code, 302)
        self.assertTrue(
            self.review.studies.filter(
                title="Screen exposure and circadian rhythm in teens",
                year=2022,
            ).exists()
        )

        with patch("urllib.request.urlopen", return_value=FakeResponse()):
            res_after = self.client.get(
                reverse("reviews:literature_search", args=[self.review.pk]),
                {"q": "circadian teens"},
            )
        self.assertContains(res_after, "Already in review")

    def test_literature_search_handles_network_error(self):
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("offline")):
            res = self.client.get(
                reverse("reviews:literature_search", args=[self.review.pk]),
                {"q": "sleep"},
            )
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Could not reach OpenAlex")


    def test_extraction_rejects_empty_submit_and_shows_preview(self):
        study = self.review.studies.filter(status=Study.Status.INCLUDED).first()
        DataExtraction.objects.filter(study=study).delete()
        study.notes = ""
        study.save(update_fields=["notes"])

        empty_res = self.client.post(
            reverse("reviews:extraction_form", args=[self.review.pk, study.pk]),
            {"sample_size": "  ", "methodology": "", "key_findings": "", "notes": ""},
        )
        self.assertEqual(empty_res.status_code, 200)
        self.assertContains(empty_res, "Enter at least one detail")
        self.assertFalse(DataExtraction.objects.filter(study=study).exists())

        saved = self.client.post(
            reverse("reviews:extraction_form", args=[self.review.pk, study.pk]),
            {"sample_size": "n=320", "key_findings": "Reduced sleep duration"},
        )
        self.assertEqual(saved.status_code, 302)

        list_res = self.client.get(reverse("reviews:extraction", args=[self.review.pk]))
        self.assertContains(list_res, "n=320")
        self.assertContains(list_res, "Reduced sleep duration")


    def test_supervisors_handles_unknown_user_without_500(self):
        res = self.client.post(
            reverse("reviews:supervisors"),
            {"identifier": "nonexistent@example.com"},
        )
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "No user with that username or email.")
