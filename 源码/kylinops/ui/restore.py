# -*- coding: utf-8 -*-
"""一键还原页面（v2.7 新增）。

和一键备份是一对：备份页里点 5 步把东西存下来，这一页点 4 步放回去。
所有动作都写清「点哪里、会看到什么、出问题怎么办」，不需要命令行。
"""

import os

from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import (QComboBox, QFileDialog, QHBoxLayout, QLabel, QPushButton,
                             QTableWidgetItem, QWidget)

from .. import backup, core, restore
from ..theme import c
from .modules import BaseModule
from .widgets import fit_button


STEPS = (
    '<b>小白照这 4 步走（不用敲命令）：</b><br>'
    '① 在下面下拉框选一个「麒麟备份-日期-时间」（<b>U 盘里的也能选</b>），点「② 读取清单」，'
    '看清是哪台机器、什么时候做的　→　'
    '② 点「③ 预演（不改文件）」，日志会一行行写「将放回：/etc/hosts」，'
    '标「本机现在没有」的是会新建的位置，看完确认没问题　→　'
    '③ 点「④ 开始还原」，弹窗列清这次还原几项、多大、留底到哪，点「是」；'
    '<b>写之前软件先把现有同名文件留底</b>，写错能回退　→　'
    '④ 点「重启相关服务」，再注销重登（桌面/输入法才生效）'
)


