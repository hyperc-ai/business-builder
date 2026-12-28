"""Keeps the packages a member installed for a Python of their own (`pip install --user`) out of this one: they would
come before the app's. Python runs this file at every start, after it put that folder on the path. (Its own site.py
cannot be changed for this: Python uses the copy built into it.)"""
import os
import site
import sys


def leave_out() -> None:
    if not site.ENABLE_USER_SITE:
        return
    here, there = (os.path.normcase(os.path.abspath(p)) for p in (os.path.dirname(__file__), site.getusersitepackages()))
    paths = [os.path.normcase(os.path.abspath(p)) for p in sys.path]
    if there in paths:
        first = paths.index(there)             # what its .pth files named follows it, then comes this folder
        end = paths.index(here, first) if here in paths[first:] else first + 1
        del sys.path[first:end]
    site.ENABLE_USER_SITE = False              # so usercustomize is not run, and a venv made from here says the same


leave_out()
del leave_out
