import csv
import io
import json
import re
import urllib.error
import urllib.parse
import urllib.request

from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Prefetch, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .forms import (
    CommentForm,
    ExtractionForm,
    FeedbackResponseForm,
    MemberForm,
    QualityAppraisalForm,
    RegistrationForm,
    ReviewForm,
    ScreeningForm,
    StudyForm,
    StudyImportForm,
    SupervisorFeedbackForm,
    SupervisorForm,
    clean_optional_year,
)
from .models import (
    DataExtraction, QualityAppraisal, Review, ReviewComment, ReviewMember,
    ScreeningDecision, Study, Supervision, SupervisorFeedback,
)


def user_can_contribute(user, review):
    """Owners and screeners can change studies."""
    return review.owner_id == user.id or review.memberships.filter(user=user).exists()


def oversight_supervisors(review):
    member_ids = review.memberships.values_list("user_id", flat=True)
    return User.objects.filter(is_active=True).filter(
        Q(student_links__student_id=review.owner_id)
        | Q(student_links__student_id__in=member_ids)
    ).exclude(Q(pk=review.owner_id) | Q(pk__in=member_ids)).distinct()


def user_can_view_review(user, review):
    return user_can_contribute(user, review) or oversight_supervisors(review).filter(pk=user.pk).exists()


def get_review_for_member(user, pk):
    """Return the review for a member or for a supervisor of someone on it."""
    review = get_object_or_404(Review, pk=pk)
    if not user_can_view_review(user, review):
        raise PermissionDenied("You do not have access to this review.")
    return review


def require_owner(user, review):
    if review.owner_id != user.id:
        raise PermissionDenied("Only the review owner can do that.")
    return review


def require_contributor(user, review):
    if not user_can_contribute(user, review):
        raise PermissionDenied(
            "Only the owner and screeners can change studies in this review."
        )
    return review


def ensure_owner_membership(review):
    membership, _created = ReviewMember.objects.get_or_create(
        review=review,
        user=review.owner,
        defaults={"role": ReviewMember.Role.OWNER},
    )
    if membership.role != ReviewMember.Role.OWNER:
        membership.role = ReviewMember.Role.OWNER
        membership.save(update_fields=["role"])
    return membership


def review_context(user, review, active_tab):
    can_contribute = user_can_contribute(user, review)
    return {
        "review": review,
        "active_tab": active_tab,
        "is_owner": review.owner_id == user.id,
        "can_contribute": can_contribute,
        "supervisor_only": not can_contribute,
        "comment_count": review.comments.count(),
    }


def review_rows_for(user):
    reviews = (
        Review.objects.filter(Q(owner=user) | Q(memberships__user=user))
        .select_related("owner")
        .distinct()
        .order_by("-created_at")
    )
    rows = []
    for review in reviews:
        counts = status_counts(review)
        if review.owner_id == user.id:
            role = "Owner"
        else:
            role = "Screener"
        rows.append(
            {
                "review": review,
                "role": role,
                "total": counts["total"],
                "screened": counts["total"] - counts["pending"],
                "included": counts["included"],
                "excluded": counts["excluded"],
                "maybe": counts["maybe"],
            }
        )
    return rows


def safe_review_next(review, raw_next):
    """Only follow a next URL that stays on this review."""
    if not raw_next or not raw_next.startswith(f"/reviews/{review.pk}/"):
        return None
    if "\\" in raw_next or raw_next.startswith("//"):
        return None
    return raw_next


def status_counts(review):
    counts = {"total": 0, "pending": 0, "included": 0, "excluded": 0, "maybe": 0}
    for status in review.studies.values_list("status", flat=True):
        counts["total"] += 1
        counts[status] = counts.get(status, 0) + 1
    return counts


def has_extracted_content(study, extraction):
    parts = [study.notes]
    if extraction is not None:
        parts.extend([extraction.sample_size, extraction.methodology, extraction.key_findings])
    return any((part or "").strip() for part in parts)


def included_rows(review):
    studies = list(review.studies.filter(status=Study.Status.INCLUDED).order_by("id"))
    extractions = {
        item.study_id: item
        for item in DataExtraction.objects.filter(study__in=studies).select_related("extracted_by")
    }
    rows = []
    for study in studies:
        extraction = extractions.get(study.id)
        rows.append(
            {
                "study": study,
                "extraction": extraction,
                "has_data": has_extracted_content(study, extraction),
            }
        )
    return rows


def parse_study_bib(text):
    """Parse BibTeX entries into study payloads."""
    parsed = []
    errors = []
    entries = re.split(r"(?=@\w+\s*\{)", text.strip())
    for idx, entry in enumerate(entries, start=1):
        entry = entry.strip()
        if not entry or not entry.startswith("@"):
            continue
        fields = {}
        for match in re.finditer(
            r"(\w+)\s*=\s*(?:\{((?:[^{}]|\{[^{}]*\})*)\}|\"([^\"]*)\"|(\d+))",
            entry,
            re.DOTALL,
        ):
            key = match.group(1).lower()
            val = match.group(2) if match.group(2) is not None else (match.group(3) if match.group(3) is not None else match.group(4))
            fields[key] = re.sub(r"\s+", " ", (val or "").strip())
        title = fields.get("title", "")
        if not title:
            errors.append(f"Entry {idx}: Title is required.")
            continue
        try:
            year = clean_optional_year(fields.get("year", ""))
        except ValidationError as exc:
            errors.append(f"Entry {idx}: {exc.messages[0]}")
            continue
        source = fields.get("doi") or fields.get("url") or fields.get("journal") or fields.get("booktitle") or ""
        parsed.append({
            "line": idx,
            "title": title,
            "authors": fields.get("author", ""),
            "year": year,
            "abstract": fields.get("abstract", ""),
            "source": source,
        })
    return parsed, errors


