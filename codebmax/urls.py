from django.urls import path

from . import github_views, views

urlpatterns = [
    path("", views.editor, name="codebmax_editor"),
    path("github/connect/", github_views.connect, name="codebmax_github_connect"),
    path("github/callback/", github_views.callback, name="codebmax_github_callback"),
    path("github/api/status/", github_views.status, name="codebmax_github_status"),
    path("github/api/disconnect/", github_views.disconnect, name="codebmax_github_disconnect"),
    path("github/api/repos/", github_views.repos, name="codebmax_github_repos"),
    path("github/api/branches/", github_views.branches, name="codebmax_github_branches"),
    path("github/api/tree/", github_views.tree, name="codebmax_github_tree"),
    path("github/api/blob/", github_views.blob, name="codebmax_github_blob"),
    path("github/api/commit/", github_views.commit, name="codebmax_github_commit"),
    path("github/api/pull/", github_views.pull_request, name="codebmax_github_pull"),
]
