from django.urls import path

from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("upload/", views.upload, name="upload"),
    path("jobs/<uuid:public_id>/", views.job_detail, name="job_detail"),
    path("jobs/<uuid:public_id>/status/", views.job_status, name="job_status"),
    path("jobs/<uuid:public_id>/download/<str:kind>/", views.download, name="job_download"),
    path("jobs/<uuid:public_id>/translate/", views.translate_job, name="job_translate"),
    path("jobs/<uuid:public_id>/clean/", views.clean_job, name="job_clean"),
    path("jobs/<uuid:public_id>/resume/", views.resume_job, name="job_resume"),
    path("jobs/<uuid:public_id>/delete/", views.delete_job, name="job_delete"),
    path("jobs/<uuid:public_id>/gap/<str:start>/audio/", views.gap_audio, name="job_gap_audio"),
    path("jobs/<uuid:public_id>/gap/<str:start>/retry/", views.gap_retry, name="job_gap_retry"),
    path("jobs/<uuid:public_id>/gap/<str:start>/fill/", views.gap_fill, name="job_gap_fill"),
    path("jobs/<uuid:public_id>/speakers/", views.rename_speakers, name="job_rename_speakers"),
    path("jobs/<uuid:public_id>/replace/", views.replace_text, name="job_replace_text"),
    path("jobs/<uuid:public_id>/summary/", views.summarize, name="job_summary"),
    path("search/", views.search, name="search"),
]