def parse_study_ris(text):
    """Parse RIS records into study payloads."""
    parsed = []
    errors = []
    records = re.split(r"^ER\s*-.*$", text, flags=re.MULTILINE)
    for idx, record in enumerate(records, start=1):
        lines = [line.strip() for line in record.splitlines() if line.strip()]
        if not any(re.match(r"^[A-Z0-9]{2}\s*-", line) for line in lines):
            continue
        authors = []
        title = ""
        year_raw = ""
        abstract = ""
        source = ""
        for line in lines:
            match = re.match(r"^([A-Z0-9]{2})\s*-\s*(.*)$", line)
            if not match:
                continue
            tag, val = match.group(1), match.group(2).strip()
            if tag in ("TI", "T1") and not title:
                title = val
            elif tag in ("AU", "A1"):
                authors.append(val)
            elif tag in ("PY", "Y1") and not year_raw:
                year_match = re.search(r"\d{4}", val)
                if year_match:
                    year_raw = year_match.group(0)
            elif tag in ("AB", "N2") and not abstract:
                abstract = val
            elif tag in ("DO", "UR") and not source:
                source = val
        if not title:
            errors.append(f"Record {idx}: Title is required.")
            continue
        try:
            year = clean_optional_year(year_raw)
        except ValidationError as exc:
            errors.append(f"Record {idx}: {exc.messages[0]}")
            continue
        parsed.append({
            "line": idx,
            "title": title,
            "authors": "; ".join(authors),
            "year": year,
            "abstract": abstract,
            "source": source,
        })
    return parsed, errors


def filter_duplicate_studies(review, parsed):
    """Return (unique_payloads, skipped_count) by matching normalized title or non-empty source."""
    existing_titles = {t.strip().lower() for t in review.studies.values_list("title", flat=True)}
    existing_sources = {s.strip().lower() for s in review.studies.values_list("source", flat=True) if s.strip()}
    unique = []
    skipped = 0
    for payload in parsed:
        norm_title = payload["title"].strip().lower()
        norm_source = payload["source"].strip().lower()
        if norm_title in existing_titles or (norm_source and norm_source in existing_sources):
            skipped += 1
            continue
        existing_titles.add(norm_title)
        if norm_source:
            existing_sources.add(norm_source)
        unique.append(payload)
    return unique, skipped


def parse_study_csv(text):
    """Turn CSV text into study field dicts. Returns (rows, error messages)."""
    rows = []
    errors = []
    reader = csv.reader(io.StringIO(text.lstrip("\ufeff"), newline=""), strict=True)
    columns = ["title", "authors", "year", "abstract", "source"]
    checked_header = False
    while True:
        line_no = reader.line_num + 1
        try:
            row = next(reader, None)
        except csv.Error as exc:
            errors.append(f"Line {line_no}: invalid CSV ({exc}).")
            break
        if row is None:
            break
        if not row or (len(row) == 1 and not row[0].strip()):
            continue
        cells = [cell.strip() for cell in row]
        if not checked_header:
            checked_header = True
            if [cell.lower() for cell in cells] != columns:
                return [], [f"Line {line_no}: expected CSV header: {','.join(columns)}."]
            continue
        if len(cells) != len(columns):
            errors.append(f"Line {line_no}: expected exactly 5 columns.")
            continue
        title, authors, year_raw, abstract, source = cells
        if not title:
            errors.append(f"Line {line_no}: title is required.")
            continue
        try:
            year = clean_optional_year(year_raw)
        except ValidationError as exc:
            errors.append(f"Line {line_no}: {exc.messages[0]}")
            continue
        rows.append(
            {
                "line": line_no,
                "title": title,
                "authors": authors,
                "year": year,
                "abstract": abstract,
                "source": source,
            }
        )
    return rows, errors


def find_user(identifier):
    try:
        return User.objects.get(username=identifier)
    except User.DoesNotExist:
        pass
    for lookup in ({"username__iexact": identifier}, {"email__iexact": identifier}):
        try:
            return User.objects.get(**lookup)
        except User.DoesNotExist:
            continue
        except User.MultipleObjectsReturned as exc:
            raise ValidationError(
                "More than one account matches. Enter the exact username."
            ) from exc
    raise ValidationError("No user with that username or email.")


def register(request):
    if request.user.is_authenticated:
        return redirect("reviews:dashboard")
    form = RegistrationForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        login(request, user)
        messages.success(request, "Account created.")
        return redirect("reviews:dashboard")
    return render(request, "registration/register.html", {"form": form})


