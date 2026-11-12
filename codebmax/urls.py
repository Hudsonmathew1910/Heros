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
    path("github/api/repo/", github_views.repo_info, name="codebmax_github_repo"),
    path("github/api/search/", github_views.search, name="codebmax_github_search"),
    path("github/api/commits/", github_views.commits, name="codebmax_github_commits"),
    path("github/api/file_at/", github_views.file_at, name="codebmax_github_file_at"),
    path("github/api/blame/", github_views.blame, name="codebmax_github_blame"),
    path("github/api/pulls/", github_views.pulls, name="codebmax_github_pulls"),
    path("github/api/pull_detail/", github_views.pull_detail, name="codebmax_github_pull_detail"),
    path("github/api/pull_comment/", github_views.pull_comment, name="codebmax_github_pull_comment"),
    path("github/api/create_repo/", github_views.create_repo, name="codebmax_github_create_repo"),
    path("github/api/create_branch/", github_views.create_branch, name="codebmax_github_create_branch"),
    path("github/api/delete_branch/", github_views.delete_branch, name="codebmax_github_delete_branch"),
    path("gh/<str:owner>/<str:repo>/", views.open_repo_link, name="codebmax_open_repo"),
    path("connect/codebmax-connect.mjs", views.connect_helper, name="codebmax_connect_helper"),
]
