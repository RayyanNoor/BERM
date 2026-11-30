from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from reviews.models import DataExtraction, Review, ReviewMember, Study


class WorkflowTests(TestCase):
    def setUp(self):
        call_command("seed_demo")
        self.review = Review.objects.get(title="Screen time and adolescent sleep")
        self.client.login(username="demo", password="demo12345")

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

    def test_supervisor_can_read_and_comment_only(self):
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
