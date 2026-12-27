# -*- coding: utf-8 -*-
"""一键还原（v2.7）：把「一键备份」生成的备份文件夹，在软件里直接放回本机。

设计给不看命令行的使用者：
· 只要选一个「麒麟备份-日期-时间」文件夹，软件自己读清单、列清楚每项会放回哪里；
· 先「预演」——一行行打印将放回的目标路径，不动任何文件；
· 再「开始还原」——写之前先把新系统里的同名文件留底到 /root/麒麟备份-回滚底稿-时间/，
  写完全部按 98_权限清单.txt 把权限修回原样（例如 /etc/sudoers 440）；
· 只存了「清单文本」的项（已装软件清单等）不写回，单独列出来提示手工处理。

全部逻辑只用标准库，不依赖 PyQt，便于命令行/自检直接调用。
"""

import json
import os
import pwd
import shutil
import stat
import time

from . import core

APP_TAG = '麒麟运管 · 一键还原'
PREFIX = '麒麟备份-'
MANIFEST = '备份清单.json'
TOUCHED = []      # 还原过程中被临时改过权限的目录（收尾时按清单修回）


# ---------------------------------------------------------------- 备份文件夹发现
def _media_dirs():
    out = []
    try:
        for name in os.listdir('/media'):
            base = os.path.join('/media', name)
            out.append(base)
            try:
                for sub in os.listdir(base):
                    out.append(os.path.join(base, sub))
            except OSError:
                pass
    except OSError:
        pass
    try:
        for name in os.listdir('/run/media'):
            base = os.path.join('/run/media', name)
            out.append(base)
            try:
                for sub in os.listdir(base):
                    out.append(os.path.join(base, sub))
            except OSError:
                pass
    except OSError:
        pass
    return out


def candidate_dirs(extra=None):
    """可能存放「麒麟备份-*」的父目录：常用位置 + U 盘挂载点 + 用户自己选过的位置。"""
    dirs = []
    for path in (extra or []):
        if path and path not in dirs:
            dirs.append(path)
    home = os.path.expanduser('~')
    for path in ('/data/麒麟备份', '/data', os.path.join(home, '麒麟备份'), home,
                 '/root/麒麟备份', '/mnt', '/opt'):
        if path not in dirs:
            dirs.append(path)
    dirs += _media_dirs()
    return dirs


def list_backups(extra_dirs=None, limit=60):
    """找出所有可还原的备份文件夹，按时间从新到旧。"""
    found = {}
    for base in candidate_dirs(extra_dirs):
        try:
            names = os.listdir(base)
        except OSError:
            continue
        for name in names:
            if not name.startswith(PREFIX):
                continue
            root = os.path.join(base, name)
            if not os.path.isdir(root):
                continue
            if not os.path.isfile(os.path.join(root, MANIFEST)):
                continue
            info = read_manifest(root)
            if not info:
                continue
            found[root] = info
    out = []
    for root, info in found.items():
        out.append({'root': root,
                    'created': info.get('created', ''),
                    'items': len(info.get('items') or []),
                    'files': (info.get('totals') or {}).get('files', 0),
                    'bytes': (info.get('totals') or {}).get('bytes', 0),
                    'host': info.get('host', ''),
                    'kernel': info.get('kernel', ''),
                    'system': info.get('system', '')})
    out.sort(key=lambda r: (r['created'], r['root']), reverse=True)
    return out[:limit]


def read_manifest(root):
    try:
        with open(os.path.join(root, MANIFEST), 'r', encoding='utf-8') as fp:
            data = json.load(fp)
        if isinstance(data, dict) and isinstance(data.get('items'), list):
            return data
    except Exception:  # noqa
        pass
    return None


def label(info):
    """给下拉框看的简短说明：时间 · 主机 · 文件数。"""
    return '%s　%s　%d 个文件　%s' % (os.path.basename(info['root']),
                                     info.get('created') or '',
                                     info.get('files') or 0,
                                     core.human_size(info.get('bytes') or 0))


