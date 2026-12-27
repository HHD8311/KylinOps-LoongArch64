# -*- coding: utf-8 -*-
"""一键备份页面（v2.6 新增，v2.7 加入「存放位置自选」）。

设计给不看命令行的使用者：
· 顶部一行「小白照这 5 步走」，按钮就是 ①~⑤，顺序即操作顺序；
· 表格直接写出「原位置（详细目录）」和「不备份会怎样」，不用翻说明书；
· 第一列勾选框＝要备份，执行前弹确认清单，跑完提示去校验。
"""

import os
import time

from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import (QFileDialog, QLabel, QListWidget, QListWidgetItem,
                             QTableWidgetItem)

from .. import backup, core, restore
from ..theme import c
from .dialogs import BaseDialog
from .modules import BaseModule


STEPS = (
    '<b>小白照这 5 步走（不用敲命令）：</b><br>'
    '① 点上方「① 换存放位置」，选<b>存到哪都行</b>（有 /data 就选 /data，没有就插 U 盘，或自己挑一个空目录）　→　'
    '② 看下面表格：<b>第一列打勾＝要备份</b>（不想备份就点一下取消），'
    '第二列是它在本机的<b>原位置目录</b>，第三列是<b>不备份会怎样</b>　→　'
    '③ 点「② 扫描一遍」看清大小，再点「③ 开始备份」，确认清单后等日志跑完　→　'
    '④ 点「④ 校验备份」，出现「<b>全部一致</b>」才算成功　→　'
    '⑤ 重装系统后在左侧「一键还原」页选中这份备份，按提示点「④ 开始还原」就能放回来'
    '（也可以在备份文件夹里跑「90_放回原处.sh」，效果一样）'
)


