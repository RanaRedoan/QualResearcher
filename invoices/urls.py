from functools import wraps

from django.conf import settings
from django.http import Http404
from django.urls import path

from . import views


def desktop_only(view):
    """Bills hold no owner, so they exist only in the single-user desktop app, never on the website."""
    @wraps(view)
    def inner(request, *args, **kwargs):
        if not settings.DESKTOP:
            raise Http404
        return view(request, *args, **kwargs)
    return inner


urlpatterns = [
    path("", desktop_only(views.home), name="bills"),
    path("new/", desktop_only(views.bill_new), name="bill_new"),
    path("<int:pk>/", desktop_only(views.bill_detail), name="bill_detail"),
    path("<int:pk>/pdf/", desktop_only(views.bill_pdf), name="bill_pdf"),
    path("<int:pk>/paid/", desktop_only(views.bill_paid), name="bill_paid"),
    path("<int:pk>/delete/", desktop_only(views.bill_delete), name="bill_delete"),
    path("clients/new/", desktop_only(views.client_edit), name="client_new"),
    path("clients/<int:pk>/", desktop_only(views.client_edit), name="client_edit"),
    path("clients/<int:pk>/delete/", desktop_only(views.client_delete), name="client_delete"),
]
