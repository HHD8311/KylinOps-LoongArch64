# -*- coding: utf-8 -*-
"""一键备份（v2.6）：把「重装银河麒麟后一定会丢」的配置、授权、打印、桌面与数据，
按它们在本机原来的绝对位置，打包成一个能看懂、能校验、能整份放回的备份文件夹。

面向不看命令行的使用者，所以每一项都写清两件事：
· 原位置（详细目录）——本机上到底在哪个文件夹，重装后要放回哪里；
· 不备份会怎样——丢了以后具体会出什么问题。

备份产物（每个备份文件夹里都有）：
  00_先读我-备份说明.md   照着读就能把东西放回去
  备份清单.json           机器可读的清单（每项的绝对路径、大小、sha256）
  99_校验用-sha256.txt    校验用；文件损坏或被改过会显示不一致
  90_放回原处.sh          默认只演练不动文件，加 --yes 才真的写回，写前自动留底
  01_… ~ 12_…             按原绝对路径存放（如 01_网络设置/etc/hosts）

全部逻辑只用标准库，不依赖 PyQt，便于在命令行/自检里直接调用。
"""

import glob
import hashlib
import json
import os
import pwd
import shutil
import stat
import time

from . import core

APP_TAG = '麒麟运管 · 一键备份'
CHUNK = 1024 * 1024


# ---------------------------------------------------------------- 备份项定义
def _home():
    """当前桌面登录用户的家目录（不是 root 的家目录）。"""
    try:
        user = core.session_user()
        path = core.user_home(user)
        if path and os.path.isdir(path):
            return path
    except Exception:  # noqa
        pass
    return os.path.expanduser('~')


def _user_name():
    try:
        name = core.session_user()
        if name:
            return name
    except Exception:  # noqa
        pass
    return pwd.getpwuid(os.getuid()).pw_name


