from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('backend', '0031_memory_and_chat_files'),
    ]

    operations = [
        migrations.AddField(
            model_name='user',
            name='is_banned',
            field=models.BooleanField(default=False),
        ),
    ]