class RestoreModule(BaseModule):
    key = 'tool_restore'
    title = '一键还原'
    subtitle = ('把「一键备份」存下来的 12 类设置放回本机：先预演看清放回哪里，'
                '再一键写回；写前自动留底、写完按原样修权限')

    columns = ['还原内容（勾选＝要还原）', '备份里的位置', '会放回到（本机原位置）', '大小 / 文件数']
    widths = [210, 330, 520]

    def __init__(self, ctx, parent=None):
        self.root_path = ''
        self.rows = []
        self.found = []
        self._prog = []
        self._flushed = 0
        self._task = None
        self._done = None
        self._timer = None
        super(RestoreModule, self).__init__(ctx, parent)

    # ------------------------------------------------------------ 界面
    def build_actions(self):
        self.add_action('① 选择备份文件夹', self._browse)
        self.add_action('② 读取清单', self._load)
        self.add_action('③ 预演（不改文件）', self._dry)
        self.add_action('④ 开始还原', self._restore, primary=True)
        self.add_action('重启相关服务', self._restart)
        self.add_stretch()
        self.add_action('打开备份文件夹', self._open)
        self.add_action('导出手册', self._export_manual)
        self.add_action('刷新', self.refresh)

    def build_extra(self):
        self.banner = QLabel(STEPS)
        self.banner.setWordWrap(True)
        self.banner.setStyleSheet(
            'background:%s; border:1px solid %s; border-radius:8px; padding:10px 12px; color:%s;'
            % (c(self.mode, 'ok_soft'), c(self.mode, 'border'), c(self.mode, 'text')))
        self.content_lay.insertWidget(0, self.banner)

        bar = QWidget()
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        tip = QLabel('本机找到的备份：')
        tip.setObjectName('SubTitle')
        lay.addWidget(tip)
        self.pick = QComboBox()
        self.pick.setMinimumWidth(520)
        self.pick.currentIndexChanged.connect(self._picked)
        lay.addWidget(self.pick, 1)
        browse = QPushButton('浏览其他位置…')
        browse.setCursor(Qt.PointingHandCursor)
        browse.clicked.connect(self._browse)
        fit_button(browse)
        lay.addWidget(browse)
        self.content_lay.insertWidget(1, bar)

        self.meta_lb = QLabel('还没有选备份文件夹：先在上面选一个，或点「浏览其他位置…」')
        self.meta_lb.setObjectName('SubTitle')
        self.meta_lb.setWordWrap(True)
        self.content_lay.insertWidget(2, self.meta_lb)

    # ------------------------------------------------------------ 候选备份
    def refresh(self):
        extra = []
        try:
            cfg = core.load_config() or {}
            extra = [cfg.get('backup_dest') or '']
        except Exception:  # noqa
            extra = []
        try:
            self.found = restore.list_backups([p for p in extra if p])
        except Exception as exc:  # noqa
            self.found = []
            self.logi('扫描备份文件夹失败：%s' % exc, 'err')
        self.pick.blockSignals(True)
        self.pick.clear()
        for info in self.found:
            self.pick.addItem(restore.label(info), info['root'])
        self.pick.blockSignals(False)
        if self.found:
            self.pick.setCurrentIndex(0)
            self.root_path = self.found[0]['root']
            self._show_meta(self.found[0])
            self.logi('找到 %d 份备份；最新一份：%s' % (len(self.found), self.found[0]['root']), 'info')
        else:
            self.root_path = ''
            self.meta_lb.setText('没在常用位置找到备份：/data/麒麟备份、家目录「麒麟备份」、U 盘都会自动找；'
                                 '插上 U 盘后点「刷新」，或点「浏览其他位置…」直接选文件夹')
        self._fill_empty()

    def _picked(self, _index):
        path = self.pick.currentData()
        if not path:
            return
        self.root_path = path
        for info in self.found:
            if info['root'] == path:
                self._show_meta(info)
                break

    def _show_meta(self, info):
        self.meta_lb.setText('这份备份：<b>%s</b>　由 <b>%s</b> 在 %s 生成（内核 %s）　'
                             '共 %s / %d 个文件　→ 点「② 读取清单」看能还原哪些项'
                             % (os.path.basename(info['root']), info.get('host') or '未知主机',
                                info.get('created') or '时间未知', info.get('kernel') or '未知',
                                core.human_size(info.get('bytes') or 0), info.get('files') or 0))

    def _browse(self):
        start = self.root_path or (self.found[0]['root'] if self.found else os.path.expanduser('~/麒麟备份'))
        path = QFileDialog.getExistingDirectory(
            self, '选择备份文件夹（名字形如「麒麟备份-20261227-181057」）', start)
        if not path:
            return
        if not os.path.isfile(os.path.join(path, restore.MANIFEST)):
            self.logi('这个文件夹里没有「%s」，不像一键备份生成的目录；'
                      '请选「麒麟备份-日期-时间」这一层文件夹' % restore.MANIFEST, 'warn')
        self.root_path = path
        self._load()

    def _fill_empty(self):
        self.rows = []
        if not self.table:
            return
        self.table.setRowCount(0)
        self.table_card.fit_rows()
        self.table_card.show_empty('先选一份备份，再点「② 读取清单」')

    # ------------------------------------------------------------ ② 读取清单
    def _load(self):
        root = self.root_path
        if not root or not os.path.isdir(root):
            self.logi('还没有选备份文件夹：先点「① 选择备份文件夹」', 'warn')
            return
        data = restore.inspect(root)
        if not data.get('ok'):
            self.logi(data.get('error', '读不了这份备份'), 'err')
            return
        self.root_path = root
        self.meta_lb.setText('这份备份：<b>%s</b>　由 <b>%s</b> 在 %s 生成（内核 %s）　共 %d 项'
                             % (os.path.basename(root), data.get('host') or '未知主机',
                                data.get('created') or '时间未知', data.get('kernel') or '未知',
                                len(data['items'])))
        rows = []
        for item in data['items']:
            targets = item['targets']
            show_back = '\n'.join(t['rel'] for t in targets[:3])
            if len(targets) > 3:
                show_back += '\n…共 %d 处（悬停看全部）' % len(targets)
            show_dst = '\n'.join(t['abs'] for t in targets[:3])
            if len(targets) > 3:
                show_dst += '\n…共 %d 处（悬停看全部）' % len(targets)
            size = '%s（%d 个文件）' % (core.human_size(item['bytes']), item['files'])
            rows.append({'key': item['key'], 'name': item['name'], 'back': show_back,
                         'dst': show_dst, 'size': size,
                         'tips': '\n'.join('%s → %s' % (t['rel'], t['abs']) for t in targets),
                         'on': True})
        self.rows = rows
        self._fill()
        manual = data.get('manual') or []
        self.logi('读取清单完成：可还原 %d 项（%s），另有 %d 项只有清单文本、需要手工处理%s'
                  % (len(rows), core.human_size(sum(i['bytes'] for i in data['items'])),
                     len(manual),
                     ('（%s）' % '、'.join(m['name'] for m in manual)) if manual else ''), 'ok')
        if not rows:
            self.logi('这份备份里没有可放回的实体文件，可能只备份了清单类内容', 'warn')
        core.audit('一键还原', '读取清单 %s（%d 项）' % (root, len(rows)))

    def _fill(self):
        table = self.table
        if not table:
            return
        table.setRowCount(len(self.rows))
        for r, row in enumerate(self.rows):
            head = QTableWidgetItem(row['name'])
            head.setFlags(Qt.ItemIsSelectable | Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
            head.setCheckState(Qt.Checked if row['on'] else Qt.Unchecked)
            head.setData(Qt.UserRole, row['key'])
            head.setForeground(QColor(c(self.mode, 'text')))
            head.setToolTip(row['name'])
            table.setItem(r, 0, head)
            for col, key in ((1, 'back'), (2, 'dst'), (3, 'size')):
                cell = QTableWidgetItem(str(row[key]))
                cell.setForeground(QColor(c(self.mode, 'text2')))
                cell.setToolTip(row['tips'] if col in (1, 2) else str(row[key]))
                table.setItem(r, col, cell)
        self.table_card.fit_rows()
        if self.rows:
            self.table_card.hide_empty()
        else:
            self.table_card.show_empty('这份备份里没有可还原的文件')

    def _selected(self):
        keys = []
        for r in range(self.table.rowCount()):
            item = self.table.item(r, 0)
            if item and item.checkState() == Qt.Checked:
                keys.append(item.data(Qt.UserRole))
        return keys

    # ------------------------------------------------------------ ③ 预演
    def _dry(self):
        if not self.root_path:
            self.logi('还没有选备份文件夹', 'warn')
            return
        keys = self._selected()
        if not keys:
            self.logi('一项都没勾选：表格第一列打勾＝要还原', 'warn')
            return
        self.logi('开始预演：只列出将放回的位置，不改任何文件…', 'info')
        self._start('还原预演', lambda: restore.dry_run(self.root_path, keys, prog=self._prog.append),
                    self._dry_done)

    def _dry_done(self, res):
        if not res or not res.get('ok'):
            self.logi('预演失败：%s' % (res or {}).get('error', '未知原因'), 'err')
            return
        self.logi('预演完成：%d 个目标位置 / %d 个文件 / 约 %s；确认无误后点「④ 开始还原」'
                  % (len(res['rows']), res['files'], core.human_size(res['bytes'])), 'ok')

    # ------------------------------------------------------------ ④ 开始还原
    def _restore(self):
        if not self.root_path:
            self.logi('还没有选备份文件夹', 'warn')
            return
        keys = self._selected()
        if not keys:
            self.logi('一项都没勾选：表格第一列打勾＝要还原', 'warn')
            return
        if not core.is_root():
            self.logi('还原需要管理员权限：请关闭后用「启动麒麟运管.sh」以管理员权限启动，再回来点「④ 开始还原」', 'err')
            return
        data = restore.plan(self.root_path, keys)
        if not data.get('ok'):
            self.logi(data.get('error', '读清单失败'), 'err')
            return
        rows = data['rows']
        nbytes, nfiles = restore.total_of(rows)
        names = [i['name'] for i in data['items']]
        text = ('这次要还原 %d 项：\n  · %s\n\n共 %d 个目标位置 / %d 个文件 / 约 %s\n'
                '备份来源：%s\n\n'
                '会先把你现在机器上的同名文件留底到 /root/麒麟备份-回滚底稿-时间/，再写回。\n'
                '点「是」开始还原。'
                % (len(names), '\n  · '.join(names), len(rows), nfiles,
                   core.human_size(nbytes), self.root_path))
        if not self.ask(text, '确认还原（会覆盖现网同名文件）'):
            return
        self.logi('开始还原 %d 项 → 先留底再写回（进度见日志，也可切「任务中心」）' % len(names), 'ok')
        self._start('一键还原', lambda: restore.run_restore(self.root_path, keys, prog=self._prog.append),
                    self._restore_done)

    def _restore_done(self, res):
        if not res or not res.get('ok'):
            self.logi('还原失败：%s' % (res or {}).get('error', '未知原因'), 'err')
            return
        self.logi('还原结果：成功 %d 项，失败 %d 项' % (res['restored'], res['failed']),
                  'ok' if not res['failed'] else 'warn')
        for line in (res.get('errors') or [])[:8]:
            self.logi('  · %s' % line, 'err')
        self.logi('留底目录（放错了从这里拷回去）：%s' % res['bak'], 'info')
        if res.get('services'):
            self.logi('下一步：点「重启相关服务」生效（%s）；桌面/输入法要注销重登'
                      % '，'.join(res['services']), 'info')
        core.audit('一键还原', '← %s（成功 %d 项）' % (self.root_path, res['restored']),
                   ok=not res['failed'])

    # ------------------------------------------------------------ 重启服务
    def _restart(self):
        if not core.is_root():
            self.logi('重启服务需要管理员权限：请以管理员权限启动后再点', 'err')
            return
        self.logi('开始重启网络、共享、打印、定时任务服务，并刷新软件源（约 10~60 秒）…', 'info')
        self._start('重启相关服务', lambda: restore.run_service_restart(prog=self._prog.append),
                    self._restart_done)

    def _restart_done(self, res):
        rows = res or []
        bad = [r for r in rows if r[1] != 0]
        self.logi('服务处理完成：%d 条命令执行，%d 条失败' % (len(rows), len(bad)),
                  'ok' if not bad else 'warn')
        for cmd, rc, out in bad[:5]:
            self.logi('  · %s 失败(rc=%d)：%s' % (cmd, rc, (out or '')[:160]), 'err')

    # ------------------------------------------------------------ 其他
    def _open(self):
        path = self.root_path or os.path.expanduser('~/麒麟备份')
        core.open_in_file_manager(path)
        self.logi('已打开：%s' % path, 'info')

    def _export_manual(self):
        import time
        default = os.path.expanduser('~/一键还原_小白操作手册-%s.md' % time.strftime('%Y%m%d'))
        path, _f = QFileDialog.getSaveFileName(self, '导出一键还原·小白操作手册', default,
                                              'Markdown (*.md)')
        if not path:
            return
        try:
            with open(path, 'w', encoding='utf-8') as fp:
                fp.write(restore.restore_manual_text())
            self.logi('手册已导出：%s' % path, 'ok')
        except Exception as exc:  # noqa
            self.logi('导出失败：%s' % exc, 'err')

    # ------------------------------------------------------------ 后台任务
    def _start(self, name, fn, done):
        self._prog = []
        self._flushed = 0
        self._done = done
        self._task = self.ctx.tasks.submit(name, fn)
        if self._timer is None:
            self._timer = QTimer(self)
            self._timer.timeout.connect(self._tick_task)
        self._timer.start(500)

    def _tick_task(self):
        while self._flushed < len(self._prog):
            self.logi(str(self._prog[self._flushed]), 'info')
            self._flushed += 1
        task = self._task
        if task is None or task.state in ('queued', 'running'):
            return
        if self._timer:
            self._timer.stop()
        if task.state == 'failed':
            self.logi('执行失败：%s' % (task.error or '未知错误'), 'err')
            return
        callback = self._done
        self._done = None
        if callback:
            callback(task.result)