class BackupModule(BaseModule):
    key = 'tool_backup'
    title = '一键备份'
    subtitle = ('把重装系统后必丢的 12 类东西（网络 / 共享 / 打印 / 授权 / 账号清单 / 桌面 / 输入法 / '
                '用户文件 / 软件清单 / 驱动 / 开机自启）按「原位置」打包，产物自带校验值和一键放回脚本')

    columns = ['备份内容（勾选＝要备份）', '原位置（详细目录，鼠标悬停看全部）',
               '不备份会怎样', '大小 / 文件数']
    widths = [200, 520, 400]

    def __init__(self, ctx, parent=None):
        try:
            cfg = core.load_config() or {}
        except Exception:  # noqa
            cfg = {}
        dest = cfg.get('backup_dest') or ''
        if not dest or not os.path.isdir(dest):
            try:
                dest = backup.default_dest()
            except Exception:  # noqa
                dest = os.path.expanduser('~/麒麟备份')
        self.dest = dest
        self.rows = []
        self.sizes = {}          # key -> (files, bytes)
        self.last_root = ''
        self._prog = []
        self._flushed = 0
        self._task = None
        self._done = None
        self._timer = None
        super(BackupModule, self).__init__(ctx, parent)

    # ------------------------------------------------------------ 界面补充
    def build_actions(self):
        self.add_action('① 换存放位置', self._choose_dest)
        self.add_action('② 扫描一遍', self._scan)
        self.add_action('③ 开始备份', self._backup, primary=True)
        self.add_action('④ 校验备份', self._verify)
        self.add_action('⑤ 打开备份文件夹', self._open)
        self.add_stretch()
        self.add_action('导出手册', self._export_manual)
        self.add_action('刷新', self.refresh)

    def build_extra(self):
        self.banner = QLabel(STEPS)
        self.banner.setWordWrap(True)
        self.banner.setStyleSheet(
            'background:%s; border:1px solid %s; border-radius:8px; padding:10px 12px; color:%s;'
            % (c(self.mode, 'ok_soft'), c(self.mode, 'border'), c(self.mode, 'text')))
        self.content_lay.insertWidget(0, self.banner)
        self.dest_lb = QLabel('')
        self.dest_lb.setObjectName('SubTitle')
        self.dest_lb.setWordWrap(True)
        self.content_lay.insertWidget(1, self.dest_lb)
        self._update_dest_label()

    def _update_dest_label(self):
        free = backup._free_space(self.dest) if os.path.isdir(self.dest) else 0
        self.dest_lb.setText('存放位置：<b>%s</b>　剩余空间：%s　'
                             '（点「① 换存放位置」可自己选：/data 数据盘、U 盘、或任意空目录；选过会记住）'
                             % (self.dest, core.human_size(free) if free else '未知'))

    # ------------------------------------------------------------ 表格
    def refresh(self):
        rows = []
        for item in backup.items():
            paths = backup.item_paths(item)
            if paths:
                show = '\n'.join(paths[:3])
                if len(paths) > 3:
                    show += '\n…共 %d 处（悬停看全部）' % len(paths)
            elif item.get('cmds'):
                show = '（命令输出，无固定目录）'
            else:
                show = '本机没有这一项'
            files, nbytes = self.sizes.get(item['key'], (None, None))
            if files is None:
                size = '点「② 扫描一遍」'
            elif files == 0 and not paths:
                size = '本机没有（跳过）'
            else:
                size = '%s（%d 个文件）' % (core.human_size(nbytes), files)
            rows.append({'key': item['key'], 'name': item['name'], 'paths': show,
                         'tips': '\n'.join(paths) if paths else show,
                         'why': item['why'], 'size': size,
                         'on': item.get('default_on', True)})
        self.rows = rows
        self._fill()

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
            head.setToolTip('%s\n%s' % (row['name'], row['why']))
            table.setItem(r, 0, head)
            for col, key in ((1, 'paths'), (2, 'why'), (3, 'size')):
                cell = QTableWidgetItem(str(row[key]))
                cell.setForeground(QColor(c(self.mode, 'text2')))
                cell.setToolTip(row['tips'] if col == 1 else str(row[key]))
                table.setItem(r, col, cell)
        self.table_card.fit_rows()
        if self.rows:
            self.table_card.hide_empty()
        else:
            self.table_card.show_empty('没有可备份的项')

    def _selected(self):
        keys = []
        for r in range(self.table.rowCount()):
            item = self.table.item(r, 0)
            if item and item.checkState() == Qt.Checked:
                keys.append(item.data(Qt.UserRole))
        return keys

    # ------------------------------------------------------------ ① 存放位置
    def _remember_dest(self, path):
        self.dest = path
        try:
            cfg = core.load_config() or {}
            cfg['backup_dest'] = path
            core.save_config(cfg)
        except Exception:  # noqa
            pass
        self._update_dest_label()

    def _candidates(self):
        """常用存放位置（带剩余空间），每一项后面都带说明。"""
        out = []
        home = os.path.expanduser('~')
        spots = [('/data/麒麟备份', '系统数据盘 /data（推荐，重装系统不会清）'),
                 ('/data', '系统数据盘 /data 根目录'),
                 ('/mnt', '/mnt（常见外挂数据盘）'),
                 (os.path.join(home, '麒麟备份'), '家目录「麒麟备份」（不推荐：重装会一起清掉）')]
        for base in (restore._media_dirs() or []):
            spots.append((base, 'U 盘 / 移动硬盘：%s' % base))
        for path, why in spots:
            try:
                if not os.path.isdir(path):
                    continue
            except OSError:
                continue
            free = backup._free_space(path)
            out.append(('%s ｜ 剩余 %s ｜ %s' % (path, core.human_size(free) if free else '未知', why),
                        path))
        return out

    def _choose_dest(self):
        dlg = DestDialog(self, self.mode, self._candidates(), self.dest)
        if dlg.exec_() != dlg.Accepted or not dlg.chosen:
            return
        path = dlg.chosen
        if os.path.abspath(path).rstrip('/') in ('/', '/etc', '/usr', '/boot', '/var', '/root'):
            self.logi('不能直接存到 %s：系统目录不适合放备份，请换 /data、U 盘或自己的文件夹' % path, 'err')
            return
        if not os.access(path, os.W_OK):
            self.logi('%s 当前不可写（可能需要管理员权限），换一个位置试试' % path, 'warn')
            return
        self._remember_dest(path)
        self.logi('备份将保存到：%s（这个选择会记住，下次打开软件还是它）' % path, 'ok')

    # ------------------------------------------------------------ ② 扫描
    def _scan(self):
        self.logi('开始扫描：逐项核对本机上的原位置、文件数与体积（只读，不改任何东西）…', 'info')
        try:
            rows = backup.scan()
        except Exception as exc:  # noqa
            self.logi('扫描失败：%s' % exc, 'err')
            return
        self.sizes = dict((r['key'], (r['files'], r['bytes'])) for r in rows)
        self.refresh()
        total = sum(r['bytes'] for r in rows)
        files = sum(r['files'] for r in rows)
        missing = [r['name'] for r in rows if not r['found'] and not r['cmds']]
        self.logi('扫描完成：%d 项，合计约 %s / %d 个文件；本机没有的项会自动跳过%s'
                  % (len(rows), core.human_size(total), files,
                     ('（%s）' % '、'.join(missing)) if missing else ''), 'ok')

    # ------------------------------------------------------------ ③ 备份
    def _backup(self):
        keys = self._selected()
        if not keys:
            self.logi('一个都没勾选：请在表格第一列把要备份的项打勾', 'warn')
            return
        names = [r['name'] for r in self.rows if r['key'] in keys]
        total = sum(self.sizes.get(k, (0, 0))[1] for k in keys)
        if not os.path.isdir(self.dest):
            try:
                core.ensure_dir(self.dest)
            except Exception as exc:  # noqa
                self.logi('存放位置不可用：%s（%s）' % (self.dest, exc), 'err')
                return
        free = backup._free_space(self.dest)
        if total and free and free < total * 1.2:
            self.logi('目标盘剩余 %s，这次约需 %s，空间可能不够（可换 /data 或 U 盘）'
                      % (core.human_size(free), core.human_size(total)), 'warn')
        text = ('这次要备份 %d 项：\n  · %s\n\n合计约 %s\n存到：%s\n\n'
                '备份只读本机文件，不会改动现有系统。点「是」开始。'
                % (len(names), '\n  · '.join(names), core.human_size(total), self.dest))
        if not self.ask(text, '确认备份清单'):
            return
        self.logi('开始备份 %d 项 → %s（可切到「任务中心」看进度）' % (len(keys), self.dest), 'ok')
        self._start('一键备份', lambda: backup.run_backup(self.dest, keys, prog=self._prog.append),
                    self._backup_done)

    def _backup_done(self, res):
        if not res or not res.get('ok'):
            self.logi('备份未完成：%s' % (res or {}).get('error', '未知原因'), 'err')
            return
        self.last_root = res['root']
        self.logi('备份完成：%d 项 / %d 个文件 / %s' % (res['items'], res['files'],
                                                        core.human_size(res['bytes'])), 'ok')
        self.logi('备份文件夹：%s' % res['root'], 'ok')
        self.logi('下一步：点「④ 校验备份」确认「全部一致」；再点「⑤ 打开备份文件夹」，'
                  '里面「00_先读我-备份说明.md」写清了每项原位置和放回方法', 'info')
        core.audit('一键备份', '→ %s（%d 个文件）' % (res['root'], res['files']))

    # ------------------------------------------------------------ ④ 校验
    def _verify(self):
        root = self.last_root
        if not root or not os.path.isdir(root):
            root = QFileDialog.getExistingDirectory(self, '选择要校验的备份文件夹（麒麟备份-日期-时间）',
                                                    self.last_root or self.dest)
        if not root:
            return
        if not os.path.isfile(os.path.join(root, '99_校验用-sha256.txt')):
            self.logi('这个文件夹里没有「99_校验用-sha256.txt」，不像一键备份生成的目录：%s' % root, 'warn')
            return
        self.logi('开始校验：逐个文件重算 SHA256（文件多时需要 1~3 分钟）…', 'info')
        self._start('校验备份', lambda: backup.verify(root),
                    lambda res: self._verify_done(root, res))

    def _verify_done(self, root, res):
        ok_count, bad = res if res else (0, ['校验失败'])
        if bad:
            self.logi('校验结果：%d 个一致，%d 个有问题 —— 这份备份不可信，建议删掉重备'
                      % (ok_count, len(bad)), 'err')
            for line in bad[:8]:
                self.logi('  · %s' % line, 'err')
            return
        self.last_root = root
        self.logi('校验结果：全部一致（%d 个文件），这份备份可以放心用' % ok_count, 'ok')

    # ------------------------------------------------------------ ⑤ 打开
    def _open(self):
        path = self.last_root if (self.last_root and os.path.isdir(self.last_root)) else self.dest
        core.open_in_file_manager(path)
        self.logi('已打开：%s' % path, 'info')

    # ------------------------------------------------------------ 导出手册
    def _export_manual(self):
        default = os.path.expanduser('~/一键备份_小白操作手册-%s.md' % time.strftime('%Y%m%d'))
        path, _f = QFileDialog.getSaveFileName(self, '导出一键备份·小白操作手册', default,
                                              'Markdown (*.md)')
        if not path:
            return
        try:
            with open(path, 'w', encoding='utf-8') as fp:
                fp.write(backup.manual_text())
            self.logi('手册已导出：%s' % path, 'ok')
        except Exception as exc:  # noqa
            self.logi('导出失败：%s' % exc, 'err')

    # ------------------------------------------------------------ 后台任务通用轮询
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


