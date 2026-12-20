"""infinsight/urls.py"""

from django.urls import path
from . import views

urlpatterns = [
    # Main page
    path("", views.infinsight_page, name="infinsight_home"),
    path("c/<uuid:session_id>/", views.infinsight_session_page, name="infinsight_session_page"),

    # Guest (non-login) status + temporary Gemini key
    path("guest/status/", views.guest_status, name="infinsight_guest_status"),
    path("guest/key/", views.guest_key, name="infinsight_guest_key"),

    # File upload + session creation
    path("upload/", views.upload_file, name="infinsight_upload"),

    # Chat
    path("chat/", views.chat, name="infinsight_chat"),
    path("skills/", views.list_skills, name="infinsight_skills"),
    path("skills/chat/", views.list_chat_skills, name="infinsight_chat_skills"),
    path("skills/upload/", views.upload_skill, name="infinsight_skill_upload"),
    path("skills/import/", views.import_chat_skills, name="infinsight_skill_import"),
    path("skills/<slug:name>/delete/", views.delete_skill, name="infinsight_skill_delete"),

    # Session list
    path("sessions/", views.list_sessions, name="infinsight_sessions"),

    # Session detail (chat history)
    path("session/<uuid:session_id>/", views.session_detail, name="infinsight_session_detail"),

    # Session status polling
    path("session/<uuid:session_id>/status/", views.session_status, name="infinsight_session_status"),

    # Session renaming
    path("session/<uuid:session_id>/rename/", views.rename_session, name="infinsight_session_rename"),

    # Session deletion
    path("session/<uuid:session_id>/delete/", views.delete_session, name="infinsight_session_delete"),
]