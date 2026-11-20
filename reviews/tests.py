from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from reviews.models import DataExtraction, Review, Study


class WorkflowTests(TestCase):
    def setUp(self):
        call_command("seed_demo")
        self.review = Review.objects.get(title="Screen time and adolescent sleep")
        self.client.login(username="demo", password="demo12345")

    def test_seed_and_pages(self):
        response = self.client.get(reverse("reviews:dashboard"))
        self.assertContains(response, "Screen time and adolescent sleep")
        self.assertContains(response, "5 studies")
        self.assertContains(response, "4 screened")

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
            {"csv_text": "only,too,many,columns,here,extra\n"},
        )
        self.assertEqual(bad.status_code, 200)
        self.assertEqual(Study.objects.filter(title="only").count(), 0)

        csv_text = (
            'title,authors,year,abstract,source\n'
            '"Quoted title","Smith, Ada",2021,"An abstract, with comma.","https://example.com/paper"\n'
        )
        imported = self.client.post(
            reverse("reviews:study_import", args=[self.review.pk]),
            {"csv_text": csv_text},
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

        cannot_edit = self.client.post(
            reverse("reviews:review_edit", args=[self.review.pk]),
            {"title": "Hijacked", "description": "", "inclusion_criteria": "", "exclusion_criteria": ""},
        )
        self.assertEqual(cannot_edit.status_code, 403)
        self.review.refresh_from_db()
        self.assertEqual(self.review.title, "Screen time and adolescent sleep")

        self.client.logout()
        anonymous = self.client.get(reverse("reviews:dashboard"))
        self.assertRedirects(anonymous, f"{reverse('login')}?next=/")
