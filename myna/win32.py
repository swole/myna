"""Win32 bindings through ctypes: only what Myna uses, with argtypes set so 64-bit handles survive."""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
from ctypes import POINTER, byref, sizeof

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
LONG_PTR = ctypes.c_ssize_t
ULONG_PTR = ctypes.c_size_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

# --- constants ---------------------------------------------------------------
WH_KEYBOARD_LL = 13
HC_ACTION = 0
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x100, 0x101, 0x104, 0x105
WM_QUIT, WM_TIMER, WM_INPUT, WM_CLOSE, WM_DESTROY = 0x12, 0x113, 0xFF, 0x10, 0x2
WM_POWERBROADCAST, WM_DEVICECHANGE, WM_WTSSESSION_CHANGE = 0x218, 0x219, 0x2B1
WM_APP = 0x8000
PBT_APMSUSPEND, PBT_APMRESUMESUSPEND, PBT_APMRESUMEAUTOMATIC = 0x4, 0x7, 0x12
WTS_SESSION_LOCK, WTS_SESSION_UNLOCK = 0x7, 0x8
LLKHF_EXTENDED, LLKHF_INJECTED, LLKHF_ALTDOWN, LLKHF_UP = 0x01, 0x10, 0x20, 0x80
INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE, KEYEVENTF_SCANCODE = 0x1, 0x2, 0x4, 0x8
RIDEV_INPUTSINK = 0x100

VK_BACK, VK_TAB, VK_RETURN, VK_SHIFT, VK_CONTROL, VK_MENU = 0x08, 0x09, 0x0D, 0x10, 0x11, 0x12
VK_ESCAPE, VK_RIGHT = 0x1B, 0x27
VK_LWIN, VK_RWIN = 0x5B, 0x5C
VK_LSHIFT, VK_RSHIFT, VK_LCONTROL, VK_RCONTROL, VK_LMENU, VK_RMENU = 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5
VK_C, VK_V, VK_Z = 0x43, 0x56, 0x5A

CF_TEXT, CF_BITMAP, CF_METAFILEPICT, CF_OEMTEXT, CF_DIB, CF_PALETTE = 1, 2, 3, 7, 8, 9
CF_UNICODETEXT, CF_ENHMETAFILE, CF_HDROP, CF_LOCALE, CF_DIBV5 = 13, 14, 15, 16, 17
CF_OWNERDISPLAY, CF_DSPTEXT, CF_DSPBITMAP, CF_DSPMETAFILEPICT, CF_DSPENHMETAFILE = 0x80, 0x81, 0x82, 0x83, 0x8E
GMEM_MOVEABLE = 0x2

GWL_EXSTYLE = -20
WS_EX_TOPMOST, WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW, WS_EX_LAYERED, WS_EX_NOACTIVATE = 0x8, 0x20, 0x80, 0x80000, 0x08000000
WS_OVERLAPPED = 0x0
HWND_TOPMOST = wt.HWND(-1)
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x1, 0x2, 0x10, 0x40
WDA_NONE, WDA_EXCLUDEFROMCAPTURE = 0x0, 0x11
MONITOR_DEFAULTTONEAREST = 2
GA_ROOT = 2
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x8
TokenElevation = 20
ERROR_ACCESS_DENIED = 5
ERROR_ALREADY_EXISTS = 183
SPI_GETCLIENTAREAANIMATION = 0x1042
CRYPTPROTECT_UI_FORBIDDEN = 0x1
MYNA_EXTRA = 0x5574746572  # dwExtraInfo on every event Myna injects


# --- structures --------------------------------------------------------------
class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wt.DWORD), ("scanCode", wt.DWORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("style", wt.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE),
                ("hIcon", wt.HICON), ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH),
                ("lpszMenuName", wt.LPCWSTR), ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HICON)]


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [("usUsagePage", wt.USHORT), ("usUsage", wt.USHORT), ("dwFlags", wt.DWORD), ("hwndTarget", wt.HWND)]


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT),
                ("dwFlags", wt.DWORD), ("szDevice", wt.WCHAR * 32)]


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]


