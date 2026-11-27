from django.contrib.auth.models import User
from django.core.management.base import BaseCommand

from reviews.models import DataExtraction, Review, ReviewComment, ReviewMember, Study, Supervision


class Command(BaseCommand):
    help = "Create the demo user (demo / demo12345) and a review with sample studies."

    def handle(self, *args, **options):
        user, _created = User.objects.get_or_create(
            username="demo",
            defaults={"email": "demo@example.com"},
        )
        user.email = "demo@example.com"
        user.set_password("demo12345")
        user.save()

        review, _created = Review.objects.get_or_create(
            owner=user,
            title="Screen time and adolescent sleep",
            defaults={
                "description": "A demo systematic review for trying screening and data extraction.",
                "inclusion_criteria": (
                    "Empirical study of adolescents (about 12–18 years).\n"
                    "Measures screen, phone, or social media use.\n"
                    "Reports a sleep outcome (duration, quality, or sleepiness).\n"
                    "Published from 2015 onward."
                ),
                "exclusion_criteria": (
                    "Review, editorial, or protocol with no primary data.\n"
                    "Adult or younger-child samples only.\n"
                    "Sleep is not an outcome.\n"
                    "Full text not available in English."
                ),
            },
        )
        ReviewMember.objects.get_or_create(
            review=review,
            user=user,
            defaults={"role": ReviewMember.Role.OWNER},
        )

        supervisor = self._supervisor_user()
        Supervision.objects.get_or_create(student=user, supervisor=supervisor)

        if review.studies.exists():
            self._ensure_comment(review, supervisor)
            self.stdout.write(
                self.style.SUCCESS(
                    "Demo user is ready (password reset to demo12345). "
                    "Supervisor login: supervisor / super12345. "
                    "The sample review already has studies, so none were added."
                )
            )
            return

        Study.objects.create(
            review=review,
            title="Evening smartphone use and sleep duration in high-school students",
            authors="Hale L; Guan S",
            year=2018,
            abstract=(
                "Cross-sectional survey of 1,200 students aged 14–17. "
                "Self-reported phone use after 9pm was associated with about "
                "28 fewer minutes of sleep on school nights."
            ),
            source="10.1000/demo.sleep.1",
            status=Study.Status.PENDING,
        )
        included = Study.objects.create(
            review=review,
            title="Social media, arousal, and sleep quality in adolescents",
            authors="Carter B; Rees P; Hale L",
            year=2016,
            abstract=(
                "Prospective diary study. Night-time social media use predicted "
                "poorer sleep quality on the PSQI, independent of total screen time."
            ),
            source="10.1000/demo.sleep.2",
            status=Study.Status.INCLUDED,
            notes="Include in the narrative synthesis.",
        )
        DataExtraction.objects.create(
            study=included,
            sample_size="320",
            methodology="Prospective diary over 14 nights, PSQI at follow-up.",
            key_findings="Night-time social media use was associated with worse sleep quality after adjusting for total screen time.",
            extracted_by=user,
        )
        Study.objects.create(
            review=review,
            title="Digital media use and insufficient sleep among US teens",
            authors="Twenge JM; Campbell WK",
            year=2018,
            abstract=(
                "Large survey reporting a dose-response pattern between daily "
                "digital-media hours and the share of teens sleeping under seven hours."
            ),
            source="10.1000/demo.sleep.3",
            status=Study.Status.INCLUDED,
        )
        Study.objects.create(
            review=review,
            title="Adolescent well-being and digital screen time: a population study",
            authors="Orben A; Przybylski AK",
            year=2019,
            abstract=(
                "Population dataset focused on well-being scales. Sleep duration "
                "appears only as a secondary covariate in a supplement."
            ),
            source="10.1000/demo.sleep.4",
            status=Study.Status.EXCLUDED,
            exclusion_reason="Sleep was not a primary outcome.",
        )
        Study.objects.create(
            review=review,
            title="Night-time phone notifications and next-day sleepiness",
            authors="Hisler G; Twenge JM; Krizan Z",
            year=2020,
            abstract=(
                "Pilot study (n=40) using phone logs. Notification counts correlated "
                "with next-day sleepiness, but the sample is small."
            ),
            source="10.1000/demo.sleep.5",
            status=Study.Status.MAYBE,
        )

        self._ensure_comment(review, supervisor)
        self.stdout.write(
            self.style.SUCCESS(
                "Demo ready. Log in as demo / demo12345. "
                "Supervisor login: supervisor / super12345."
            )
        )

    def _supervisor_user(self):
        supervisor, _created = User.objects.get_or_create(
            username="supervisor",
            defaults={"email": "supervisor@example.com"},
        )
        supervisor.email = "supervisor@example.com"
        supervisor.set_password("super12345")
        supervisor.save()
        return supervisor

    def _ensure_comment(self, review, supervisor):
        if review.comments.filter(author=supervisor).exists():
            return
        study = review.studies.filter(status=Study.Status.EXCLUDED).first()
        ReviewComment.objects.create(
            review=review,
            author=supervisor,
            study=study,
            body=(
                "The exclusion reason matches the protocol if sleep has to be a "
                "primary outcome. Say that explicitly in the report, and check the "
                "maybe study before you include it."
            ),
        )
