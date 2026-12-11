"""把 Javis 装成 ~/Applications/Javis.app：只在菜单栏显示，双击启动，可以设为开机启动。

  Contents/Info.plist              只在菜单栏显示（LSUIElement），以及麦克风、自动化的用途说明
  Contents/MacOS/Javis             主程序（C，在本机编译）：在自己的进程里载入项目 .venv 的 Python，运行 python -m javis run。
                                   进程本身就是 Javis.app，所以：
                                   · Javis 运行时再次打开 App，macOS 把「重新打开」事件发给它，Javis 打开设置窗口；
                                   · 通知显示 Javis 的名字和图标（不再是「脚本编辑器」）；
                                   · 屏幕录制、麦克风等权限记在 Javis 名下，而不是「终端」。
  Contents/Resources/*.aiff        系统提示音的副本（通知中心只在 App 包里找通知的声音文件）
  Contents/Resources/Javis.icns    图标（在本机绘制）

Python 没有共享库（静态编译）时退回子进程方式：主程序以子进程运行 Resources/launch.sh 并等它结束；
没有 C 编译器时主程序就是 launch.sh。这两种方式下通知会显示为「脚本编辑器」，再次打开 App 也不会弹出设置窗口。

App 直接运行项目里的源码：改了代码重启 Javis 就生效，不用重新安装；移动了项目目录才需要重新安装。
"""
from __future__ import annotations

import math
import os
import plistlib
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from .. import __version__
from ..config import ROOT

APP_PATH = Path("~/Applications/Javis.app").expanduser()
BUNDLE_ID = "local.javis.desktop"
LSREGISTER = ("/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework"
              "/Support/lsregister")

SPAWN_C = r"""
/* Javis.app 启动器（子进程方式）：以子进程运行 Resources/launch.sh 并等待，退出信号转发给它。 */
#include <errno.h>
#include <libgen.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/wait.h>

extern char **environ;
static volatile pid_t child = -1;

static void forward(int sig) {
    if (child > 0) kill(child, sig);
}

int main(void) {
    char exe[PATH_MAX], real[PATH_MAX], script[PATH_MAX];
    uint32_t size = sizeof(exe);
    if (_NSGetExecutablePath(exe, &size) != 0 || realpath(exe, real) == NULL) return 1;
    snprintf(script, sizeof(script), "%s/../Resources/launch.sh", dirname(real));
    char *argv[] = {"/bin/zsh", script, NULL};
    struct sigaction sa = {0};
    sa.sa_handler = forward;
    sigemptyset(&sa.sa_mask);
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGHUP, &sa, NULL);
    pid_t pid;
    if (posix_spawn(&pid, "/bin/zsh", NULL, NULL, argv, environ) != 0) {
        perror("posix_spawn");
        return 1;
    }
    child = pid;
    int status = 0;
    while (waitpid(pid, &status, 0) < 0) {
        if (errno != EINTR) return 1;
    }
    return WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
}
"""