class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.c_void_p)]


class TOKEN_ELEVATION(ctypes.Structure):
    _fields_ = [("TokenIsElevated", wt.DWORD)]


# --- prototypes ---------------------------------------------------------------
def _p(fn, res, *args):
    fn.restype = res
    fn.argtypes = list(args)
    return fn


_p(user32.SetWindowsHookExW, wt.HHOOK, ctypes.c_int, HOOKPROC, wt.HINSTANCE, wt.DWORD)
_p(user32.UnhookWindowsHookEx, wt.BOOL, wt.HHOOK)
_p(user32.CallNextHookEx, LRESULT, wt.HHOOK, ctypes.c_int, wt.WPARAM, wt.LPARAM)
_p(user32.GetMessageW, wt.BOOL, POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT)
_p(user32.TranslateMessage, wt.BOOL, POINTER(wt.MSG))
_p(user32.DispatchMessageW, LRESULT, POINTER(wt.MSG))
_p(user32.PostThreadMessageW, wt.BOOL, wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM)
_p(user32.SendInput, wt.UINT, wt.UINT, POINTER(INPUT), ctypes.c_int)
_p(user32.MapVirtualKeyW, wt.UINT, wt.UINT, wt.UINT)
_p(user32.GetAsyncKeyState, ctypes.c_short, ctypes.c_int)
_p(user32.RegisterClassExW, wt.ATOM, POINTER(WNDCLASSEXW))
_p(user32.CreateWindowExW, wt.HWND, wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
   ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID)