class DestDialog(BaseDialog):
    """选择备份存放位置：常用位置带剩余空间，也可以自己挑任意目录。

    v2.7 新增。以前是用 QInputDialog 让用户选，样式会透明、文字与页面重叠；
    改成本对话框后有自己的标题栏、说明、列表与「就用这个位置」按钮，
    最后一项「自己挑一个目录…」再弹 QFileDialog，任意文件夹都行。
    """

    BROWSE = '__browse__'

    def __init__(self, parent, mode, candidates, current):
        super(DestDialog, self).__init__(parent, '选择备份存放位置', mode, 680, 430)
        self.chosen = ''
        tip = QLabel('备份文件夹会建在你选的这个目录里（名字形如「麒麟备份-20261227-181057」）。<br>'
                     '建议选<b>不在系统盘</b>的位置：有 /data 数据盘就选它，没有就插 U 盘；'
                     '也可以「自己挑一个目录」，任意文件夹都行。')
        tip.setObjectName('SubTitle')
        tip.setWordWrap(True)
        self.root.addWidget(tip)
        self.lst = QListWidget()
        self.lst.setMinimumHeight(220)
        self.lst.setStyleSheet('QListWidget{border:1px solid %s; border-radius:6px;}'
                               % c(mode, 'border'))
        cur_row = 0
        for index, (text, path) in enumerate(candidates):
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, path)
            self.lst.addItem(item)
            try:
                if path and current and os.path.abspath(path) == os.path.abspath(current):
                    cur_row = index
            except Exception:  # noqa
                pass
        browse = QListWidgetItem('自己挑一个目录…（弹出选择框，任意文件夹都行）')
        browse.setData(Qt.UserRole, self.BROWSE)
        self.lst.addItem(browse)
        self.lst.setCurrentRow(cur_row)
        self.root.addWidget(self.lst, 1)
        self.ok_btn = self.add_buttons('就用这个位置')
        self.ok_btn.clicked.connect(self._ok)

    def _ok(self):
        item = self.lst.currentItem()
        if item is None:
            return
        path = item.data(Qt.UserRole)
        if path == self.BROWSE:
            start = os.path.expanduser('~/麒麟备份')
            picked = QFileDialog.getExistingDirectory(
                self, '选择备份存放位置（任意目录都行，建议不在系统盘）',
                start if os.path.isdir(start) else os.path.expanduser('~'))
            if not picked:
                return
            self.chosen = picked
            self.accept()
            return
        self.chosen = path
        self.accept()