# ---------------------------------------------------------------- 读取清单
def inspect(root):
    """读一个备份文件夹，返回可还原项与「只能手工处理」的项。"""
    info = read_manifest(root)
    if not info:
        return {'ok': False, 'error': '这个文件夹里没有「%s」，不像一键备份生成的东西：%s'
                                      % (MANIFEST, root)}
    rows, manual = [], []
    for entry in info['items']:
        paths = [p for p in (entry.get('paths') or []) if not str(p.get('abs', '')).startswith('(命令输出)')]
        cmds = [p for p in (entry.get('paths') or []) if str(p.get('abs', '')).startswith('(命令输出)')]
        files = sum(p.get('files') or 0 for p in paths)
        nbytes = sum(p.get('bytes') or 0 for p in paths)
        base = {'key': entry.get('key') or entry.get('folder') or entry.get('name'),
                'name': entry.get('name') or entry.get('folder'),
                'folder': entry.get('folder') or '',
                'why': entry.get('why') or '',
                'restore': entry.get('restore') or '',
                'files': files, 'bytes': nbytes,
                'targets': [{'rel': p.get('rel'), 'abs': p.get('abs'),
                             'exists': os.path.exists(p.get('abs') or ''),
                             'files': p.get('files') or 0, 'bytes': p.get('bytes') or 0}
                            for p in paths],
                'cmds': [p.get('rel') for p in cmds]}
        if base['targets']:
            rows.append(base)
        if cmds or entry.get('note'):
            manual.append(base)
    return {'ok': True, 'root': root, 'info': info, 'items': rows, 'manual': manual,
            'system': info.get('system', ''), 'host': info.get('host', ''),
            'kernel': info.get('kernel', ''), 'created': info.get('created', '')}


def plan(root, keys=None):
    """把清单摊平成「一行一个放回动作」，供表格和日志使用。"""
    data = inspect(root)
    if not data.get('ok'):
        return data
    picked = []
    for item in data['items']:
        if keys and item['key'] not in keys:
            continue
        for target in item['targets']:
            src = os.path.join(root, target['rel'] or '')
            picked.append({'key': item['key'], 'name': item['name'],
                           'src': target['rel'], 'abs': target['abs'],
                           'exists': target['exists'], 'files': target['files'],
                           'bytes': target['bytes'], 'tip': item['restore'],
                           'is_dir': os.path.isdir(src)})
    return {'ok': True, 'rows': picked, 'items': data['items'], 'manual': data['manual'],
            'info': data['info']}


def total_of(rows):
    return sum(r.get('bytes') or 0 for r in rows), sum(r.get('files') or 0 for r in rows)


# ---------------------------------------------------------------- 预演
def dry_run(root, keys=None, prog=None):
    """只打印将放回的目标，不动任何文件。"""
    def note(msg):
        if prog:
            try:
                prog(msg)
            except Exception:  # noqa
                pass

    data = plan(root, keys)
    if not data.get('ok'):
        return data
    rows = data['rows']
    if not rows:
        return {'ok': False, 'error': '这份备份里没有可放回的文件（可能只存了清单文本）'}
    note('备份来源：%s（%s 由 %s 在 %s 上生成）'
         % (root, data['info'].get('created', ''), data['info'].get('host', ''),
            data['info'].get('system', '')))
    note('开始预演：下面只列出「会放回哪里」，不改任何文件')
    missing = 0
    for r in rows:
        flag = '' if r['exists'] else '（本机现在没有，会新建）'
        note('将放回：%s    ← %s%s' % (r['abs'], r['src'], flag))
        if not r['exists']:
            missing += 1
    nbytes, nfiles = total_of(rows)
    note('预演结束：%d 个目标位置，%d 个文件，约 %s；其中 %d 个本机现在不存在'
         % (len(rows), nfiles, core.human_size(nbytes), missing))
    note('确认没问题后点「④ 开始还原」；软件会先把现有同名文件留底，再写回')
    return {'ok': True, 'rows': rows, 'files': nfiles, 'bytes': nbytes}


# ---------------------------------------------------------------- 真还原
def _owner_for(path):
    """家目录里的文件要交还给原来的用户，不然还原后用户改不了自己的文件。"""
    parts = path.strip('/').split('/')
    if len(parts) >= 2 and parts[0] == 'home':
        try:
            pw = pwd.getpwnam(parts[1])
            return pw.pw_uid, pw.pw_gid
        except KeyError:
            return None
    return (0, 0)


def _apply_one(src, dst):
    """把一个备份节点写回原位。

    目录采用「合并覆盖」而不是先删后建：/etc 下有些目录（如 /etc/.kylin_act）
    权限很怪、删不掉，先删后建会失败；合并覆盖只会替换里面的同名文件。
    """
    if os.path.islink(src):
        target = os.readlink(src)
        if os.path.lexists(dst):
            if os.path.isdir(dst) and not os.path.islink(dst):
                shutil.rmtree(dst, ignore_errors=True)
            else:
                os.remove(dst)
        os.symlink(target, dst)
        return
    if os.path.isdir(src):
        if os.path.isdir(dst) and not os.path.islink(dst):
            # /etc 下有些目录权限很怪（没有 x 位，如 /etc/.kylin_act），先临时补上再写
            try:
                mode = stat.S_IMODE(os.stat(dst).st_mode)
                if mode != (mode | 0o700):
                    os.chmod(dst, mode | 0o700)
            except OSError:
                pass
            TOUCHED.append(dst)
            for name in os.listdir(src):
                _apply_one(os.path.join(src, name), os.path.join(dst, name))
            return
        if os.path.lexists(dst):
            if os.path.isdir(dst) and not os.path.islink(dst):
                shutil.rmtree(dst, ignore_errors=True)
            else:
                os.remove(dst)
        shutil.copytree(src, dst, symlinks=True)
        return
    if os.path.isdir(dst) and not os.path.islink(dst):
        shutil.rmtree(dst, ignore_errors=True)
    elif os.path.lexists(dst):
        os.remove(dst)
    shutil.copy2(src, dst)