_p(user32.DestroyWindow, wt.BOOL, wt.HWND)
_p(user32.DefWindowProcW, LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_p(user32.SetTimer, ULONG_PTR, wt.HWND, ULONG_PTR, wt.UINT, ctypes.c_void_p)
_p(user32.KillTimer, wt.BOOL, wt.HWND, ULONG_PTR)
_p(user32.RegisterRawInputDevices, wt.BOOL, POINTER(RAWINPUTDEVICE), wt.UINT, wt.UINT)
_p(user32.GetForegroundWindow, wt.HWND)
_p(user32.GetWindowThreadProcessId, wt.DWORD, wt.HWND, POINTER(wt.DWORD))
_p(user32.GetWindowTextLengthW, ctypes.c_int, wt.HWND)
_p(user32.GetWindowTextW, ctypes.c_int, wt.HWND, wt.LPWSTR, ctypes.c_int)
_p(user32.GetClassNameW, ctypes.c_int, wt.HWND, wt.LPWSTR, ctypes.c_int)
_p(user32.IsWindow, wt.BOOL, wt.HWND)
_p(user32.GetAncestor, wt.HWND, wt.HWND, wt.UINT)
_p(user32.MonitorFromWindow, wt.HMONITOR, wt.HWND, wt.DWORD)
_p(user32.GetMonitorInfoW, wt.BOOL, wt.HMONITOR, POINTER(MONITORINFOEXW))
_p(user32.GetWindowRect, wt.BOOL, wt.HWND, POINTER(wt.RECT))
_p(user32.SetWindowDisplayAffinity, wt.BOOL, wt.HWND, wt.DWORD)
_p(user32.GetWindowDisplayAffinity, wt.BOOL, wt.HWND, POINTER(wt.DWORD))
_p(user32.GetWindowLongPtrW, LONG_PTR, wt.HWND, ctypes.c_int)
_p(user32.SetWindowLongPtrW, LONG_PTR, wt.HWND, ctypes.c_int, LONG_PTR)
_p(user32.SetWindowPos, wt.BOOL, wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT)
_p(user32.GetLastInputInfo, wt.BOOL, POINTER(LASTINPUTINFO))
_p(user32.SystemParametersInfoW, wt.BOOL, wt.UINT, wt.UINT, ctypes.c_void_p, wt.UINT)
_p(user32.OpenClipboard, wt.BOOL, wt.HWND)
_p(user32.CloseClipboard, wt.BOOL)
_p(user32.EmptyClipboard, wt.BOOL)
_p(user32.GetClipboardData, wt.HANDLE, wt.UINT)
_p(user32.SetClipboardData, wt.HANDLE, wt.UINT, wt.HANDLE)
_p(user32.EnumClipboardFormats, wt.UINT, wt.UINT)
_p(user32.RegisterClipboardFormatW, wt.UINT, wt.LPCWSTR)
_p(user32.GetClipboardFormatNameW, ctypes.c_int, wt.UINT, wt.LPWSTR, ctypes.c_int)
_p(user32.GetClipboardSequenceNumber, wt.DWORD)
_p(user32.IsClipboardFormatAvailable, wt.BOOL, wt.UINT)
_p(user32.GetClipboardOwner, wt.HWND)
_p(kernel32.GlobalAlloc, wt.HGLOBAL, wt.UINT, ctypes.c_size_t)
_p(kernel32.GlobalLock, ctypes.c_void_p, wt.HGLOBAL)
_p(kernel32.GlobalUnlock, wt.BOOL, wt.HGLOBAL)
_p(kernel32.GlobalSize, ctypes.c_size_t, wt.HGLOBAL)
_p(kernel32.GlobalFree, wt.HGLOBAL, wt.HGLOBAL)
_p(kernel32.LocalFree, wt.HLOCAL, wt.HLOCAL)
_p(kernel32.GetModuleHandleW, wt.HMODULE, wt.LPCWSTR)
_p(kernel32.GetCurrentThreadId, wt.DWORD)
_p(kernel32.GetCurrentProcess, wt.HANDLE)
_p(kernel32.GetTickCount, wt.DWORD)
_p(kernel32.GetTickCount64, ctypes.c_ulonglong)
_p(kernel32.OpenProcess, wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
_p(kernel32.CloseHandle, wt.BOOL, wt.HANDLE)
_p(kernel32.QueryFullProcessImageNameW, wt.BOOL, wt.HANDLE, wt.DWORD, wt.LPWSTR, POINTER(wt.DWORD))
_p(kernel32.CreateMutexW, wt.HANDLE, ctypes.c_void_p, wt.BOOL, wt.LPCWSTR)
_p(advapi32.OpenProcessToken, wt.BOOL, wt.HANDLE, wt.DWORD, POINTER(wt.HANDLE))
_p(advapi32.GetTokenInformation, wt.BOOL, wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD, POINTER(wt.DWORD))
_p(crypt32.CryptProtectData, wt.BOOL, POINTER(DATA_BLOB), wt.LPCWSTR, POINTER(DATA_BLOB), ctypes.c_void_p,
   ctypes.c_void_p, wt.DWORD, POINTER(DATA_BLOB))
_p(crypt32.CryptUnprotectData, wt.BOOL, POINTER(DATA_BLOB), ctypes.c_void_p, POINTER(DATA_BLOB), ctypes.c_void_p,
   ctypes.c_void_p, wt.DWORD, POINTER(DATA_BLOB))
_p(wtsapi32.WTSRegisterSessionNotification, wt.BOOL, wt.HWND, wt.DWORD)
_p(wtsapi32.WTSUnRegisterSessionNotification, wt.BOOL, wt.HWND)


# --- helpers ------------------------------------------------------------------
def last_error() -> int:
    return ctypes.get_last_error()


def tick() -> int:
    """32-bit millisecond tick, the same clock as KBDLLHOOKSTRUCT.time."""
    return kernel32.GetTickCount()


def tick_diff(later: int, earlier: int) -> int:
    return (later - earlier) & 0xFFFFFFFF


def key_input(vk: int, up: bool = False, scan: int | None = None, extended: bool = False) -> INPUT:
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.ki.wVk = vk
    inp.ki.wScan = scan if scan is not None else user32.MapVirtualKeyW(vk, 0)
    flags = KEYEVENTF_KEYUP if up else 0
    if extended:
        flags |= KEYEVENTF_EXTENDEDKEY
    inp.ki.dwFlags = flags
    inp.ki.dwExtraInfo = MYNA_EXTRA
    return inp


def unicode_input(ch: int, up: bool = False) -> INPUT:
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.ki.wVk = 0
    inp.ki.wScan = ch
    inp.ki.dwFlags = KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if up else 0)
    inp.ki.dwExtraInfo = MYNA_EXTRA
    return inp


def send_inputs(inputs: list[INPUT]) -> int:
    if not inputs:
        return 0
    arr = (INPUT * len(inputs))(*inputs)
    return user32.SendInput(len(inputs), arr, sizeof(INPUT))


def send_mask_key(vk: int = 0xE8) -> None:
    """Inject a do-nothing key so Windows sees a combination: no Start menu, no menu bar, no KeyTips."""
    send_inputs([key_input(vk, False, scan=0), key_input(vk, True, scan=0)])


def send_chord(mod_vk: int, key_vk: int) -> int:
    return send_inputs([key_input(mod_vk), key_input(key_vk), key_input(key_vk, True), key_input(mod_vk, True)])


def async_down(vk: int) -> bool:
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


MODIFIER_VKS = (VK_LSHIFT, VK_RSHIFT, VK_LCONTROL, VK_RCONTROL, VK_LMENU, VK_RMENU, VK_LWIN, VK_RWIN)


def any_modifier_down() -> bool:
    return any(async_down(vk) for vk in MODIFIER_VKS)


def idle_ms() -> int:
    lii = LASTINPUTINFO()
    lii.cbSize = sizeof(LASTINPUTINFO)
    user32.GetLastInputInfo(byref(lii))
    return tick_diff(tick(), lii.dwTime)


def animations_enabled() -> bool:
    val = wt.BOOL(1)
    if user32.SystemParametersInfoW(SPI_GETCLIENTAREAANIMATION, 0, byref(val), 0):
        return bool(val.value)
    return True


def window_text(hwnd) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def class_name(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def window_pid(hwnd) -> int:
    pid = wt.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, byref(pid))
    return pid.value


def process_path(pid: int) -> str:
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        size = wt.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, byref(size)):
            return buf.value
        return ""
    finally:
        kernel32.CloseHandle(h)