EMBED_C = r"""
/* Javis.app 主程序（python -m javis install-app 在本机编译）：在本进程里运行项目 .venv 的 Python，执行 python -m javis run。
   进程本身就是 Javis.app：再次打开 App 时收到「重新打开」事件；通知和权限都记在 Javis 名下。 */
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static const char *PROJECT = @PROJECT@;
static const char *PYTHON = @PYTHON@;       /* 项目的 .venv/bin/python：不解析软链接，Python 靠它找到 pyvenv.cfg */
static const char *LIBPYTHON = @LIBPYTHON@; /* 这个 Python 的共享库（Python.framework/Versions/X.Y/Python） */
static const char *DATA_DIR = @DATA_DIR@;
static const char *LOG = @LOG@;
static const char *CONFIG = @CONFIG@;       /* 空 = 默认的 config.toml */

typedef int (*py_main_t)(int, char **);

static void mkdirs(const char *path) {
    char buf[PATH_MAX];
    if (strlcpy(buf, path, sizeof(buf)) >= sizeof(buf)) return;
    for (char *p = buf + 1; *p; p++) {
        if (*p == '/') { *p = 0; mkdir(buf, 0755); *p = '/'; }
    }
    mkdir(buf, 0755);
}

int main(void) {
    char exe[PATH_MAX], self[PATH_MAX];
    uint32_t size = sizeof(exe);
    if (_NSGetExecutablePath(exe, &size) != 0 || realpath(exe, self) == NULL) self[0] = 0;
    setenv("PATH", "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin", 1);
    setenv("JAVIS_APP", "1", 1);
    setenv("PYTHONUNBUFFERED", "1", 1);
    if (self[0]) setenv("JAVIS_APP_EXECUTABLE", self, 1);  /* 保存设置后重启时重新执行它 */
    mkdirs(DATA_DIR);
    int fd = open(LOG, O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (fd >= 0) {
        dup2(fd, STDOUT_FILENO);
        dup2(fd, STDERR_FILENO);
        if (fd > STDERR_FILENO) close(fd);
    }
    if (chdir(PROJECT) != 0) {
        fprintf(stderr, "Javis.app：进不去项目目录 %s（%s）。移动了项目的话，在新位置重新运行 python -m javis install-app\n",
                PROJECT, strerror(errno));
        return 1;
    }
    char *args[] = {(char *)PYTHON, "-m", "javis", "-c", (char *)CONFIG, "run", NULL};
    if (!CONFIG[0]) {
        args[3] = "run";
        args[4] = NULL;
    }
    int n = 0;
    while (args[n]) n++;
    setenv("__PYVENV_LAUNCHER__", PYTHON, 1);  /* 和 .venv/bin/python 做的一样：让 Python 使用项目的虚拟环境 */
    void *lib = dlopen(LIBPYTHON, RTLD_NOW | RTLD_GLOBAL);
    py_main_t py_main = lib ? (py_main_t)dlsym(lib, "Py_BytesMain") : NULL;
    if (py_main) return py_main(n, args);
    fprintf(stderr, "Javis.app：载入 %s 失败（%s），改用 %s 启动：通知和权限会记在 Python 名下\n", LIBPYTHON, dlerror(), PYTHON);
    unsetenv("__PYVENV_LAUNCHER__");
    execv(PYTHON, args);
    fprintf(stderr, "Javis.app：无法启动 %s（%s）\n", PYTHON, strerror(errno));
    return 1;
}
"""


def launch_script(project: Path, python: Path, data_dir: Path, config: Path | None = None) -> str:
    q = lambda p: shlex.quote(str(p))  # noqa: E731
    cfg_arg = f" -c {q(config)}" if config else ""
    return f"""#!/bin/zsh
# Javis.app 的启动脚本（由 python -m javis install-app 生成，重新安装会覆盖）
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export JAVIS_APP=1
export PYTHONUNBUFFERED=1
cd {q(project)} || exit 1
mkdir -p {q(data_dir)}
exec {q(python)} -m javis{cfg_arg} run >> {q(data_dir / "app.log")} 2>&1
"""


def info_plist(project: Path) -> dict:
    return {
        "CFBundleName": "Javis", "CFBundleDisplayName": "Javis", "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleExecutable": "Javis", "CFBundlePackageType": "APPL", "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleShortVersionString": __version__, "CFBundleVersion": __version__, "CFBundleIconFile": "Javis",
        "LSUIElement": True, "LSMinimumSystemVersion": "13.0", "NSHighResolutionCapable": True,
        "NSMicrophoneUsageDescription": "Javis 用麦克风听你说话：唤醒词和语音指令都在本机识别。",
        "NSAppleEventsUsageDescription": "Javis 通过 System Events 读取前台窗口，并在你同意后操作日历、提醒事项等应用。",
        "JavisProjectDir": str(project),
    }


def c_string(text: str) -> str:
    """C 字符串字面量：可打印的 ASCII 原样保留，其余字节（中文、引号、反斜杠等）写成八进制转义。"""
    out = []
    for b in os.fsencode(text):
        ch = chr(b)
        out.append(ch if 0x20 <= b < 0x7F and ch not in '"\\?' else f"\\{b:03o}")
    return '"' + "".join(out) + '"'


