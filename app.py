#!/usr/bin/env python3
"""一键安装多个微信：本地 GUI 服务与平台分发入口。"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import json
import os
import platform
import plistlib
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
ICONS = ROOT / "assets" / "icons"
BASE_BUNDLE = "com.tencent.xinWeChat"
MAC_MARKER = ".wechat-multi-open-managed.json"
WINDOWS_MANIFEST = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "WeChatMultiLauncher" / "instances.json"


def is_numbered_wechat_clone(bundle_id: str) -> bool:
    if not isinstance(bundle_id, str) or not bundle_id.startswith(BASE_BUNDLE):
        return False
    suffix = bundle_id[len(BASE_BUNDLE):]
    return suffix.isdigit() and int(suffix) >= 2


def valid_display_name(value: str) -> bool:
    return bool(value) and len(value) <= 40 and value not in (".", "..") and not any(
        ord(c) < 32 or c in '/\\:*?"<>|' for c in value
    )


def run(cmd: list[str], *, timeout: int = 1800) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, text=True, encoding="utf-8", errors="replace", stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, timeout=timeout, check=False)


def mac_find_wechat() -> Path | None:
    candidates = [Path("/Applications/WeChat.app"), Path.home() / "Applications/WeChat.app"]
    for folder in (Path("/Applications"), Path.home() / "Applications"):
        if folder.exists():
            candidates.extend(p for p in folder.glob("*.app") if p not in candidates)
    for app in candidates:
        info = app / "Contents" / "Info.plist"
        if not info.exists():
            continue
        try:
            with info.open("rb") as f:
                if plistlib.load(f).get("CFBundleIdentifier") == BASE_BUNDLE:
                    return app
        except Exception:
            pass
    return None


def windows_find_wechat() -> Path | None:
    if os.name != "nt":
        return None
    import winreg
    keys = [r"Software\Tencent\WeChat", r"Software\Tencent\Weixin"]
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for key_name in keys:
            try:
                with winreg.OpenKey(hive, key_name) as key:
                    install, _ = winreg.QueryValueEx(key, "InstallPath")
                    install_path = Path(install)
                    if install_path.is_file() and install_path.name.lower() in ("weixin.exe", "wechat.exe"):
                        return install_path
                    for exe in ("Weixin.exe", "WeChat.exe"):
                        candidate = install_path / exe
                        if candidate.exists():
                            return candidate
            except OSError:
                continue
    roots = [Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tencent" / "WeChat",
             Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tencent" / "Weixin",
             Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Tencent" / "WeChat"]
    for root in roots:
        for exe in ("Weixin.exe", "WeChat.exe"):
            if (root / exe).exists():
                return root / exe
    return None


def windows_close_instance_mutex(pid: int) -> bool:
    """Close only known WeChat instance mutex handles in the newly launched process."""
    if os.name != "nt":
        raise RuntimeError("Windows 多开只能在 Windows 系统运行。")
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ntdll = ctypes.WinDLL("ntdll")
    PROCESS_DUP_HANDLE = 0x0040
    DUPLICATE_CLOSE_SOURCE = 0x00000001
    DUPLICATE_SAME_ACCESS = 0x00000002
    SYSTEM_EXTENDED_HANDLE_INFORMATION = 64
    STATUS_INFO_LENGTH_MISMATCH = 0xC0000004
    markers = ("WeChat_App_Instance", "Weixin_App_Instance", "App_Instance_Identity_Mutex")

    class UNICODE_STRING(ctypes.Structure):
        _fields_ = [("Length", wt.USHORT), ("MaximumLength", wt.USHORT), ("Buffer", ctypes.c_void_p)]

    class HANDLE_ENTRY(ctypes.Structure):
        _fields_ = [("Object", ctypes.c_void_p), ("UniqueProcessId", ctypes.c_size_t),
                    ("HandleValue", ctypes.c_size_t), ("GrantedAccess", wt.ULONG),
                    ("CreatorBackTraceIndex", wt.USHORT), ("ObjectTypeIndex", wt.USHORT),
                    ("HandleAttributes", wt.ULONG), ("Reserved", wt.ULONG)]

    class HANDLE_INFO_HEADER(ctypes.Structure):
        _fields_ = [("NumberOfHandles", ctypes.c_size_t), ("Reserved", ctypes.c_size_t)]

    kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    kernel32.OpenProcess.restype = wt.HANDLE
    kernel32.GetCurrentProcess.restype = wt.HANDLE
    kernel32.DuplicateHandle.argtypes = [wt.HANDLE, wt.HANDLE, wt.HANDLE,
        ctypes.POINTER(wt.HANDLE), wt.DWORD, wt.BOOL, wt.DWORD]
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    ntdll.NtQuerySystemInformation.restype = wt.LONG
    ntdll.NtQueryObject.restype = wt.LONG
    target = kernel32.OpenProcess(PROCESS_DUP_HANDLE, False, pid)
    if not target:
        return False
    current = kernel32.GetCurrentProcess()
    try:
        size = 1 << 20
        raw = None
        while size <= (1 << 26):
            raw = ctypes.create_string_buffer(size)
            returned = wt.ULONG()
            status = ntdll.NtQuerySystemInformation(SYSTEM_EXTENDED_HANDLE_INFORMATION,
                raw, size, ctypes.byref(returned))
            status &= 0xFFFFFFFF
            if status == 0:
                break
            if status != STATUS_INFO_LENGTH_MISMATCH:
                return False
            size *= 2
        else:
            return False
        header = ctypes.cast(raw, ctypes.POINTER(HANDLE_INFO_HEADER)).contents
        base = ctypes.addressof(raw) + ctypes.sizeof(HANDLE_INFO_HEADER)
        entry_size = ctypes.sizeof(HANDLE_ENTRY)
        closed = False
        for i in range(min(header.NumberOfHandles, 4_000_000)):
            entry = HANDLE_ENTRY.from_address(base + i * entry_size)
            if entry.UniqueProcessId != pid:
                continue
            duplicate = wt.HANDLE()
            ok = kernel32.DuplicateHandle(target, wt.HANDLE(entry.HandleValue), current,
                ctypes.byref(duplicate), 0, False, DUPLICATE_SAME_ACCESS)
            if not ok:
                continue
            try:
                type_buf = ctypes.create_string_buffer(4096)
                ret = wt.ULONG()
                status = ntdll.NtQueryObject(duplicate, 2, type_buf, len(type_buf), ctypes.byref(ret))
                status &= 0xFFFFFFFF
                if status != 0:
                    continue
                type_name = ctypes.cast(type_buf, ctypes.POINTER(UNICODE_STRING)).contents
                if not type_name.Buffer or ctypes.wstring_at(type_name.Buffer, type_name.Length // 2) != "Mutant":
                    continue
                name_buf = ctypes.create_string_buffer(8192)
                status = ntdll.NtQueryObject(duplicate, 1, name_buf, len(name_buf), ctypes.byref(ret))
                status &= 0xFFFFFFFF
                if status != 0:
                    continue
                object_name = ctypes.cast(name_buf, ctypes.POINTER(UNICODE_STRING)).contents
                if not object_name.Buffer:
                    continue
                name = ctypes.wstring_at(object_name.Buffer, object_name.Length // 2)
                if any(mark in name for mark in markers):
                    # Close the original handle in the target process, not the duplicate here.
                    ok = kernel32.DuplicateHandle(target, wt.HANDLE(entry.HandleValue), target,
                        None, 0, False, DUPLICATE_CLOSE_SOURCE)
                    if ok:
                        closed = True
            finally:
                kernel32.CloseHandle(duplicate)
        return closed
    finally:
        kernel32.CloseHandle(target)


def windows_has_visible_window(pid: int) -> bool:
    if os.name != "nt":
        return False
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    found = ctypes.c_bool(False)
    enum_proc_type = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def callback(hwnd, _):
        process_id = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(process_id))
        if process_id.value == pid and user32.IsWindowVisible(hwnd):
            found.value = True
            return False
        return True
    callback_ref = enum_proc_type(callback)
    user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    user32.GetWindowThreadProcessId.restype = wt.DWORD
    user32.IsWindowVisible.argtypes = [wt.HWND]
    user32.IsWindowVisible.restype = wt.BOOL
    user32.EnumWindows.argtypes = [enum_proc_type, wt.LPARAM]
    user32.EnumWindows(callback_ref, 0)
    return found.value


def windows_launch_instance(exe: Path) -> dict:
    """Start one additional process and remove only its recognized WeChat mutex."""
    if os.name != "nt":
        raise RuntimeError("Windows 多开只能在 Windows 系统运行。")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class STARTUPINFO(ctypes.Structure):
        _fields_ = [("cb", wt.DWORD), ("lpReserved", wt.LPWSTR), ("lpDesktop", wt.LPWSTR),
                    ("lpTitle", wt.LPWSTR), ("dwX", wt.DWORD), ("dwY", wt.DWORD),
                    ("dwXSize", wt.DWORD), ("dwYSize", wt.DWORD), ("dwXCountChars", wt.DWORD),
                    ("dwYCountChars", wt.DWORD), ("dwFillAttribute", wt.DWORD),
                    ("dwFlags", wt.DWORD), ("wShowWindow", wt.WORD), ("cbReserved2", wt.WORD),
                    ("lpReserved2", ctypes.POINTER(ctypes.c_byte)), ("hStdInput", wt.HANDLE),
                    ("hStdOutput", wt.HANDLE), ("hStdError", wt.HANDLE)]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [("hProcess", wt.HANDLE), ("hThread", wt.HANDLE),
                    ("dwProcessId", wt.DWORD), ("dwThreadId", wt.DWORD)]

    startup = STARTUPINFO(); startup.cb = ctypes.sizeof(STARTUPINFO)
    info = PROCESS_INFORMATION()
    command = ctypes.create_unicode_buffer(f'"{exe}"')
    kernel32.CreateProcessW.argtypes = [wt.LPCWSTR, wt.LPWSTR, ctypes.c_void_p,
        ctypes.c_void_p, wt.BOOL, wt.DWORD, ctypes.c_void_p, wt.LPCWSTR,
        ctypes.POINTER(STARTUPINFO), ctypes.POINTER(PROCESS_INFORMATION)]
    kernel32.CreateProcessW.restype = wt.BOOL
    kernel32.ResumeThread.argtypes = [wt.HANDLE]
    kernel32.ResumeThread.restype = wt.DWORD
    kernel32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    kernel32.WaitForSingleObject.restype = wt.DWORD
    kernel32.TerminateProcess.argtypes = [wt.HANDLE, wt.UINT]
    kernel32.TerminateProcess.restype = wt.BOOL
    ok = kernel32.CreateProcessW(str(exe), command, None, None, False, 0x00000004,
                                 None, str(exe.parent), ctypes.byref(startup), ctypes.byref(info))
    if not ok:
        raise RuntimeError(f"启动微信失败（Windows 错误 {ctypes.get_last_error()}）。")
    try:
        if kernel32.ResumeThread(info.hThread) == 0xFFFFFFFF:
            kernel32.TerminateProcess(info.hProcess, 1)
            raise RuntimeError(f"恢复微信进程失败（Windows 错误 {ctypes.get_last_error()}）。")
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if windows_close_instance_mutex(info.dwProcessId):
                return {"pid": int(info.dwProcessId), "method": "mutex"}
            if time.monotonic() > deadline - 11 and windows_has_visible_window(info.dwProcessId):
                return {"pid": int(info.dwProcessId), "method": "visible-window"}
            if kernel32.WaitForSingleObject(info.hProcess, 0) == 0:
                raise RuntimeError("微信进程启动后立即退出；可能是当前版本不兼容多开。")
            time.sleep(0.12)
        raise RuntimeError("15 秒内未确认微信实例启动成功；没有把仅存活的后台进程当作成功。")
    finally:
        kernel32.CloseHandle(info.hThread)
        kernel32.CloseHandle(info.hProcess)


def windows_install(items: list[dict]) -> dict:
    exe = windows_find_wechat()
    if not exe:
        raise RuntimeError("未找到 Windows 微信程序。")
    # Create one launch per requested instance. This follows the upstream mutex method;
    # the per-account storage model still requires verification on the target Windows build.
    launched = []
    local_root = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "WeChatMultiLauncher"
    icon_root = local_root / "icons"
    shortcut_root = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop"
    icon_root.mkdir(parents=True, exist_ok=True)
    shortcut_root.mkdir(parents=True, exist_ok=True)
    vbs = local_root / "create-shortcut.vbs"
    vbs.write_text('Set sh = CreateObject("WScript.Shell")\nSet lnk = sh.CreateShortcut(WScript.Arguments(0))\nlnk.TargetPath = WScript.Arguments(1)\nlnk.Arguments = WScript.Arguments(2)\nlnk.WorkingDirectory = WScript.Arguments(3)\nlnk.IconLocation = WScript.Arguments(4)\nlnk.Save\n', encoding="utf-8")
    if getattr(sys, "frozen", False):
        target = sys.executable
        launch_args = lambda p: f'--launch-instance "{p}"'
    else:
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        target = str(pythonw if pythonw.exists() else Path(sys.executable))
        launch_args = lambda p: f'"{Path(__file__).resolve()}" --launch-instance "{p}"'
    validated = []
    seen_names = set()
    for item in items:
        name = str(item.get("name", "")).strip()
        avatar = str(item.get("avatar", ""))
        if not valid_display_name(name):
            raise RuntimeError("微信显示名称不能为空，最多 40 个字符。")
        if name.casefold() in seen_names:
            raise RuntimeError("两个实例的显示名称不能相同。")
        seen_names.add(name.casefold())
        avatar_path = (ICONS / avatar).resolve()
        if ICONS.resolve() not in avatar_path.parents or not avatar_path.is_file():
            raise RuntimeError("所选头像文件无效。")
        shortcut = shortcut_root / f"{name}.lnk"
        if shortcut.exists():
            raise RuntimeError(f"桌面已存在同名快捷方式：{shortcut.name}。请换一个名称。")
        validated.append((name, avatar_path, shortcut))
    for name, avatar_path, shortcut in validated:
        # Windows shortcut icon: ICO container embedding the original PNG (Vista+ supports PNG frames).
        png_256 = icon_root / (str(len(launched) + 1) + "-256.png")
        resize_ps = ("Add-Type -AssemblyName System.Drawing; "
                     "$i=[System.Drawing.Image]::FromFile($args[0]); "
                     "$b=New-Object System.Drawing.Bitmap 256,256; "
                     "$g=[System.Drawing.Graphics]::FromImage($b); "
                     "$g.DrawImage($i,0,0,256,256); "
                     "$b.Save($args[1],[System.Drawing.Imaging.ImageFormat]::Png); "
                     "$g.Dispose();$b.Dispose();$i.Dispose()")
        resized = run(["powershell.exe", "-NoProfile", "-Command", resize_ps, str(avatar_path), str(png_256)], timeout=30)
        if resized.returncode != 0 or not png_256.exists():
            raise RuntimeError(f"生成 Windows 图标失败：{resized.stdout}")
        png = png_256.read_bytes()
        ico = icon_root / (str(len(launched) + 1) + ".ico")
        header = b"\x00\x00\x01\x00\x01\x00" + bytes([0, 0, 0, 0]) + b"\x01\x00\x20\x00" + len(png).to_bytes(4, "little") + (22).to_bytes(4, "little")
        ico.write_bytes(header + png)
        args = launch_args(exe)
        made = run(["cscript.exe", "//nologo", str(vbs), str(shortcut), target, args, str(exe.parent), str(ico)], timeout=30)
        if made.returncode != 0:
            raise RuntimeError(f"创建桌面快捷方式失败：{made.stdout}")
        launched.append({"name": name, "shortcut": str(shortcut), "icon": str(ico), **windows_launch_instance(exe)})
    manifest = WINDOWS_MANIFEST
    manifest.parent.mkdir(parents=True, exist_ok=True)
    try:
        existing = json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else []
        if not isinstance(existing, list):
            existing = []
    except (OSError, json.JSONDecodeError):
        existing = []
    existing.extend(launched)
    temp_manifest = manifest.with_suffix(".tmp")
    temp_manifest.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
    temp_manifest.replace(manifest)
    return {"ok": True, "created": launched,
            "message": f"已启动 {len(launched)} 个额外微信进程。Windows 此方式不会复制程序文件；账号数据是否完全隔离仍需在当前微信版本上核验。"}


def detect_status() -> dict:
    system = platform.system().lower()
    if system == "darwin":
        source = mac_find_wechat()
        found = []
        used_numbers = set()
        for folder in (Path("/Applications"), Path.home() / "Applications"):
            if folder.exists():
                for app in folder.glob("*.app"):
                    try:
                        with (app / "Contents" / "Info.plist").open("rb") as f:
                            info = plistlib.load(f)
                        bid = info.get("CFBundleIdentifier", "")
                        if is_numbered_wechat_clone(bid):
                            suffix = bid[len(BASE_BUNDLE):]
                            if suffix.isdigit():
                                used_numbers.add(int(suffix))
                            # Any numbered WeChat bundle clone is uninstallable, regardless
                            # of which tool created it. The official original ID is excluded.
                            managed = True
                            found.append({"name": info.get("CFBundleDisplayName") or info.get("CFBundleName") or app.stem,
                                          "bundle_id": bid, "path": str(app), "managed": managed})
                    except Exception:
                        continue
        next_numbers = []
        n = 2
        while len(next_numbers) < 2:
            if n not in used_numbers:
                next_numbers.append(n)
            n += 1
        return {"platform": "macOS", "platform_key": "macos", "source": str(source) if source else None,
                "instances": found, "ready": bool(source),
                "next_numbers": next_numbers,
                "message": "已检测到原版微信。" if source else "未找到原版微信，请先安装官方微信。"}
    if system == "windows":
        source = windows_find_wechat()
        instances = []
        try:
            records = json.loads(WINDOWS_MANIFEST.read_text(encoding="utf-8")) if WINDOWS_MANIFEST.exists() else []
            desktop = (Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop").resolve()
            icon_root = (WINDOWS_MANIFEST.parent / "icons").resolve()
            for record in records if isinstance(records, list) else []:
                shortcut = Path(str(record.get("shortcut", ""))).resolve()
                icon = Path(str(record.get("icon", ""))).resolve()
                if desktop in shortcut.parents and shortcut.suffix.lower() == ".lnk" and shortcut.is_file():
                    instances.append({"name": str(record.get("name", shortcut.stem)), "path": str(shortcut),
                                      "icon": str(icon) if icon_root in icon.parents else None, "managed": True})
        except (OSError, json.JSONDecodeError, AttributeError):
            pass
        return {"platform": "Windows", "platform_key": "windows", "source": str(source) if source else None,
                "instances": instances, "ready": bool(source),
                "message": "已检测到微信程序。" if source else "未找到微信，请先安装官方 Windows 微信。"}
    return {"platform": platform.system(), "platform_key": "unsupported", "source": None,
            "instances": [], "ready": False, "message": "当前系统暂不支持。"}


def plist_set(path: Path, values: dict[str, str]) -> None:
    """Read binary/XML/OpenStep plist through plutil, then write a binary plist."""
    with tempfile.NamedTemporaryFile(suffix=".plist", delete=False) as tmp:
        temp_path = Path(tmp.name)
    try:
        converted = run(["/usr/bin/plutil", "-convert", "xml1", "-o", str(temp_path), str(path)])
        if converted.returncode != 0:
            raise RuntimeError(f"无法读取本地化名称文件：{path.name}\n{converted.stdout}")
        with temp_path.open("rb") as f:
            data = plistlib.load(f)
        data.update(values)
        path.write_bytes(plistlib.dumps(data, fmt=plistlib.FMT_BINARY))
    finally:
        temp_path.unlink(missing_ok=True)


def png_to_icns(png: Path, output: Path) -> None:
    iconset = Path(tempfile.mkdtemp(prefix="wechat-icon-")) / "avatar.iconset"
    iconset.mkdir(parents=True)
    try:
        for size in (16, 32, 64, 128, 256, 512):
            for scale in (1, 2):
                px = size * scale
                out = iconset / f"icon_{size}x{size}{'@2x' if scale == 2 else ''}.png"
                r = run(["/usr/bin/sips", "-z", str(px), str(px), str(png), "--out", str(out)])
                if r.returncode != 0:
                    raise RuntimeError(f"头像转换失败：{r.stdout}")
        r = run(["/usr/bin/iconutil", "-c", "icns", str(iconset), "-o", str(output)])
        if r.returncode != 0:
            raise RuntimeError(f"生成 icns 失败：{r.stdout}")
    finally:
        shutil.rmtree(iconset.parent, ignore_errors=True)


def mac_install(items: list[dict]) -> dict:
    source = mac_find_wechat()
    if not source:
        raise RuntimeError("没有检测到原版微信。请先安装 /Applications/WeChat.app。")
    source_info_path = source / "Contents" / "Info.plist"
    with source_info_path.open("rb") as f:
        source_info = plistlib.load(f)
    if source_info.get("CFBundleIdentifier") != BASE_BUNDLE:
        raise RuntimeError("检测到的源程序不是原版微信，已停止以避免复制错误应用。")
    if shutil.which("codesign") is None or not Path("/usr/libexec/PlistBuddy").exists():
        raise RuntimeError("系统缺少 codesign / PlistBuddy，无法安全创建副本。")

    dest_root = Path.home() / "Applications"
    dest_root.mkdir(parents=True, exist_ok=True)
    validated = []
    seen_names = set()
    for item in items:
        name = str(item.get("name", "")).strip()
        avatar = str(item.get("avatar", ""))
        if not valid_display_name(name):
            raise RuntimeError("微信显示名称不能为空，最多 40 个字符，且不能包含 Windows/macOS 文件名禁用字符。")
        if name.casefold() in seen_names:
            raise RuntimeError("两个实例的显示名称不能相同。")
        seen_names.add(name.casefold())
        avatar_path = (ICONS / avatar).resolve()
        if ICONS.resolve() not in avatar_path.parents or not avatar_path.is_file() or avatar_path.suffix.lower() != ".png":
            raise RuntimeError("所选头像文件无效。")
        if (dest_root / f"{name}.app").exists():
            raise RuntimeError(f"应用程序目录已存在同名应用：{name}.app。请换一个名称。")
        validated.append((name, avatar_path))
    created = []
    for name, avatar_path in validated:
        # Find the first unused bundle number and destination name. Never overwrite an existing clone.
        dest = dest_root / f"{name}.app"
        n = 2
        while True:
            bundle_id = f"{BASE_BUNDLE}{n}"
            bundle_used = False
            for folder in (Path("/Applications"), dest_root):
                if folder.exists():
                    for app in folder.glob("*.app"):
                        try:
                            with (app / "Contents" / "Info.plist").open("rb") as f:
                                if plistlib.load(f).get("CFBundleIdentifier") == bundle_id:
                                    bundle_used = True
                                    break
                        except Exception:
                            pass
                if bundle_used:
                    break
            if not bundle_used:
                break
            n += 1
            if n > 999:
                raise RuntimeError("可用的微信实例编号已耗尽。")

        staging_dir = Path(tempfile.mkdtemp(prefix=".wechat-install-", dir=dest_root))
        temp_dest = staging_dir / f"{name}.app"
        # APFS clone copy first; fall back to regular recursive copy.
        cp = run(["/bin/cp", "-cR", str(source), str(temp_dest)], timeout=1800)
        if cp.returncode != 0:
            shutil.rmtree(temp_dest, ignore_errors=True)
            cp = run(["/bin/cp", "-R", str(source), str(temp_dest)], timeout=1800)
        if cp.returncode != 0:
            shutil.rmtree(staging_dir, ignore_errors=True)
            raise RuntimeError(f"复制微信失败：{cp.stdout}")
        try:
            info_path = temp_dest / "Contents" / "Info.plist"
            with info_path.open("rb") as f:
                info = plistlib.load(f)
            info["CFBundleIdentifier"] = bundle_id
            info["CFBundleName"] = name
            info["CFBundleDisplayName"] = name
            info_path.write_bytes(plistlib.dumps(info, fmt=plistlib.FMT_BINARY))

            resources = temp_dest / "Contents" / "Resources"
            for strings in resources.glob("*.lproj/InfoPlist.strings"):
                plist_set(strings, {"CFBundleName": name, "CFBundleDisplayName": name})
            icon_file = resources / "AppIcon.icns"
            png_to_icns(avatar_path, icon_file)
            (resources / MAC_MARKER).write_text(json.dumps({"bundle_id": bundle_id, "path": str(dest),
                "name": name, "managed_by": "wechat-multi-open"}, ensure_ascii=False), encoding="utf-8")

            signed = run(["/usr/bin/codesign", "--force", "--deep", "--sign", "-", str(temp_dest)], timeout=600)
            if signed.returncode != 0:
                raise RuntimeError(f"微信副本重签失败：{signed.stdout}")
            verified = run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(temp_dest)], timeout=300)
            if verified.returncode != 0:
                raise RuntimeError(f"签名验证失败：{verified.stdout}")
            run(["/usr/bin/xattr", "-dr", "com.apple.quarantine", str(temp_dest)])
            temp_dest.rename(dest)
            run(["/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister", "-f", str(dest)])
            run(["/usr/bin/defaults", "write", bundle_id, "SUEnableAutomaticChecks", "-bool", "NO"])
            run(["/usr/bin/defaults", "write", bundle_id, "SUAutomaticallyUpdate", "-bool", "NO"])
            shutil.rmtree(staging_dir, ignore_errors=True)
            opened = run(["/usr/bin/open", str(dest)], timeout=30)
            if opened.returncode != 0:
                raise RuntimeError(f"副本已安装在 {dest}，但启动失败：{opened.stdout}")
            created.append({"name": name, "bundle_id": bundle_id, "path": str(dest)})
        except Exception:
            shutil.rmtree(staging_dir, ignore_errors=True)
            raise
    return {"ok": True, "created": created,
            "message": f"已创建并启动 {len(created)} 个微信副本。原版微信及已有副本均未覆盖。"}


def uninstall_instance(instance_path: str) -> dict:
    """Remove a numbered WeChat clone, or a registered Windows launcher shortcut."""
    if platform.system().lower() == "darwin":
        app = Path(instance_path).expanduser().resolve()
        allowed_roots = (Path("/Applications").resolve(), (Path.home() / "Applications").resolve())
        if not any(root == app.parent for root in allowed_roots) or app.suffix != ".app" or not app.is_dir():
            raise RuntimeError("只能卸载 /Applications 或当前用户 ~/Applications 中的微信副本。")
        try:
            with (app / "Contents" / "Info.plist").open("rb") as f:
                info = plistlib.load(f)
        except Exception as e:
            raise RuntimeError("无法读取该应用的微信身份信息，拒绝卸载。") from e
        bid = info.get("CFBundleIdentifier", "")
        if not is_numbered_wechat_clone(bid):
            raise RuntimeError("该应用不是可识别的微信多开副本；原版微信不会被卸载。")
        run(["/usr/bin/osascript", "-e", f'tell application id "{bid}" to quit'], timeout=15)
        time.sleep(0.5)
        removed = run(["/bin/rm", "-rf", str(app)], timeout=300)
        if removed.returncode != 0 or app.exists():
            raise RuntimeError(f"删除微信副本失败：{removed.stdout}")
        run(["/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister", "-u", str(app)])
        return {"ok": True, "message": f"已卸载 {info.get('CFBundleDisplayName') or info.get('CFBundleName') or app.stem}。微信账号数据目录已保留。"}
    if platform.system().lower() == "windows":
        requested = Path(instance_path).resolve()
        try:
            records = json.loads(WINDOWS_MANIFEST.read_text(encoding="utf-8"))
        except Exception as e:
            raise RuntimeError("没有找到本工具的 Windows 安装记录。") from e
        kept, match = [], None
        desktop = (Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop").resolve()
        icon_root = (WINDOWS_MANIFEST.parent / "icons").resolve()
        for record in records if isinstance(records, list) else []:
            shortcut = Path(str(record.get("shortcut", ""))).resolve()
            if shortcut == requested:
                match = record
            else:
                kept.append(record)
        if match is None or desktop not in requested.parents or requested.suffix.lower() != ".lnk":
            raise RuntimeError("未找到该快捷方式的本工具安装记录，拒绝卸载。")
        requested.unlink(missing_ok=True)
        icon = Path(str(match.get("icon", ""))).resolve()
        if icon_root in icon.parents:
            icon.unlink(missing_ok=True)
        temp_manifest = WINDOWS_MANIFEST.with_suffix(".tmp")
        temp_manifest.write_text(json.dumps(kept, ensure_ascii=False, indent=2), encoding="utf-8")
        temp_manifest.replace(WINDOWS_MANIFEST)
        return {"ok": True, "message": f"已移除 {match.get('name', requested.stem)} 的桌面快捷方式。微信程序及账号数据未删除。"}
    raise RuntimeError("当前系统暂不支持卸载。")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def _local_request(self) -> bool:
        expected = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get("Host", "").lower() != expected:
            return False
        origin = self.headers.get("Origin")
        return origin is None or origin == f"http://{expected}"

    def _send(self, status: int, payload: bytes, content_type: str):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if not self._local_request():
            return self._send(403, b"Forbidden", "text/plain")
        path = unquote(urlparse(self.path).path)
        if path == "/api/status":
            body = json.dumps(detect_status(), ensure_ascii=False).encode()
            return self._send(200, body, "application/json; charset=utf-8")
        if path.startswith("/assets/icons/"):
            file = (ROOT / "assets" / "icons" / path.removeprefix("/assets/icons/")).resolve()
            if ICONS.resolve() not in file.parents or not file.is_file():
                return self._send(404, b"Not found", "text/plain")
            return self._send(200, file.read_bytes(), "image/png")
        if path == "/" or path == "/index.html":
            return self._send(200, (WEB / "index.html").read_bytes(), "text/html; charset=utf-8")
        if path in ("/style.css", "/app.js"):
            file = WEB / path.lstrip("/")
            typ = "text/css; charset=utf-8" if path.endswith(".css") else "application/javascript; charset=utf-8"
            return self._send(200, file.read_bytes(), typ)
        return self._send(404, b"Not found", "text/plain")

    def do_POST(self):
        if not self._local_request():
            return self._send(403, b"Forbidden", "text/plain")
        if self.path not in ("/api/install", "/api/uninstall"):
            return self._send(404, b"Not found", "text/plain")
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length > 200_000:
                raise ValueError("请求内容过大。")
            payload = json.loads(self.rfile.read(length))
            if self.path == "/api/uninstall":
                path = payload.get("path")
                if not isinstance(path, str) or not path:
                    raise ValueError("请选择要卸载的微信实例。")
                result = uninstall_instance(path)
                body = json.dumps(result, ensure_ascii=False).encode()
                return self._send(200, body, "application/json; charset=utf-8")
            items = payload.get("items", [])
            if not 1 <= len(items) <= 2:
                raise ValueError("一次只能创建 1 或 2 个微信副本。")
            if platform.system().lower() == "darwin":
                result = mac_install(items)
            elif platform.system().lower() == "windows":
                result = windows_install(items)
            else:
                raise RuntimeError("当前系统暂不支持。")
            body = json.dumps(result, ensure_ascii=False).encode()
            return self._send(200, body, "application/json; charset=utf-8")
        except Exception as e:
            body = json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False).encode()
            return self._send(400, body, "application/json; charset=utf-8")


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--launch-instance":
        if len(sys.argv) < 3:
            raise SystemExit("Missing WeChat executable path")
        try:
            windows_launch_instance(Path(sys.argv[2]))
        except Exception as e:
            print(str(e), file=sys.stderr)
            raise SystemExit(2)
        raise SystemExit(0)
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.daemon_threads = True
    host, port = server.server_address
    url = f"http://{host}:{port}/"
    print(f"GUI: {url}", flush=True)
    threading.Timer(0.7, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
