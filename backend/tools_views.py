"""
backend/tools_views.py
----------------------
API of the Skills & Connectors and Memory settings pages, of the / and @ menus in the message box, and of files in chats.
"""

import logging
import re
import uuid
from datetime import timedelta
from urllib.parse import quote, urlsplit

import requests
from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.utils import timezone
from django_ratelimit.core import is_ratelimited
from django_ratelimit.decorators import ratelimit

from . import chat_files, make_files, mcp_servers, media_router, memory, skill_files
from .connectors import CONNECTORS, token_works
from .encryption import encrypt_api_key
from .mcp_client import McpClient, McpError, project_page
from .models import Api, ChatFile, Setting, UserMcpServer, UserMemory, UserSkill
from .utils import safe_error_response
from .views import _guest_ip_key, json_only, login_required_json, optional_login_json

logger = logging.getLogger(__name__)

MAX_SKILLS = skill_files.MAX_SKILLS


def _fail(message, status=400):
    return JsonResponse({"status": "fail", "message": message}, status=status)


@optional_login_json
def list_tools(request):
    """GET /api/tools: every skill and connector this visitor can use."""
    user = request.user_obj
    skills = {s.name: {"name": s.name, "description": s.description, "own": False}
              for s in skill_files.built_in().values()}
    connected, servers = set(), []
    if user:
        servers = _servers(user)
        for s in UserSkill.objects.filter(user=user).order_by("name"):
            skills[s.name] = {"name": s.name, "description": s.description, "own": True}
        connected = set(Api.objects.filter(user=user, model_name__startswith="connector:").values_list("model_name", flat=True))
    return JsonResponse({
        "status": "success",
        "skills": sorted(skills.values(), key=lambda s: s["name"]),
        # Guests cannot use connectors, like web search
        "connectors": [{
            "id": c.id, "name": c.name, "icon": c.icon, "description": c.description, "account": c.account,
            "connected": c.key_name in connected, "ready": _ready(c, connected),
            "token_help": c.token_help, "token_url": c.token_url,
        } for c in CONNECTORS.values()] if user else [],
        "mcp": servers,
    })


def _ready(connector, connected):
    """@image and the like have no account of their own: they need one of those that can do it."""
    if connector.makes and not connector.account:
        return any(i not in CONNECTORS or CONNECTORS[i].key_name in connected for i in media_router.makers(connector.makes[0]))
    return connector.account != "required" or connector.key_name in connected


def _servers(user):
    """The free MCP servers and the user's own. The address and token of an own one stay on the server."""
    saved = {s.handle: s for s in UserMcpServer.objects.filter(user=user).order_by("created_at")}
    free = [{"id": p.id, "name": p.name, "icon": p.icon, "description": p.description, "own": False,
             "enabled": saved[p.id].enabled if p.id in saved else p.default_on} for p in mcp_servers.PRESETS.values()]
    own = [{"id": s.handle, "name": s.name, "icon": "fa-solid fa-plug", "description": s.description, "own": True,
            "enabled": s.enabled, "allow_all": s.allow_all, "host": urlsplit(s.url).hostname or "",
            "tools": [{"name": name, "used": reads or s.allow_all} for name, reads in s.tools]}
           for s in saved.values() if s.url and s.handle not in mcp_servers.PRESETS]
    return own + free


@login_required_json
def upload_skill(request):
    """POST /api/skills/upload with a .skill, .zip or .md file. A skill of the same name is replaced."""
    if request.method != "POST":
        return _fail("Method not allowed", 405)
    file = request.FILES.get("file")
    if not file:
        return _fail("Choose a .skill file")
    if file.size > skill_files.MAX_FILE_BYTES:
        return _fail("The file is too big (the limit is 2 MB).")
    try:
        skill = skill_files.save_upload(request.user_obj, file.name, file.read())
    except skill_files.SkillError as e:
        return _fail(str(e))
    return JsonResponse({"status": "success", "name": skill.name, "skipped": list(skill.skipped)})


