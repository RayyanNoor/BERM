from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

from reviews import views as review_views
from reviews.forms import LoginForm

urlpatterns = [
    path("admin/", admin.site.urls),
    path(
        "accounts/login/",
        auth_views.LoginView.as_view(
            template_name="registration/login.html",
            form_class=LoginForm,
            redirect_authenticated_user=True,
        ),
        name="login",
    ),
    path("accounts/logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("accounts/register/", review_views.register, name="register"),
    path("", include("reviews.urls")),
]
