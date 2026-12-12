#!/usr/bin/python3
"""Exercise the installed Snapper GUI against a named disposable config."""
import sys
import traceback
from uuid import uuid4

import dbus
from snappergui import snapper
from snappergui.application import Application
from gi.repository import GLib


def main():
    if len(sys.argv) != 2 or not sys.argv[1].startswith('lab-'):
        raise SystemExit('Pass the name of a disposable lab-* Snapper config')
    config = sys.argv[1]
    description = f'fedora-workstation GUI smoke {uuid4()}'
    app = Application()
    errors = []
    snapshot = None
    deadline = GLib.get_monotonic_time() + 30 * GLib.USEC_PER_SEC

    def check_widget():
        nonlocal snapshot
        ui = app.snappergui
        assert ui and ui.window.get_visible(), 'GTK window did not open'
        assert config in ui.configView, f'Snapper config not listed: {config}'
        ui.stack.set_visible_child_name(config)
        widget = ui.configView[config]
        snapshot = snapper.CreateSingleSnapshot(config, description, '', dbus.Dictionary({}, signature='ss'))
        while True:
            model = widget._TreeView.get_model()
            if model is not None and any(row[0] == snapshot and row[5] == description for row in model):
                break
            yield 'D-Bus create signal did not populate the GTK widget'
        snapper.DeleteSnapshots(config, dbus.Array([snapshot], signature='u'))
        while any(row[0] == snapshot for row in widget._TreeView.get_model()):
            yield 'D-Bus delete signal did not update the GTK widget'
        snapshot = None
        print(f'Snapper GTK window and D-Bus create/list/delete passed for {config}')

    steps = check_widget()

    def cleanup():
        try:
            if snapshot is not None and any(row[0] == snapshot for row in snapper.ListSnapshots(config)):
                snapper.DeleteSnapshots(config, dbus.Array([snapshot], signature='u'))
        except Exception:
            errors.append(traceback.format_exc())
        app.quit()

    def poll():
        try:
            waiting = next(steps)
            if GLib.get_monotonic_time() < deadline:
                return GLib.SOURCE_CONTINUE
            errors.append(waiting)
        except StopIteration:
            pass
        except Exception:
            errors.append(traceback.format_exc())
        cleanup()
        return GLib.SOURCE_REMOVE

    GLib.timeout_add(200, poll)
    exit_code = app.run([sys.argv[0]])
    if errors:
        print(''.join(errors), file=sys.stderr)
    return bool(exit_code or errors)


if __name__ == '__main__':
    sys.exit(main())