def _restore_perms(root, restored):
    """按 98_权限清单.txt 把权限修回原样，只处理这次还原涉及到的路径。"""
    path = os.path.join(root, '98_权限清单.txt')
    if not os.path.isfile(path):
        return 0
    prefixes = tuple(os.path.join('/', p.strip('/')) for p in restored)
    fixed = 0
    try:
        with open(path, 'r', encoding='utf-8') as fp:
            for line in fp:
                line = line.strip()
                if not line or line.startswith('#'):
                    continue
                if '|' not in line:
                    continue
                mode, target = line.split('|', 1)
                if prefixes and not (target.startswith(prefixes) or target in restored):
                    continue
                if not os.path.lexists(target):
                    continue
                try:
                    os.chmod(target, int(mode, 8))
                    fixed += 1
                except Exception:  # noqa
                    pass
    except Exception:  # noqa
        pass
    return fixed


def run_restore(root, keys=None, prog=None, bak_root='/root'):
    """真的写回。写前把现有同名文件留底到 /root/麒麟备份-回滚底稿-时间/。"""
    def note(msg):
        if prog:
            try:
                prog(msg)
            except Exception:  # noqa
                pass

    if not core.is_root():
        return {'ok': False, 'error': '还原需要管理员权限：请用「启动麒麟运管.sh」以管理员权限启动后再试'}
    data = plan(root, keys)
    if not data.get('ok'):
        return data
    rows = data['rows']
    if not rows:
        return {'ok': False, 'error': '这份备份里没有可放回的文件'}

    stamp = time.strftime('%Y%m%d-%H%M%S')
    bak = os.path.join(bak_root, '麒麟备份-回滚底稿-%s' % stamp)
    core.ensure_dir(bak)
    note('现有文件留底目录：%s' % bak)

    ok = 0
    fail = 0
    errors = []
    restored = []
    del TOUCHED[:]
    for index, r in enumerate(rows, 1):
        src = os.path.join(root, r['src'])
        dst = r['abs']
        note('还原 %d/%d：%s' % (index, len(rows), dst))
        if not os.path.lexists(src):
            note('  ！备份里没有这个文件，跳过：%s' % r['src'])
            errors.append('%s（备份里缺失）' % dst)
            fail += 1
            continue
        try:
            if os.path.lexists(dst):
                safe_inside = os.path.join(bak, dst.strip('/'))
                core.ensure_dir(os.path.dirname(safe_inside))
                if os.path.isdir(dst) and not os.path.islink(dst):
                    shutil.copytree(dst, safe_inside, symlinks=True)
                elif os.path.islink(dst):
                    os.symlink(os.readlink(dst), safe_inside)
                else:
                    shutil.copy2(dst, safe_inside)
            core.ensure_dir(os.path.dirname(dst))
            _apply_one(src, dst)
            owner = _owner_for(dst)
            if owner:
                uid, gid = owner
                for base_dir, dirs, names in os.walk(dst):
                    try:
                        os.lchown(base_dir, uid, gid)
                    except OSError:
                        pass
                    for name in dirs + names:
                        try:
                            os.lchown(os.path.join(base_dir, name), uid, gid)
                        except OSError:
                            pass
                if not os.path.isdir(dst):
                    try:
                        os.lchown(dst, uid, gid)
                    except OSError:
                        pass
            ok += 1
            restored.append(dst)
        except Exception as exc:  # noqa
            fail += 1
            if isinstance(exc, PermissionError):
                tips = ('%s：被系统安全策略拒绝写入（麒麟 KySec 文件保护 / 只读属性）。'
                        '处理办法：在「安全中心 → 文件保护」里对该目录临时放行后重试，'
                        '或手工把备份里对应的文件拷回原位。' % dst)
            else:
                tips = '%s：%s' % (dst, exc)
            errors.append(tips)
            note('  ！失败：%s' % tips)

    fixed = _restore_perms(root, restored + list(TOUCHED))
    note('按备份里记录的原始权限修回：%d 个文件/目录' % fixed)
    hint = services_hint([r['key'] for r in rows])
    if hint:
        note('还原完成，建议重启这些服务：%s' % ' '.join(hint))
    note('还原结束：成功 %d 项，失败 %d 项；留底在 %s' % (ok, fail, bak))
    return {'ok': True, 'restored': ok, 'failed': fail, 'errors': errors,
            'bak': bak, 'services': hint, 'rows': rows}