def dashboard(request):
    if not request.user.is_authenticated:
        return render(
            request,
            "reviews/landing.html",
            {
                "stats": {
                    "reviews": Review.objects.count(),
                    "studies": Study.objects.count(),
                    "decisions": ScreeningDecision.objects.count(),
                    "researchers": User.objects.count(),
                }
            },
        )
    student_groups = []
    links = (
        Supervision.objects.filter(supervisor=request.user)
        .select_related("student")
        .order_by("student__username")
    )
    for link in links:
        student_groups.append(
            {
                "student": link.student,
                "reviews": review_rows_for(link.student),
            }
        )
    return render(
        request,
        "reviews/dashboard.html",
        {
            "review_rows": review_rows_for(request.user),
            "student_groups": student_groups,
            "my_supervisors": Supervision.objects.filter(student=request.user).select_related(
                "supervisor"
            ),
        },
    )


@login_required
def supervisors(request):
    form = SupervisorForm()
    if request.method == "POST":
        form = SupervisorForm(request.POST)
        if form.is_valid():
            try:
                chosen = find_user(form.cleaned_data["identifier"])
            except ValidationError as exc:
                form.add_error("identifier", exc)
            else:
                if chosen.id == request.user.id:
                    form.add_error("identifier", "You cannot add yourself as a supervisor.")
                elif Supervision.objects.filter(student=request.user, supervisor=chosen).exists():
                    form.add_error("identifier", f"{chosen.username} is already your supervisor.")
                else:
                    Supervision.objects.create(student=request.user, supervisor=chosen)
                    messages.success(
                        request,
                        f"{chosen.username} can now read your reviews and leave comments.",
                    )
                    return redirect("reviews:supervisors")
    return render(
        request,
        "reviews/supervisors.html",
        {
            "form": form,
            "links": Supervision.objects.filter(student=request.user).select_related("supervisor"),
        },
    )


@login_required
@require_POST
def supervisor_remove(request, pk):
    link = get_object_or_404(Supervision, pk=pk, student=request.user)
    username = link.supervisor.username
    link.delete()
    messages.success(request, f"Removed {username} as your supervisor.")
    return redirect("reviews:supervisors")


@login_required
def review_create(request):
    form = ReviewForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        review = form.save(commit=False)
        review.owner = request.user
        with transaction.atomic():
            review.save()
            ensure_owner_membership(review)
        messages.success(request, "Review created.")
        return redirect("reviews:review_detail", pk=review.pk)
    return render(request, "reviews/review_form.html", {"form": form, "is_edit": False})


@login_required
def review_edit(request, pk):
    review = get_review_for_member(request.user, pk)
    require_owner(request.user, review)
    form = ReviewForm(request.POST or None, instance=review)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Review updated.")
        return redirect("reviews:review_detail", pk=review.pk)
    return render(
        request,
        "reviews/review_form.html",
        {"form": form, "is_edit": True, "review": review},
    )


@login_required
@require_POST
def review_delete(request, pk):
    review = get_review_for_member(request.user, pk)
    require_owner(request.user, review)
    title = review.title
    review.delete()
    messages.success(request, f'Deleted review "{title}".')
    return redirect("reviews:dashboard")


@login_required
def review_detail(request, pk):
    review = get_review_for_member(request.user, pk)
    studies = review.studies.all()
    q = request.GET.get("q", "").strip()
    status_filter = request.GET.get("status", "").strip()
    if q:
        studies = studies.filter(
            Q(title__icontains=q)
            | Q(authors__icontains=q)
            | Q(abstract__icontains=q)
            | Q(source__icontains=q)
        )
    if status_filter in Study.Status.values:
        studies = studies.filter(status=status_filter)
    context = review_context(request.user, review, "studies")
    context["studies"] = studies
    context["q"] = q
    context["status_filter"] = status_filter
    context["status_choices"] = Study.Status.choices
    return render(request, "reviews/review_detail.html", context)


@login_required
def study_add(request, pk):
    review = get_review_for_member(request.user, pk)
    require_contributor(request.user, review)
    form = StudyForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        study = form.save(commit=False)
        study.review = review
        study.save()
        messages.success(request, "Study added.")
        return redirect("reviews:review_detail", pk=review.pk)
    context = review_context(request.user, review, "studies")
    context["form"] = form
    context["is_edit"] = False
    return render(request, "reviews/study_form.html", context)


@login_required
def study_edit(request, pk, study_pk):
    review = get_review_for_member(request.user, pk)
    require_contributor(request.user, review)
    study = get_object_or_404(Study, pk=study_pk, review=review)
    form = StudyForm(request.POST or None, instance=study)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Study updated.")
        return redirect("reviews:review_detail", pk=review.pk)
    context = review_context(request.user, review, "studies")
    context["form"] = form
    context["study"] = study
    context["is_edit"] = True
    return render(request, "reviews/study_form.html", context)