@login_required_json
def delete_skill(request, name):
    if request.method != "POST":
        return _fail("Method not allowed", 405)
    if not UserSkill.objects.filter(user=request.user_obj, name=name).delete()[0]:
        return _fail("Skill not found", 404)
    return JsonResponse({"status": "success"})


@login_required_json
@json_only
def connect(request, connector_id):
    """POST /api/connectors/<id>/connect {"token": "..."}: checks the token, then stores it encrypted."""
    connector = CONNECTORS.get(connector_id)
    if not connector or not connector.account:
        return _fail("Connector not found", 404)
    token = str(request.json_data.get("token", "")).strip()
    if not token or not token.isascii() or not token.isprintable() or len(token) > 500:
        return _fail("Paste the token first")
    try:
        if not token_works(connector, token):
            return _fail(f"{connector.name} did not accept this token. Check it and try again.")
        Api.objects.update_or_create(
            user=request.user_obj, model_name=connector.key_name,
            defaults={"api_key_encrypted": encrypt_api_key(token)})
    except requests.RequestException:
        return _fail(f"{connector.name} did not answer. Try again in a minute.", 502)
    except Exception as e:
        return safe_error_response(request, logger, "connect", e)
    return JsonResponse({"status": "success"})


@login_required_json
def disconnect(request, connector_id):
    if request.method != "POST":
        return _fail("Method not allowed", 405)
    connector = CONNECTORS.get(connector_id)
    if not connector:
        return _fail("Connector not found", 404)
    Api.objects.filter(user=request.user_obj, model_name=connector.key_name).delete()
    return JsonResponse({"status": "success"})


@login_required_json
@ratelimit(key=lambda group, request: str(request.user_obj.user_id), rate="20/h", block=False)
@json_only
def add_mcp(request):
    """POST /api/mcp/add {name, url, token, description, allow_all}: tries the server, then saves it."""
    if getattr(request, "limited", False):
        return _fail("Too many tries. Please wait an hour.", 429)
    data = request.json_data
    name = " ".join(str(data.get("name", "")).split())[:60]
    url, token = str(data.get("url", "")).strip(), str(data.get("token", "")).strip()
    description = " ".join(str(data.get("description", "")).split())[:200]
    handle = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40]
    if not re.match(r"[a-z]", handle):
        return _fail("Give it a name that starts with a letter (A to Z).")
    mine = UserMcpServer.objects.filter(user=request.user_obj)
    if handle in CONNECTORS or handle in mcp_servers.PRESETS or mine.filter(handle=handle).exists():
        return _fail(f"The name @{handle} is already used. Choose another one.")
    if mine.exclude(url="").count() >= mcp_servers.MAX_CUSTOM:
        return _fail(f"You can add {mcp_servers.MAX_CUSTOM} servers. Delete one first.")
    if len(url) > 2000 or len(token) > 4000 or not token.isascii() or (token and not token.isprintable()):
        return _fail("The address or the token is not valid.")
    if project_page(url):
        return _fail(project_page(url))
    try:
        with McpClient(url, token) as client:
            tools = client.list_tools()
    except McpError as e:
        return _fail(str(e))
    except (ValueError, requests.RequestException):
        return _fail("This address is not valid.")
    if not tools:
        return _fail("This server has no tools.")
    if not description:
        names = ", ".join(re.sub(r"[_-]+", " ", t["name"]) for t in tools[:6])
        description = f"Can do: {names}"[:200]
    found = [[t["name"][:100], mcp_servers.only_reads(t)] for t in tools[:60]]
    UserMcpServer.objects.create(
        user=request.user_obj, handle=handle, name=name, description=description, url=url, token=token,
        allow_all=data.get("allow_all") is True, tools=found)
    return JsonResponse({"status": "success", "id": handle, "tools": len(found), "reading": sum(reads for _, reads in found)})