def _token_elevated(hproc) -> bool | None:
    tok = wt.HANDLE()
    if not advapi32.OpenProcessToken(hproc, TOKEN_QUERY, byref(tok)):
        return None
    try:
        te = TOKEN_ELEVATION()
        ret = wt.DWORD(0)
        if advapi32.GetTokenInformation(tok, TokenElevation, byref(te), sizeof(te), byref(ret)):
            return bool(te.TokenIsElevated)
        return None
    finally:
        kernel32.CloseHandle(tok)


def self_elevated() -> bool:
    return bool(_token_elevated(kernel32.GetCurrentProcess()))


def process_elevated(pid: int) -> bool:
    """True when the target runs elevated (SendInput from a normal process can't reach it).

    A token we are not allowed to open is treated as elevated: that is what UIPI blocks.
    """
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return last_error() == ERROR_ACCESS_DENIED
    try:
        res = _token_elevated(h)
        if res is None:
            return True
        return res
    finally:
        kernel32.CloseHandle(h)


def monitor_device(hwnd) -> str:
    hmon = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
    mi = MONITORINFOEXW()
    mi.cbSize = sizeof(MONITORINFOEXW)
    if hmon and user32.GetMonitorInfoW(hmon, byref(mi)):
        return mi.szDevice
    return ""


def monitor_origin(hwnd) -> str:
    """"left,top" of the monitor holding most of the window, in physical pixels. Qt 6 keeps each screen's
    top-left in physical pixels too (only the size is scaled), so this lines up with QScreen.geometry()."""
    hmon = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
    mi = MONITORINFOEXW()
    mi.cbSize = sizeof(MONITORINFOEXW)
    if hmon and user32.GetMonitorInfoW(hmon, byref(mi)):
        return f"{mi.rcMonitor.left},{mi.rcMonitor.top}"
    return ""


