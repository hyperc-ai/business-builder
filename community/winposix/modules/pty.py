"""pty for bizbuilder/terminal.py alone (hooks.py). term.py puts its own openpty in place."""


def openpty():
    raise OSError("the terminal needs winposix/term.py")