@login_required_json
@json_only
def update_mcp(request, handle):
    """POST /api/mcp/<id>/update {"enabled": bool}, {"allow_all": bool} or {"token": "..."}, which is tried first"""
    if "token" in request.json_data:
        return _new_token(request, handle)
    changes = {k: request.json_data[k] for k in ("enabled", "allow_all") if isinstance(request.json_data.get(k), bool)}
    server = UserMcpServer.objects.filter(user=request.user_obj, handle=handle)
    if handle in mcp_servers.PRESETS:
        if "enabled" not in changes:
            return _fail("Nothing to change")
        UserMcpServer.objects.update_or_create(
            user=request.user_obj, handle=handle, defaults={"enabled": changes["enabled"]})
    elif not changes or not server.update(**changes):
        return _fail("MCP server not found", 404)
    return JsonResponse({"status": "success"})


def _new_token(request, handle):
    if is_ratelimited(request, group="mcp_token", key=lambda group, r: str(r.user_obj.user_id), rate="20/h", increment=True):
        return _fail("Too many tries. Please wait an hour.", 429)
    server = UserMcpServer.objects.filter(user=request.user_obj, handle=handle).exclude(url="").first()
    if not server or handle in mcp_servers.PRESETS:
        return _fail("MCP server not found", 404)
    token = str(request.json_data["token"]).strip()
    if not token or len(token) > 4000 or not token.isascii() or not token.isprintable():
        return _fail("Paste the token first")
    try:
        with McpClient(server.url, token) as client:
            client.list_tools()
    except McpError as e:
        return _fail(str(e))
    except (ValueError, requests.RequestException):
        return _fail("The server did not answer. Try again in a minute.")
    server.token = token
    server.save(update_fields=["token"])
    return JsonResponse({"status": "success"})


@login_required_json
def delete_mcp(request, handle):
    if request.method != "POST":
        return _fail("Method not allowed", 405)
    if not UserMcpServer.objects.filter(user=request.user_obj, handle=handle).exclude(url="").delete()[0]:
        return _fail("MCP server not found", 404)
    return JsonResponse({"status": "success"})


@login_required_json
def list_memories(request):
    """GET /api/memory: everything Heros remembers about this user."""
    enabled = Setting.objects.filter(user=request.user_obj).values_list("memory_enabled", flat=True).first()
    return JsonResponse({
        "status": "success", "enabled": enabled is not False, "limit": memory.MAX_MEMORIES, "max_chars": memory.MAX_CHARS,
        "memories": [{"id": str(m.pk), "text": m.text, "source": m.source, "date": m.updated_at.isoformat()}
                     for m in memory.load(request.user_obj)]})


@login_required_json
@json_only
def add_memories(request):
    """POST /api/memory/add {"text": "...", "import": bool}: one memory, or with import one for each line or JSON entry."""
    text, importing = request.json_data.get("text"), request.json_data.get("import") is True
    if not isinstance(text, str) or not text.strip():
        return _fail("Write something first")
    if len(text) > 500_000:
        return _fail("This is too long. Import at most 500 KB.")
    if not importing and len(text) > memory.MAX_CHARS:
        return _fail(f"Keep one memory under {memory.MAX_CHARS} characters, or use Import.")
    found = memory.read_import(text) if importing else [memory.clean(text)]
    known = {m.text.lower().rstrip(".") for m in memory.load(request.user_obj)}
    new = [t for t in found if t.lower().rstrip(".") not in known]
    room = max(0, memory.MAX_MEMORIES - len(known))
    if new and not room:
        return _fail(f"Memory is full ({memory.MAX_MEMORIES}). Delete some first.")
    if not new:
        return _fail("Heros already remembers this." if found else "Found nothing to import.")
    # The list shows the newest first, and the first line of an import should stand first
    now, source = timezone.now(), "import" if importing else "manual"
    UserMemory.objects.bulk_create(
        UserMemory(user=request.user_obj, text=item, source=source, updated_at=now - timedelta(microseconds=i))
        for i, item in enumerate(new[:room]))
    return JsonResponse({"status": "success", "added": len(new[:room]), "skipped": len(found) - len(new[:room])})