@login_required
def study_import(request, pk):
    review = get_review_for_member(request.user, pk)
    require_contributor(request.user, review)
    form = StudyImportForm(request.POST, request.FILES) if request.method == "POST" else StudyImportForm()
    if request.method == "POST" and form.is_valid():
        raw_text = form.cleaned_data["csv_file"]
        filename = request.FILES["csv_file"].name.lower()
        if filename.endswith(".bib"):
            parsed, errors = parse_study_bib(raw_text)
        elif filename.endswith(".ris"):
            parsed, errors = parse_study_ris(raw_text)
        else:
            parsed, errors = parse_study_csv(raw_text)
        if not errors:
            for payload in parsed:
                study = Study(
                    review=review,
                    title=payload["title"],
                    authors=payload["authors"],
                    year=payload["year"],
                    abstract=payload["abstract"],
                    source=payload["source"],
                )
                try:
                    study.full_clean()
                except ValidationError as exc:
                    errors.append(f"Line {payload['line']}: {exc.messages[0]}")
        if errors:
            shown = errors[:8]
            extra = len(errors) - len(shown)
            text = " ".join(shown)
            if extra:
                text += f" (+{extra} more)"
            messages.error(request, text)
        elif not parsed:
            messages.error(request, "No studies found in that file.")
        else:
            skipped = 0
            if form.cleaned_data.get("skip_duplicates", True):
                parsed, skipped = filter_duplicate_studies(review, parsed)
            with transaction.atomic():
                for payload in parsed:
                    Study.objects.create(
                        review=review,
                        title=payload["title"],
                        authors=payload["authors"],
                        year=payload["year"],
                        abstract=payload["abstract"],
                        source=payload["source"],
                    )
            msg = f"Imported {len(parsed)} studies."
            if skipped:
                msg += f" Skipped {skipped} duplicate(s)."
            messages.success(request, msg)
            return redirect("reviews:review_detail", pk=review.pk)
    context = review_context(request.user, review, "studies")
    context["form"] = form
    return render(request, "reviews/study_import.html", context)


@login_required
@require_POST
def study_delete(request, pk, study_pk):
    review = get_review_for_member(request.user, pk)
    require_owner(request.user, review)
    study = get_object_or_404(Study, pk=study_pk, review=review)
    study.delete()
    messages.success(request, "Study deleted.")
    return redirect("reviews:review_detail", pk=review.pk)


@login_required
@require_POST
def study_bulk_delete(request, pk):
    review = get_review_for_member(request.user, pk)
    require_owner(request.user, review)
    selected = request.POST.get("study_ids", "")
    if not selected:
        messages.error(request, "Select at least one study to delete.")
        return redirect("reviews:review_detail", pk=review.pk)
    ids = selected.split(",")
    if any(not value.isascii() or not value.isdecimal() or len(value) > 19 for value in ids):
        messages.error(request, "Invalid study selection.")
        return redirect("reviews:review_detail", pk=review.pk)
    _, deleted = review.studies.filter(pk__in=ids).delete()
    messages.success(request, f"Studies deleted: {deleted.get(Study._meta.label, 0)}.")
    return redirect("reviews:review_detail", pk=review.pk)


def _study_from_request(review, raw_id):
    try:
        study_id = int(raw_id)
    except (TypeError, ValueError):
        return None
    return Study.objects.filter(review=review, pk=study_id).first()


def _screening_neighbors(review, study):
    ids = list(review.studies.values_list("id", flat=True))
    if study is None or study.id not in ids:
        return None, None, 0, len(ids)
    index = ids.index(study.id)
    prev_id = ids[index - 1] if index > 0 else None
    next_id = ids[index + 1] if index + 1 < len(ids) else None
    return prev_id, next_id, index + 1, len(ids)


@login_required
def screening(request, pk):
    review = get_review_for_member(request.user, pk)
    counts = status_counts(review)
    study = None
    form = ScreeningForm()

    if request.method == "POST":
        require_contributor(request.user, review)
        study = _study_from_request(review, request.POST.get("study_id"))
        if study is None:
            messages.error(request, "That study is not in this review.")
            return redirect("reviews:screening", pk=review.pk)
        form = ScreeningForm(request.POST)
        action = request.POST.get("action")
        if action not in {"included", "excluded", "maybe"}:
            messages.error(request, "Choose include, exclude, or maybe.")
        elif form.is_valid():
            reason = form.cleaned_data["exclusion_reason"].strip()
            if action == "excluded" and not reason:
                form.add_error("exclusion_reason", "Enter a reason when excluding a study.")
            else:
                with transaction.atomic():
                    study = get_object_or_404(review.studies.select_for_update(), pk=study.pk)
                    exclusion_reason = reason if action == Study.Status.EXCLUDED else ""
                    ScreeningDecision.objects.create(
                        study=study,
                        reviewer=request.user,
                        previous_status=study.status,
                        status=action,
                        exclusion_reason=exclusion_reason,
                    )
                    study.status = action
                    study.exclusion_reason = exclusion_reason
                    study.save(update_fields=["status", "exclusion_reason"])
                messages.success(request, f'Saved decision for "{study.title[:80]}".')
                nxt = review.studies.filter(status=Study.Status.PENDING, id__gt=study.id).order_by("id").first()
                if nxt is None:
                    nxt = review.studies.filter(status=Study.Status.PENDING).order_by("id").first()
                url = reverse("reviews:screening", args=[review.pk])
                if nxt is not None:
                    return redirect(f"{url}?study={nxt.pk}")
                return redirect(url)
    else:
        study_id = request.GET.get("study")
        if study_id:
            study = _study_from_request(review, study_id)
            if study is None:
                messages.error(request, "That study is not in this review.")
                return redirect("reviews:screening", pk=review.pk)
        else:
            study = review.studies.filter(status=Study.Status.PENDING).order_by("id").first()
            if study is None:
                study = review.studies.order_by("id").first()
        if study is not None:
            form = ScreeningForm(initial={"exclusion_reason": study.exclusion_reason})

    prev_id, next_id, position, total = _screening_neighbors(review, study)
    context = review_context(request.user, review, "screening")
    context.update(
        {
            "study": study,
            "decisions": study.decisions.select_related("reviewer") if study else [],
            "form": form,
            "counts": counts,
            "screened": counts["total"] - counts["pending"],
            "prev_id": prev_id,
            "next_id": next_id,
            "position": position,
            "all_done": counts["total"] > 0 and counts["pending"] == 0,
            "study_comments": (
                review.comments.filter(study=study).select_related("author") if study else []
            ),
        }
    )
    return render(request, "reviews/screening.html", context)


