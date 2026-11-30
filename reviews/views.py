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
    CommentForm,
    ExtractionForm,
    MemberForm,
    RegistrationForm,
    ReviewForm,
    ScreeningForm,
    StudyForm,
    StudyImportForm,
    SupervisorForm,
    clean_optional_year,
)
from .models import DataExtraction, Review, ReviewComment, ReviewMember, Study, Supervision


def user_can_contribute(user, review):
    """Owners and screeners can change studies. Supervisors only read and comment."""
    return review.owner_id == user.id or review.memberships.filter(user=user).exists()


def user_can_view_review(user, review):
    if user_can_contribute(user, review):
        return True
    student_ids = set(review.memberships.values_list("user_id", flat=True))
    student_ids.add(review.owner_id)
    return Supervision.objects.filter(supervisor=user, student_id__in=student_ids).exists()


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
            "Only the owner and screeners can change this review. Supervisors can leave comments."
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
        return render(request, "reviews/landing.html")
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
            chosen = find_user(form.cleaned_data["identifier"])
            if chosen is None:
                form.add_error("identifier", "No user with that username or email.")
            elif chosen.id == request.user.id:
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
    context = review_context(request.user, review, "studies")
    context["studies"] = studies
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
        parsed, errors = parse_study_csv(form.cleaned_data["csv_file"])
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
    context.update({"study": study, "form": form, "extraction": extraction})
    return render(request, "reviews/extraction_form.html", context)


@login_required
def summary(request, pk):
    review = get_review_for_member(request.user, pk)
    context = review_context(request.user, review, "summary")
    context["counts"] = status_counts(review)
    selected = request.GET.get("status", "total")
    if selected not in Study.Status.values:
        selected = "total"

    studies = review.studies.order_by("id")
    if selected != "total":
        studies = studies.filter(status=selected)
    included = {
        row["study"].pk: row
        for row in included_rows(review)
    } if selected in ("total", Study.Status.INCLUDED) else {}
    context["rows"] = [included.get(study.pk, {"study": study}) for study in studies]
    context["selected"] = selected
    context["heading"] = "All studies" if selected == "total" else f"{Study.Status(selected).label} studies"
    context["show_extraction"] = selected in ("total", Study.Status.INCLUDED)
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


@login_required
def comments(request, pk):
    review = get_review_for_member(request.user, pk)
    context = review_context(request.user, review, "comments")
    context["form"] = CommentForm(review=review)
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
