"""@cloudflare, @pollinations, @wavespeed and @elevenlabs are connectors now: what used these names before gets another one."""
from django.db import migrations

KEYS = {"connector:video": "connector:wavespeed", "connector:cloudflare-key": "connector:cloudflare",
        "connector:pollinations-key": "connector:pollinations"}
SERVERS = {"cloudflare": "cloudflare-docs", "pollinations": "pollinations-mcp", "wavespeed": "wavespeed-mcp",
           "elevenlabs": "elevenlabs-mcp", "sound": "sound-mcp"}


def rename(apps, keys, servers):
    Api, Server = apps.get_model("backend", "Api"), apps.get_model("backend", "UserMcpServer")
    for old, new in keys.items():
        taken = Api.objects.filter(model_name=new).values_list("user_id", flat=True)
        Api.objects.filter(model_name=old).exclude(user_id__in=list(taken)).update(model_name=new)
    for old, new in servers.items():
        taken = Server.objects.filter(handle=new).values_list("user_id", flat=True)
        Server.objects.filter(handle=old).exclude(user_id__in=list(taken)).update(handle=new)


def forwards(apps, schema_editor):
    rename(apps, KEYS, SERVERS)


def backwards(apps, schema_editor):
    rename(apps, {new: old for old, new in KEYS.items()}, {new: old for old, new in SERVERS.items()})


class Migration(migrations.Migration):

    dependencies = [
        ("backend", "0033_chatfile_made"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