@login_required
def extraction_list(request, pk):
    review = get_review_for_member(request.user, pk)
    context = review_context(request.user, review, "extraction")
    context["rows"] = included_rows(review)
    return render(request, "reviews/extraction.html", context)


@login_required
def extraction_edit(request, pk, study_pk):
    review = get_review_for_member(request.user, pk)
    study = get_object_or_404(Study, pk=study_pk, review=review, status=Study.Status.INCLUDED)
    extraction = DataExtraction.objects.filter(study=study).first()
    if request.method == "POST":
        require_contributor(request.user, review)
        form = ExtractionForm(request.POST, instance=extraction)
        if form.is_valid():
            with transaction.atomic():
                updated = Study.objects.filter(
                    pk=study.pk, status=Study.Status.INCLUDED
                ).update(notes=form.cleaned_data["notes"])
                if not updated:
                    messages.error(request, "This study is no longer included.")
                    return redirect("reviews:extraction", pk=review.pk)
                DataExtraction.objects.update_or_create(
                    study=study,
                    defaults={
                        "sample_size": form.cleaned_data["sample_size"],
                        "methodology": form.cleaned_data["methodology"],
                        "key_findings": form.cleaned_data["key_findings"],
                        "extracted_by": request.user,
                    },
                )
            messages.success(request, "Extraction saved.")
            return redirect("reviews:extraction_form", pk=review.pk, study_pk=study.pk)
    else:
        form = ExtractionForm(instance=extraction, initial={"notes": study.notes})
    context = review_context(request.user, review, "extraction")
    context.update({
        "study": study,
        "form": form,
        "extraction": extraction,
        "has_data": has_extracted_content(study, extraction),
    })
    return render(request, "reviews/extraction_form.html", context)


@login_required
def evidence(request, pk):
    review = get_review_for_member(request.user, pk)
    studies = review.studies.filter(status=Study.Status.INCLUDED).select_related("extraction").prefetch_related(
        Prefetch("appraisals", queryset=QualityAppraisal.objects.select_related("reviewer").order_by("reviewer__username"))
    )
    selected = request.GET.get("filter", "all")
    if selected not in ("all", "disagreements", "needs_review"):
        selected = "all"
    rows = []
    for study in studies:
        appraisals = list(study.appraisals.all())
        disagreements = [
            str(QualityAppraisal._meta.get_field(field).verbose_name)
            for field in QualityAppraisalForm.Meta.fields[:3]
            if len({getattr(appraisal, field) for appraisal in appraisals}) > 1
        ]
        if selected == "disagreements" and not disagreements:
            continue
        if selected == "needs_review" and len(appraisals) >= 2:
            continue
        rows.append({
            "study": study,
            "appraisals": appraisals,
            "disagreements": disagreements,
            "has_own_appraisal": any(appraisal.reviewer_id == request.user.pk for appraisal in appraisals),
        })
    context = review_context(request.user, review, "evidence")
    context.update(rows=rows, selected=selected)
    return render(request, "reviews/evidence.html", context)


@login_required
def appraisal_edit(request, pk, study_pk):
    review = get_review_for_member(request.user, pk)
    require_contributor(request.user, review)
    study = get_object_or_404(review.studies, pk=study_pk, status=Study.Status.INCLUDED)
    appraisal = study.appraisals.filter(reviewer=request.user).first()
    form = QualityAppraisalForm(request.POST if request.method == "POST" else None, instance=appraisal)
    if request.method == "POST" and form.is_valid():
        QualityAppraisal.objects.update_or_create(
            study=study, reviewer=request.user, defaults=form.cleaned_data,
        )
        messages.success(request, "Saved your quality appraisal.")
        return redirect("reviews:evidence", pk=review.pk)
    context = review_context(request.user, review, "evidence")
    context.update(study=study, form=form)
    return render(request, "reviews/appraisal_form.html", context)


