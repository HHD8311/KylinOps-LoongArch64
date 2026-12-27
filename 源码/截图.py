# -*- coding: utf-8 -*-
"""离屏渲染截图：用于在没有显示器的环境里验证界面。

SHOT_PAGES 支持：
    home / share / chat / printer / ... （模块页）
    dlg_share   新建共享对话框
    dlg_health  系统体检对话框
"""
import os
import sys

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QApplication

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from kylinops import core, samba  # noqa
from kylinops.app import Ctx, MainWindow, _pick_font  # noqa


def main():
    app = QApplication(sys.argv)
    app.setStyle('Fusion')
    app.setFont(_pick_font())
    ctx = Ctx(app, mode=os.environ.get('SHOT_THEME', 'light'))
    ctx.mode = os.environ.get('SHOT_THEME', 'light')
    ctx.config['theme'] = ctx.mode
    win = MainWindow(ctx)
    win.resize(1400, 872)
    win.show()

    pages = (os.environ.get('SHOT_PAGES') or 'home,share').split(',')
    outdir = os.environ.get('SHOT_DIR', '/tmp/shots')
    os.makedirs(outdir, exist_ok=True)

    def grab_widget(widget, name):
        path = os.path.join(outdir, '%s-%s.png' % (name, ctx.mode))
        widget.grab().save(path)
        print('saved', path)

    def grab_next(i=0):
        if i >= len(pages):
            app.quit()
            return
        key = pages[i]
        if key.startswith('dlg_'):
            from kylinops.ui.dialogs import HealthDialog, ShareDialog
            if key == 'dlg_share':
                dlg = ShareDialog(win, ctx.mode, users=samba.list_samba_users())
            else:
                dlg = HealthDialog(win, ctx.mode, samba.health_check())
            dlg.show()
            app.processEvents()

            def do_dlg():
                grab_widget(dlg, key)
                dlg.close()
                QTimer.singleShot(200, lambda: grab_next(i + 1))

            QTimer.singleShot(700, do_dlg)
            return

        win.open(key)
        app.processEvents()

        def do_grab():
            grab_widget(win, key)
            QTimer.singleShot(300, lambda: grab_next(i + 1))

        QTimer.singleShot(800, do_grab)

    QTimer.singleShot(600, lambda: grab_next(0))
    app.exec_()


if __name__ == '__main__':
    main()