SERVICE_HINTS = {
    'network': 'systemctl restart NetworkManager',
    'samba': 'systemctl restart smbd nmbd',
    'printer': 'systemctl restart cups',
    'apt': 'apt-get update',
    'cron': 'systemctl restart cron',
}


def services_hint(keys):
    """按还原了哪些项，给出要重启的服务。"""
    out = []
    joined = ' '.join(keys or [])
    for key, cmd in (('net', SERVICE_HINTS['network']), ('samba', SERVICE_HINTS['samba']),
                     ('print', SERVICE_HINTS['printer']), ('apt', SERVICE_HINTS['apt']),
                     ('cron', SERVICE_HINTS['cron']), ('auto', SERVICE_HINTS['cron'])):
        if key in joined and cmd not in out:
            out.append(cmd)
    return out


def run_service_restart(prog=None):
    """把还原后该重启的服务一起重启，并返回每一步结果。"""
    cmds = ['systemctl restart NetworkManager', 'systemctl restart smbd nmbd',
            'systemctl restart cups', 'systemctl restart cron', 'apt-get update']
    out = []
    for cmd in cmds:
        rc, text = core.sh(cmd, timeout=180)
        out.append((cmd, rc, (text or '').strip()))
        if prog:
            try:
                prog('%s → %s' % (cmd, '成功' if rc == 0 else '失败(rc=%d)' % rc))
            except Exception:  # noqa
                pass
    return out


def restore_manual_text():
    """「还原」这一页的小白操作手册，界面里可导出。"""
    return '\n'.join([
        '# 麒麟运管 · 一键还原｜小白操作手册',
        '',
        '> 一句话：**选备份文件夹 → 预演看清单 → 开始还原**，写之前软件自动把现有同名文件留底，写错能回退。',
        '',
        '## 一、什么时候用',
        '',
        '- 重装系统之后，把「一键备份」存下的网络、共享、打印机、软件源、激活授权、桌面、输入法、自启任务等放回来；',
        '- 或者系统被改坏了，想回到备份那一刻的配置。',
        '',
        '## 二、四步操作（在软件里点，不用敲命令）',
        '',
        '1. **打开「一键还原」**：左侧 `系统运维` → 分组「备份与还原」→ 卡片「一键还原」。',
        '2. **① 选择备份文件夹**：下拉框会列出本机找到的所有「麒麟备份-日期-时间」（/data、家目录、U 盘都会扫）；'
        '找不到就点「浏览其他位置…」自己选。选中后点「② 读取清单」，页面会显示这份备份是哪台机器、什么时候做的、共多少文件。',
        '3. **③ 预演（不改文件）**：日志会一行行打印「将放回：/etc/hosts ← 01_网络设置/etc/hosts」，'
        '并标出「本机现在没有，会新建」的位置。看完确认没问题再往下。',
        '4. **④ 开始还原**：弹窗会列出这次要还原几项、合计多大、留底到哪，点「是」开始。'
        '软件先把现有同名文件拷到 `/root/麒麟备份-回滚底稿-时间/`，再写回，最后按备份里的权限清单把权限改回原样。',
        '',
        '## 三、还原之后要做的两件事',
        '',
        '1. 点「重启相关服务」：自动执行 `systemctl restart NetworkManager / smbd nmbd / cups / cron` 与 `apt-get update`；',
        '2. 桌面、输入法这类要**注销重新登录**才生效；账号与 sudo 清单需要你对照 txt 清单用「用户管理」重建（软件不会替你改账号密码）。',
        '',
        '## 四、放错了怎么办',
        '',
        '- 留底目录 `/root/麒麟备份-回滚底稿-时间/` 里是按原路径存好的旧文件，把它拷回原位置即可；',
        '- 也可以在软件里重新选「还原」前的另一份备份再还原一次。',
        '',
        '## 五、几个常见问题',
        '',
        '- **备份里只有清单文本的项会还原吗？** 不会，它们（已装软件清单、账号与 sudo 文本清单）只作对照，软件会单独列出来提示你手工处理。',
        '- **能只还原其中几项吗？** 能。表格第一列打勾＝要还原，取消勾选就不动。',
        '- **还原要管理员权限吗？** 要。用「启动麒麟运管.sh」以管理员权限启动；没有权限时软件会直接提示，不会只写一半。',
        '- **换机器能还原吗？** 配置类可以；授权类要看激活是否绑定硬件；驱动类要求内核版本一致（备份清单里记了内核版本）。',
        '',
    ])
