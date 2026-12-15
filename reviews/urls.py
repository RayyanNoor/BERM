from django.urls import path

from . import views

app_name = "reviews"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("supervisors/", views.supervisors, name="supervisors"),
    path("supervisors/<int:pk>/remove/", views.supervisor_remove, name="supervisor_remove"),
    path("reviews/new/", views.review_create, name="review_create"),
    path("reviews/<int:pk>/", views.review_detail, name="review_detail"),
    path("reviews/<int:pk>/edit/", views.review_edit, name="review_edit"),
    path("reviews/<int:pk>/delete/", views.review_delete, name="review_delete"),
    path("reviews/<int:pk>/studies/add/", views.study_add, name="study_add"),
    path("reviews/<int:pk>/studies/import/", views.study_import, name="study_import"),
    path("reviews/<int:pk>/search/", views.literature_search, name="literature_search"),
    path("reviews/<int:pk>/search/add/", views.literature_search_add, name="literature_search_add"),
    path("reviews/<int:pk>/studies/<int:study_pk>/edit/", views.study_edit, name="study_edit"),
    path("reviews/<int:pk>/studies/delete-selected/", views.study_bulk_delete, name="study_bulk_delete"),
    path("reviews/<int:pk>/studies/<int:study_pk>/delete/", views.study_delete, name="study_delete"),
    path("reviews/<int:pk>/screening/", views.screening, name="screening"),
    path("reviews/<int:pk>/extraction/", views.extraction_list, name="extraction"),
    path("reviews/<int:pk>/extraction/<int:study_pk>/", views.extraction_edit, name="extraction_form"),
    path("reviews/<int:pk>/summary/", views.summary, name="summary"),
    path("reviews/<int:pk>/evidence/", views.evidence, name="evidence"),
    path("reviews/<int:pk>/oversight/", views.oversight, name="oversight"),
    path("reviews/<int:pk>/oversight/studies/<int:study_pk>/", views.supervisor_feedback_edit, name="supervisor_feedback"),
    path("reviews/<int:pk>/oversight/feedback/<int:feedback_pk>/respond/", views.feedback_respond, name="feedback_respond"),
    path("reviews/<int:pk>/evidence/<int:study_pk>/appraise/", views.appraisal_edit, name="appraisal_edit"),
    path("reviews/<int:pk>/summary/export/", views.summary_export, name="summary_export"),
    path("reviews/<int:pk>/comments/", views.comments, name="comments"),
    path("reviews/<int:pk>/comments/add/", views.comment_create, name="comment_create"),
    path(
        "reviews/<int:pk>/comments/<int:comment_pk>/delete/",
        views.comment_delete,
        name="comment_delete",
    ),
    path("reviews/<int:pk>/members/", views.members, name="members"),
    path(
        "reviews/<int:pk>/members/<int:membership_pk>/remove/",
        views.member_remove,
        name="member_remove",
    ),
]
