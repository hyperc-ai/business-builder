#!/usr/bin/env python3
"""A desktop that shows tray icons, as far as a program can tell: owns org.kde.StatusNotifierWatcher on the session bus
and writes the name of every icon that registers to the file it is given. For scripts/smoke.js."""
import sys

import gi
from gi.repository import Gio, GLib

XML = """<node><interface name="org.kde.StatusNotifierWatcher">
<method name="RegisterStatusNotifierItem"><arg type="s" direction="in"/></method>
<property name="IsStatusNotifierHostRegistered" type="b" access="read"/>
<property name="ProtocolVersion" type="i" access="read"/>
</interface></node>"""


def call(conn, sender, path, iface, method, params, invocation):
    with open(sys.argv[1], "a") as f:
        f.write(f"{params[0]}\n")
    invocation.return_value(None)


def get(conn, sender, path, iface, name):
    return GLib.Variant("b", True) if name == "IsStatusNotifierHostRegistered" else GLib.Variant("i", 0)


def on_bus(conn, name):
    conn.register_object("/StatusNotifierWatcher", Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0], call, get, None)


Gio.bus_own_name(Gio.BusType.SESSION, "org.kde.StatusNotifierWatcher", Gio.BusNameOwnerFlags.NONE, on_bus, None, None)
GLib.MainLoop().run()
