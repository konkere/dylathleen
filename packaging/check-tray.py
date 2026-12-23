"""Run inside check-rc-x11 against the installed package and the session notification server."""
import logging
import os
import subprocess

from PyQt5.QtTest import QTest

from dylathleen.api.abstract.model import PackageUpdate
from dylathleen.tray import new_tray_icon
from dylathleen.view.core.config import CoreConfigManager
from dylathleen.session.updates import report, notify

if os.getenv('DYLATHLEEN_TEST_CONTAINER') != '1' or os.geteuid() == 0:
    raise SystemExit('Run as an ordinary user in a disposable container.')

config = CoreConfigManager().get_config()
config['system']['notifications'] = True
app, tray = new_tray_icon(config, logging.getLogger('tray'), subscribe=False)
tray.show()
QTest.qWait(500)
assert tray.isSystemTrayAvailable() and tray.isVisible() and not tray.icon().isNull()
update = PackageUpdate('test', '2', 'flatpak', 'Editor')
state = {}
for _ in range(2):
    state, alert = report(state, ([update], False, False))
    if alert:
        notify(state, config['locale'])
    tray.display_report(dict(state, available=True))
    assert tray.icon().cacheKey() == tray.icon_updates.cacheKey() and '1 available update' in tray.toolTip()
tray.display_report({})
assert tray.icon().cacheKey() == tray.icon_default.cacheKey()
tray.action_about.trigger()
assert tray.dialog_about.isVisible()
tray.dialog_about.close()
QTest.qWait(200)
assert tray.isVisible()
for action, attr, title in ((tray.action_manage, 'manage_process', 'Dylath-Leen'),
                            (tray.action_settings, 'settings_process', 'Settings (Dylath-Leen)')):
    action.trigger()
    child = getattr(tray, attr)
    try:
        action.trigger()
        assert getattr(tray, attr) is child
        for _ in range(300):
            lines = subprocess.check_output(['wmctrl', '-lp'], text=True).splitlines()
            found = [line.split(None, 4)[0] for line in lines if len(line.split(None, 4)) == 5
                     and line.split()[2] == str(child.pid) and line.split(None, 4)[4] == title]
            if found:
                break
            QTest.qWait(100)
        assert found, (title, lines)
        subprocess.run(['wmctrl', '-ic', found[0]], check=True)
        assert child.wait(timeout=15) == 0
    finally:
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=10)
tray.hide()
print('Tray updates, About, main window and settings passed.')