def items():
    """返回备份项清单。每项：
    key        唯一标识（界面里用它记勾选状态）
    name       中文名（表格第一列）
    why        不备份会怎样（表格第三列）
    paths      原位置：绝对路径清单，可直接拷贝
    globs      原位置：按通配符找文件（授权、许可这类名字不固定的）
    cmds       [(文件名, 命令)] 把命令输出存成文本，用于「清单/参照」类
    restore    放回后需要做的动作（一句话，写进说明和脚本）
    default_on 默认是否打勾（用户文件这类量大项默认不勾）
    """
    home = _home()
    user = _user_name()
    return [
        {
            'key': 'net', 'name': '网络设置',
            'paths': ['/etc/hosts', '/etc/hostname', '/etc/resolv.conf',
                      '/etc/NetworkManager/system-connections',
                      '/etc/NetworkManager/NetworkManager.conf',
                      '/etc/network/interfaces'],
            'why': '重装后 IP、网关、DNS、hosts 全部复位：共享服务器、内网业务系统、'
                   '打印机按名字都连不上，要一台台重新问 IP',
            'restore': '放回后执行 systemctl restart NetworkManager（hosts 立即生效）',
        },
        {
            'key': 'samba', 'name': '共享与 Samba',
            'paths': ['/etc/samba/smb.conf', '/etc/samba/smbusers',
                      '/var/lib/samba/usershares'],
            'why': '重装后所有共享文件夹和共享账号消失，同事的 Windows 映射盘全部断连，'
                   '要重新建共享、重新给每个人设 Samba 密码',
            'restore': '放回后执行 systemctl restart smbd；Samba 账号密码需用 smbpasswd 重设',
        },
        {
            'key': 'printer', 'name': '打印机与驱动',
            'paths': ['/etc/cups/ppd', '/etc/cups/printers.conf', '/etc/cups/cupsd.conf'],
            'why': '重装后打印机列表清空，型号和 PPD 驱动要重新找、重新装，'
                   '网络打印机还得重新输地址',
            'restore': '放回后执行 systemctl restart cups，打印机直接出现在列表里',
        },
        {
            'key': 'apt', 'name': '软件源与 APT',
            'paths': ['/etc/apt/sources.list', '/etc/apt/sources.list.d',
                      '/etc/apt/apt.conf.d', '/etc/apt/preferences.d'],
            'why': '重装后只剩默认源：内网源、离线源、代理配置全没了，'
                   '装软件会报「无法定位软件包」或一直卡在连接',
            'restore': '放回后执行 apt-get update',
        },
        {
            'key': 'license', 'name': '系统激活与软件授权',
            'paths': ['/etc/.kyinfo', '/etc/.kyactivation', '/etc/.kyhwid',
                      '/etc/.kyhardware', '/etc/LICENSE', '/etc/os-release'],
            'globs': ['/etc/.ky*', '/etc/LICENSE*', '/etc/kylin/license*',
                      '/var/lib/kylin-activation/*', '/var/lib/kylin-license/*',
                      '/etc/*.lic', '/opt/*/license*.dat', '/opt/*/license*.lic',
                      '/opt/*/bin/*.lic', '/usr/local/*/license*.lic',
                      '/usr/local/*/license*.dat', '/etc/vmware/license*',
                      '/opt/dmdbms/bin/dm.lic', '/opt/KingbaseES/*/license*'],
            'why': '这是最容易丢也最难补的一项：麒麟服务序列号、激活码、硬件绑定信息，'
                   '以及达梦/金仓/WPS/MATLAB/VMware 的授权文件，重装后没有就得重新申请',
            'restore': '重装后按「00_先读我」里的激活说明导入 .kyactivation；软件授权按文件名放回原目录',
        },
        {
            'key': 'account', 'name': '账号与 sudo 清单',
            'paths': ['/etc/sudoers.d', '/etc/sudoers'],
            'cmds': [('账号清单.txt', 'getent passwd'),
                     ('用户组清单.txt', 'getent group'),
                     ('sudo 组成员.txt', 'getent group sudo; getent group wheel'),
                     ('账号有效期与锁定状态.txt', 'passwd -S -a 2>/dev/null')],
            'why': '重装后账号全没了：业务账号要一个个重建，谁能 sudo 也要重新授权，'
                   '密码规则和到期时间容易漏',
            'restore': '对照「账号清单.txt」用「用户管理」重建账号；sudoers.d 可直接放回 '
                       '/etc/sudoers.d（务必先 visudo -c 检查）',
        },
        {
            'key': 'desktop', 'name': '桌面与主题',
            'paths': ['{HOME}/.config/ukui', '{HOME}/.config/gtk-3.0',
                      '{HOME}/.config/dconf', '{HOME}/.config/kylin',
                      '{HOME}/.local/share/backgrounds'],
            'cmds': [('桌面配置.dconf', 'dconf dump /')],
            'why': '重装后壁纸、任务栏位置、快捷键、字体大小、窗口样式全部复位，'
                   '要照记忆一点点调回来',
            'restore': '放回后执行 dconf load / < 桌面配置.dconf，注销重登生效',
        },
        {
            'key': 'ime', 'name': '输入法与字体',
            'paths': ['{HOME}/.config/fcitx', '{HOME}/.config/fcitx5',
                      '{HOME}/.local/share/fcitx5', '{HOME}/.config/fontconfig',
                      '{HOME}/.local/share/fonts'],
            'why': '重装后搜狗/五笔的自造词、词库、常用短语全丢，自装字体也没了，'
                   '打字习惯要重新养一遍',
            'restore': '放回后注销重登；字体执行 fc-cache -fv',
        },
        {
            'key': 'data', 'name': '用户文件（桌面/文档/下载/图片）',
            'paths': ['{HOME}/桌面', '{HOME}/文档', '{HOME}/下载', '{HOME}/图片'],
            'why': '重装系统会连家目录一起清掉：桌面上的表格、文档里的合同、下载的安装包'
                   '全没了，而且没有任何提示',
            'restore': '放回 /home/<用户名>/ 下对应目录即可（文件名不变）',
            'default_on': False,
        },
        {
            'key': 'soft', 'name': '已装软件清单',
            'paths': [],
            'cmds': [('已装软件清单.txt', 'dpkg --get-selections | grep -v deinstall'),
                     ('手动安装的deb清单.txt',
                      'grep -h " install " /var/log/dpkg.log* 2>/dev/null | tail -200'),
                     ('软件源可用包数量.txt', 'apt-cache stats 2>/dev/null | head -8')],
            'why': '重装后想不起来原来装过什么：专业软件、插件、驱动包只能靠回忆一个个找',
            'restore': '仅作对照清单：用「应用商店修复」或离线 deb 批量安装照单装回',
        },
        {
            'key': 'driver', 'name': '自装驱动与内核模块',
            'paths': ['/lib/modules/{KERNEL}/extra', '/etc/modprobe.d', '/etc/modules'],
            'why': '重装后自己编译的网卡/显卡/采集卡驱动没了，外设直接不工作，'
                   '而驱动源码可能已经找不到',
            'restore': '放回后执行 depmod -a；内核版本必须与备份时一致（见清单里的 kernel）',
        },
        {
            'key': 'autostart', 'name': '开机自启与定时任务',
            'paths': ['/etc/rc.local', '/etc/xdg/autostart', '/etc/cron.d',
                      '/var/spool/cron/crontabs', '{HOME}/.config/autostart'],
            'why': '重装后开机自启的业务程序、每天定时备份/同步的任务全都不再执行，'
                   '往往过几天才发现数据没同步',
            'restore': '放回后执行 systemctl restart cron；自启项重新登录后生效',
        },
    ]