@login_required
def oversight(request, pk):
    review = get_review_for_member(request.user, pk)
    context = review_context(request.user, review, "oversight")
    supervisors = {user.pk: user.username for user in oversight_supervisors(review).order_by("username")}
    personal_queue = context["supervisor_only"]
    feedback = SupervisorFeedback.objects.select_related("supervisor", "responded_by").order_by("supervisor__username")
    studies = review.studies.filter(status=Study.Status.INCLUDED).prefetch_related(
        Prefetch("supervisor_feedback", queryset=feedback)
    )
    selected = request.GET.get("filter", "all")
    available_filters = {"all", "unreviewed", "outstanding"}
    if personal_queue:
        available_filters.add("follow_up")
    if selected not in available_filters:
        selected = "all"
    rows = []
    for study in studies:
        entries = list(study.supervisor_feedback.all())
        active_entries = {entry.supervisor_id: entry for entry in entries if entry.supervisor_id in supervisors}
        pending = [name for supervisor_id, name in supervisors.items() if supervisor_id not in active_entries]
        own_feedback = active_entries.get(request.user.pk)
        relevant_entries = [own_feedback] if own_feedback else []
        if not personal_queue:
            relevant_entries = active_entries.values()
        requests = [entry for entry in relevant_entries if entry.outcome == SupervisorFeedback.Outcome.CHANGES_REQUESTED]
        if selected == "outstanding" and not requests:
            continue
        if selected == "follow_up" and not any(entry.response for entry in requests):
            continue
        if selected == "unreviewed" and (own_feedback if personal_queue else not pending):
            continue
        rows.append({
            "study": study,
            "entries": entries,
            "pending": pending,
            "reviewed_count": len(active_entries),
            "own_feedback": own_feedback,
            "all_endorsed": bool(active_entries) and not pending and all(
                entry.outcome == SupervisorFeedback.Outcome.ENDORSED for entry in active_entries.values()
            ),
        })
    context.update(rows=rows, selected=selected, supervisors=supervisors)
    return render(request, "reviews/oversight.html", context)


@login_required
def supervisor_feedback_edit(request, pk, study_pk):
    review = get_review_for_member(request.user, pk)
    if user_can_contribute(request.user, review):
        raise PermissionDenied("Only supervisors outside the review team can record oversight feedback.")
    study = get_object_or_404(review.studies, pk=study_pk, status=Study.Status.INCLUDED)
    feedback = study.supervisor_feedback.filter(supervisor=request.user).first()
    form = SupervisorFeedbackForm(request.POST if request.method == "POST" else None, instance=feedback)
    if request.method == "POST" and form.is_valid():
        if form.has_changed():
            defaults = form.cleaned_data.copy()
            if defaults["outcome"] == SupervisorFeedback.Outcome.CHANGES_REQUESTED:
                defaults.update(response="", responded_by=None, responded_at=None)
            SupervisorFeedback.objects.update_or_create(
                study=study, supervisor=request.user, defaults=defaults,
            )
            messages.success(request, "Saved supervisor feedback.")
        return redirect("reviews:oversight", pk=review.pk)
    context = review_context(request.user, review, "oversight")
    context.update(study=study, form=form, heading="Supervisor feedback", submit_label="Save feedback")
    return render(request, "reviews/oversight_form.html", context)


@login_required
def feedback_respond(request, pk, feedback_pk):
    review = get_review_for_member(request.user, pk)
    require_contributor(request.user, review)
    feedback_query = SupervisorFeedback.objects.filter(
        study__review=review, study__status=Study.Status.INCLUDED,
        outcome=SupervisorFeedback.Outcome.CHANGES_REQUESTED,
        supervisor__in=oversight_supervisors(review),
    )
    feedback = get_object_or_404(feedback_query.select_related("study", "supervisor"), pk=feedback_pk)
    if feedback.response and request.user.pk not in (review.owner_id, feedback.responded_by_id):
        raise PermissionDenied("The team response can be edited by its author or the review owner.")
    form = FeedbackResponseForm(request.POST if request.method == "POST" else None, instance=feedback)
    if request.method == "POST" and form.is_valid():
        saved = feedback_query.filter(
            pk=feedback.pk, updated_at=feedback.updated_at, responded_at=feedback.responded_at,
        ).update(
            response=form.cleaned_data["response"], responded_by=request.user, responded_at=timezone.now(),
        )
        if saved:
            messages.success(request, "Saved the team response for the supervisor to review.")
        else:
            messages.error(request, "The feedback changed before your response was saved. Open it again to review the changes.")
        return redirect("reviews:oversight", pk=review.pk)
    context = review_context(request.user, review, "oversight")
    context.update(study=feedback.study, feedback=feedback, form=form, heading="Respond to feedback", submit_label="Save response")
    return render(request, "reviews/oversight_form.html", context)


@login_required
def summary(request, pk):
    review = get_review_for_member(request.user, pk)
    context = review_context(request.user, review, "summary")
    context["counts"] = status_counts(review)
    included = {row["study"].pk: row for row in included_rows(review)}
    context["extracted"] = sum(row["has_data"] for row in included.values())
    context["screened"] = context["counts"]["total"] - context["counts"]["pending"]
    selected = request.GET.get("status", "total")
    if selected not in Study.Status.values:
        selected = "total"

    studies = review.studies.order_by("id")
    if selected != "total":
        studies = studies.filter(status=selected)
    context["rows"] = [included.get(study.pk, {"study": study}) for study in studies]
    context["selected"] = selected
    context["heading"] = "All studies" if selected == "total" else f"{Study.Status(selected).label} studies"
    context["show_extraction"] = selected in ("total", Study.Status.INCLUDED)
    return render(request, "reviews/summary.html", context)


