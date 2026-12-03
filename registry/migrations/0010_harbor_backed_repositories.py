"""Repositories, tags and teams now live in Harbor (or are gone); stars keep only a name."""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('registry', '0009_repository_starred_by'),
    ]

    operations = [
        migrations.DeleteModel(name='TeamRepositoryPermission'),
        migrations.DeleteModel(name='Tag'),
        migrations.DeleteModel(name='Team'),
        migrations.DeleteModel(name='Repository'),
        migrations.CreateModel(
            name='Star',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('repository', models.CharField(max_length=511)),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='stars', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'ordering': ['repository'],
            },
        ),
        migrations.AddConstraint(
            model_name='star',
            constraint=models.UniqueConstraint(fields=('user', 'repository'), name='unique_star_per_user'),
        ),
    ]
