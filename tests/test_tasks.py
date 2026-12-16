from apps.core.tasks import ping


def test_ping_task_eager(settings):
    settings.CELERY_TASK_ALWAYS_EAGER = True
    from config.celery import app

    app.conf.task_always_eager = True
    try:
        assert ping.delay().get() == "pong"
    finally:
        app.conf.task_always_eager = False