@login_required_json
@json_only
def update_memory(request, memory_id):
    row = UserMemory.objects.filter(user=request.user_obj, pk=memory_id).first()
    if not row:
        return _fail("Memory not found", 404)
    text = request.json_data.get("text")
    if len(memory.clean(text)) < 3 or len(text) > memory.MAX_CHARS:
        return _fail(f"Write 3 to {memory.MAX_CHARS} characters.")
    memory.edit(request.user_obj, row, text)
    return JsonResponse({"status": "success"})


@login_required_json
def delete_memory(request, memory_id):
    if request.method != "POST":
        return _fail("Method not allowed", 405)
    if not UserMemory.objects.filter(user=request.user_obj, pk=memory_id).delete()[0]:
        return _fail("Memory not found", 404)
    return JsonResponse({"status": "success"})


@login_required_json
def clear_memories(request):
    if request.method != "POST":
        return _fail("Method not allowed", 405)
    UserMemory.objects.filter(user=request.user_obj).delete()
    return JsonResponse({"status": "success"})


def _download(name, data, mime):
    response = HttpResponse(data, content_type=mime)
    response["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(name)}"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required_json
def chat_file(request, file_id):
    """GET /api/files/<id>: a file that this user uploaded in a chat, or a picture or video that Heros made for them."""
    row = ChatFile.objects.filter(user=request.user_obj, pk=file_id).first()
    data = chat_files.read(row) if row else None
    if data is None:
        return _fail("This file is no longer stored", 404)
    # Only a real picture gets its own type, so that the page can show it
    response = _download(row.name, data, media_router.media_type(data) or "application/octet-stream")
    response["Accept-Ranges"] = "bytes"
    part = re.fullmatch(r"bytes=(\d+)-(\d*)", request.headers.get("Range", ""))      # Safari plays a video only in parts
    if part and int(part[1]) < len(data):
        start, end = int(part[1]), min(int(part[2] or len(data)), len(data) - 1)
        if start <= end:
            response.status_code, response.content = 206, data[start:end + 1]
            response["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
    return response


@login_required_json
def storage(request):
    """GET /api/storage: how full the two spaces of the user are, and their files."""
    used = chat_files.used(request.user_obj)
    return JsonResponse({"status": "success", "files": chat_files.listing(request.user_obj), "spaces": {
        name: {"used": used[made], "limit": chat_files.MAX_SPACE[made]} for name, made in (("made", True), ("uploads", False))}})


@login_required_json
@json_only
def delete_files(request):
    """POST /api/files/delete {ids}"""
    ids = request.json_data.get("ids")
    try:
        ids = [uuid.UUID(str(i)) for i in ids[:1000]] if isinstance(ids, list) else []
    except ValueError:
        ids = []
    if not ids:
        return _fail("Choose a file to delete.")
    return JsonResponse({"status": "success", "deleted": chat_files.erase(request.user_obj, ids)})


def _who(group, request):
    return str(request.user_obj.user_id) if request.user_obj else _guest_ip_key(group, request)


# No CSRF check: it only turns text the caller already has into a file and changes nothing; the Zeno extension uses it too
@csrf_exempt
@optional_login_json
@ratelimit(key=_who, rate="60/h", block=False)
@json_only
def make_file(request):
    """POST /api/files/make {name, content}: the real file for a file card in a reply."""
    if getattr(request, "limited", False):
        return _fail("Too many files. Please try again later.", 429)
    try:
        name, data, mime = make_files.make(request.json_data.get("name", ""), request.json_data.get("content"))
    except make_files.FileError as e:
        return _fail(str(e))
    except Exception as e:
        return safe_error_response(request, logger, "make_file", e)
    return _download(name, data, mime)
