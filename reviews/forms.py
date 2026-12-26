from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator

from .models import DataExtraction, QualityAppraisal, Review, ReviewComment, Study, SupervisorFeedback

INPUT_CLASS = (
    "w-full rounded-md border border-gray-300 px-3 py-2 text-sm shadow-sm "
    "focus:border-indigo-500 focus:outline-none focus:ring-1 focus:ring-indigo-500"
)


def style_form(form):
    """Add the same Tailwind classes to every text widget."""
    for field in form.fields.values():
        widget = field.widget
        if getattr(widget, "input_type", "") == "checkbox":
            continue
        existing = widget.attrs.get("class", "")
        widget.attrs["class"] = f"{INPUT_CLASS} {existing}".strip()
    return form


def clean_optional_year(value):
    """Return a publication year, or None when the cell is blank."""
    if value is None:
        return None
    if isinstance(value, int):
        year = value
    else:
        text = str(value).strip()
        if text == "":
            return None
        if not text.isdecimal():
            raise ValidationError("Enter a valid year.")
        try:
            year = int(text)
        except ValueError as exc:
            raise ValidationError("Enter a year between 1000 and 2100.") from exc
    if year < 1000 or year > 2100:
        raise ValidationError("Enter a year between 1000 and 2100.")
    return year


class StyledForm(forms.Form):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        style_form(self)


class StyledModelForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        style_form(self)


class ReviewForm(StyledModelForm):
    class Meta:
        model = Review
        fields = ["title", "description", "inclusion_criteria", "exclusion_criteria"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
            "inclusion_criteria": forms.Textarea(attrs={"rows": 4}),
            "exclusion_criteria": forms.Textarea(attrs={"rows": 4}),
        }


class StudyForm(StyledModelForm):
    class Meta:
        model = Study
        fields = ["title", "authors", "year", "abstract", "source"]
        widgets = {"abstract": forms.Textarea(attrs={"rows": 6})}

    def clean_year(self):
        try:
            return clean_optional_year(self.cleaned_data.get("year"))
        except ValidationError as exc:
            raise forms.ValidationError(exc.messages) from exc


class StudyImportForm(StyledForm):
    csv_file = forms.FileField(
        label="Study file (CSV, BibTeX, or RIS)",
        validators=[FileExtensionValidator(["csv", "bib", "ris"])],
        widget=forms.ClearableFileInput(attrs={"accept": ".csv,.bib,.ris,text/csv"}),
        help_text="Upload a UTF-8 .csv, .bib, or .ris file up to 5 MB.",
    )
    skip_duplicates = forms.BooleanField(
        required=False,
        initial=True,
        label="Skip duplicate studies (matching title or DOI/source)",
    )

    def clean_csv_file(self):
        upload = self.cleaned_data["csv_file"]
        if upload.size > 5 * 1024 * 1024:
            raise ValidationError("The file must be 5 MB or smaller.")
        try:
            return upload.read().decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValidationError("Save the file as UTF-8 and upload it again.") from exc


class ScreeningForm(StyledForm):
    exclusion_reason = forms.CharField(
        label="Exclusion reason",
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Required when you choose Exclude.",
    )


class ExtractionForm(StyledModelForm):
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 4}))
    field_order = ["sample_size", "methodology", "key_findings", "notes"]

    class Meta:
        model = DataExtraction
        fields = ["sample_size", "methodology", "key_findings"]
        widgets = {
            "methodology": forms.Textarea(attrs={"rows": 4}),
            "key_findings": forms.Textarea(attrs={"rows": 5}),
        }

    def clean(self):
        cleaned = super().clean()
        fields = ("sample_size", "methodology", "key_findings", "notes")
        if not any((cleaned.get(name) or "").strip() for name in fields):
            raise ValidationError(
                "Enter at least one detail (sample size, methodology, key findings, or notes) before saving."
            )
        return cleaned


class QualityAppraisalForm(StyledModelForm):
    class Meta:
        model = QualityAppraisal
        fields = ["design", "bias", "reporting", "rationale"]
        widgets = {"rationale": forms.Textarea(attrs={"rows": 4})}
        help_texts = {
            "design": "Is the design suitable for the research question?",
            "bias": "Does the paper address relevant sources of bias?",
            "reporting": "Are the outcomes and how they were measured reported clearly?",
            "rationale": "Cite the methods, results, or limitations that support your ratings.",
        }


class SupervisorFeedbackForm(StyledModelForm):
    class Meta:
        model = SupervisorFeedback
        fields = ["outcome", "rationale"]
        widgets = {"rationale": forms.Textarea(attrs={"rows": 4})}


class FeedbackResponseForm(StyledModelForm):
    response = forms.CharField(label="Team response", widget=forms.Textarea(attrs={"rows": 4}))

    class Meta:
        model = SupervisorFeedback
        fields = ["response"]


class LoginForm(AuthenticationForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        style_form(self)


class RegistrationForm(UserCreationForm):
    email = forms.EmailField(
        max_length=User._meta.get_field("email").max_length,
        required=False,
        help_text="Optional. Review owners can use this address to find your account.",
    )

    class Meta(UserCreationForm.Meta):
        fields = ("username", "email")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        style_form(self)

    def clean_email(self):
        email = self.cleaned_data["email"]
        if email and User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("An account already uses this email address.")
        return email


class MemberForm(StyledForm):
    identifier = forms.CharField(
        label="Username or email",
        max_length=User._meta.get_field("email").max_length,
        widget=forms.TextInput(attrs={"placeholder": "username or email"}),
    )


class SupervisorForm(StyledForm):
    identifier = forms.CharField(
        label="Supervisor username or email",
        max_length=150,
        widget=forms.TextInput(attrs={"placeholder": "username or email"}),
    )


class CommentForm(StyledModelForm):
    class Meta:
        model = ReviewComment
        fields = ["body", "study"]
        labels = {
            "body": "Comment",
            "study": "About a study (optional)",
        }
        widgets = {"body": forms.Textarea(attrs={"rows": 4})}

    def __init__(self, *args, review, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["study"].queryset = review.studies.all()
        self.fields["study"].required = False
        self.fields["study"].empty_label = "General comment on the whole review"
