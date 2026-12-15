# All worker options, with their default and inclusive limits. Unknown keys are errors.
OPTIONS = {
    "workers": (4, 1, 64),
    "delay": (0, 0, 300),
    "attempts": (3, 1, 10),
}