def _expand(item):
    """把 {HOME}/{KERNEL} 占位符换成真实路径，返回(固定路径, 通配符)。"""
    kernel = os.uname().release
    home = _home()
    paths = [(p.replace('{HOME}', home).replace('{KERNEL}', kernel)) for p in item.get('paths', [])]
    globs = [(g.replace('{HOME}', home).replace('{KERNEL}', kernel)) for g in item.get('globs', [])]
    return paths, globs


def item_paths(item):
    """这一项在本机上真实存在的路径（含通配符展开），已去重、已排序。"""
    paths, globs = _expand(item)
    found = []
    for p in paths:
        if os.path.exists(p):
            found.append(p)
    for pattern in globs:
        for p in glob.glob(pattern):
            if os.path.exists(p) and p not in found:
                found.append(p)
    return sorted(found)


def _tree_size(path):
    """返回(文件数, 字节数)。只统计普通文件，符号链接不计。"""
    if os.path.isfile(path):
        try:
            return 1, os.path.getsize(path)
        except OSError:
            return 0, 0
    files, total = 0, 0
    for root, _dirs, names in os.walk(path, onerror=lambda e: None):
        for name in names:
            fp = os.path.join(root, name)
            try:
                if os.path.islink(fp):
                    continue
                total += os.path.getsize(fp)
                files += 1
            except OSError:
                continue
    return files, total


def scan(keys=None):
    """扫描每项在本机上是否存在、占多少空间。返回清单（不写任何文件）。"""
    rows = []
    for item in items():
        if keys and item['key'] not in keys:
            continue
        found = item_paths(item)
        files, size = 0, 0
        for p in found:
            f, s = _tree_size(p)
            files += f
            size += s
        rows.append({'key': item['key'], 'name': item['name'], 'why': item['why'],
                     'restore': item['restore'], 'found': found, 'files': files,
                     'bytes': size, 'cmds': item.get('cmds', []),
                     'default_on': item.get('default_on', True)})
    return rows


# ---------------------------------------------------------------- 工具
def _sha256(path):
    h = hashlib.sha256()
    try:
        with open(path, 'rb') as fp:
            while True:
                block = fp.read(CHUNK)
                if not block:
                    break
                h.update(block)
    except OSError:
        return ''
    return h.hexdigest()


def _rel(abs_path):
    """绝对路径 → 备份文件夹内的相对路径（去掉开头的 /）。"""
    return abs_path.lstrip('/')


def _copy_path(src, dst):
    """把 src 复制到 dst，保留权限与时间。"""
    core.ensure_dir(os.path.dirname(dst))
    if os.path.isdir(src) and not os.path.islink(src):
        if os.path.isdir(dst):
            shutil.rmtree(dst, ignore_errors=True)
        shutil.copytree(src, dst, symlinks=True)
    else:
        if os.path.lexists(dst):
            try:
                os.remove(dst)
            except OSError:
                pass
        shutil.copy2(src, dst)


def _share_readable(root, user=''):
    """把备份交给桌面用户并保证「能读、能拷到 U 盘」。

    root 跑程序时拷出来的文件属主是 root、权限 700/600，普通用户连复制都会失败；
    这里统一改成桌面用户所有，并补上读权限（目录补 rx、文件补 r）。
    原始权限逐条写进 98_权限清单.txt，放回脚本会照它 chmod 回去。
    """
    uid = gid = -1
    try:
        pw = pwd.getpwnam(user or _user_name())
        uid, gid = pw.pw_uid, pw.pw_gid
    except Exception:  # noqa
        pass
    mode_lines = []
    for base, dirs, names in os.walk(root):
        for target in dirs + names:
            fp = os.path.join(base, target)
            if target == '98_权限清单.txt':
                continue
            try:
                st = os.lstat(fp)
            except OSError:
                continue
            rel = os.path.relpath(fp, root).replace('\\', '/')
            parts = rel.split('/')
            abs_target = '/' + '/'.join(parts[1:]) if len(parts) >= 2 else ''
            if abs_target:
                mode_lines.append('%o|%s' % (stat.S_IMODE(st.st_mode), abs_target))
            try:
                if uid >= 0:
                    os.lchown(fp, uid, gid)
                if not stat.S_ISLNK(st.st_mode):
                    add = 0o555 if stat.S_ISDIR(st.st_mode) else 0o444
                    os.chmod(fp, stat.S_IMODE(st.st_mode) | add)
            except OSError:
                continue
    # 备份根目录本身也交给用户：否则小白在文件管理器里删不掉这个文件夹
    try:
        if uid >= 0:
            os.lchown(root, uid, gid)
        os.chmod(root, 0o755)
    except OSError:
        pass
    mode_file = os.path.join(root, '98_权限清单.txt')
    try:
        with open(mode_file, 'w', encoding='utf-8') as fp:
            fp.write('# 原始权限|放回目标（90_放回原处.sh 会照这里 chmod 回去）\n')
            fp.write('\n'.join(sorted(mode_lines)) + '\n')
        if uid >= 0:
            os.lchown(mode_file, uid, gid)
        os.chmod(mode_file, 0o644)
    except OSError:
        pass


