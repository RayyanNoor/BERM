from django.contrib import admin

from .models import DataExtraction, Review, ReviewMember, Study


@admin.register(Review)
class ReviewAdmin(admin.ModelAdmin):
    list_display = ("title", "owner", "created_at")
    search_fields = ("title", "owner__username")


@admin.register(ReviewMember)
class ReviewMemberAdmin(admin.ModelAdmin):
    list_display = ("review", "user", "role")
    list_filter = ("role",)


@admin.register(Study)
class StudyAdmin(admin.ModelAdmin):
    list_display = ("title", "review", "year", "status")
    list_filter = ("status",)
    search_fields = ("title", "authors")


@admin.register(DataExtraction)
class DataExtractionAdmin(admin.ModelAdmin):
    list_display = ("study", "sample_size", "extracted_by", "updated_at")
