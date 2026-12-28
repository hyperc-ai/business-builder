"""The app's calls to language models are not recorded. The app calls these where it finishes one and where it cleans up."""


def record(*_args, **_named) -> None:
    pass


def prune(*_args) -> None:
    pass