def default_dest():
    """默认存放位置：优先 /data（Kylin 的数据分区），否则家目录下「麒麟备份」。"""
    for cand in ('/data/麒麟备份', '/home/%s/麒麟备份' % _user_name()):
        try:
            core.ensure_dir(cand)
            probe = os.path.join(cand, '.write-test')
            with open(probe, 'w') as fp:
                fp.write('ok')
            os.remove(probe)
            return cand
        except Exception:  # noqa
            continue
    return os.path.expanduser('~/麒麟备份')


def _free_space(path):
    try:
        st = os.statvfs(path)
        return st.f_bavail * st.f_frsize
    except Exception:  # noqa
        return 0


# ---------------------------------------------------------------- 备份
def run_backup(dest_root, keys=None, prog=None, readme_extra=''):
    """执行备份。dest_root 是父目录，函数会在里面建「麒麟备份-日期-时间」。
    prog 是可选的进度回调：prog('文字')。返回结果字典。"""
    def note(msg):
        if prog:
            try:
                prog(msg)
            except Exception:  # noqa
                pass

    rows = scan(keys)
    picked = [r for r in rows if r['found'] or r['cmds']]
    if not picked:
        return {'ok': False, 'error': '没有可备份的内容：本机上这些位置都不存在'}

    stamp = time.strftime('%Y%m%d-%H%M%S')
    root = os.path.join(dest_root, '麒麟备份-%s' % stamp)
    core.ensure_dir(root)
    note('备份文件夹：%s' % root)

    manifest = {
        'app': APP_TAG, 'app_version': core.APP_VERSION,
        'created': time.strftime('%Y-%m-%d %H:%M:%S'),
        'host': '', 'user': _user_name(), 'home': _home(),
        'kernel': os.uname().release, 'arch': os.uname().machine,
        'items': [],
    }
    try:
        sysinfo = core.SysInfo()
        manifest['host'] = sysinfo.hostname
        manifest['system'] = sysinfo.os_name
    except Exception:  # noqa
        manifest.setdefault('system', '')

    total_files, total_bytes = 0, 0
    sha_lines = []
    restore_rows = []      # (备份内相对路径, 原绝对路径, 说明)
    manual_steps = []

    for index, row in enumerate(picked, 1):
        folder_name = '%02d_%s' % (index, row['name'])
        folder = os.path.join(root, folder_name)
        core.ensure_dir(folder)
        entry = {'key': row['key'], 'name': row['name'], 'why': row['why'],
                 'restore': row['restore'], 'folder': folder_name, 'paths': [],
                 'note': ''}
        note('正在备份 %d/%d：%s' % (index, len(picked), row['name']))

        # 1) 目录 / 文件按原绝对路径拷贝
        for src in row['found']:
            rel = _rel(src)
            dst = os.path.join(folder, rel)
            files, size = _tree_size(src)
            try:
                _copy_path(src, dst)
            except Exception as exc:  # noqa
                entry['paths'].append({'abs': src, 'rel': os.path.join(folder_name, rel),
                                       'files': 0, 'bytes': 0, 'error': str(exc)})
                note('  ！%s 复制失败：%s（可能需要管理员权限）' % (src, exc))
                continue
            entry['paths'].append({'abs': src, 'rel': os.path.join(folder_name, rel),
                                   'files': files, 'bytes': size})
            total_files += files
            total_bytes += size
            restore_rows.append((os.path.join(folder_name, rel), src, row['restore']))

        # 2) 命令输出存成文本（清单类，不涉及文件夹回写）
        for fname, cmd in row.get('cmds', []):
            rc, out = core.sh(cmd, timeout=120)
            target = os.path.join(folder, fname)
            try:
                with open(target, 'w', encoding='utf-8') as fp:
                    fp.write('# 采集命令：%s\n# 采集时间：%s\n# 返回码：%s\n\n'
                             % (cmd, time.strftime('%Y-%m-%d %H:%M:%S'), rc))
                    fp.write(out or '（无输出）\n')
                entry['paths'].append({'abs': '(命令输出) %s' % cmd,
                                       'rel': os.path.join(folder_name, fname),
                                       'files': 1, 'bytes': os.path.getsize(target)})
                total_files += 1
                total_bytes += os.path.getsize(target)
                manual_steps.append('%s：%s' % (row['name'], fname))
            except Exception as exc:  # noqa
                note('  ！生成 %s 失败：%s' % (fname, exc))

        manifest['items'].append(entry)

    # 3.1) sha256 校验清单
    note('正在计算校验值…')
    for dirpath, _dirs, names in os.walk(root):
        for name in names:
            if name in ('99_校验用-sha256.txt',):
                continue
            fp = os.path.join(dirpath, name)
            if os.path.islink(fp):
                continue
            digest = _sha256(fp)
            if digest:
                sha_lines.append('%s  %s' % (digest, os.path.relpath(fp, root).replace('\\', '/')))
    with open(os.path.join(root, '99_校验用-sha256.txt'), 'w', encoding='utf-8') as fp:
        fp.write('\n'.join(sorted(sha_lines)) + '\n')

    # 4) 清单
    manifest['totals'] = {'files': total_files, 'bytes': total_bytes, 'items': len(manifest['items'])}
    with open(os.path.join(root, '备份清单.json'), 'w', encoding='utf-8') as fp:
        json.dump(manifest, fp, ensure_ascii=False, indent=2)

    # 5) 说明与放回脚本
    with open(os.path.join(root, '00_先读我-备份说明.md'), 'w', encoding='utf-8') as fp:
        fp.write(readme_text(manifest, root, readme_extra))
    script = os.path.join(root, '90_放回原处.sh')
    with open(script, 'w', encoding='utf-8', newline='\n') as fp:
        fp.write(restore_script(restore_rows, manual_steps))
    try:
        os.chmod(script, os.stat(script).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    except OSError:
        pass

    # 6) 最后一步：属主交还桌面用户 + 补齐读权限（否则 root 拷出来的 700/600 文件，
    #    普通用户连「拷到 U 盘」都做不到），原始权限写进 98_权限清单.txt 供放回时还原
    note('正在把备份文件夹交给当前用户、并记录原始权限…')
    _share_readable(root)

    note('备份完成：%d 个文件，共 %s' % (total_files, core.human_size(total_bytes)))
    return {'ok': True, 'root': root, 'files': total_files, 'bytes': total_bytes,
            'items': len(manifest['items']), 'manifest': manifest}


def manual_text():
    """独立的「小白操作手册」：界面里点「导出手册」就存这份，安装目录里也放一份。"""
    lines = [
        '# 麒麟运管 · 一键备份｜小白操作手册',
        '',
        '> 一句话：**点 5 下，把「重装系统一定会丢」的东西存成一个文件夹；重装后跑一个脚本放回去。**',
        '> 不用记命令，下面每一步都写清了点哪里、会看到什么、出问题怎么办。',
        '',
        '## 一、先认清：这个功能解决什么问题',
        '',
        '重装系统会把系统盘上的设置全部清掉。除了你自己的文件，还有 12 类东西会跟着消失，'
        '而且大多数人事前想不到——比如共享文件夹、打印机驱动、系统激活码、'
        '内网软件源、开机自启的业务程序。一条条重新配，通常要花一整天。',
        '',
        '「一键备份」把这 12 类东西**按它们在本机原来的位置**打包，'
        '所以放回去的时候不需要你判断「这文件该放哪」，脚本会照原路放回。',
        '',
        '## 二、五步操作（在软件里点，不用命令行）',
        '',
        '1. **打开软件**：双击「麒麟运管」→ 左侧点「系统运维」→ 分组「备份与还原」→ 卡片「一键备份」。',
        '2. **换存放位置（第 1 步按钮）**：点「① 换存放位置」，选一个**不在系统盘上**的空盘'
        '（有 `/data` 分区就选 `/data`；没有就插 U 盘选 U 盘）。'
        '备份默认放在 `/data/麒麟备份`，选完按钮下面会显示当前存放位置和剩余空间。',
        '3. **看清要备份什么（这一步只看，不用点）**：表格四列分别是'
        '「备份内容」「原位置（详细目录）」「不备份会怎样」「大小」。'
        '**第一列前面的勾=要备份**，不想备份就点一下取消勾选；'
        '「用户文件（桌面/文档/下载/图片）」默认不勾，文件多、耗时长，需要就自己勾上。',
        '4. **点「③ 开始备份」**：会先弹一个确认框，列出「这次要备份的 N 项 + 合计大小 + 存到哪」，'
        '看一遍点「是」。然后等日志区跑完（一般 1~3 分钟；勾了用户文件可能要十几分钟）。'
        '跑完日志最后一行是「备份完成：X 个文件，共 Y」。',
        '5. **点「④ 校验备份」**：出现「全部一致（N 个文件）」才算真的成功；'
        '如果有「内容不一致/文件不见了」，把那份备份删掉重新备份一次。',
        '',
        '备份成功后点「⑤ 打开备份文件夹」，里面会看到这些文件：',
        '',
        '| 文件/文件夹 | 作用 |',
        '| --- | --- |',
        '| `00_先读我-备份说明.md` | **先看这个**：里面列了每项的原位置和放回方法 |',
        '| `备份清单.json` | 机器可读清单（路径、大小、校验值），不用管 |',
        '| `99_校验用-sha256.txt` | 校验用清单，用来判断文件有没有坏 |',
        '| `98_权限清单.txt` | 每个文件原来是什么权限；放回时脚本照它 chmod 回去（如 sudoers 440）|',
        '| `90_放回原处.sh` | **重装后跑它**：默认只演练，加 `--yes` 才真的写回 |',
        '| `01_网络设置` … `12_…` | 按原绝对路径存放的实体文件 |',
        '',
        '## 三、重装系统后怎么放回去（两种方式，任选）',
        '',
        '**方式 A：在软件里点（推荐，v2.7 起）** —— 打开「麒麟运管 → 系统运维 → 备份与还原 → 一键还原」，'
        '在下拉框选中这份「麒麟备份-日期-时间」（U 盘里的也能选）→ 点「② 读取清单」→ 点「③ 预演（不改文件）」'
        '看一遍将放回的位置 → 点「④ 开始还原」。软件会先把新系统里的同名文件留底到 '
        '`/root/麒麟备份-回滚底稿-时间/`，再写回，并按 `98_权限清单.txt` 把权限改回原样；'
        '最后点「重启相关服务」即可。',
        '',
        '**方式 B：跑脚本（老办法，效果一样）**',
        '',
        '1. 装好新系统、能进桌面后，把整个「麒麟备份-日期-时间」文件夹拷回新系统（放哪都行，'
        '桌面也可以）。',
        '2. 打开文件夹，双击 `90_放回原处.sh` → 选「在终端中运行」→ 它会**只演练**：'
        '一行行打印「将放回：/etc/hosts」这样的清单，不动你任何文件。',
        '3. 确认清单没问题后，在终端里执行：`sudo bash 90_放回原处.sh --yes`。'
        '它会先把新系统里的同名文件留底到 `/root/麒麟备份-回滚底稿-时间/`，再照原路放回。'
        '放完按提示执行一次 `systemctl restart NetworkManager smbd cups cron; apt-get update`。',
        '',
        '> 放错了不怕：留底目录里的文件可以原样拷回去。',
        '',
        '## 四、12 类备份内容逐条说明（原位置 + 丢了会怎样）',
        '',
        '| # | 备份内容 | 原位置（本机详细目录） | 不备份会怎样 | 放回后要做什么 |',
        '| --- | --- | --- | --- | --- |',
    ]
    for idx, item in enumerate(items(), 1):
        paths = item_paths(item)
        cell = '<br>'.join('`%s`' % p for p in paths) if paths else '（命令输出，无目录）'
        lines.append('| %d | **%s** | %s | %s | %s |'
                     % (idx, item['name'], cell, item['why'], item['restore']))
    lines += [
        '',
        '## 五、几个常被问到的问题',
        '',
        '- **备份能直接换机器用吗？** 配置类（网络、共享、打印、软件源、桌面、输入法）可以；'
        '授权类要看激活是否绑定硬件（`.kyhwid` 就是机器码），换机器需重新激活；'
        '驱动类要求内核版本一致（清单里记了 kernel）。',
        '- **备份会改我现在的系统吗？** 不会。备份只读不写，唯一写入的地方是你选的存放位置。',
        '- **要多大空间？** 表格最后一列就是每项大小，全部勾选一般是几十 MB 到几 GB'
        '（大头是用户文件）；按钮下方显示了目标盘剩余空间，不够会提示。',
        '- **多久做一次？** 建议在「要重装系统之前」「装完新软件/改完共享之后」各做一次，'
        '并保留最近 2~3 份。',
        '- **备份里有敏感内容吗？** 有：激活码、授权文件、`/etc/sudoers`。'
        '不要把备份文件夹发到群里或公网。',
        '',
    ]
    return '\n'.join(lines)


def verify(root):
    """按 99_校验用-sha256.txt 重新算一遍，返回(正常数, 错误列表)。"""
    list_file = os.path.join(root, '99_校验用-sha256.txt')
    if not os.path.isfile(list_file):
        return 0, ['缺少 99_校验用-sha256.txt，这不是本程序生成的备份']
    ok_count, bad = 0, []
    with open(list_file, 'r', encoding='utf-8') as fp:
        for line in fp:
            line = line.rstrip('\n')
            if not line.strip() or '  ' not in line:
                continue
            digest, rel = line.split('  ', 1)
            target = os.path.join(root, rel)
            if not os.path.exists(target):
                bad.append('文件不见了：%s' % rel)
                continue
            digest_now = _sha256(target)
            if not digest_now:
                bad.append('读不了（权限不够，请用管理员权限再校验）：%s' % rel)
                continue
            if digest_now != digest:
                bad.append('内容不一致：%s' % rel)
                continue
            ok_count += 1
    return ok_count, bad


# ---------------------------------------------------------------- 文案
def readme_text(manifest, root, extra=''):
    lines = [
        '# %s' % APP_TAG,
        '',
        '> 这份备份是「麒麟运管 → 一键备份」生成的，**照着本文件就能把东西放回去**。',
        '',
        '| 项目 | 内容 |', '| --- | --- |',
        '| 备份时间 | %s |' % manifest.get('created', ''),
        '| 主机名 | %s |' % (manifest.get('host') or '—'),
        '| 系统 | %s（内核 %s，%s）|' % (manifest.get('system') or '银河麒麟',
                                          manifest.get('kernel', ''), manifest.get('arch', '')),
        '| 登录用户 | %s（家目录 %s）|' % (manifest.get('user', ''), manifest.get('home', '')),
        '| 备份位置 | `%s` |' % root,
        '| 合计 | %d 个文件，%s |' % (manifest['totals']['files'],
                                      core.human_size(manifest['totals']['bytes'])),
        '',
        '## 一、这份备份里有什么（每一项的原位置都写清楚了）',
        '',
        '| 备份内容 | 原位置（详细目录） | 不备份会怎样 | 放回后要做什么 |',
        '| --- | --- | --- | --- |',
    ]
    for entry in manifest['items']:
        abs_list = [p['abs'] for p in entry['paths']]
        lines.append('| **%s** | %s | %s | %s |' % (
            entry['name'],
            '<br>'.join('`%s`' % a for a in abs_list) if abs_list else '（命令输出，无目录）',
            entry['why'], entry['restore']))
    lines += [
        '',
        '## 二、重装系统后怎么放回去',
        '',
        '**最省事的做法**：打开「麒麟运管 → 系统运维 → 备份与还原 → **一键还原**」，选这份备份文件夹 →'
        '「② 读取清单」→「③ 预演」→「④ 开始还原」，软件会先留底再写回，写完全按本份清单恢复权限。',
        '',
        '也可以按下面的老办法手动跑脚本（效果一样）：',
        '',
        '1. **先别急着开机操作**：把这份文件夹拷到 U 盘或另一台电脑，确认能打开、'
        '能看到上面的文件。',
        '2. **装好新系统、能进桌面后**，把整个文件夹拷回新系统的家目录（例如 `/home/用户名/`）。',
        '3. 打开文件夹里的 **`90_放回原处.sh`**：',
        '   - 先直接双击/运行一次（**不加参数**）→ 它只「演练」，一行行告诉你将要放回哪些路径，'
        '不动任何文件；',
        '   - 确认没问题后，在终端里执行 `sudo bash 90_放回原处.sh --yes` → 真正写回；'
        '写回前它会把新系统里的同名文件先备份到 `/root/麒麟备份-回滚底稿-时间/`，'
        '放错了还能拿回来。',
        '',
        '> 放回 `网络设置`、`共享与 Samba`、`打印机与驱动` 之后，记得按每一项的'
        '「放回后要做什么」重启对应服务（说明里已逐条写明）。',
        '',
        '## 三、怎么确认备份没坏',
        '',
        '- 在「麒麟运管 → 系统运维 → 备份与还原 → 一键备份」里点 **「④ 校验备份」**，'
        '出现「全部一致」才算成功；',
        '- 也可以在任何 Linux 上执行：`cd 备份文件夹 && sha256sum -c 99_校验用-sha256.txt`。',
        '',
        '## 四、注意',
        '',
        '- 备份里含激活码、授权文件、`/etc/sudoers` 等敏感内容，**不要外发**，'
        '建议存公司内网盘或加密 U 盘；',
        '- 「用户文件」如果没打勾就没在这份备份里，需要单独拷贝；',
        '- 账号/密码不会以可登录的形式备份（只存清单），重装后请用「用户管理」重建账号并重设密码。',
    ]
    if extra:
        lines += ['', '## 五、本次备注', '', extra]
    return '\n'.join(lines) + '\n'


def restore_script(rows, manual_steps):
    """生成 90_放回原处.sh：默认演练，--yes 才写回，写前留底。"""
    body = ['#!/bin/bash',
            '# %s 生成的「放回原处」脚本' % APP_TAG,
            '# 用法：bash 90_放回原处.sh            → 只演练，不动文件',
            '#      sudo bash 90_放回原处.sh --yes → 真的写回（写前自动留底）',
            'set -u',
            'HERE="$(cd "$(dirname "$0")" && pwd)"',
            'YES=0',
            '[ "${1:-}" = "--yes" ] && YES=1',
            'STAMP="$(date +%Y%m%d-%H%M%S)"',
            'BAK="/root/麒麟备份-回滚底稿-$STAMP"',
            '',
            'if [ "$YES" = "1" ] && [ "$(id -u)" != "0" ]; then',
            '  echo "写回需要管理员权限，请用：sudo bash $0 --yes"',
            '  exit 1',
            'fi',
            '',
            'echo "备份目录：$HERE"',
            'if [ "$YES" = "1" ]; then echo "模式：写回（原文件留底到 $BAK）"; '
            'else echo "模式：演练（不改任何文件，确认后加 --yes 再跑一次）"; fi',
            'echo',
            'ROWS=(']
    for rel, dst, note in rows:
        body.append('"%s|%s|%s"' % (rel, dst, note.replace('|', '/')))
    body += [')',
             '',
             'ok=0; skip=0',
             'for row in "${ROWS[@]}"; do',
             '  src="${row%%|*}"; rest="${row#*|}"',
             '  dst="${rest%%|*}"; tip="${rest#*|}"',
             '  s="$HERE/$src"',
             '  if [ ! -e "$s" ]; then echo "跳过（备份里没有）：$dst"; skip=$((skip+1)); continue; fi',
             '  if [ "$YES" = "0" ]; then echo "将放回：$dst    ← $src"; ok=$((ok+1)); continue; fi',
             '  mkdir -p "$BAK/$(dirname "${dst#/}")" 2>/dev/null',
             '  if [ -e "$dst" ]; then cp -a "$dst" "$BAK/$(dirname "${dst#/}")/" 2>/dev/null; fi',
             '  mkdir -p "$(dirname "$dst")"',
             '  rm -rf "$dst"',
             '  if cp -a --no-preserve=ownership "$s" "$dst"; then echo "已放回：$dst"; ok=$((ok+1)); '
             'else echo "失败：$dst"; fi',
             '  [ -n "$tip" ] && echo "    ↳ 放回后要做：$tip"',
             'done',
             '',
             'echo',
             'if [ "$YES" = "1" ] && [ -f "$HERE/98_权限清单.txt" ]; then',
             '  echo "按备份时记录的原始权限修回…"',
             '  while IFS="|" read -r m p; do',
             '    case "$m" in \\#*) continue ;; esac',
             '    if [ -e "$p" ]; then chmod "$m" "$p" 2>/dev/null; fi',
             '  done < "$HERE/98_权限清单.txt"',
             '  echo "权限已按原样修回（例如 /etc/sudoers 恢复 440）"',
             'fi',
             'echo',
             'echo "完成：$ok 项，跳过 $skip 项"',
             'if [ "$YES" = "1" ]; then',
             '  echo "原文件留底：$BAK"',
             '  echo "建议接着执行：systemctl restart NetworkManager smbd cups cron; apt-get update"',
             'fi',
             '']
    if manual_steps:
        body += ['# 以下内容只存了清单/文本，需要照着手工处理：']
        for step in manual_steps:
            body.append('#   · %s' % step)
        body.append('')
    return '\n'.join(body)