def foreground_fullscreen() -> bool:
    """True when the foreground window covers its whole monitor (a game, a video, a slideshow)."""
    hwnd = user32.GetForegroundWindow()
    if not hwnd or class_name(hwnd) in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
        return False
    r = wt.RECT()
    mi = MONITORINFOEXW()
    mi.cbSize = sizeof(MONITORINFOEXW)
    hmon = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
    if not (user32.GetWindowRect(hwnd, byref(r)) and hmon and user32.GetMonitorInfoW(hmon, byref(mi))):
        return False
    m = mi.rcMonitor
    return r.left <= m.left and r.top <= m.top and r.right >= m.right and r.bottom >= m.bottom


def set_exstyle(hwnd, add: int = 0, remove: int = 0) -> None:
    cur = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    new = (cur | add) & ~remove
    if new != cur:
        user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, new)


def exclude_from_capture(hwnd, on: bool = True) -> bool:
    ok = bool(user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE if on else WDA_NONE))
    if not ok:
        return False
    val = wt.DWORD(0)
    user32.GetWindowDisplayAffinity(hwnd, byref(val))
    return val.value == (WDA_EXCLUDEFROMCAPTURE if on else WDA_NONE)


def keep_topmost(hwnd) -> None:
    user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)


psapi = ctypes.WinDLL("psapi", use_last_error=True)
_p(psapi.EmptyWorkingSet, wt.BOOL, wt.HANDLE)


class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
    _fields_ = [("cb", wt.DWORD), ("PageFaultCount", wt.DWORD), ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t), ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t), ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t), ("PrivateUsage", ctypes.c_size_t)]


_p(psapi.GetProcessMemoryInfo, wt.BOOL, wt.HANDLE, POINTER(PROCESS_MEMORY_COUNTERS_EX), wt.DWORD)


def trim_working_set() -> None:
    """Hand idle pages back to Windows (they come back as soft faults on next use)."""
    psapi.EmptyWorkingSet(kernel32.GetCurrentProcess())


def memory_mb() -> tuple[float, float]:
    c = PROCESS_MEMORY_COUNTERS_EX()
    c.cb = sizeof(c)
    psapi.GetProcessMemoryInfo(kernel32.GetCurrentProcess(), byref(c), c.cb)
    return c.WorkingSetSize / 2 ** 20, c.PrivateUsage / 2 ** 20


# --- DPAPI ----------------------------------------------------------------------
_ENTROPY = b"Myna v1 local history"


def _blob(data: bytes):
    buf = ctypes.create_string_buffer(data, len(data))
    return DATA_BLOB(len(data), ctypes.cast(buf, ctypes.c_void_p)), buf


def protect(data: bytes) -> bytes:
    if data is None:
        return None
    inp, _b1 = _blob(data)
    ent, _b2 = _blob(_ENTROPY)
    out = DATA_BLOB()
    if not crypt32.CryptProtectData(byref(inp), None, byref(ent), None, None, CRYPTPROTECT_UI_FORBIDDEN, byref(out)):
        raise OSError(last_error(), "CryptProtectData failed")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


def unprotect(data: bytes) -> bytes:
    if data is None:
        return None
    inp, _b1 = _blob(data)
    ent, _b2 = _blob(_ENTROPY)
    out = DATA_BLOB()
    if not crypt32.CryptUnprotectData(byref(inp), None, byref(ent), None, None, CRYPTPROTECT_UI_FORBIDDEN, byref(out)):
        raise OSError(last_error(), "CryptUnprotectData failed")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


def protect_text(text: str | None) -> bytes | None:
    return None if text is None else protect(text.encode("utf-8"))


def unprotect_text(blob: bytes | None) -> str | None:
    return None if blob is None else unprotect(blob).decode("utf-8")


# --- single instance -------------------------------------------------------------
def acquire_mutex(name: str):
    """Return the mutex handle, or None when another instance holds it."""
    ctypes.set_last_error(0)
    h = kernel32.CreateMutexW(None, False, name)
    if not h:
        return None
    if last_error() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(h)
        return None
    return h


def release_mutex(h) -> None:
    if h:
        kernel32.CloseHandle(h)
