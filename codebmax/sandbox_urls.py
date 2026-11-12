from django.urls import path

from . import sandbox

# Mounted at /__codebmax/, and served only on the sandbox host (see sandbox.PreviewHostMiddleware).
urlpatterns = [
    path("bridge/", sandbox.bridge, name="codebmax_sandbox_bridge"),
    path("sw.js", sandbox.service_worker, name="codebmax_sandbox_worker"),
]
