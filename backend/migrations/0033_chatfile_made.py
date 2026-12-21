from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('backend', '0032_user_is_banned'),
    ]

    operations = [
        migrations.AddField(
            model_name='chatfile',
            name='made',
            field=models.BooleanField(default=False),
        ),
    ]
