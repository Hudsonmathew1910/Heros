"""
infinsight/models.py
--------------------
Database models for the Infinsight AI Personal Data Analyst feature.
Three core models: ProjectSession, UploadedFile, ChatMessage.
"""

import uuid
from django.db import models
from backend.models import User, EncryptedTextField  # Reference existing User model and encryption field


class UploadedFile(models.Model):
    """Tracks every file a user uploads."""

    FILE_TYPE_CHOICES = [
        ("csv", "CSV"),
        ("excel", "Excel"),
        ("pdf", "PDF"),
    ]

    file_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # user is NULL for guest (non-login) uploads; anon_key then identifies the guest.
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="infinsight_files", null=True, blank=True)
    anon_key = models.CharField(max_length=64, blank=True, default="", db_index=True)
    # Uploads from before the files were kept in the database are on disk here (see stored_files.py)
    file = models.FileField(upload_to="infinsight/uploads/%Y/%m/%d/", blank=True)
    data = models.BinaryField(null=True)                    # the file, compressed and encrypted
    stored = models.PositiveIntegerField(default=0)         # how many bytes `data` takes
    original_filename = models.CharField(max_length=255)
    file_type = models.CharField(max_length=10, choices=FILE_TYPE_CHOICES)
    file_size = models.PositiveBigIntegerField(help_text="Size in bytes")
    metadata = models.JSONField(default=dict, blank=True)
    # e.g. {"rows": 1200, "columns": ["name","age"], "pages": 5}
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.original_filename} ({self.user.name if self.user else 'guest'})"


class ProjectSession(models.Model):
    """
    One session = one uploaded file.
    All chats within this session are scoped to that file's data.
    """

    STATUS_CHOICES = [
        ("processing", "Processing"),
        ("ready", "Ready"),
        ("error", "Error"),
    ]

    session_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="infinsight_sessions", null=True, blank=True)
    anon_key = models.CharField(max_length=64, blank=True, default="", db_index=True)
    # Guest-created sessions are temporary: deleted (files, vectors, chats) after this time.
    # Cleared (kept forever) when the guest logs in before it passes.
    expires_at = models.DateTimeField(null=True, blank=True, db_index=True)
    uploaded_file = models.OneToOneField(
        UploadedFile, on_delete=models.CASCADE, related_name="session"
    )
    session_name = models.CharField(max_length=200)
    pinecone_namespace = models.CharField(max_length=300, blank=True)
    # namespace format: "infinsight_{user_id}_{session_id}"
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="processing")
    chunk_count = models.PositiveIntegerField(default=0, help_text="Number of chunks indexed")
    error_message = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return f"{self.session_name} — {self.user.name if self.user else 'guest'}"

    def save(self, *args, **kwargs):
        if not self.pinecone_namespace:
            owner = str(self.user.user_id).replace('-', '') if self.user else f"guest{self.anon_key}"
            self.pinecone_namespace = (
                f"infinsight_{owner}_{str(self.session_id).replace('-', '')}"
            )
        super().save(*args, **kwargs)


class ChatMessage(models.Model):
    """Stores every turn (user message + AI response) in a session."""

    message_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.ForeignKey(
        ProjectSession, on_delete=models.CASCADE, related_name="messages"
    )
    user_message = EncryptedTextField()
    ai_response = EncryptedTextField()
    sources_used = models.JSONField(default=list, blank=True)
    # e.g. [{"chunk": "...", "score": 0.91}]
    model_used = models.CharField(max_length=100, default="gemini-1.5-flash")
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["timestamp"]

    def __str__(self):
        return f"[{self.session.session_name}] {self.user_message[:60]}"


class AnalysisSkill(models.Model):
    """A skill a user added to Infinsight: their own file, or a copy of a skill from the Heros chat."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="analysis_skills")
    name = models.CharField(max_length=64)
    description = models.CharField(max_length=1024)
    instructions = models.TextField()
    from_chat = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("user", "name")

    def __str__(self):
        return f"/{self.name} - {self.user.name}"
