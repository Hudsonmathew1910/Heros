from django.db import models

from backend.models import EncryptedTextField, User


class GitHubConnection(models.Model):
    """A Heros user's link to their GitHub account."""

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="github_connection")
    access_token = EncryptedTextField()
    github_login = models.CharField(max_length=39)
    github_id = models.BigIntegerField()
    scopes = models.CharField(max_length=255, blank=True)
    # GitHub App tokens expire after 8 hours and are renewed with the refresh token.
    # OAuth app tokens don't expire, so these stay empty for them.
    refresh_token = EncryptedTextField(blank=True, default="")
    token_expires_at = models.DateTimeField(null=True, blank=True)
    refresh_expires_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        # The token must never appear here, because this text can reach logs and the admin.
        return f"{self.github_login} ({self.user_id})"