def python_library(python: Path) -> Path | None:
    """这个 Python 的共享库：python.org / Homebrew 的 Python.framework，或用 --enable-shared 编译的 libpython。
    静态编译的 Python 没有，返回 None。"""
    code = ("import os, sysconfig as s\n"
            "v = s.get_config_var\n"
            "lib = v('LDLIBRARY') or ''\n"
            "print(os.path.join(v('PYTHONFRAMEWORKPREFIX'), lib) if v('PYTHONFRAMEWORK') else\n"
            "      os.path.join(v('LIBDIR') or '', lib) if v('Py_ENABLE_SHARED') else '')\n")
    try:
        r = subprocess.run([str(python), "-I", "-c", code], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = r.stdout.strip()
    path = Path(out) if r.returncode == 0 and out else None
    return path if path and path.is_file() else None


def embed_source(project: Path, python: Path, library: Path, data_dir: Path, config: Path | None = None) -> str:
    values = {"@PROJECT@": project, "@PYTHON@": python, "@LIBPYTHON@": library, "@DATA_DIR@": data_dir,
              "@LOG@": data_dir / "app.log", "@CONFIG@": config or ""}
    src = EMBED_C
    for key, value in values.items():
        src = src.replace(key, c_string(str(value)))
    return src


def _compile(source: str, out: Path) -> bool:
    clang = shutil.which("clang") or (shutil.which("xcrun") and "xcrun")
    if not clang:
        return False
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "main.c"
        src.write_text(source)
        cmd = ([clang, "clang"] if clang == "xcrun" else [clang]) + [
            "-O2", "-Wall", "-mmacosx-version-min=13.0", "-o", str(out), str(src)]
        r = subprocess.run(cmd, capture_output=True, text=True)
    return r.returncode == 0 and out.exists()


def _copy_sounds(resources: Path) -> None:
    for sound in Path("/System/Library/Sounds").glob("*.aiff"):
        shutil.copyfile(sound, resources / sound.name)


# ---- 图标：深色圆角底 + 发光圆环 + 三段内弧 + 中心光点（CoreGraphics 绘制，线程安全）----------
def draw_icon(size: int, path: Path) -> None:
    import Quartz as Q

    s = size / 1024.0
    cs = Q.CGColorSpaceCreateWithName(Q.kCGColorSpaceSRGB)
    ctx = Q.CGBitmapContextCreate(None, size, size, 8, 0, cs, Q.kCGImageAlphaPremultipliedLast)
    color = lambda r, g, b, a=1.0: Q.CGColorCreate(cs, [r, g, b, a])  # noqa: E731
    inset = 100 * s
    Q.CGContextSaveGState(ctx)
    Q.CGContextAddPath(ctx, Q.CGPathCreateWithRoundedRect(
        Q.CGRectMake(inset, inset, size - 2 * inset, size - 2 * inset), 185 * s, 185 * s, None))
    Q.CGContextClip(ctx)
    bg = Q.CGGradientCreateWithColorComponents(cs, [0.10, 0.15, 0.27, 1.0, 0.02, 0.04, 0.09, 1.0], [0.0, 1.0], 2)
    Q.CGContextDrawLinearGradient(ctx, bg, (0, size - inset), (0, inset), 0)
    cx = cy = size / 2
    cyan = (0.33, 0.84, 1.0)
    Q.CGContextSetShadowWithColor(ctx, (0, 0), 48 * s, color(*cyan, 0.85))
    Q.CGContextSetStrokeColorWithColor(ctx, color(*cyan))
    Q.CGContextSetLineWidth(ctx, 46 * s)
    Q.CGContextAddArc(ctx, cx, cy, 255 * s, 0, 2 * math.pi, 0)
    Q.CGContextStrokePath(ctx)
    Q.CGContextSetLineCap(ctx, Q.kCGLineCapRound)
    Q.CGContextSetLineWidth(ctx, 26 * s)
    Q.CGContextSetStrokeColorWithColor(ctx, color(0.62, 0.92, 1.0))
    for start in (100, 220, 340):
        Q.CGContextAddArc(ctx, cx, cy, 165 * s, math.radians(start), math.radians(start + 70), 0)
        Q.CGContextStrokePath(ctx)
    core = Q.CGGradientCreateWithColorComponents(
        cs, [1.0, 1.0, 1.0, 1.0, 0.45, 0.88, 1.0, 1.0, 0.33, 0.84, 1.0, 0.0], [0.0, 0.45, 1.0], 3)
    Q.CGContextDrawRadialGradient(ctx, core, (cx, cy), 0, (cx, cy), 92 * s, 0)
    Q.CGContextRestoreGState(ctx)
    image = Q.CGBitmapContextCreateImage(ctx)
    url = Q.CFURLCreateFromFileSystemRepresentation(None, str(path).encode(), len(str(path).encode()), False)
    dest = Q.CGImageDestinationCreateWithURL(url, "public.png", 1, None)
    Q.CGImageDestinationAddImage(dest, image, None)
    if not Q.CGImageDestinationFinalize(dest):
        raise RuntimeError(f"写入图标失败：{path}")


def make_icns(out: Path) -> bool:
    if not shutil.which("iconutil"):
        return False
    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "Javis.iconset"
        iconset.mkdir()
        for pt in (16, 32, 128, 256, 512):
            draw_icon(pt, iconset / f"icon_{pt}x{pt}.png")
            draw_icon(pt * 2, iconset / f"icon_{pt}x{pt}@2x.png")
        r = subprocess.run(["iconutil", "-c", "icns", "-o", str(out), str(iconset)], capture_output=True, text=True)
    return r.returncode == 0


# ---- 安装 / 卸载 ----------------------------------------------------------------------------------
def build_app(dest: Path | None = None, *, project: Path = ROOT, python: Path | None = None,
              data_dir: Path | None = None, config: Path | None = None, icon: bool = True, sounds: bool = True,
              register: bool = True, embed: bool = True) -> dict:
    """生成 Javis.app（默认 ~/Applications/Javis.app）。返回 {"path", "launcher", "icon"}。

    launcher："embedded"（App 自己运行 Python）/ "compiled"（子进程方式：Python 没有共享库，或 embed=False）
    / "script"（没有 C 编译器）。"""
    dest = dest or APP_PATH
    python = python or (project / ".venv" / "bin" / "python")
    if not python.exists():
        python = Path(sys.executable)
    data_dir = (data_dir or Path("~/.javis")).expanduser()
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.building")
    shutil.rmtree(tmp, ignore_errors=True)
    contents = tmp / "Contents"
    (contents / "MacOS").mkdir(parents=True)
    (contents / "Resources").mkdir()
    with open(contents / "Info.plist", "wb") as f:
        plistlib.dump(info_plist(project), f)
    exe = contents / "MacOS" / "Javis"
    library = python_library(python) if embed else None
    if library and _compile(embed_source(project, python, library, data_dir, config), exe):
        launcher = "embedded"
    else:
        script = contents / "Resources" / "launch.sh"
        script.write_text(launch_script(project, python, data_dir, config))
        script.chmod(0o755)
        launcher = "compiled"
        if not _compile(SPAWN_C, exe):  # 没有编译器时退回脚本启动（权限可能记在解释器名下）
            launcher = "script"
            exe.write_text('#!/bin/zsh\nexec /bin/zsh "${0:A:h}/../Resources/launch.sh"\n')
    exe.chmod(0o755)
    if sounds:
        _copy_sounds(contents / "Resources")
    has_icon = icon and make_icns(contents / "Resources" / "Javis.icns")
    subprocess.run(["codesign", "--force", "--sign", "-", str(tmp)], capture_output=True)  # 本机临时签名
    if dest.exists():
        shutil.rmtree(dest)
    tmp.rename(dest)
    if register and Path(LSREGISTER).exists():
        subprocess.run([LSREGISTER, "-f", str(dest)], capture_output=True)
    return {"path": str(dest), "launcher": launcher, "icon": has_icon}


def app_status(dest: Path | None = None) -> dict:
    dest = dest or APP_PATH
    info = dest / "Contents" / "Info.plist"
    if not info.exists():
        return {"installed": False, "path": str(dest)}
    try:
        with open(info, "rb") as f:
            data = plistlib.load(f)
    except (OSError, plistlib.InvalidFileException):
        data = {}
    project = data.get("JavisProjectDir")
    return {"installed": True, "path": str(dest), "project": project, "current": project == str(ROOT),
            "version": data.get("CFBundleShortVersionString", "")}


def remove_app(dest: Path | None = None) -> bool:
    """移到废纸篓（不直接删除），并取消开机启动。"""
    from . import system

    dest = dest or APP_PATH

    if not dest.exists():
        return False
    if system.login_item_enabled():
        system.set_login_item(dest, False)
    from Foundation import NSURL, NSFileManager

    ok, _url, _err = NSFileManager.defaultManager().trashItemAtURL_resultingItemURL_error_(
        NSURL.fileURLWithPath_(str(dest)), None, None)
    return bool(ok)