@login_required
def summary_export(request, pk):
    review = get_review_for_member(request.user, pk)
    selected = request.GET.get("status")
    studies = review.studies.select_related("extraction").order_by("pk")
    if selected in Study.Status.values:
        studies = studies.filter(status=selected)

    response = HttpResponse("\ufeff", content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="berm-review-{review.pk}.csv"'
    writer = csv.writer(response)
    writer.writerow([
        "Title", "Authors", "Year", "Source", "Status", "Exclusion reason",
        "Sample size", "Methodology", "Key findings", "Notes",
    ])
    for study in studies.iterator():
        extraction = getattr(study, "extraction", None) if study.status == Study.Status.INCLUDED else None
        values = [
            study.title, study.authors, study.year, study.source, study.get_status_display(),
            study.exclusion_reason, getattr(extraction, "sample_size", ""),
            getattr(extraction, "methodology", ""), getattr(extraction, "key_findings", ""),
            study.notes if study.status == Study.Status.INCLUDED else "",
        ]
        for index, value in enumerate(values):
            if isinstance(value, str) and (
                value.lstrip().startswith(("=", "+", "-", "@"))
                or value.startswith(("\t", "\r", "\n"))
            ):
                values[index] = "'" + value
        writer.writerow(values)
    return response


@login_required
def members(request, pk):
    review = get_review_for_member(request.user, pk)
    if request.method == "POST":
        require_owner(request.user, review)
    ensure_owner_membership(review)
    form = MemberForm()
    if request.method == "POST":
        form = MemberForm(request.POST)
        if form.is_valid():
            try:
                user = find_user(form.cleaned_data["identifier"])
            except ValidationError as exc:
                form.add_error("identifier", exc)
            else:
                created = False
                if user.pk != review.owner_id:
                    _, created = review.memberships.get_or_create(user=user)
                if created:
                    messages.success(request, f"Added {user.username}.")
                    return redirect("reviews:members", pk=review.pk)
                form.add_error("identifier", "That user is already a member of this review.")
    context = review_context(request.user, review, "members")
    context["form"] = form
    context["memberships"] = review.memberships.select_related("user")
    return render(request, "reviews/members.html", context)


@login_required
@require_POST
def member_remove(request, pk, membership_pk):
    review = get_review_for_member(request.user, pk)
    require_owner(request.user, review)
    membership = get_object_or_404(ReviewMember, pk=membership_pk, review=review)
    if membership.user_id == review.owner_id or membership.role == ReviewMember.Role.OWNER:
        messages.error(request, "The owner cannot be removed.")
    else:
        username = membership.user.username
        membership.delete()
        messages.success(request, f"Removed {username}.")
    return redirect("reviews:members", pk=review.pk)


@login_required
def comments(request, pk):
    review = get_review_for_member(request.user, pk)
    context = review_context(request.user, review, "comments")
    initial = {}
    study_id = request.GET.get("study", "").strip()
    if study_id.isdecimal():
        study = review.studies.filter(pk=int(study_id)).first()
        if study:
            initial["study"] = study
    context["form"] = CommentForm(review=review, initial=initial)
    context["comment_list"] = review.comments.select_related("author", "study")
    return render(request, "reviews/comments.html", context)


@login_required
def comment_create(request, pk):
    review = get_review_for_member(request.user, pk)
    if request.method != "POST":
        return redirect("reviews:comments", pk=review.pk)
    form = CommentForm(request.POST, review=review)
    if form.is_valid():
        comment = form.save(commit=False)
        comment.review = review
        comment.author = request.user
        comment.save()
        messages.success(request, "Comment added.")
        nxt = safe_review_next(review, request.POST.get("next"))
        if nxt:
            return redirect(nxt)
        return redirect("reviews:comments", pk=review.pk)
    context = review_context(request.user, review, "comments")
    context["form"] = form
    context["comment_list"] = review.comments.select_related("author", "study")
    return render(request, "reviews/comments.html", context)


@login_required
@require_POST
def comment_delete(request, pk, comment_pk):
    review = get_review_for_member(request.user, pk)
    comment = get_object_or_404(ReviewComment, pk=comment_pk, review=review)
    if comment.author_id != request.user.id and review.owner_id != request.user.id:
        raise PermissionDenied("You can only delete your own comments.")
    comment.delete()
    messages.success(request, "Comment deleted.")
    nxt = safe_review_next(review, request.POST.get("next"))
    if nxt:
        return redirect(nxt)
    return redirect("reviews:comments", pk=review.pk)


def reconstruct_openalex_abstract(inverted_index):
    """Rebuild plain-text abstract from an OpenAlex inverted index dict."""
    if not isinstance(inverted_index, dict) or not inverted_index:
        return ""
    words = {}
    for token, positions in inverted_index.items():
        if not isinstance(positions, list):
            continue
        for pos in positions:
            if isinstance(pos, int) and pos >= 0:
                words[pos] = token
    if not words:
        return ""
    return " ".join(words[i] for i in sorted(words))


def query_openalex(query, year_from=None, limit=12):
    """Query OpenAlex works API and normalize results into study dictionaries."""
    params = {"search": query, "per-page": str(limit)}
    if year_from is not None:
        params["filter"] = f"from_publication_date:{year_from}-01-01"
    url = "https://api.openalex.org/works?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "BERM-SLR-App/1.0 (mailto:berm-student-project@example.org)"},
    )
    with urllib.request.urlopen(req, timeout=8) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    results = []
    for work in payload.get("results", []):
        title = (work.get("display_name") or work.get("title") or "").strip()
        if not title:
            continue
        author_names = []
        for authorship in work.get("authorships") or []:
            name = (authorship.get("author") or {}).get("display_name")
            if name:
                author_names.append(name.strip())
        authors = ", ".join(author_names)[:500]
        year = work.get("publication_year")
        if not isinstance(year, int) or year < 1000 or year > 2100:
            year = None
        abstract = reconstruct_openalex_abstract(work.get("abstract_inverted_index"))
        doi = (work.get("doi") or "").strip()
        venue = (((work.get("primary_location") or {}).get("source") or {}).get("display_name") or "").strip()
        landing = ((work.get("primary_location") or {}).get("landing_page_url") or "").strip()
        source = (doi or landing or venue)[:500]
        results.append(
            {
                "title": title[:500],
                "authors": authors,
                "year": year,
                "abstract": abstract,
                "source": source,
                "venue": venue,
                "cited_by_count": work.get("cited_by_count") or 0,
            }
        )
    return results


