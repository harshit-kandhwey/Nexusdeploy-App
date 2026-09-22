# name -> (option, default, minimum). The soft limit raises inside the task so it can
# clean up; the hard limit kills the child. The visibility timeout is how long Redis
# waits for an acknowledgement before redelivering, so it must outlast the hard limit.
_CELERY_SETTINGS = {
    "CELERY_TASK_SOFT_TIME_LIMIT": ("task_soft_time_limit", 30, 1),
    "CELERY_TASK_TIME_LIMIT": ("task_time_limit", 60, 2),
    "CELERY_PREFETCH_MULTIPLIER": ("worker_prefetch_multiplier", 1, 1),
    "CELERY_VISIBILITY_TIMEOUT": ("visibility_timeout", 3600, 60),
}


def parse_celery_options(environ):
    """
    Celery reliability settings from CELERY_TASK_SOFT_TIME_LIMIT, CELERY_TASK_TIME_LIMIT
    (seconds), CELERY_PREFETCH_MULTIPLIER and CELERY_VISIBILITY_TIMEOUT (seconds).
    Returns (options, errors); every invalid value is reported, none silently defaulted.
    """
    options, errors = {}, []
    for var, (key, default, minimum) in _CELERY_SETTINGS.items():
        raw = environ.get(var)
        if raw is None or raw.strip() == "":
            options[key] = default
            continue
        try:
            value = int(raw.strip())
        except ValueError:
            errors.append(f"{var} must be an integer, got {raw!r}")
            continue
        if value < minimum:
            errors.append(f"{var} must be at least {minimum}, got {value}")
            continue
        options[key] = value
    if not errors:
        if options["task_soft_time_limit"] >= options["task_time_limit"]:
            errors.append("CELERY_TASK_SOFT_TIME_LIMIT must be lower than CELERY_TASK_TIME_LIMIT")
        if options["visibility_timeout"] <= options["task_time_limit"]:
            errors.append(
                "CELERY_VISIBILITY_TIMEOUT must be higher than CELERY_TASK_TIME_LIMIT, "
                "or Redis redelivers a task that is still running"
            )
    return options, errors
