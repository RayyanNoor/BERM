from django.contrib.auth.models import User
from django.db import models


class Review(models.Model):
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name="owned_reviews")
    created_at = models.DateTimeField(auto_now_add=True)
    inclusion_criteria = models.TextField(blank=True)
    exclusion_criteria = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.title


class ReviewMember(models.Model):
    class Role(models.TextChoices):
        OWNER = "owner", "Owner"
        SCREENER = "screener", "Screener"

    review = models.ForeignKey(Review, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="review_memberships")
    role = models.CharField(max_length=20, choices=Role.choices, default=Role.SCREENER)

    class Meta:
        unique_together = [("review", "user")]
        ordering = ["role", "user__username"]

    def __str__(self):
        return f"{self.user.username} ({self.role}) on {self.review}"


class Study(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        INCLUDED = "included", "Included"
        EXCLUDED = "excluded", "Excluded"
        MAYBE = "maybe", "Maybe"

    review = models.ForeignKey(Review, on_delete=models.CASCADE, related_name="studies")
    title = models.CharField(max_length=500)
    authors = models.CharField(max_length=500, blank=True)
    year = models.PositiveIntegerField(null=True, blank=True)
    abstract = models.TextField(blank=True)
    source = models.CharField(max_length=500, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    exclusion_reason = models.TextField(blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return self.title

    @property
    def source_is_url(self):
        return self.source.startswith("http://") or self.source.startswith("https://")


class ScreeningDecision(models.Model):
    study = models.ForeignKey(Study, on_delete=models.CASCADE, related_name="decisions")
    reviewer = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="screening_decisions")
    previous_status = models.CharField(max_length=20, choices=Study.Status.choices)
    status = models.CharField(max_length=20, choices=Study.Status.choices)
    exclusion_reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]


class QualityAppraisal(models.Model):
    class Rating(models.TextChoices):
        ADEQUATE = "adequate", "Adequate"
        CONCERN = "concern", "Concern"
        UNCLEAR = "unclear", "Unclear"

    study = models.ForeignKey(Study, on_delete=models.CASCADE, related_name="appraisals")
    reviewer = models.ForeignKey(User, on_delete=models.CASCADE, related_name="quality_appraisals")
    design = models.CharField("Study design", max_length=10, choices=Rating.choices)
    bias = models.CharField("Bias control", max_length=10, choices=Rating.choices)
    reporting = models.CharField("Outcome reporting", max_length=10, choices=Rating.choices)
    rationale = models.TextField()
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["study", "reviewer"], name="unique_study_appraisal_reviewer"),
        ]


class SupervisorFeedback(models.Model):
    class Outcome(models.TextChoices):
        ENDORSED = "endorsed", "Endorsed"
        CHANGES_REQUESTED = "changes_requested", "Changes requested"

    study = models.ForeignKey(Study, on_delete=models.CASCADE, related_name="supervisor_feedback")
    supervisor = models.ForeignKey(User, on_delete=models.CASCADE, related_name="study_feedback")
    outcome = models.CharField(max_length=20, choices=Outcome.choices)
    rationale = models.TextField()
    updated_at = models.DateTimeField(auto_now=True)
    response = models.TextField(blank=True)
    responded_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="supervisor_feedback_responses"
    )
    responded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["study", "supervisor"], name="unique_study_feedback_supervisor"),
        ]


class Supervision(models.Model):
    """A student chooses a user who may read their reviews and comment."""

    student = models.ForeignKey(User, on_delete=models.CASCADE, related_name="supervisor_links")
    supervisor = models.ForeignKey(User, on_delete=models.CASCADE, related_name="student_links")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("student", "supervisor")]
        ordering = ["supervisor__username"]

    def __str__(self):
        return f"{self.supervisor.username} supervises {self.student.username}"

    def clean(self):
        from django.core.exceptions import ValidationError

        if self.student_id and self.student_id == self.supervisor_id:
            raise ValidationError("You cannot add yourself as a supervisor.")


class ReviewComment(models.Model):
    review = models.ForeignKey(Review, on_delete=models.CASCADE, related_name="comments")
    author = models.ForeignKey(User, on_delete=models.CASCADE, related_name="review_comments")
    study = models.ForeignKey(
        "Study",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="comments",
    )
    body = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"Comment by {self.author.username} on {self.review}"


class DataExtraction(models.Model):
    study = models.OneToOneField(Study, on_delete=models.CASCADE, related_name="extraction")
    sample_size = models.CharField(max_length=100, blank=True)
    methodology = models.TextField(blank=True)
    key_findings = models.TextField(blank=True)
    extracted_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="extractions",
    )
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Extraction for {self.study}"
