import csv
import io

from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from .forms import (
    ExtractionForm,
    MemberForm,
    RegistrationForm,
    ReviewForm,
    ScreeningForm,
    StudyForm,
    StudyImportForm,
    clean_optional_year,
)
from .models import DataExtraction, Review, ReviewMember, Study


def get_review_for_member(user, pk):
    """Return the review when the user owns it or is a member. Otherwise 403."""
    review = get_object_or_404(Review, pk=pk)
    is_owner = review.owner_id == user.id
    is_member = review.memberships.filter(user=user).exists()
    if not is_owner and not is_member:
        raise PermissionDenied("You do not have access to this review.")
    return review


def require_owner(user, review):
    if review.owner_id != user.id:
        raise PermissionDenied("Only the review owner can do that.")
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
    return {
        "review": review,
        "active_tab": active_tab,
        "is_owner": review.owner_id == user.id,
    }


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


def parse_study_csv(text):
    """Turn pasted CSV into study field dicts. Returns (rows, error messages)."""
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
        if not row or not any(cell.strip() for cell in row):
            continue
        cells = [cell.strip() for cell in row]
        if not checked_header:
            checked_header = True
            if len(cells) >= 2 and [cell.lower() for cell in cells] == columns[: len(cells)]:
                continue
        if len(cells) > 5:
            errors.append(
                f"Line {line_no}: expected at most 5 columns (quote fields that contain commas)."
            )
            continue
        cells.extend([""] * (5 - len(cells)))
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


@login_required
def dashboard(request):
    reviews = (
        Review.objects.filter(Q(owner=request.user) | Q(memberships__user=request.user))
        .select_related("owner")
        .distinct()
        .order_by("-created_at")
    )
    review_rows = []
    for review in reviews:
        counts = status_counts(review)
        role = "Owner" if review.owner_id == request.user.id else "Screener"
        review_rows.append(
            {
                "review": review,
                "role": role,
                "total": counts["total"],
                "screened": counts["total"] - counts["pending"],
            }
        )
    return render(request, "reviews/dashboard.html", {"review_rows": review_rows})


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
    context = review_context(request.user, review, "studies")
    context["studies"] = studies
    return render(request, "reviews/review_detail.html", context)


@login_required
def study_add(request, pk):
    review = get_review_for_member(request.user, pk)
    form = StudyForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        study = form.save(commit=False)
        study.review = review
        study.save()
        messages.success(request, "Study added.")
        return redirect("reviews:review_detail", pk=review.pk)
    context = review_context(request.user, review, "studies")
    context["form"] = form
    return render(request, "reviews/study_form.html", context)


@login_required
def study_import(request, pk):
    review = get_review_for_member(request.user, pk)
    form = StudyImportForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        parsed, errors = parse_study_csv(form.cleaned_data["csv_text"])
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
            messages.error(request, "No studies found in that CSV.")
        else:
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
            messages.success(request, f"Imported {len(parsed)} studies.")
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
                study.status = action
                study.exclusion_reason = reason if action == "excluded" else ""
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
            "form": form,
            "counts": counts,
            "screened": counts["total"] - counts["pending"],
            "prev_id": prev_id,
            "next_id": next_id,
            "position": position,
            "all_done": counts["total"] > 0 and counts["pending"] == 0,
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
    context.update({"study": study, "form": form, "extraction": extraction})
    return render(request, "reviews/extraction_form.html", context)


@login_required
def summary(request, pk):
    review = get_review_for_member(request.user, pk)
    context = review_context(request.user, review, "summary")
    context["counts"] = status_counts(review)
    context["rows"] = included_rows(review)
    return render(request, "reviews/summary.html", context)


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