def suggest_search_queries(review):
    """Derive up to 3 concise search queries from the review's title."""
    stop_words = {
        "a", "an", "and", "are", "as", "at", "be", "between", "by", "effect",
        "effects", "for", "from", "how", "impact", "impacts", "in", "into",
        "is", "literature", "meta", "analysis", "of", "on", "or", "overview",
        "review", "role", "scoping", "study", "studies", "systematic", "the",
        "to", "versus", "vs", "with",
    }
    words = [
        w for w in re.findall(r"[a-zA-Z0-9]+", (review.title or "").lower())
        if w not in stop_words and len(w) > 1
    ]
    if not words:
        return []
    candidates = []
    if len(words) <= 4:
        candidates.append(" ".join(words))
    else:
        candidates.append(" ".join(words[:4]))
        candidates.append(" ".join(words[-4:]))
        candidates.append(" ".join(words[:2] + words[-2:]))
    if len(words) >= 3:
        candidates.append(" ".join(words[:3]))
    seen = set()
    unique = []
    for query in candidates:
        if query and query not in seen:
            seen.add(query)
            unique.append(query)
        if len(unique) == 3:
            break
    return unique


@login_required
def literature_search(request, pk):
    review = get_review_for_member(request.user, pk)
    q = request.GET.get("q", "").strip()
    year_raw = request.GET.get("year_from", "").strip()
    year_from = None
    search_error = ""
    results = []

    if year_raw:
        try:
            year_from = clean_optional_year(year_raw)
        except ValidationError:
            search_error = "Enter a valid start year between 1000 and 2100."

    if q and not search_error:
        try:
            results = query_openalex(q, year_from=year_from)
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            search_error = "Could not reach OpenAlex right now. Check your internet connection or use CSV/BibTeX/RIS import."

    existing_titles = {t.strip().lower() for t in review.studies.values_list("title", flat=True)}
    existing_sources = {s.strip().lower() for s in review.studies.values_list("source", flat=True) if s.strip()}
    for item in results:
        norm_title = item["title"].strip().lower()
        norm_source = item["source"].strip().lower()
        item["already_added"] = norm_title in existing_titles or (bool(norm_source) and norm_source in existing_sources)

    context = review_context(request.user, review, "search")
    context["q"] = q
    context["year_from"] = year_raw
    context["results"] = results
    context["search_error"] = search_error
    context["suggested_queries"] = suggest_search_queries(review)
    return render(request, "reviews/literature_search.html", context)


@login_required
@require_POST
def literature_search_add(request, pk):
    review = get_review_for_member(request.user, pk)
    require_contributor(request.user, review)

    title = request.POST.get("title", "").strip()[:500]
    authors = request.POST.get("authors", "").strip()[:500]
    abstract = request.POST.get("abstract", "").strip()
    source = request.POST.get("source", "").strip()[:500]
    try:
        year = clean_optional_year(request.POST.get("year", ""))
    except ValidationError:
        year = None

    if not title:
        messages.error(request, "Cannot add a study without a title.")
    else:
        dup_titles = {t.strip().lower() for t in review.studies.values_list("title", flat=True)}
        dup_sources = {s.strip().lower() for s in review.studies.values_list("source", flat=True) if s.strip()}
        if title.lower() in dup_titles or (source and source.lower() in dup_sources):
            messages.info(request, "That study is already in this review.")
        else:
            Study.objects.create(
                review=review,
                title=title,
                authors=authors,
                year=year,
                abstract=abstract,
                source=source,
            )
            messages.success(request, f'Added "{title}" to this review.')

    next_params = {}
    if request.POST.get("q"):
        next_params["q"] = request.POST["q"]
    if request.POST.get("year_from"):
        next_params["year_from"] = request.POST["year_from"]
    target = reverse("reviews:literature_search", args=[review.pk])
    if next_params:
        target += "?" + urllib.parse.urlencode(next_params)
    return redirect(target)
