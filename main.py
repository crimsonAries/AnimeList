import os
import sys
import re
import html
import json
import time
import queue
import zipfile
import shutil
import webbrowser
import traceback
import threading
import urllib.parse
import difflib
import bisect
import base64
import zlib
import ctypes
from ctypes import wintypes
from collections import defaultdict, Counter
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
import webview
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# ==================== 路径与常量 ====================

def get_resource_dir():
    if getattr(sys, 'frozen', False):
        return sys._MEIPASS
    else:
        return os.path.dirname(os.path.abspath(__file__))

def get_data_dir():
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    else:
        return os.path.dirname(os.path.abspath(__file__))

RESOURCE_DIR = get_resource_dir()
DATA_DIR = get_data_dir()

DATA_ROOT = os.path.join(DATA_DIR, "date")
os.makedirs(DATA_ROOT, exist_ok=True)

DATA_FILE = os.path.join(DATA_ROOT, "local_data.json")
DETAIL_MAIN_FILE = os.path.join(DATA_ROOT, "detail_main.json")
DETAIL_EXTRA_FILE = os.path.join(DATA_ROOT, "detail_extra.json")
USER_FILE = os.path.join(DATA_ROOT, "user_data.json")
STATE_FILE = os.path.join(DATA_ROOT, "app_state.json")
HISTORY_FILE = os.path.join(DATA_ROOT, "history_date.json")
PERSON_BENCH_FILE = os.path.join(DATA_ROOT, "person_bench.json")
PERSON_BENCH_VERSION = 1
HISTORY_KEEP = 13
# 历史/收录规则版本：过往季度评分人数>=100、当前季度>=10、未来季度无要求；
# 季度归属一律以归档日期所在季度为准，而不是运行当天。
HISTORY_RULE_VERSION = 2
DATA_RULE_VERSION = 2
DETAIL_SCHEMA_VERSION = 5  # v2: meta_tags; v3/v4: is_long_running; v5: 周变化按上一周归档/历史快照计算
PAST_MIN_SCORE_COUNT = 100
CURRENT_MIN_SCORE_COUNT = 10
BGM_AUTH_FILE = os.path.join(DATA_ROOT, "bgm_auth.json")
BGM_API_BASE = "https://api.bgm.tv"
BGM_USER_AGENT = "crimsonAries/AnimeList/4.8 (https://github.com/crimsonAries/AnimeList)"


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def _set_window_round_region(hwnd, radius=12):
    try:
        if os.name != "nt" or not hwnd:
            return
        user32 = ctypes.windll.user32
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return
        w = rect.right - rect.left
        h = rect.bottom - rect.top
        if w <= 0 or h <= 0:
            return
        if radius is None or radius <= 0:
            user32.SetWindowRgn.argtypes = [wintypes.HWND, ctypes.c_void_p, wintypes.BOOL]
            user32.SetWindowRgn.restype = ctypes.c_int
            user32.SetWindowRgn(hwnd, None, True)
            return
        try:
            scale = float(user32.GetDpiForWindow(hwnd)) / 96.0
        except Exception:
            scale = 1.0
        rad = max(1, int(round(radius * scale)))
        gdi = ctypes.windll.gdi32
        gdi.CreateRoundRectRgn.restype = ctypes.c_void_p
        rgn = gdi.CreateRoundRectRgn(0, 0, w + 1, h + 1, rad, rad)
        if rgn:
            user32.SetWindowRgn.argtypes = [wintypes.HWND, ctypes.c_void_p, wintypes.BOOL]
            user32.SetWindowRgn.restype = ctypes.c_int
            if not user32.SetWindowRgn(hwnd, rgn, True):
                gdi.DeleteObject(ctypes.c_void_p(rgn))
    except Exception:
        pass


def _apply_window_round_region(window, radius=12):
    try:
        if os.name != "nt" or window is None or getattr(window, "native", None) is None:
            return
        hwnd = int(window.native.Handle.ToInt32())
        _set_window_round_region(hwnd, radius)
    except Exception:
        pass


def _apply_window_chrome(window):
    try:
        if os.name != "nt" or window is None or getattr(window, "native", None) is None:
            return
        hwnd = int(window.native.Handle.ToInt32())
        user32 = ctypes.windll.user32
        GWL_STYLE = -16
        style = user32.GetWindowLongW(hwnd, GWL_STYLE)
        user32.SetWindowLongW(hwnd, GWL_STYLE, style | 0x00020000 | 0x00080000)
        user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0027)
    except Exception:
        pass


_SHADOW_HWND = 0
_SHADOW_MAIN_HWND = 0
_SHADOW_CLASS_NAME = "AnimeListShadowWindow"
_SHADOW_WNDPROC = None
_SHADOW_BRUSH = None
_SHADOW_READY = threading.Event()


def _shadow_wndproc(hwnd, msg, wparam, lparam):
    try:
        if msg == 0x0002:
            ctypes.windll.user32.PostQuitMessage(0)
            return 0
        return ctypes.windll.user32.DefWindowProcW(hwnd, msg, wparam, lparam)
    except Exception:
        return 0


def _shadow_thread_main(main_hwnd):
    global _SHADOW_HWND, _SHADOW_MAIN_HWND, _SHADOW_WNDPROC, _SHADOW_BRUSH
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        gdi32 = ctypes.windll.gdi32
        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = ctypes.c_ssize_t
        user32.PostQuitMessage.argtypes = [ctypes.c_int]
        WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        class _WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", ctypes.c_void_p),
                ("hIcon", ctypes.c_void_p),
                ("hCursor", ctypes.c_void_p),
                ("hbrBackground", ctypes.c_void_p),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", ctypes.c_void_p),
            ]

        _SHADOW_WNDPROC = WNDPROC(_shadow_wndproc)
        gdi32.CreateSolidBrush.restype = ctypes.c_void_p
        _SHADOW_BRUSH = gdi32.CreateSolidBrush(0)
        hinst = kernel32.GetModuleHandleW(None)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.style = 0
        wc.lpfnWndProc = _SHADOW_WNDPROC
        wc.hInstance = hinst
        wc.hbrBackground = _SHADOW_BRUSH
        wc.lpszClassName = _SHADOW_CLASS_NAME
        user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
        user32.RegisterClassExW.restype = wintypes.ATOM
        user32.RegisterClassExW(ctypes.byref(wc))
        user32.CreateWindowExW.restype = ctypes.c_void_p
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        ]
        hwnd = user32.CreateWindowExW(
            0x00080000 | 0x00000020 | 0x00000080 | 0x08000000,
            _SHADOW_CLASS_NAME, "", 0x80000000,
            0, 0, 0, 0, 0, 0, hinst, 0
        )
        if not hwnd:
            return
        user32.SetLayeredWindowAttributes.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.BYTE, wintypes.DWORD]
        user32.SetLayeredWindowAttributes(hwnd, 0, 95, 0x00000002)
        _SHADOW_HWND = hwnd
        _SHADOW_MAIN_HWND = main_hwnd
        _SHADOW_READY.set()
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user32.GetMessageW.restype = ctypes.c_int
        user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), 0, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
    except Exception:
        _SHADOW_HWND = 0
    finally:
        _SHADOW_READY.set()


def _init_window_shadow(main_hwnd):
    global _SHADOW_MAIN_HWND
    try:
        if os.name != "nt" or not main_hwnd:
            return
        if _SHADOW_HWND:
            _SHADOW_MAIN_HWND = main_hwnd
            _update_window_shadow()
            return
        _SHADOW_READY.clear()
        threading.Thread(target=_shadow_thread_main, args=(main_hwnd,), daemon=True).start()
        _SHADOW_READY.wait(1.0)
        if _SHADOW_HWND:
            _update_window_shadow()
    except Exception:
        pass


def _update_window_shadow(visible=True):
    try:
        if os.name != "nt" or not _SHADOW_HWND or not _SHADOW_MAIN_HWND:
            return
        user32 = ctypes.windll.user32
        main_hwnd = _SHADOW_MAIN_HWND
        if not visible or not main_hwnd or not user32.IsWindowVisible(main_hwnd) or user32.IsIconic(main_hwnd):
            user32.ShowWindow(_SHADOW_HWND, 0)
            return
        rect = wintypes.RECT()
        if not user32.GetWindowRect(main_hwnd, ctypes.byref(rect)):
            return
        margin = 8
        w = rect.right - rect.left + margin * 2
        h = rect.bottom - rect.top + margin * 2
        x = rect.left - margin
        y = rect.top - margin
        gdi32 = ctypes.windll.gdi32
        gdi32.CreateRoundRectRgn.restype = ctypes.c_void_p
        gdi32.CreateRoundRectRgn.argtypes = [ctypes.c_int] * 6
        rgn = gdi32.CreateRoundRectRgn(0, 0, w + 1, h + 1, 36, 36)
        if rgn:
            user32.SetWindowRgn.argtypes = [wintypes.HWND, ctypes.c_void_p, wintypes.BOOL]
            user32.SetWindowRgn.restype = ctypes.c_int
            user32.SetWindowRgn(_SHADOW_HWND, rgn, True)
        user32.SetWindowPos.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        user32.SetWindowPos(_SHADOW_HWND, main_hwnd, x, y, w, h, 0x0010)
        user32.ShowWindow(_SHADOW_HWND, 4)
    except Exception:
        pass


def _destroy_window_shadow():
    global _SHADOW_HWND
    try:
        if _SHADOW_HWND:
            ctypes.windll.user32.PostMessageW(_SHADOW_HWND, 0x0010, 0, 0)
    except Exception:
        pass
    _SHADOW_HWND = 0



ARCHIVE_DIR = os.path.join(DATA_ROOT, "archive_data")

RE_TIME = re.compile(r"([0-9]{1,2}:[0-9]{2})")
RE_CLEAN_TEXT = re.compile(r'[^\w\u4e00-\u9fa5]')
RE_WEEKDAY = re.compile(r'([一二三四五六日天1-7])')
# 更新解析用字节级预筛正则(整行二进制匹配，兼容空白)：命中候选集才做 json.loads，跳过海量无关行
RE_B_TYPE2 = re.compile(rb'"type"\s*:\s*2\s*[,}]')
RE_B_SUBJECT_ID = re.compile(rb'"subject_id"\s*:\s*(\d+)')
RE_B_ID = re.compile(rb'"id"\s*:\s*(\d+)')
RE_CJK_CHAR = re.compile(r'[\u4e00-\u9fff]')
RE_KANA_CHAR = re.compile(r'[\u3040-\u30ff]')
INFOBOX_NAME_PRIORITY = ('简体中文名', '中文名', '中文译名', '第二中文名', '译名', '大陆译名', '台湾译名', '香港译名')


def _clean_infobox_name_value(value):
    s = html.unescape(str(value or ''))
    s = re.sub(r'(?is)<ref\b[^>]*>.*?</ref>', '', s)
    s = re.sub(r'(?is)<[^>]+>', '', s)
    s = re.sub(r'\[\[(?:[^|\]]*\|)?([^\]]+)\]\]', r'\1', s)
    s = re.sub(r'\[https?://[^\s\]]+\s*([^\]]*)\]', r'\1', s)
    s = s.strip().lstrip('*:：•-').strip()
    return re.sub(r'\s+', ' ', s)


def _parse_infobox_entries(infobox):
    text = str(infobox or '').replace('\r\n', '\n').replace('\r', '\n')
    entries = []
    cur_key = None
    cur_vals = []

    def flush():
        nonlocal cur_key, cur_vals
        if cur_key is not None:
            entries.append((cur_key, cur_vals))
        cur_key = None
        cur_vals = []

    for raw in text.split('\n'):
        line = raw.strip()
        if not line:
            if cur_key is not None:
                cur_vals.append('')
            continue
        if line.startswith('}}'):
            flush()
            continue
        m = re.match(r'^\|\s*([^=]+?)\s*=(.*)$', line)
        if m:
            flush()
            cur_key = m.group(1).strip()
            cur_vals = [m.group(2).strip()]
        elif cur_key is not None:
            cur_vals.append(line)
    flush()
    if not entries:
        body = re.sub(r'^\s*\{\{\s*infobox\s*', '', text, flags=re.I)
        body = re.sub(r'\s*\}\}\s*$', '', body)
        for part in body.split('|'):
            if '=' in part:
                k, v = part.split('=', 1)
                entries.append((k.strip(), [v.strip()]))
    return entries


def _is_chinese_display_name(name):
    return bool(name and RE_CJK_CHAR.search(name) and not RE_KANA_CHAR.search(name))


def _extract_infobox_chinese_name(infobox):
    entries = _parse_infobox_entries(infobox)

    def norm_key(k):
        return re.sub(r'\s+', '', str(k or ''))

    ranked = []
    for idx, (key, vals) in enumerate(entries):
        nk = norm_key(key)
        rank = None
        for pidx, pk in enumerate(INFOBOX_NAME_PRIORITY):
            if nk == pk:
                rank = pidx
                break
        if rank is None and ('中文名' in nk or '中文译名' in nk or nk.endswith('译名')):
            rank = len(INFOBOX_NAME_PRIORITY) + idx
        if rank is not None:
            ranked.append((rank, vals))
    ranked.sort(key=lambda x: x[0])
    for _, vals in ranked:
        for raw in vals:
            name = _clean_infobox_name_value(raw)
            if name and name not in ('—', '-', 'N/A', '暂无') and not RE_KANA_CHAR.search(name):
                return name
    alias_candidates = []
    for key, vals in entries:
        nk = norm_key(key)
        if '别名' not in nk and '別名' not in nk:
            continue
        for raw in vals:
            line = html.unescape(str(raw or '')).strip()
            if not line or line in ('{', '}') or line.startswith('{{'):
                continue
            bracket = re.match(r'^\[(?:([^|\]]+)\|)?([^\]]*)\]$', line)
            if bracket:
                label = (bracket.group(1) or '').strip()
                value = bracket.group(2).strip()
                if not value:
                    continue
                if '中文' in label or '译名' in label:
                    alias_candidates.append((0, value))
                elif not label:
                    alias_candidates.append((1, value))
                elif any(x in label for x in ('别名', '昵称', '其他名义')):
                    alias_candidates.append((2, value))
                continue
            cleaned = _clean_infobox_name_value(line)
            if not cleaned:
                continue
            m = re.match(r'^([^=:：]{1,20})\s*[=:：]\s*(.+)$', cleaned)
            if m:
                label = m.group(1)
                cleaned = m.group(2).strip()
                priority = 0 if ('中文' in label or '译名' in label) else 2
            else:
                priority = 2
            alias_candidates.append((priority, cleaned))
    alias_candidates.sort(key=lambda x: x[0])
    for _, candidate in alias_candidates:
        for part in re.split(r'[、/]', candidate):
            name = _clean_infobox_name_value(part)
            if _is_chinese_display_name(name):
                return name
    return ''


def _preferred_display_name(record):
    if not isinstance(record, dict):
        return ''
    name_cn = str(record.get('name_cn') or '').strip()
    if name_cn:
        return name_cn
    name = _extract_infobox_chinese_name(record.get('infobox') or '')
    if name:
        return name
    return str(record.get('name') or '').strip()
WEEKDAY_MAP = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "日": 7, "天": 7,
               "1": 1, "2": 2, "3": 3, "4": 4, "5": 5, "6": 6, "7": 7}
EPISODE_LIMIT = 100
GITHUB_API_URL = "https://api.github.com/repos/bangumi/Archive/releases/tags/archive"

# 下载不再测速：固定源顺序，下载中按速率判定切换
# 低速看门狗：每 5 秒记一段字节数；任一连续两段(约10秒)合计低于 1MB 即判定当前源过慢并切换
SPEED_SAMPLE_SECONDS = 5
LOW_SPEED_TEN_SEC_BYTES = 1 * 1024 * 1024
# 建立连接(拿到响应头)超过该秒数判失败换源
CONNECT_LIMIT_SECONDS = 2.0

# Bangumi 职位常量映射 (依据同目录 subject_staffs.yml 中的 anime 职位表补全，未收录的兜底显示数字编号)
POS_MAP = {
    "1": "原作", "2": "导演", "3": "脚本", "4": "分镜", "5": "演出", "6": "音乐", "7": "人物原案",
    "8": "人物设定", "9": "构图", "10": "系列构成", "11": "美术监督", "13": "色彩设计",
    "14": "总作画监督", "15": "作画监督", "16": "机械设定", "17": "摄影监督", "18": "监修",
    "19": "道具设计", "20": "原画", "21": "第二原画", "22": "动画检查", "23": "助理制片人",
    "24": "制作助理", "25": "背景美术", "26": "色彩指定", "27": "数码绘图", "28": "剪辑",
    "29": "原案", "30": "主题歌编曲", "31": "主题歌作曲", "32": "主题歌作词", "33": "主题歌演出",
    "34": "插入歌演出", "35": "企画", "36": "企划制作人", "37": "制作管理", "38": "宣传",
    "39": "录音", "40": "录音助理", "41": "系列监督", "42": "製作", "43": "设定",
    "44": "音响监督", "45": "音响", "46": "音效", "47": "特效", "48": "配音监督", "49": "联合导演",
    "50": "背景设定", "51": "补间动画", "52": "执行制片人", "53": "助理制片人", "54": "制片人",
    "55": "音乐助理", "56": "制作进行", "57": "演员监督", "58": "总制片人", "59": "联合制片人",
    "60": "台词编辑", "61": "后期制片协调", "62": "制作助理", "63": "制作", "64": "制作协调",
    "65": "音乐制作", "66": "特别鸣谢", "67": "动画制作", "69": "CG 导演", "70": "机械作画监督",
    "71": "美术设计", "72": "副导演", "73": "OP・ED 分镜", "74": "总导演", "75": "3DCG",
    "76": "制作协力", "77": "动作作画监督", "80": "监制", "81": "协力", "82": "摄影",
    "83": "制作进行协力", "84": "设定制作", "85": "音乐制作人", "86": "3DCG 导演", "87": "动画制片人",
    "88": "特效作画监督", "89": "主演出", "90": "作画监督助理", "91": "演出助理", "92": "主动画师",
    "93": "上色", "94": "上色检查", "95": "色彩检查", "96": "美术板", "97": "美术", "98": "印象板",
    "99": "2D 设计", "100": "3D 设计", "101": "技术导演", "102": "特技导演", "103": "色彩脚本",
    "104": "分镜协力", "105": "分镜抄写", "106": "副人物设定", "107": "客座人物设定", "108": "构图监修",
    "109": "构图作画监督", "110": "总作画监督助理", "111": "道具作画监督", "112": "概念设计",
    "113": "服装设计", "114": "标题设计", "115": "设定协力", "116": "音乐监督", "117": "选曲",
    "118": "插入歌作词", "119": "插入歌作曲", "120": "插入歌编曲", "121": "创意制片人",
    "122": "副制片人", "123": "制作统括", "124": "现场制片人", "125": "文艺制作", "127": "企画协力",
    "128": "OP・ED 演出", "129": "Bank 分镜演出", "130": "Live 分镜演出", "131": "剧中剧分镜演出",
    "132": "剧中剧人设", "133": "视觉导演", "134": "创意总监", "135": "特摄效果", "136": "视觉效果",
    "137": "动作导演", "138": "转场绘", "139": "插画", "140": "角色作画监督", "141": "作画监修",
    "142": "机设原案", "143": "概念艺术", "144": "视觉概念", "145": "画面设计", "146": "怪物设计",
    "147": "故事概念", "148": "剧本协调", "149": "脚本协力", "150": "副系列构成", "151": "构成协力",
    "152": "录音工作室", "153": "整音", "154": "音响制作担当", "155": "在线剪辑", "156": "离线剪辑",
    "157": "3D 动画师", "158": "CG 制作人", "159": "宣传制片人", "160": "美术制作人",
    "161": "音响制作人", "162": "CG 制作进行", "163": "美术制作进行", "164": "美术监督助理",
    "165": "色彩设计助理", "166": "摄影监督助理", "167": "制作管理助理", "168": "设定制作助理",
    "169": "剪辑助理", "170": "宣传协力", "171": "建模/模型", "172": "视觉开发/外观开发",
    "173": "动画导演", "174": "发行", "175": "原作协力", "176": "製作协力", "177": "製作统括",
    "178": "制作事务", "179": "OP・ED 动画制作", "180": "3DCG 导演助理", "181": "CG 导演助理",
    "182": "制作制片人"
}

def translate_position(raw_pos):
    if isinstance(raw_pos, list):
        nums = [str(x) for x in raw_pos if x]
    else:
        nums = [str(raw_pos)] if raw_pos else []
    display = '/'.join(POS_MAP.get(n, n) for n in nums)
    sort_key = min((int(n) for n in nums), default=0)
    return display, sort_key

def normalize_tags(tags):
    out = []
    if not tags:
        return out
    for t in tags:
        if isinstance(t, dict):
            name = t.get('name') or ''
            count = t.get('count') or 0
            if name:
                out.append([name, count])
        elif isinstance(t, str) and t:
            out.append([t, 0])
    return out

# 隐藏项过滤标记：依据标签名做包含匹配，追加 5 个布尔字段
TAG_KEYWORDS = {
    'is_compilation': ("总集篇", "拆分放送", "TV版", "TV剪辑版"),
    'is_short_mv': ("短片", "泡面番", "MV", "Music Video"),
    'is_cn': ("国产", "国漫"),
    'is_western': ("欧美", "美国"),
    'is_r18': ("里番",),
}

def normalize_meta_tags(tags):
    """Bangumi 公共标签（meta_tags）统一为去重后的字符串列表，保留原顺序。"""
    out = []
    if not tags:
        return out
    if isinstance(tags, str):
        tags = [tags]
    for t in tags:
        if isinstance(t, dict):
            name = t.get('name') or ''
        else:
            name = t or ''
        name = str(name).strip()
        if name and name not in out:
            out.append(name)
    return out


def calc_anime_flags(tags):
    names = [t[0] for t in tags]
    return {
        key: any(any(k in name for k in keywords) for name in names)
        for key, keywords in TAG_KEYWORDS.items()
    }

def source_label(url, direct_url):
    return "GitHub 直连" if url == direct_url else url.split("//")[1].split("/")[0]

# 每个下载源尝试独立线程执行，主控负责 2 秒连接硬超时与取消守卫；
_PART_LOCK = threading.Lock()

def _attempt_download_worker(label, url, proxies, zip_part, zip_path, total_size,
                             session_holder, established, cancel, result_q):
    session = get_session()
    # 显式代理失败后的直连尝试不能再次被环境变量代理接管。
    session.trust_env = False
    session_holder.append(session)
    offset = 0
    try:
        st = read_state()
        st['progress'] = f"正在连接下载源 {label} 5%"
        write_state(st)
        with _PART_LOCK:
            if os.path.exists(zip_part):
                offset = os.path.getsize(zip_part)
        if offset > 0:
            print(f"断点续传 {offset / 1024 / 1024:.0f}MB [{label}] ...")
        headers = {'Range': f'bytes={offset}-'} if offset > 0 else None
        t0 = time.time()
        with session.get(url, timeout=(2, 15), stream=True,
                         headers=headers, proxies=proxies) as r:
            elapsed = time.time() - t0
            if elapsed > CONNECT_LIMIT_SECONDS:
                raise Exception(f"建立连接耗时 {elapsed:.1f}s(>2s)")
            if cancel.is_set():
                raise Exception("已放弃")
            if offset > 0 and r.status_code == 200:
                offset = 0
                print("服务器不支持断点续传，从头重新下载")
            established.set()
            mode = "ab" if offset > 0 else "wb"
            last_report = 0.0
            seg_bytes = 0
            seg_t0 = time.time()
            seg_hist = []
            with open(zip_part, mode) as f:
                for chunk in r.iter_content(chunk_size=8192):
                    for task_name in ("update", "history"):
                        with _TASK_LOCK:
                            active = task_name in _TASKS and _TASKS[task_name]["status"] in ("running", "paused")
                        if active:
                            task_pause_gate(task_name)
                            break
                    if SHUTDOWN_EVENT.is_set():
                        raise Exception("操作已取消")
                    if cancel.is_set():
                        raise Exception("已放弃")
                    if not chunk:
                        continue
                    f.write(chunk)
                    offset += len(chunk)
                    seg_bytes += len(chunk)
                    now = time.time()
                    if now - seg_t0 >= SPEED_SAMPLE_SECONDS:
                        seg_t0 = now
                        seg_hist.append(seg_bytes)
                        seg_bytes = 0
                        if len(seg_hist) > 2:
                            seg_hist.pop(0)
                        spd = seg_hist[-1] / SPEED_SAMPLE_SECONDS
                        if len(seg_hist) == 2 and (seg_hist[0] + seg_hist[1]) < LOW_SPEED_TEN_SEC_BYTES:
                            raise Exception("下载速度过慢(连续10秒低于1MB)")
                        if not cancel.is_set() and total_size > 0:
                            pct = min(100, int(offset / total_size * 100))
                            overall = 5 + int(pct * 50 / 100)
                            st = read_state()
                            st['progress'] = f"正在下载 {overall}% ({spd / 1024 / 1024:.2f} MB/s)"
                            write_state(st)
                    elif total_size > 0 and now - last_report >= 0.2:
                        last_report = now
                        pct = min(100, int(offset / total_size * 100))
                        overall = 5 + int(pct * 50 / 100)
                        st = read_state()
                        st['progress'] = f"正在下载 {overall}%"
                        write_state(st)
        if cancel.is_set():
            raise Exception("已放弃")
        os.replace(zip_part, zip_path)
        session.close()
        result_q.put(("ok", None))
    except Exception as e:
        if not cancel.is_set():
            result_q.put(("fail", str(e)))


def _attempt_source(label, url, proxies, zip_part, zip_path, total_size):
    # 返回 (True, None) 成功；(False, reason)：reason='abandoned' 表示被主控强制放弃
    established = threading.Event()
    cancel = threading.Event()
    session_holder = []
    result_q = queue.Queue()
    t = threading.Thread(target=_attempt_download_worker,
                         args=(label, url, proxies, zip_part, zip_path, total_size,
                               session_holder, established, cancel, result_q),
                         daemon=True)
    t.start()
    if not established.wait(timeout=CONNECT_LIMIT_SECONDS):
        # 2 秒内未建立连接：强制放弃(关闭专属会话以打断阻塞)，等待线程收尾
        cancel.set()
        for s in session_holder:
            try:
                s.close()
            except Exception:
                pass
        t.join(timeout=5.0)
        return False, "abandoned"
    try:
        status, msg = result_q.get(timeout=300)
    except queue.Empty:
        cancel.set()
        for s in session_holder:
            try:
                s.close()
            except Exception:
                pass
        t.join(timeout=5.0)
        return False, "abandoned"
    if status == "ok":
        return True, None
    return False, msg or "失败"


def download_archive_zip(zip_url, zip_path, total_size=0):
    # 不做测速直接下载。有无系统代理都是三个源(GitHub直连/gh-proxy/ghfast)，
    # 有系统代理时三个都走系统代理，无代理时三个都直连；每源只试一次；
    # 2 秒内无法建立连接或下载中 10 秒累计 <1MB 即换下一源；全源失败清理 .part 并报错退出
    zip_part = zip_path + ".part"
    px = _system_proxy()
    direct = zip_url
    sources = [("GitHub 直连", direct),
               ("gh-proxy.com", "https://gh-proxy.com/" + zip_url),
               ("ghfast.top", "https://ghfast.top/" + zip_url)]
    attempts = []
    for label, url in sources:
        attempts.append((label, url, px))
        if px:
            attempts.append((label + "(直连)", url, None))
    failures = []
    for label, url, proxies in attempts:
        ok, info = _attempt_source(label, url, proxies, zip_part, zip_path, total_size)
        if ok:
            print(f"下载完成 [{label}]")
            return
        if info == "abandoned":
            # 连接超时被放弃：被放弃的线程已由 cancel/close/join 保证不再写盘，
            # 保留 .part 让下一源从已下载进度安全续传
            print(f"[{label}] 连接超时被放弃，切换下一源(保留断点)")
            failures.append(f"{label}: 建立连接超时(>2s)")
        else:
            print(f"[{label}] 中断: {info}")
            failures.append(f"{label}: {info}")
    try:
        if os.path.exists(zip_part):
            os.remove(zip_part)
    except OSError:
        pass
    raise Exception("所有下载源均失败：" + "；".join(failures) + "。请检查网络连接后重试。")

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
SHUTDOWN_EVENT = threading.Event()

_TASK_LOCK = threading.Lock()
_TASKS = {}

def task_state(name):
    with _TASK_LOCK:
        task = _TASKS.get(name)
        if not task:
            return {"status": "idle", "progress": ""}
        return {
            "status": task["status"],
            "progress": task.get("progress", ""),
            "result": task.get("result"),
            "error": task.get("error", "")
        }

def task_pause_gate(name):
    while True:
        with _TASK_LOCK:
            task = _TASKS.get(name)
            if not task or not task["pause"].is_set():
                return
            task["status"] = "paused"
        time.sleep(0.2)

def set_task_progress(name, text):
    with _TASK_LOCK:
        task = _TASKS.get(name)
        if task:
            task["progress"] = text

def start_task(name, target, *args):
    with _TASK_LOCK:
        old = _TASKS.get(name)
        if old and old["status"] in ("running", "paused"):
            return False
        task = {"status": "running", "progress": "", "pause": threading.Event(), "result": None, "error": ""}
        _TASKS[name] = task
    try:
        state = read_state()
        state.pop("task_error", None)
        write_state(state)
    except Exception:
        pass

    def runner():
        try:
            result = target(*args)
            with _TASK_LOCK:
                task["status"] = "done"
                task["result"] = result
        except Exception as exc:
            with _TASK_LOCK:
                task["status"] = "error"
                task["error"] = str(exc)
            try:
                state = read_state()
                state["task_error"] = f"{name}: {exc}"
                state["progress"] = "错误"
                write_state(state)
            except Exception:
                pass
    threading.Thread(target=runner, name="AnimeList-" + name, daemon=True).start()
    return True

def toggle_task(name):
    with _TASK_LOCK:
        task = _TASKS.get(name)
        if not task or task["status"] not in ("running", "paused"):
            return "idle"
        if task["pause"].is_set():
            task["pause"].clear()
            task["status"] = "running"
        else:
            task["pause"].set()
            task["status"] = "paused"
        return task["status"]

# ==================== 系统代理接入 ====================
# requests 只认 HTTP(S)_PROXY 环境变量、不读 Windows 系统代理；
# 浏览器走系统代理(如 Clash 127.0.0.1:7890)快而程序直连被限速/卡住，故主动读取注册表接入

def _registry_proxy():
    try:
        import winreg
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as k:
            enabled = winreg.QueryValueEx(k, "ProxyEnable")[0]
            server = winreg.QueryValueEx(k, "ProxyServer")[0]
        if not enabled or not server:
            return None
        # Windows 代理可能是单地址，也可能是 http=...;https=... 形式。
        # PAC(AutoConfigURL)暂不解析；没有可用静态地址时交给直连兜底。
        def normalize(value):
            value = str(value or '').strip()
            if not value:
                return None
            return value if '://' in value else 'http://' + value

        if ';' in server or '=' in server:
            result = {}
            for item in server.split(';'):
                if '=' not in item:
                    continue
                scheme, value = item.split('=', 1)
                scheme = scheme.strip().lower()
                if scheme in ('http', 'https'):
                    proxy = normalize(value)
                    if proxy:
                        result[scheme] = proxy
            if result:
                fallback = result.get('https') or result.get('http')
                result.setdefault('http', fallback)
                result.setdefault('https', fallback)
                return result
        proxy = normalize(server)
        return {'http': proxy, 'https': proxy} if proxy else None
    except Exception:
        return None

def _env_proxies():
    http_p = os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy")
    https_p = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if http_p or https_p:
        def normalize(value):
            value = str(value or '').strip()
            if not value:
                return None
            return value if '://' in value else 'http://' + value
        http_p = normalize(http_p)
        https_p = normalize(https_p) or http_p
        return {"http": http_p or https_p, "https": https_p}
    return None

def _system_proxy():
    return _registry_proxy()

def active_proxies():
    # 显式环境变量优先，其次系统代理；每次读取以支持运行期间切换代理。
    return _env_proxies() or _system_proxy()

# ==================== 存储 ====================

_ATOMIC_SAVE_LOCK = threading.Lock()


def atomic_save(file_path, data):
    tmp_file = f"{file_path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with _ATOMIC_SAVE_LOCK:
        try:
            with open(tmp_file, "w", encoding="utf-8") as f:
                # 将整个序列化结果写入临时文件（约 14MB），避免后台线程写盘时读取到半截数据
                json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_file, file_path)
        finally:
            try:
                if os.path.exists(tmp_file):
                    os.remove(tmp_file)
            except OSError:
                pass

def read_state():
    try:
        with open(STATE_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}

def write_state(state):
    atomic_save(STATE_FILE, state)

def load_local_data():
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        return {"rank": [], "rating": [], "collect": [], "broadcast": []}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        try:
            obj, _ = json.JSONDecoder().raw_decode(text.lstrip())
            if isinstance(obj, dict):
                try:
                    with open(DATA_FILE + ".corrupt", "w", encoding="utf-8") as bf:
                        bf.write(text)
                except OSError:
                    pass
                try:
                    atomic_save(DATA_FILE, obj)
                except Exception:
                    pass
                return obj
        except Exception:
            pass
        return {"rank": [], "rating": [], "collect": [], "broadcast": []}

def save_local_data(data):
    atomic_save(DATA_FILE, data)

def load_history_data():
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {"version": 1, "snapshots": {}}
    except (FileNotFoundError, json.JSONDecodeError):
        return {"version": 1, "snapshots": {}}

def save_history_data(data):
    atomic_save(HISTORY_FILE, data)

def history_snapshot_from_local(data, archive_abs=None):
    """由当前本地榜单生成本周历史快照；收录与评分有效性按归档日期所在季度判断。"""
    if archive_abs is None:
        archive_abs = quarter_abs_from_datetime(datetime.now())
    result = {}
    for key in ("rank", "rating", "collect"):
        for group in data.get(key, []) or []:
            group_abs = quarter_abs_from_group(group[0]) if group else None
            item_abs = group_abs if group_abs is not None else -1
            min_count = collect_min_score_count(item_abs, archive_abs)
            for item in group[1] or []:
                sid = str(item.get("subject_id"))
                if sid in result:
                    continue
                score = item.get("score_exact")
                if score is None:
                    score = item.get("score_num") or 0
                score_count = int(item.get("score_cnt") or 0)
                # 过往>=100 / 当前>=10 才收录；未来季度无要求。未达门槛的作品不写入该周快照。
                if min_count > 0 and score_count < min_count:
                    continue
                if not history_score_valid(item_abs, archive_abs, score_count):
                    score = None
                favorite = item.get("pop_count")
                if favorite is None:
                    raw = item.get("favorite")
                    if isinstance(raw, dict):
                        favorite = sum(v for v in raw.values() if isinstance(v, (int, float)))
                    elif isinstance(raw, (int, float)):
                        favorite = int(raw)
                result[sid] = {
                    "score": round(float(score), 2) if score else None,
                    "score_count": score_count,
                    "collect": int(favorite or 0)
                }
    return result

def history_date_from_name(name):
    m = re.search(r"(\d{4}-\d{2}-\d{2})", str(name))
    return m.group(1) if m else None


def archive_datetime_from_name(name):
    """归档日期（来自 dump-YYYY-MM-DD... 文件名），解析失败才回退到当天。"""
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", str(name or ""))
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass
    return datetime.now()


def quarter_abs_from_datetime(dt):
    return dt.year * 4 + (dt.month - 1) // 3


def quarter_abs_from_group(group_key):
    """榜单分组键 [year, 'N月'] 或 [start_year, 'YYYY-YYYY'] 的绝对季度。"""
    try:
        gq_num = int(str(group_key[1]).replace('月', ''))
    except (ValueError, TypeError, IndexError):
        return None
    return int(group_key[0]) * 4 + (gq_num - 1) // 3


def subject_quarter_info(date_str):
    """作品播出日期 -> (年, 季度起始月, 绝对季度)，含季度末十天顺延规则。"""
    if not date_str:
        return None
    try:
        parts = str(date_str).split('-')
        year = int(parts[0])
        month = 1
        day = 1
        if len(parts) >= 2:
            try:
                month = int(parts[1])
                if month == 0:
                    month = 1
            except Exception:
                pass
        if len(parts) >= 3:
            try:
                day = int(parts[2])
            except Exception:
                pass
        q = ((month - 1) // 3) * 3 + 1
        if month in (3, 6, 9, 12):
            month_end_day = (31, 30, 30, 31)[month // 3 - 1]
            if day >= month_end_day - 9:
                q += 3
                if q > 10:
                    q = 1
                    year += 1
        return year, q, year * 4 + (q - 1) // 3
    except Exception:
        return None


def is_long_running_anime(infobox, start_date, archive_year):
    """识别超长连载作品：用于人物出道时间/活跃跨度时排除，避免因长期连载原作的开播日期拉早人物出道。
    规则：话数 >= 200，或实际播放跨度 >= 12 个季度（3 年），或标记连载中且开播已超过 3 年。"""
    try:
        fields = {}
        for k, vals in _parse_infobox_entries(infobox):
            kk = str(k).strip()
            if kk not in fields:
                fields[kk] = str(vals[0]).strip() if vals else ""
        eps = fields.get('\u8bdd\u6570') or fields.get('\u96c6\u6570') or ""
        end_raw = fields.get('\u64ad\u653e\u7ed3\u675f') or fields.get('\u653e\u9001\u7ed3\u675f') or ""
        qinfo = subject_quarter_info(start_date)
        if not qinfo:
            return False
        start_abs = qinfo[2]
        m = re.match(r'^\s*(\d+)', eps)
        episodes = int(m.group(1)) if m else None
        if episodes is not None and episodes >= 200:
            return True
        m_end = re.search(r'(\d{4})\s*\u5e74\s*(\d{1,2})', end_raw)
        if m_end:
            try:
                end_abs = int(m_end.group(1)) * 4 + (max(1, min(12, int(m_end.group(2)))) - 1) // 3
                # 长篇连续剧：至少 100 话且播放跨度达到 12 个季度（3 年）
                if episodes is not None and episodes >= 100 and end_abs - start_abs + 1 >= 12:
                    return True
            except (TypeError, ValueError):
                pass
        ongoing = any(ch in eps for ch in ('*', '?', '\uff1f'))
        if ongoing and not m_end and archive_year and (start_abs // 4) <= int(archive_year) - 3:
            return True
        return False
    except Exception:
        return False


def collect_min_score_count(item_abs, archive_abs):
    """按归档日期所在季度划分：过往>=100、当前>=10、未来无要求。"""
    if item_abs < archive_abs:
        return PAST_MIN_SCORE_COUNT
    if item_abs == archive_abs:
        return CURRENT_MIN_SCORE_COUNT
    return 0


def history_score_valid(item_abs, archive_abs, score_count):
    threshold = collect_min_score_count(item_abs, archive_abs)
    if threshold > 0:
        return score_count >= threshold
    return score_count > 0

def history_catalog_ids():
    """Current catalog works: union of the three ranking tables in local_data.
    History snapshots are sparse and only store these works, so every week has
    the same universe no matter whether it was built from an archive or a data update."""
    data = load_local_data()
    ids = set()
    for key in ("rank", "rating", "collect"):
        for group in data.get(key, []) or []:
            if not isinstance(group, (list, tuple)) or len(group) < 2:
                continue
            for item in group[1] or []:
                sid = str(item.get("subject_id") or "")
                if sid:
                    ids.add(sid)
    return ids

def _sparse_history_snapshot(snapshot, catalog_ids):
    if not isinstance(snapshot, dict):
        return {}
    out = {}
    for sid, val in snapshot.items():
        sid_s = str(sid)
        if sid_s in catalog_ids and isinstance(val, dict):
            out[sid_s] = val
    return out

def update_history_snapshot(snapshot_date, snapshot, source="local"):
    history = load_history_data()
    snapshots = history.setdefault("snapshots", {})
    date_s = str(snapshot_date)
    snapshots[date_s] = snapshot
    meta = history.setdefault("meta", {})
    meta[date_s] = {"source": source, "format": "sparse-v3", "rule_version": HISTORY_RULE_VERSION}
    base_dates = history.get("archive_dates")
    if isinstance(base_dates, list) and base_dates:
        all_dates = [str(d) for d in base_dates] + [str(d) for d in snapshots.keys()]
    else:
        all_dates = [str(d) for d in snapshots.keys()]
    keep = sorted(set(all_dates), reverse=True)[:HISTORY_KEEP]
    history["archive_dates"] = keep
    history["snapshots"] = {k: snapshots[k] for k in keep if k in snapshots}
    history["meta"] = {k: meta[k] for k in keep if k in meta}
    history["version"] = 2
    save_history_data(history)
    return len(history["snapshots"])

def history_progress_from_count(count):
    return min(100, int(int(count or 0) * 100 / HISTORY_KEEP)) if HISTORY_KEEP else 0


def history_progress():
    history = load_history_data()
    return history_progress_from_count(len(history.get("snapshots", {})))

def _load_json_file(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}

def _save_json_compact(path, data):
    tmp_file = path + ".tmp"
    with open(tmp_file, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp_file, path)

def load_detail_main():
    return _load_json_file(DETAIL_MAIN_FILE)

def load_detail_extra():
    return _load_json_file(DETAIL_EXTRA_FILE)

def save_detail_main(data):
    _save_json_compact(DETAIL_MAIN_FILE, data)

def save_detail_extra(data):
    _save_json_compact(DETAIL_EXTRA_FILE, data)

def has_detail_data():
    try:
        return os.path.getsize(DETAIL_MAIN_FILE) > 0
    except OSError:
        return False

_FILE_CACHE = {}
_FILE_CACHE_LOCK = threading.Lock()
# 防止预热(第一次点详情开关)与首次取详情并发时对详情文件双重解析
_FILE_LOAD_LOCK = threading.Lock()

def load_file_cached(path, loader):
    # 注意: 返回的是共享缓存对象，调用方必须视为只读，不得修改
    st = os.stat(path)
    key = (st.st_mtime, st.st_size)
    with _FILE_CACHE_LOCK:
        entry = _FILE_CACHE.get(path)
        if entry and entry[0] == key:
            return entry[1]
    # 双检 + 串行：同路径同时只有一次 loader() 在执行，其余调用等待后直接命中缓存
    with _FILE_LOAD_LOCK:
        with _FILE_CACHE_LOCK:
            entry = _FILE_CACHE.get(path)
            if entry and entry[0] == key:
                return entry[1]
        data = loader()
        with _FILE_CACHE_LOCK:
            _FILE_CACHE[path] = (key, data)
    return data

def load_local_data_cached():
    return load_file_cached(DATA_FILE, load_local_data)

def load_detail_main_cached():
    return load_file_cached(DETAIL_MAIN_FILE, load_detail_main)

def load_detail_extra_cached():
    return load_file_cached(DETAIL_EXTRA_FILE, load_detail_extra)

# ---------- 制作人员 / 声优搜索索引（按需构建，随 detail_main 文件变化自动重建） ----------
_STAFF_VA_INDEX_CACHE = {"key": None, "entries": [], "characters": {}}
_STAFF_VA_INDEX_LOCK = threading.Lock()

def _merge_role_value(container, sid_s, val):
    cur = container.get(sid_s)
    if cur is None:
        container[sid_s] = val
    elif isinstance(cur, str):
        if cur != val:
            container[sid_s] = [cur, val] if cur else [val]
    elif val not in cur:
        cur.append(val)

def _load_staff_va_index():
    st = os.stat(DETAIL_MAIN_FILE)
    key = (st.st_mtime, st.st_size)
    cached = _STAFF_VA_INDEX_CACHE
    if cached["key"] == key:
        return cached["entries"], cached["characters"]
    with _STAFF_VA_INDEX_LOCK:
        if cached["key"] == key:
            return cached["entries"], cached["characters"]
        detail = load_detail_main_cached()
        persons = detail.get("persons") or {}
        anime = detail.get("anime") or {}
        idx = {}
        for sid, v in anime.items():
            sid_s = str(sid)
            for s in (v.get("staff") or []):
                if not isinstance(s, (list, tuple)) or not s:
                    continue
                pid = str(s[0])
                pos = str(s[1]).strip() if len(s) > 1 and s[1] is not None else ""
                e = idx.get(pid)
                if e is None:
                    e = [{}, {}, False, False]
                    idx[pid] = e
                _merge_role_value(e[0], sid_s, pos)
                e[2] = True
            for c in (v.get("characters") or []):
                if not isinstance(c, (list, tuple)) or len(c) < 2:
                    continue
                cid = str(c[0]) if c[0] is not None else ""
                vas = c[1] if isinstance(c[1], (list, tuple)) else [c[1]]
                for pid in vas:
                    if pid is None:
                        continue
                    pid = str(pid)
                    e = idx.get(pid)
                    if e is None:
                        e = [{}, {}, False, False]
                        idx[pid] = e
                    _merge_role_value(e[1], sid_s, cid)
                    e[3] = True
        entries = []
        for pid, e in idx.items():
            name = persons.get(pid) or ""
            if not name or name in ("未知", "未知角色"):
                continue
            staff_map, va_map, is_staff, is_va = e
            all_sids = tuple(sorted(set(staff_map.keys()) | set(va_map.keys()), key=lambda x: (len(x), x)))
            entries.append((pid, str(name), str(name).lower(), staff_map, va_map, bool(is_staff), bool(is_va), all_sids))
        entries.sort(key=lambda x: (-len(x[7]), x[2], x[0]))
        cached["key"] = key
        cached["entries"] = entries
        cached["characters"] = detail.get("characters") or {}
        return entries, cached["characters"]

# ---------- 角色声优类型索引（主角 / 配角 / 客串 / 其他），来自 detail_extra.career_va ----------
_CAST_ROLE_INDEX_CACHE = {"key": None, "by_pid": {}}
_CAST_ROLE_INDEX_LOCK = threading.Lock()
CAST_ROLE_LABELS = (("1", "主角"), ("2", "配角"), ("3", "客串"), ("0", "其他"))
CAST_ROLE_LABEL_TO_KEY = {"主角": "1", "配角": "2", "客串": "3", "其他": "0"}

def _norm_cast_role(rt):
    try:
        t = int(rt)
    except (TypeError, ValueError):
        t = 0
    return str(t) if t in (1, 2, 3) else "0"

def _load_cast_role_index():
    try:
        st = os.stat(DETAIL_EXTRA_FILE)
    except OSError:
        return {}
    key = (st.st_mtime, st.st_size)
    cached = _CAST_ROLE_INDEX_CACHE
    if cached["key"] == key:
        return cached["by_pid"]
    with _CAST_ROLE_INDEX_LOCK:
        if cached["key"] == key:
            return cached["by_pid"]
        by_pid = {}
        try:
            detail_extra = load_detail_extra_cached()
            career_va = detail_extra.get("career_va") or {}
            for pid, arr in career_va.items():
                if not isinstance(arr, (list, tuple)):
                    continue
                rec = {}
                for entry in arr:
                    if not isinstance(entry, (list, tuple)) or len(entry) < 2:
                        continue
                    sid = str(entry[0])
                    cid = str(entry[1]) if entry[1] is not None else ""
                    if not cid:
                        continue
                    rk = _norm_cast_role(entry[2] if len(entry) > 2 else None)
                    rec.setdefault(sid, {})[cid] = rk
                if rec:
                    by_pid[str(pid)] = rec
        except Exception:
            by_pid = {}
        cached["key"] = key
        cached["by_pid"] = by_pid
        return by_pid

# ---------- 人物详情页：数据概览 / 百分位 / 饼图 / 共事关系 ----------
PERSON_METRIC_KEYS = ("debut", "activity", "works", "good", "avg", "dispute")
# 人物页“统计”饼图只统计 meta_tags 中的类型/题材标签，排除地区、放送形态、原作来源、分级等非题材标签
PERSON_NON_GENRE_META_TAGS = {
    "日本", "中国", "欧美", "美国", "法国", "韩国", "香港", "台湾", "英国",
    "俄罗斯", "苏联", "捷克", "德国", "加拿大", "澳大利亚", "泰国", "印度",
    "TV", "OVA", "剧场版", "WEB", "短片", "短片集", "MV", "PV", "CM",
    "动态漫画", "R18",
    "原创", "漫画改", "小说改", "游戏改", "影视改", "动画改", "轻小说改",
    "绘本改", "音乐改", "同人",
}
_PERSON_BENCH_CACHE = {"key": None, "data": None}
_PERSON_BENCH_LOCK = threading.Lock()
_PERSON_CACHE_LOCK = threading.Lock()
_PERSON_DETAIL_CACHE = {"key": None, "items": {}}
_PERSON_COLLAB_CACHE = {"key": None, "items": {}}


def _person_cache_get(cache, pid, key):
    with _PERSON_CACHE_LOCK:
        if cache["key"] != key:
            cache["key"] = key
            cache["items"] = {}
            return None
        return cache["items"].get(pid)


def _person_cache_set(cache, pid, key, value, limit=160):
    with _PERSON_CACHE_LOCK:
        if cache["key"] != key:
            cache["key"] = key
            cache["items"] = {}
        items = cache["items"]
        items[pid] = value
        if len(items) > limit:
            try:
                items.pop(next(iter(items)))
            except (StopIteration, KeyError):
                pass


def _person_benchmark_key():
    parts = []
    for path in (DATA_FILE, DETAIL_MAIN_FILE, DETAIL_EXTRA_FILE, PERSON_BENCH_FILE):
        try:
            st = os.stat(path)
            parts.append((path, st.st_mtime_ns, st.st_size))
        except OSError:
            parts.append((path, None, None))
    return tuple(parts)


def _person_benchmark_meta(data=None):
    data = data if isinstance(data, dict) else load_local_data_cached()
    return {
        "bench_version": PERSON_BENCH_VERSION,
        "archive_date": str(data.get("archive_date") or ""),
        "data_abs_quarter": data.get("data_abs_quarter"),
        "detail_version": data.get("detail_version"),
        "rec_scores_version": data.get("rec_scores_version"),
    }


def _load_saved_person_benchmark():
    try:
        with open(PERSON_BENCH_FILE, "r", encoding="utf-8") as f:
            payload = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    if not isinstance(payload, dict):
        return None
    meta = _person_benchmark_meta()
    for k, v in meta.items():
        if payload.get(k) != v:
            return None
    if not isinstance(payload.get("groups"), dict):
        return None
    try:
        payload["long_running_sids"] = set(str(x) for x in (payload.get("long_running_sids") or []))
    except Exception:
        return None
    return payload


def _save_person_benchmark(bench):
    payload = dict(bench)
    payload["long_running_sids"] = sorted(str(x) for x in (bench.get("long_running_sids") or []))
    payload.update(_person_benchmark_meta())
    _save_json_compact(PERSON_BENCH_FILE, payload)


def _compute_person_benchmark():
    data = load_local_data_cached()
    extra = load_detail_extra_cached()
    detail_main = load_detail_main_cached()
    long_running_sids = {
        str(sid) for sid, anime in (detail_main.get("anime") or {}).items()
        if isinstance(anime, dict) and anime.get("is_long_running")
    }
    current_abs = data.get("data_abs_quarter")
    try:
        current_abs = int(current_abs)
    except (TypeError, ValueError):
        archive_date = str(data.get("archive_date") or "")
        current_abs = quarter_abs_from_datetime(archive_datetime_from_name(archive_date))

    score_map = {}
    for key_name in ("rank", "rating", "collect"):
        for group in data.get(key_name, []) or []:
            if not isinstance(group, (list, tuple)) or len(group) < 2:
                continue
            for a in group[1] or []:
                if not isinstance(a, dict):
                    continue
                sid = str(a.get("subject_id") or "")
                if not sid or sid in score_map:
                    continue
                sc = a.get("score_exact")
                if sc is None:
                    sc = a.get("score_num")
                try:
                    sc = float(sc)
                except (TypeError, ValueError):
                    sc = None
                score_map[sid] = sc if sc is not None and sc > 0 else None

    career_subjects = extra.get("career_subjects") or {}
    date_abs = {}
    date_year = {}
    for sid, meta in career_subjects.items():
        if not isinstance(meta, (list, tuple)) or len(meta) < 2:
            continue
        qinfo = subject_quarter_info(meta[1])
        if qinfo:
            sid_s = str(sid)
            date_abs[sid_s] = qinfo[2]
            date_year[sid_s] = qinfo[0]

    groups = {}
    for group_name, career_key in (("staff", "career_staff"), ("cast", "career_va")):
        career = extra.get(career_key) or {}
        rows = []
        for pid, arr in career.items():
            if not isinstance(arr, (list, tuple)) or not arr:
                continue
            sids = set()
            for entry in arr:
                if isinstance(entry, (list, tuple)) and entry:
                    sids.add(str(entry[0]))
            if not sids:
                continue
            rows.append(_person_metrics(sids, date_abs, score_map, current_abs, long_running_sids))
        works_sorted = sorted(m["works"] for m, _ in rows if m.get("works") is not None)
        lists = {k: [] for k in PERSON_METRIC_KEYS}
        for metrics, extra_info in rows:
            works_pct = _person_percentile_tier(works_sorted, metrics.get("works"), lower_better=False)
            rated = _person_rated_quality(metrics, works_pct)
            for k in PERSON_METRIC_KEYS:
                if k == "avg":
                    v = rated.get("avg")
                elif k == "dispute":
                    v = rated.get("dispute")
                else:
                    v = metrics.get(k)
                if v is not None:
                    lists[k].append(v)
        for k in lists:
            lists[k].sort()
        groups[group_name] = {"lists": lists, "persons": len(rows)}

    return {
        "current_abs": current_abs,
        "score_map": score_map,
        "date_abs": date_abs,
        "date_year": date_year,
        "long_running_sids": long_running_sids,
        "groups": groups,
    }


def rebuild_person_benchmark_file():
    """更新数据后重建 person_bench.json；清除文件缓存后按磁盘最新数据计算。"""
    with _FILE_CACHE_LOCK:
        _FILE_CACHE.clear()
    bench = _compute_person_benchmark()
    _save_person_benchmark(bench)
    with _PERSON_BENCH_LOCK:
        _PERSON_BENCH_CACHE["key"] = _person_benchmark_key()
        _PERSON_BENCH_CACHE["data"] = bench
    return bench


def _person_metrics(sids, date_abs, score_map, current_abs, long_running_sids=None):
    """按人物参与作品计算六项原始指标。
    超长连载作品只从“出道时间/活跃季度跨度”的日期样本中排除，仍计入作品数量与评分统计。"""
    works_count = len(sids)
    abs_list = []
    scores = []
    lr = long_running_sids or set()
    activity_works_count = 0
    for sid in sids:
        if sid not in lr:
            activity_works_count += 1
        absq = date_abs.get(sid)
        if absq is not None and sid not in lr:
            abs_list.append(absq)
        sc = score_map.get(sid)
        if sc is not None and sc > 0:
            scores.append(sc)
    earliest = min(abs_list) if abs_list else None
    latest = max(abs_list) if abs_list else None
    debut_quarters = max(0, current_abs - earliest) if earliest is not None else None
    # 活跃季度数 = 最新作品季度与最老作品季度之间跨越的季度数（包含首尾季度）
    active_quarters = (latest - earliest + 1) if (earliest is not None and latest is not None) else 0
    # 活跃度分子同样排除超长连载作品；作品数量本身仍保留全部作品
    activity = (activity_works_count / active_quarters) if active_quarters else None
    good_count = sum(1 for s in scores if s >= 7.0)
    avg = (sum(scores) / len(scores)) if scores else None
    dispute = None
    if scores and avg is not None:
        dispute = (sum((s - avg) ** 2 for s in scores) / len(scores)) ** 0.5
    metrics = {
        "debut": debut_quarters,
        "activity": activity,
        "works": works_count,
        "good": good_count,
        "avg": avg,
        "dispute": dispute,
    }
    extra = {
        "earliest_abs": earliest,
        "active_quarters": active_quarters,
        "good_count": good_count,
        "scored_count": len(scores),
    }
    return metrics, extra


def _build_person_benchmark(force_recompute=False):
    """为全部制作人员/角色声优分别建立六项指标分布（用于人物百分位）。
    优先读取更新数据时预计算好的 person_bench.json，缺失或版本不匹配时才现场计算并回写。"""
    key = _person_benchmark_key()
    cached = _PERSON_BENCH_CACHE
    if cached["key"] == key and cached["data"] is not None:
        return cached["data"]
    with _PERSON_BENCH_LOCK:
        if cached["key"] == key and cached["data"] is not None:
            return cached["data"]
        bench = None
        if not force_recompute:
            bench = _load_saved_person_benchmark()
        if bench is None:
            bench = _compute_person_benchmark()
            try:
                _save_person_benchmark(bench)
            except Exception:
                pass
        cached["key"] = _person_benchmark_key()
        cached["data"] = bench
        return bench


def _person_rated_quality(metrics, works_pct):
    """评级用（同时用于展示的单一百分位口径）：
    平均分 ×（1 − 作品数量百分位/200）；作品分差 + 作品数量百分位/100。"""
    out = {"avg": None, "dispute": None}
    if works_pct is None:
        return out
    if metrics.get("avg") is not None:
        factor = 1.0 - 0.5 * (float(works_pct) / 100.0)
        out["avg"] = float(metrics["avg"]) * factor
    if metrics.get("dispute") is not None:
        # 作品数量百分位按百分比数值换算为小数（前 1% -> 0.01）后相加
        out["dispute"] = float(metrics["dispute"]) + float(works_pct) / 100.0
    return out


def _person_percentile_tier(sorted_vals, value, lower_better=False):
    if value is None or not sorted_vals:
        return None
    n = len(sorted_vals)
    if lower_better:
        k = bisect.bisect_left(sorted_vals, value)
    else:
        k = n - bisect.bisect_right(sorted_vals, value)
    return min(100, max(1, (k * 100 + n - 1) // n))


def get_person_detail_data(person_id, mode=""):
    pid = str(person_id or "").strip()
    if not pid:
        return {"error": "人物 ID 为空"}
    bench = _build_person_benchmark()
    cache_key = _person_benchmark_key()
    cached_detail = _person_cache_get(_PERSON_DETAIL_CACHE, pid, cache_key)
    if cached_detail is not None:
        return cached_detail
    detail_main = load_detail_main_cached()
    detail_extra = load_detail_extra_cached()
    current_abs = bench["current_abs"]
    date_abs = bench["date_abs"]
    date_year = bench["date_year"]
    score_map = bench["score_map"]
    long_running_sids = bench.get("long_running_sids") or set()

    staff_entries = []
    for entry in (detail_extra.get("career_staff") or {}).get(pid, []) or []:
        if isinstance(entry, (list, tuple)) and len(entry) >= 2:
            staff_entries.append((str(entry[0]), str(entry[1]).strip()))
    va_entries = []
    for entry in (detail_extra.get("career_va") or {}).get(pid, []) or []:
        if isinstance(entry, (list, tuple)) and len(entry) >= 2:
            va_entries.append((str(entry[0]), str(entry[1]), entry[2] if len(entry) > 2 else None))
    staff_sids = {sid for sid, _ in staff_entries}
    va_sids = {sid for sid, _, _ in va_entries}
    all_sids = staff_sids | va_sids
    is_staff = bool(staff_sids)
    is_va = bool(va_sids)
    if not is_staff and not is_va:
        return {"error": "未找到该人物的履历数据"}
    kind = "both" if (is_staff and is_va) else ("staff" if is_staff else "cast")

    # 同时具备制作与声优履历的人物只按作品数量较多的一类展示和计算百分位
    if is_staff and is_va:
        bench_group = "staff" if len(staff_sids) >= len(va_sids) else "cast"
    elif is_staff:
        bench_group = "staff"
    else:
        bench_group = "cast"

    metrics, extra_info = _person_metrics(all_sids, date_abs, score_map, current_abs, long_running_sids)
    group_info = bench["groups"][bench_group]
    raw_works_pct = _person_percentile_tier(
        group_info["lists"].get("works") or [], metrics.get("works"), lower_better=False
    )
    # 平均分/作品分差使用作品数量百分位调整后的数值，再在调整后的同类型池中排百分位；
    # 概览展示的 metrics 仍保留原始值
    adjusted_quality = _person_rated_quality(metrics, raw_works_pct)
    percentiles = {}
    for k in PERSON_METRIC_KEYS:
        if k == "avg":
            pct_value = adjusted_quality.get("avg")
        elif k == "dispute":
            pct_value = adjusted_quality.get("dispute")
        else:
            pct_value = metrics.get(k)
        percentiles[k] = _person_percentile_tier(
            group_info["lists"].get(k) or [],
            pct_value,
            lower_better=(k == "dispute"),
        )
    earliest = extra_info["earliest_abs"]
    debut_label = ""
    if earliest is not None:
        # 出道年月取最早季度内作品的实际播出年月（如 1994年4月），不再显示 Q1/Q2
        earliest_dates = []
        for sid in all_sids:
            if sid in long_running_sids:
                continue
            if date_abs.get(sid) == earliest:
                meta = (detail_extra.get("career_subjects") or {}).get(sid)
                if isinstance(meta, (list, tuple)) and len(meta) >= 2 and meta[1]:
                    earliest_dates.append(str(meta[1]))
        if earliest_dates:
            first_date = min(earliest_dates)
            try:
                ymd = first_date.split("-")
                dy = int(ymd[0])
                dm = int(ymd[1]) if len(ymd) >= 2 else 1
                if dm <= 0:
                    dm = 1
                debut_label = f"{dy}年{dm}月"
            except (ValueError, TypeError, IndexError):
                debut_label = ""
        if not debut_label:
            debut_label = f"{earliest // 4}年{(earliest % 4) * 3 + 1}月"
    debut_q = metrics.get("debut")
    debut_years = (debut_q // 4) if debut_q is not None else None
    debut_rem_quarters = (debut_q % 4) if debut_q is not None else None

    # 按年份统计参与作品数量（补齐活跃区间内没有作品的年份；折线图同样排除超长连载作品）
    year_counts = Counter()
    for sid in all_sids:
        if sid in long_running_sids:
            continue
        y = date_year.get(sid)
        if y is not None:
            year_counts[int(y)] += 1
    yearly = []
    peak = None
    if year_counts:
        y_min, y_max = min(year_counts), max(year_counts)
        yearly = [{"year": y, "count": int(year_counts.get(y, 0))} for y in range(y_min, y_max + 1)]
        peak_item = max(yearly, key=lambda x: (x["count"], -x["year"]))
        peak = {"year": peak_item["year"], "count": peak_item["count"]}

    anime_map = detail_main.get("anime") or {}
    persons_map = detail_main.get("persons") or {}

    # 参与作品标签分布：只统计 meta_tags 中的类型/题材标签（地区/形态/原作来源等不计入）
    tag_counts = Counter()
    for sid in all_sids:
        anime = anime_map.get(sid)
        if not isinstance(anime, dict):
            continue
        names = []
        for x in (anime.get("meta_tags") or []):
            name = str(x).strip()
            if name and name not in PERSON_NON_GENRE_META_TAGS:
                names.append(name)
        for name in dict.fromkeys(names):
            tag_counts[name] += 1
    tags = [{"label": k, "count": int(v)} for k, v in sorted(tag_counts.items(), key=lambda kv: (-kv[1], kv[0]))]

    # 制作职位分布（制作人员）/ 配音角色类型分布（声优）
    pos_counts = Counter()
    for _, pos in staff_entries:
        if pos:
            pos_counts[pos] += 1
    positions = [{"label": k, "count": int(v)} for k, v in sorted(pos_counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    role_counts = Counter()
    for _, _, role_type in va_entries:
        try:
            rt = int(role_type)
        except (TypeError, ValueError):
            rt = 0
        label = {1: "主角", 2: "配角", 3: "客串"}.get(rt, "其他")
        role_counts[label] += 1
    role_order = ("主角", "配角", "客串", "其他")
    roles = [{"label": lbl, "count": int(role_counts[lbl])} for lbl in role_order if role_counts.get(lbl)]

    name = str(persons_map.get(pid) or "").strip()
    group_info = bench["groups"][bench_group]
    result = {
        "success": True,
        "pid": pid,
        "name": name,
        "kind": kind,
        "is_staff": is_staff,
        "is_va": is_va,
        "staff_works": len(staff_sids),
        "va_works": len(va_sids),
        "works_count": len(all_sids),
        "scored_count": extra_info["scored_count"],
        "good_count": extra_info["good_count"],
        "active_quarters": extra_info["active_quarters"],
        "current_abs": current_abs,
        "debut_label": debut_label,
        "debut_years": debut_years,
        "debut_quarters": debut_rem_quarters,
        "metrics": metrics,
        "adjusted_metrics": adjusted_quality,
        "percentiles": percentiles,
        "benchmark_group": bench_group,
        "benchmark_persons": group_info.get("persons", 0),
        "benchmark_size": len(group_info["lists"].get("works") or []),
        "yearly": yearly,
        "peak": peak,
        "tags": tags,
        "positions": positions,
        "roles": roles,
    }
    _person_cache_set(_PERSON_DETAIL_CACHE, pid, cache_key, result)
    return result


def get_person_collaborators_data(person_id):
    """按需计算人物共事关系（概览接口不再顺带计算，避免高作品数人物首次打开卡顿）。"""
    pid = str(person_id or "").strip()
    if not pid:
        return {"error": "人物 ID 为空"}
    cache_key = _person_benchmark_key()
    cached = _person_cache_get(_PERSON_COLLAB_CACHE, pid, cache_key)
    if cached is not None:
        return cached
    detail_main = load_detail_main_cached()
    detail_extra = load_detail_extra_cached()
    anime_map = detail_main.get("anime") or {}
    persons_map = detail_main.get("persons") or {}
    staff_sids = set()
    for entry in (detail_extra.get("career_staff") or {}).get(pid, []) or []:
        if isinstance(entry, (list, tuple)) and entry:
            staff_sids.add(str(entry[0]))
    va_sids = set()
    for entry in (detail_extra.get("career_va") or {}).get(pid, []) or []:
        if isinstance(entry, (list, tuple)) and len(entry) >= 2:
            va_sids.add(str(entry[0]))
    all_sids = staff_sids | va_sids
    if not all_sids:
        result = {"success": True, "pid": pid, "collaborators": [], "collaborators_staff": [], "collaborators_cast": [], "collaborators_total": 0, "collaborators_staff_total": 0, "collaborators_cast_total": 0}
        _person_cache_set(_PERSON_COLLAB_CACHE, pid, cache_key, result, limit=120)
        return result

    collab = {}
    for sid in all_sids:
        anime = anime_map.get(sid)
        if not isinstance(anime, dict):
            continue
        staff_pids = set()
        for s in anime.get("staff") or []:
            if isinstance(s, (list, tuple)) and s:
                q = str(s[0])
                if q and q != pid:
                    staff_pids.add(q)
        va_pids = set()
        for c in anime.get("characters") or []:
            if not isinstance(c, (list, tuple)) or len(c) < 2:
                continue
            vas = c[1] if isinstance(c[1], (list, tuple)) else [c[1]]
            for v in vas:
                if v is None:
                    continue
                q = str(v)
                if q and q != pid:
                    va_pids.add(q)
        for q in staff_pids:
            rec = collab.get(q)
            if rec is None:
                rec = collab[q] = [set(), set(), set()]
            rec[0].add(sid)
            rec[1].add(sid)
        for q in va_pids:
            rec = collab.get(q)
            if rec is None:
                rec = collab[q] = [set(), set(), set()]
            rec[0].add(sid)
            rec[2].add(sid)
    collaborators = []
    for q, rec in collab.items():
        name = str(persons_map.get(q) or "").strip()
        if not name or name in ("未知", "未知角色"):
            continue
        collaborators.append({
            "pid": q,
            "name": name,
            "all": len(rec[0]),
            "staff": len(rec[1]),
            "cast": len(rec[2]),
        })
    collaborators.sort(key=lambda x: (-x["all"], -x["staff"], -x["cast"], x["name"], x["pid"]))
    collab_total = len(collaborators)
    collab_limit = 100
    collaborators_all = collaborators[:collab_limit]
    staff_all = sorted(
        [x for x in collaborators if x["staff"] > 0],
        key=lambda x: (-x["staff"], -x["all"], -x["cast"], x["name"], x["pid"]),
    )
    cast_all = sorted(
        [x for x in collaborators if x["cast"] > 0],
        key=lambda x: (-x["cast"], -x["all"], -x["staff"], x["name"], x["pid"]),
    )
    result = {
        "success": True,
        "pid": pid,
        "collaborators": collaborators_all,
        "collaborators_staff": staff_all[:collab_limit],
        "collaborators_cast": cast_all[:collab_limit],
        "collaborators_total": collab_total,
        "collaborators_staff_total": len(staff_all),
        "collaborators_cast_total": len(cast_all),
    }
    _person_cache_set(_PERSON_COLLAB_CACHE, pid, cache_key, result, limit=120)
    return result


def _role_values(val):
    if val is None:
        return []
    if isinstance(val, (list, tuple, set)):
        return [str(x).strip() for x in val if str(x).strip()]
    s = str(val).strip()
    return [s] if s else []

def _staff_facets(staff_map):
    counts = {}
    for pos in (staff_map or {}).values():
        for p in _role_values(pos):
            counts[p] = counts.get(p, 0) + 1
    items = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return [{"key": p, "label": p, "count": c} for p, c in items]

def _cast_facets(pid, va_map, role_by_pid):
    va_map = va_map or {}
    rec = role_by_pid.get(pid, {})
    counts = {}
    for sid, val in va_map.items():
        seen = set()
        rec_sid = rec.get(sid, {})
        for cid in _role_values(val):
            rk = rec_sid.get(cid, "0")
            if rk not in seen:
                seen.add(rk)
                counts[rk] = counts.get(rk, 0) + 1
    return [{"key": k, "label": label, "count": counts[k]}
            for k, label in CAST_ROLE_LABELS if counts.get(k)]

def _facet_filtered_sids(entry, mode, facet_key, role_by_pid):
    if not facet_key:
        return None
    if mode == "staff":
        out = []
        for sid, pos in (entry[3] or {}).items():
            if facet_key in _role_values(pos):
                out.append(sid)
        return tuple(out)
    if mode == "cast":
        pid = entry[0]
        rec = role_by_pid.get(pid, {})
        out = []
        for sid, val in (entry[4] or {}).items():
            rec_sid = rec.get(sid, {})
            if any(rec_sid.get(cid, "0") == facet_key for cid in _role_values(val)):
                out.append(sid)
        return tuple(out)
    return None

def search_staff_va_entries(query, mode="both", limit=10, pid=None, facet=None):
    raw = str(query or "").strip()
    mode = str(mode or "both").lower()
    if mode not in ("staff", "cast", "both"):
        mode = "both"
    pid_filter = "" if pid is None else str(pid).strip()
    facet_raw = "" if facet is None else str(facet).strip()
    if mode == "staff" and facet_raw:
        facet_key = facet_raw
    elif mode == "cast" and facet_raw:
        facet_key = CAST_ROLE_LABEL_TO_KEY.get(facet_raw, _norm_cast_role(facet_raw))
    else:
        facet_key = ""
    empty = {"success": True, "query": raw, "mode": mode, "facet": facet_key, "subject_ids": [], "persons": [], "subject_roles": {}, "match_count": 0, "work_count": 0}
    if not raw and not pid_filter:
        return empty
    tokens = [t for t in raw.lower().split() if t] if raw else []
    q_compact = "".join(tokens)
    entries, char_names = _load_staff_va_index()
    role_by_pid = _load_cast_role_index() if mode in ("cast", "both") else {}
    matched = []
    for entry in entries:
        pid, name, name_l, staff_map, va_map, is_staff, is_va, all_sids = entry
        if pid_filter:
            if pid != pid_filter:
                continue
        else:
            if not all(tok in name_l for tok in tokens):
                continue
        if mode == "staff":
            if not is_staff or not staff_map:
                continue
            sids = tuple(staff_map.keys())
        elif mode == "cast":
            if not is_va or not va_map:
                continue
            sids = tuple(va_map.keys())
        else:
            if not all_sids:
                continue
            sids = all_sids
        if facet_key and mode in ("staff", "cast"):
            fsids = _facet_filtered_sids(entry, mode, facet_key, role_by_pid)
            if fsids is None:
                fsids = sids
            if not fsids:
                continue
            sids = fsids
        if pid_filter:
            tier = 0
        elif raw and (name_l == raw.lower() or name_l.replace(" ", "") == q_compact):
            tier = 0
        elif tokens and name_l.startswith(tokens[0]):
            tier = 1
        else:
            tier = 2
        matched.append((tier, -len(sids), len(name), name_l, pid, name, sids, is_staff, is_va, staff_map, va_map))
    if not matched:
        return empty
    matched.sort(key=lambda x: (x[0], x[1], x[2], x[3], x[4]))
    # 精确同名时只用精确匹配者筛选；否则合并所有名称包含关键词的人员作品
    exact = [m for m in matched if m[0] == 0]
    chosen = matched if pid_filter else (exact if exact else matched)
    union = set()
    for m in chosen:
        union.update(m[6])
    subject_roles = {}
    if mode in ("staff", "both"):
        for m in chosen:
            for sid, pos in m[9].items():
                vals = _role_values(pos)
                if facet_key:
                    if facet_key not in vals:
                        continue
                    vals = [facet_key]
                roles = subject_roles.get(sid)
                if roles is None:
                    roles = subject_roles[sid] = {}
                arr = roles.get("positions")
                if arr is None:
                    arr = roles["positions"] = []
                for val in vals:
                    if val and val not in arr:
                        arr.append(val)
    if mode in ("cast", "both"):
        for m in chosen:
            pid = m[4]
            rec = role_by_pid.get(pid, {}) if facet_key else {}
            for sid, cids in m[10].items():
                vals = _role_values(cids)
                if facet_key:
                    rec_sid = rec.get(sid, {})
                    vals = [cid for cid in vals if rec_sid.get(cid, "0") == facet_key]
                    if not vals:
                        continue
                roles = subject_roles.get(sid)
                if roles is None:
                    roles = subject_roles[sid] = {}
                arr = roles.get("characters")
                if arr is None:
                    arr = roles["characters"] = []
                for cid in vals:
                    if cid and not any(x[0] == cid for x in arr):
                        arr.append([cid, char_names.get(cid) or "未知角色"])
    for sid, roles in list(subject_roles.items()):
        if not roles.get("positions"):
            roles.pop("positions", None)
        if not roles.get("characters"):
            roles.pop("characters", None)
        if not roles:
            subject_roles.pop(sid, None)
    try:
        lim = max(1, min(int(limit or 10), 30))
    except (TypeError, ValueError):
        lim = 10
    person_hits = []
    for m in matched[:lim]:
        _, _, _, _, pid, name, sids, is_staff, is_va, staff_map, va_map = m
        if mode == "staff":
            facets = _staff_facets(staff_map)
        elif mode == "cast":
            facets = _cast_facets(pid, va_map, role_by_pid)
        else:
            facets = []
        person_hits.append({
            "pid": pid,
            "name": name,
            "count": len(sids),
            "staff": is_staff,
            "va": is_va,
            "sids": list(sids),
            "facets": facets,
        })
    return {"success": True, "query": raw, "mode": mode, "facet": facet_key, "subject_ids": sorted(union), "persons": person_hits, "subject_roles": subject_roles, "match_count": len(matched), "work_count": len(union)}

def load_user_watched():
    try:
        with open(USER_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return []

def save_user_watched(watched_list):
    atomic_save(USER_FILE, watched_list)

# ==================== 网络会话 ====================

_SHARED_SESSION = None

def get_session():
    session = requests.Session()
    retry_strategy = Retry(
        total=3,
        backoff_factor=1,
        status_forcelist=[429, 500, 502, 503, 504],
    )
    session.mount("https://", HTTPAdapter(max_retries=retry_strategy, pool_connections=10, pool_maxsize=10))
    session.headers.update({'User-Agent': USER_AGENT})
    return session

def get_shared_session():
    # 全局共享会话：复用连接池，避免每次请求重新握手(requests.Session 对并发 GET 是安全的)
    global _SHARED_SESSION
    if _SHARED_SESSION is None:
        _SHARED_SESSION = get_session()
    return _SHARED_SESSION

def safe_request(url, timeout=(5, 10), session=None, headers=None):
    if SHUTDOWN_EVENT.is_set():
        raise Exception("操作已取消")
    if session is None:
        session = get_shared_session()
    try:
        resp = session.get(url, timeout=timeout, headers=headers, proxies=active_proxies())
        if resp.status_code != 200 and resp.status_code != 206:
            raise Exception(f"HTTP {resp.status_code}")
        return resp
    except requests.RequestException as e:
        if SHUTDOWN_EVENT.is_set():
            raise Exception("操作已取消")
        raise Exception(f"请求失败: {str(e)}")

# ==================== 推荐分与段位（统一全量池，数据更新时计算并落地） ====================

REC_SCORES_VERSION = 16

def _is_special_anime(a):
    return bool(a.get('is_compilation') or a.get('is_short_mv') or a.get('is_cn')
                or a.get('is_western') or a.get('is_r18'))

# 数据完整：五维(总排名/评分/热度/评分数/标准差)均有有效值；
# 不完整作品与特殊项目同样不占名额(不计入作品总数)
def _is_complete_anime(a):
    return ((a.get('overall_rank') or 999999) != 999999
            and (a.get('score_num') or 0) > 0
            and (a.get('pop_count') or 0) > 0
            and (a.get('score_cnt') or 0) > 0
            and a.get('std') is not None)

# 单维档位贡献(0~100，除以 10 即该维 0~10 分)：档位 = floor(k*100/total)，
# k 为池内严格更优的常规作品数；k=0(榜首)得满分 100，k 达到 total(最差)得 0
def _percentile_score(k, total):
    return max(0, 100 - (100 * k) // total)

# 段位与推荐分共用同一"完整池"：三张榜单(综合/评分/热度)全部条目按 subject_id 去重后即池，
# 常规数 total_regular = 池中非特殊(非总集/短片/国产/欧美/里番)且数据完整(五维均有有效值)的作品数；
# 总排名维度取更小值为优；评分/人数维度取更大值为优，同值按总排名(overall_rank 更小者更优)
# 打破并列，与榜单显示排序口径一致(负值反转后统一升序二分统计)。
# 特殊项目与数据不完整作品均不占名额：不进入计数与分母，自身顺延取当前档位(段位、贡献同理)。
# 无效指标值(总排名 999999 未上榜 / 评分为 0)：段位不出字段；贡献按"全部常规更优"自然为 0。
# 标准差维度取更小值为优(低标准差=争议小)，推荐分维度取更大值为优；二者有效值放宽为 >= 0。
# 各维度同值一律按总排名(唯一)打破并列，与榜单显示排序口径一致。
# 每部作品落地：pct_rank/pct_score/pct_pop/pct_cnt/pct_std/pct_rec = 各维段位 ceil(k*100/total) 最小 1%、封顶 100%，
# 推荐度 = 6×(1−评分百分位) + 3×(1−热度百分位) + 1×(1−标准差百分位)，各百分位取该维段位(1~100，越小越优)；
#   评分/热度/标准差百分位即 pct_score/pct_pop/pct_std(基于常规池段位)，直接作为最终推荐分(不再做 min/max 重映射)；
#   缺任一所需段位(评分/热度/标准差)者不写推荐度；
# 三榜各自保存副本，逐条写齐后与榜单一并入库
def fill_rec_scores(data, archive_abs=None):
    if archive_abs is None:
        archive_abs = quarter_abs_from_datetime(datetime.now())
    current_abs = archive_abs
    subjects = {}
    for key in ('rank', 'rating', 'collect'):
        for group in data.get(key, []):
            group_abs = quarter_abs_from_group(group[0])
            # 未来两个季度的未播出作品不进入推荐分/百分位池(不占用分母、不影响现有作品段位)
            if group_abs is not None and group_abs > current_abs:
                continue
            for a in group[1]:
                subjects.setdefault(str(a['subject_id']), a)
    regulars = [a for a in subjects.values() if not _is_special_anime(a) and _is_complete_anime(a)]
    total_regular = len(regulars)
    if total_regular <= 0:
        return False
    # 复合键：总排名唯一，故总排名以外的各维度同值一律按总排名打破并列
    # (键为 (指标键, overall_rank)，升序 => 指标更优在前、同值排名更高者在前)
    rank_vals = sorted(a.get('overall_rank') for a in regulars)
    score_vals = sorted((-(a.get('score_num') or 0), a.get('overall_rank') or 999999) for a in regulars)
    pop_vals = sorted((-(a.get('pop_count') or 0), a.get('overall_rank') or 999999) for a in regulars)
    cnt_vals = sorted((-(a.get('score_cnt') or 0), a.get('overall_rank') or 999999) for a in regulars)
    std_vals = sorted((a.get('std') if a.get('std') is not None else float('inf'), a.get('overall_rank') or 999999) for a in regulars)

    def dimension(metric, values, composite, invalid, positive=True, value_map=None, negate=True):
        k_map = {}
        tier_map = {}
        for sid, a in subjects.items():
            v = value_map.get(sid) if value_map is not None else a.get(metric)
            valid = v is not None and v != invalid and (v > 0 if positive else v >= 0)
            if valid:
                if composite:
                    vv = -v if negate else v
                    k = bisect.bisect_left(values, (vv, a.get('overall_rank') or 999999))
                else:
                    k = bisect.bisect_left(values, v)
                tier_map[sid] = min(100, max(1, (k * 100 + total_regular - 1) // total_regular))
            else:
                k = total_regular
            k_map[sid] = k
        return k_map, tier_map

    rank_k, rank_t = dimension('overall_rank', rank_vals, False, 999999)
    score_k, score_t = dimension('score_num', score_vals, True, 0)
    pop_k, pop_t = dimension('pop_count', pop_vals, True, 0)
    cnt_k, cnt_t = dimension('score_cnt', cnt_vals, True, 0)
    std_k, std_t = dimension('std', std_vals, True, -1, positive=False, negate=False)

    # 推荐度 = 6×(1−评分百分位) + 3×(1−热度百分位) + 1×(1−标准差百分位)
    # 各百分位取该维段位(1~100，越小越优)；缺任一所需段位(评分/热度/标准差)者不计算(不写 rec_score)
    rec_map = {}
    for sid in subjects:
        t_score = score_t.get(sid)
        t_pop = pop_t.get(sid)
        t_std = std_t.get(sid)
        if t_score is None or t_pop is None or t_std is None:
            continue
        rec_map[sid] = round(6 * (1 - t_score / 100.0) + 3 * (1 - t_pop / 100.0) + (1 - t_std / 100.0), 2)
    # 推荐分档位：以已算好的推荐分为准(越大越前)，同值按总排名打破并列(有效值放宽为 >= 0)
    rec_vals = sorted((-(rec_map[sid]), a.get('overall_rank') or 999999)
                      for sid, a in subjects.items() if sid in rec_map and not _is_special_anime(a))
    rec_k, rec_t = dimension('rec_score', rec_vals, True, -1, positive=False, value_map=rec_map)
    for key in ('rank', 'rating', 'collect'):
        for group in data.get(key, []):
            for a in group[1]:
                sid = str(a['subject_id'])
                if sid in rec_map:
                    a['rec_score'] = rec_map[sid]
                if sid in rank_t:
                    a['pct_rank'] = rank_t[sid]
                if sid in score_t:
                    a['pct_score'] = score_t[sid]
                if sid in pop_t:
                    a['pct_pop'] = pop_t[sid]
                if sid in cnt_t:
                    a['pct_cnt'] = cnt_t[sid]
                if sid in std_t:
                    a['pct_std'] = std_t[sid]
                if sid in rec_t:
                    a['pct_rec'] = rec_t[sid]
    data['rec_scores_version'] = REC_SCORES_VERSION
    return True

# ==================== 归档更新 ====================

def update_local_data():
    task_pause_gate("update")
    state = read_state()
    # 清除上次失败残留的错误状态，避免本次更新期间前端轮询持续显示"更新失败"
    state.pop('error', None)
    state['progress'] = "开始更新 0%"
    write_state(state)

    try:
        state['progress'] = "获取版本信息 2%"
        write_state(state)
        # 版本检查快速失败：代理不可用时再尝试直连，避免浏览器代理与程序代理不一致
        # 导致更新在第一步直接失败。直连请求关闭 trust_env，防止重新读入失效环境变量。
        configured_proxy = active_proxies()
        proxy_options = [configured_proxy]
        if configured_proxy:
            proxy_options.append(None)
        request_errors = []
        resp = None
        for proxy in proxy_options:
            session = requests.Session()
            session.trust_env = False
            try:
                resp = session.get(
                    GITHUB_API_URL,
                    timeout=(5, 10),
                    headers={'User-Agent': USER_AGENT},
                    proxies=proxy
                )
                if resp.status_code == 200:
                    break
                detail = resp.text.strip().replace('\n', ' ')[:200]
                request_errors.append(f"HTTP {resp.status_code}" + (f": {detail}" if detail else ""))
            except requests.RequestException as exc:
                request_errors.append(str(exc))
            finally:
                session.close()
        if not resp or resp.status_code != 200:
            # API 403/429 时从 Release 页面读取下载链接，避免 API 限流阻断正常更新。
            assets = fetch_archive_assets()
            latest_asset = max(assets, key=lambda x: (x[0], x[1]))[2]
        else:
            release_data = resp.json()
            zip_assets = [asset for asset in release_data.get('assets', [])
                          if asset['name'].startswith('dump-') and asset['name'].endswith('.zip')]
            if not zip_assets:
                raise Exception("在 Github Release 中未解析到符合 dump-*.zip 格式的数据包。")
            zip_assets.sort(key=lambda x: x['name'], reverse=True)
            latest_asset = zip_assets[0]
        zip_url = latest_asset['browser_download_url']
        zip_filename = latest_asset['name']
        zip_path = os.path.join(ARCHIVE_DIR, zip_filename)

        local_data = load_local_data()
        archive_dt = archive_datetime_from_name(zip_filename)
        date_key = history_date_from_name(zip_filename) or archive_dt.strftime("%Y-%m-%d")
        archive_year = archive_dt.year
        archive_abs = quarter_abs_from_datetime(archive_dt)
        if (state.get('archive_version') == zip_filename and has_detail_data()
                and local_data.get('rec_scores_version') == REC_SCORES_VERSION
                and local_data.get('data_rule_version') == DATA_RULE_VERSION
                and local_data.get('detail_version') == DETAIL_SCHEMA_VERSION
                and local_data.get('data_abs_quarter') == archive_abs):
            update_history_snapshot(date_key, history_snapshot_from_local(local_data, archive_abs))
            state['archive_date'] = date_key.replace('-', '')
            state['history_progress'] = history_progress()
            state['progress'] = "已是最新版本 100%"
            write_state(state)
            try:
                if os.path.exists(ARCHIVE_DIR): shutil.rmtree(ARCHIVE_DIR)
            except OSError: pass
            return

        if not os.path.exists(ARCHIVE_DIR):
            os.makedirs(ARCHIVE_DIR)
        print(f"开始下载 {zip_filename} ...")
        download_archive_zip(zip_url, zip_path, latest_asset.get('size', 0))

        state['progress'] = "解压数据 60%"
        write_state(state)
        with zipfile.ZipFile(zip_path, 'r') as z:
            jsonlines = {}
            for name in z.namelist():
                base = name.rsplit('/', 1)[-1]
                if base.endswith('.jsonlines'):
                    jsonlines[base] = name
            subject_filename = next((n for k, n in jsonlines.items() if k == 'subject.jsonlines'), None)
            if not subject_filename:
                raise Exception("解压成功，但未找到 subject 数据文件。")
            detail_filenames = {}
            for key, aliases in {
                'person': ['person.jsonlines'],
                'character': ['character.jsonlines'],
                'subject_characters': ['subject-characters.jsonlines', 'subject_characters.jsonlines'],
                'subject_persons': ['subject-persons.jsonlines', 'subject_persons.jsonlines'],
                'person_characters': ['person-characters.jsonlines', 'person_characters.jsonlines'],
            }.items():
                detail_filenames[key] = next((n for k, n in jsonlines.items() if k in aliases), None)
            for f in [subject_filename] + [f for f in detail_filenames.values() if f]:
                z.extract(f, path=ARCHIVE_DIR)

        subject_path = os.path.join(ARCHIVE_DIR, subject_filename)

        state['progress'] = "处理榜单数据 65%"
        write_state(state)

        all_animes_brief = {}
        anime_data = defaultdict(list)
        bucket_data = defaultdict(list)
        detail_anime = {}
        # 季度划分一律以归档日期所在季度为准：过往>=100、当前>=10、未来无要求
        current_abs = archive_abs
        current_year = archive_year

        subject_size = os.path.getsize(subject_path)
        last_report = 0.0
        with open(subject_path, 'rb') as f:
            while True:
                task_pause_gate("update")
                line = f.readline()
                if not line:
                    break
                # 按文件读取进度实时上报(节流)。注意: for line in f 迭代期间禁止调用 tell(), 必须用 readline()
                if time.time() - last_report >= 0.2:
                    last_report = time.time()
                    ratio = f.tell() / subject_size if subject_size else 0
                    state['progress'] = f"处理榜单数据 {65 + int(ratio * 20)}%"
                    write_state(state)
                # 字节级预筛：仅动画条目(type=2)解码，漫画/音乐/游戏等行直接跳过
                if not RE_B_TYPE2.search(line):
                    continue
                try:
                    item = json.loads(line)
                    date_str = item.get('date')
                    if not date_str: continue
                    
                    title = item.get('name_cn') or item.get('name') or "未知标题"
                    score_num = item.get('score') or 0.0
                    
                    all_animes_brief[str(item['id'])] = {
                        "title": title,
                        "date": date_str
                    }
                    
                    qinfo = subject_quarter_info(date_str)
                    if not qinfo:
                        continue
                    year, item_quarter_start, item_abs = qinfo
                    if year > archive_year + 1: continue
                    # 允许收录到未来两个季度(当前季度之后两个)，更远的整季未公布数据丢弃
                    if item_abs > current_abs + 2: continue
                    score_details = item.get('score_details') or {}
                    score_cnt = sum(v for v in score_details.values() if isinstance(v, (int, float)))  # 评分人数(评分数)
                    # 按归档日期所在季度判断：过往>=100、当前>=10、未来无要求
                    min_score_count = collect_min_score_count(item_abs, current_abs)
                    if score_cnt < min_score_count: continue
                    # 精确评分与标准差：评分分布(1~10 分档)的加权平均/加权总体标准差；
                    # 归档 score 仅 1 位小数，精确平均分可给出两位小数；标准差保留两位小数
                    score_exact = None
                    std = None
                    if score_cnt > 0:
                        try:
                            mean = sum(int(k) * v for k, v in score_details.items()) / score_cnt
                            var = sum(v * (int(k) - mean) ** 2 for k, v in score_details.items()) / score_cnt
                            score_exact = round(mean, 2)
                            std = round(var ** 0.5, 2)
                        except (ValueError, TypeError):
                            score_exact = None
                            std = None
                    # 收藏人数(热度)：favorite 为各收藏状态计数对象时求总和，纯数字直读，异常回退评分人数
                    fav = item.get('favorite')
                    if isinstance(fav, dict) and fav:
                        collect_count = sum(v for v in fav.values() if isinstance(v, (int, float)))
                    elif isinstance(fav, (int, float)):
                        collect_count = int(fav)
                    else:
                        collect_count = score_cnt

                    tags_normalized = normalize_tags(item.get('tags'))
                    meta_tags_normalized = normalize_meta_tags(item.get('meta_tags'))
                    long_running_flag = is_long_running_anime(item.get('infobox'), date_str, archive_year)
                    anime_obj = {
                        "subject_id": item['id'],
                        "title": title,
                        "score_num": score_num,
                        "score_exact": score_exact,
                        "score_cnt": score_cnt,
                        "std": std,
                        "pop_count": collect_count,
                        "overall_rank": item.get('rank') or 999999,
                        "score_str": f"{score_num:.1f}" if score_num else "N/A",
                        "url": f"https://bgm.tv/subject/{item['id']}"
                    }
                    anime_obj.update(calc_anime_flags(tags_normalized))
                    detail_anime[str(item['id'])] = {
                        "title": title,
                        "date": date_str,
                        "rank": item.get('rank') or 999999,
                        "score_cnt": score_cnt,
                        "pop_count": collect_count,
                        "score": score_num,
                        "summary": item.get('summary') or '',
                        "meta_tags": meta_tags_normalized,
                        "tags": tags_normalized,
                        "is_long_running": long_running_flag,
                    }
                    # 2000 年及以后按季度归组；1970-1999 按"近细远粗"分段聚合(更早的不入榜)
                    if year >= 2000:
                        anime_data[(year, f"{item_quarter_start}月")].append(anime_obj)
                    elif year >= 1970:
                        # 分段：1970-1979 / 1980-1987 / 1988-1993 / 1994-1997 / 1998-1999
                        if year <= 1979: bidx = 0
                        elif year <= 1987: bidx = 1
                        elif year <= 1993: bidx = 2
                        elif year <= 1997: bidx = 3
                        else: bidx = 4
                        bucket_data[bidx].append(anime_obj)
                except Exception: continue

        final_data = { "rank": [], "rating": [], "collect": [], "broadcast": [], "plan": [] }
        # 记录归档日期所在绝对季度（不是运行当天）：前端未来分组与百分位池均以此为准
        final_data['data_abs_quarter'] = current_abs
        final_data['data_rule_version'] = DATA_RULE_VERSION
        final_data['detail_version'] = DETAIL_SCHEMA_VERSION
        final_data['archive_date'] = archive_dt.strftime('%Y-%m-%d')
        old_data = load_local_data()
        final_data["broadcast"] = old_data.get("broadcast", [])
        final_data["plan"] = old_data.get("plan", [])
        prev_map = {}
        current_date_key = archive_dt.strftime('%Y-%m-%d')
        history_snapshots = (load_history_data().get('snapshots') or {})
        previous_dates = sorted(str(d) for d in history_snapshots.keys() if str(d) < current_date_key)
        used_history_delta = False
        # 周变化优先取上一周历史快照（同一归档重算时也不会把上周变成自己）
        if previous_dates:
            prev_snapshot = history_snapshots.get(previous_dates[-1])
            if isinstance(prev_snapshot, dict) and prev_snapshot:
                for sid, val in prev_snapshot.items():
                    if not isinstance(val, dict):
                        continue
                    prev_map[str(sid)] = {
                        'score': val.get('score'),
                        'pop': val.get('collect'),
                    }
                used_history_delta = True
        if not used_history_delta:
            same_archive_rebuild = str(old_data.get('archive_date') or '') == current_date_key
            for key in ('rank', 'rating', 'collect'):
                for group in old_data.get(key, []) or []:
                    if not isinstance(group, (list, tuple)) or len(group) < 2:
                        continue
                    for old_item in group[1] or []:
                        sid = str(old_item.get('subject_id'))
                        if not sid or sid in prev_map:
                            continue
                        if same_archive_rebuild and old_item.get('prev_score') is not None:
                            prev_score = old_item.get('prev_score')
                        else:
                            prev_score = old_item.get('score_exact')
                            if prev_score is None:
                                prev_score = old_item.get('score_num')
                        if same_archive_rebuild and old_item.get('prev_pop') is not None:
                            prev_pop = old_item.get('prev_pop')
                        else:
                            prev_pop = old_item.get('pop_count')
                        prev_map[sid] = {
                            'score': prev_score,
                            'pop': prev_pop,
                        }

        def attach_delta(anime_item):
            prev = prev_map.get(str(anime_item.get('subject_id')))
            if not prev:
                return
            cur_score = anime_item.get('score_exact')
            if cur_score is None:
                cur_score = anime_item.get('score_num')
            prev_score = prev.get('score')
            if cur_score is not None and prev_score is not None:
                anime_item['prev_score'] = prev_score
                anime_item['score_delta'] = round(float(cur_score) - float(prev_score), 2)
            prev_pop = prev.get('pop')
            if prev_pop is not None:
                delta = int(anime_item.get('pop_count') or 0) - int(prev_pop)
                anime_item['prev_pop'] = int(prev_pop)
                anime_item['pop_delta'] = delta
                anime_item['pop_pct'] = round(delta / int(prev_pop) * 100, 1) if prev_pop else 0.0

        for group_key in anime_data:
            for anime_item in anime_data[group_key]:
                attach_delta(anime_item)
        for bucket_key in bucket_data:
            for anime_item in bucket_data[bucket_key]:
                attach_delta(anime_item)

        sorted_keys = sorted(anime_data.keys(), key=lambda x: (x[0], int(x[1].replace('月', ''))), reverse=True)

        for key in sorted_keys:
            year, quarter = key
            animes = anime_data[key]
            group_abs = year * 4 + (int(quarter.replace('月', '')) - 1) // 3
            # 未来两个季度：未播出作品尚无总排名/评分数，三榜统一按收藏数排序；不按前 60 截断
            is_future = group_abs > current_abs
            if is_future:
                rank_list = collect_list = rating_list = sorted(
                    animes, key=lambda x: (x['pop_count'], -x['overall_rank']), reverse=True)
            else:
                # 过往/当前季度已按归档日期所在季度在条目级过滤(过往>=100、当前>=10)，不再限制每榜前 60
                rank_list = sorted([a for a in animes if a['overall_rank'] < 999999],
                                   key=lambda x: x['overall_rank'])
                rating_list = sorted(animes,
                                     key=lambda x: (x['score_exact'] if x.get('score_exact') is not None else x['score_num'], -x['overall_rank']), reverse=True)
                collect_list = sorted(animes,
                                      key=lambda x: (x['pop_count'], -x['overall_rank']), reverse=True)
            if rank_list: final_data["rank"].append([[year, quarter], rank_list])
            if rating_list: final_data["rating"].append([[year, quarter], rating_list])
            if collect_list: final_data["collect"].append([[year, quarter], collect_list])

        # 2000 年以前按"近细远粗"分段(10/8/6/4/2 年)聚合成行，追加在三张榜单末尾：
        # 行键为 [起始年, "YYYY-YYYY"]，段内按三榜各自口径排序，不再限制前 60；前端从起始年<2000 识别为聚合行
        for bidx, start_year, end_year in (
                (4, 1998, 1999), (3, 1994, 1997), (2, 1988, 1993),
                (1, 1980, 1987), (0, 1970, 1979)):
            animes = bucket_data.get(bidx)
            if not animes:
                continue
            era_label = f"{start_year}-{end_year}"
            rank_list = sorted([a for a in animes if a['overall_rank'] < 999999], key=lambda x: x['overall_rank'])
            rating_list = sorted([a for a in animes if a['score_cnt'] >= 100],
                                 key=lambda x: (x['score_exact'] if x.get('score_exact') is not None else x['score_num'], -x['overall_rank']), reverse=True)
            collect_list = sorted(animes, key=lambda x: (x['pop_count'], -x['overall_rank']), reverse=True)
            if rank_list: final_data["rank"].append([[start_year, era_label], rank_list])
            if rating_list: final_data["rating"].append([[start_year, era_label], rating_list])
            if collect_list: final_data["collect"].append([[start_year, era_label], collect_list])

        # 推荐分/段位基于三榜去重的完整池计算并落地(含 2000 年前聚合行的作品)；季度基准为归档季度
        fill_rec_scores(final_data, archive_abs)

        table_ids = set()
        for key in ('rank', 'rating', 'collect'):
            for group in final_data[key]:
                for a in group[1]: table_ids.add(str(a['subject_id']))
                
        table_detail_anime = {sid: d for sid, d in detail_anime.items() if sid in table_ids}

        state['progress'] = "处理详情数据 87%"
        write_state(state)

        def scan_jsonlines(path, id_pattern, id_ints):
            # 字节级预筛：先按 id 正则整行匹配，命中候选集合(整数 id)才 json.loads；
            # 正则无法定位(格式异常)时兜底解码后按主键判断
            if not path:
                return
            with open(path, 'rb') as f:
                for line in f:
                    m = id_pattern.search(line)
                    try:
                        if m:
                            if int(m.group(1)) in id_ints:
                                yield json.loads(line)
                        else:
                            item = json.loads(line)
                            key = item.get('subject_id') if id_pattern is RE_B_SUBJECT_ID else item.get('id')
                            if key is not None and int(key) in id_ints:
                                yield item
                    except Exception:
                        continue

        table_ids_int = {int(s) for s in table_ids}
        sc_path = os.path.join(ARCHIVE_DIR, detail_filenames['subject_characters']) if detail_filenames['subject_characters'] else None
        sp_path = os.path.join(ARCHIVE_DIR, detail_filenames['subject_persons']) if detail_filenames['subject_persons'] else None
        pc_path = os.path.join(ARCHIVE_DIR, detail_filenames['person_characters']) if detail_filenames['person_characters'] else None

        # 阶段一：三个详情关联文件并行扫描(各自独立容器，结果后再合并)
        # subject-characters 扫描范围扩大到全部动画条目：除榜单作品的详情角色外，
        # 还为声优履历 career_va 提供 (作品, 角色) -> 角色类型(主角/配角/客串/其他)。
        all_anime_ids_int = {int(s) for s in all_animes_brief if str(s).isdigit()}

        def scan_subject_characters():
            raw = defaultdict(list)
            needed = set()
            role_map = {}
            for sc in scan_jsonlines(sc_path, RE_B_SUBJECT_ID, all_anime_ids_int):
                sid = str(sc.get('subject_id') or '')
                cid = str(sc.get('character_id') or '')
                if sid not in all_animes_brief or not cid:
                    continue
                try:
                    typ = int(sc.get('type'))
                except (TypeError, ValueError):
                    typ = 0
                role_map[(sid, cid)] = typ
                if sid in table_ids:
                    raw[sid].append((typ or 99, sc.get('order') or 9999, cid))
                    needed.add(cid)
            return raw, needed, role_map

        def scan_subject_persons():
            staff = defaultdict(list)
            needed = set()
            career = []
            for sp in scan_jsonlines(sp_path, RE_B_SUBJECT_ID, table_ids_int):
                sid = str(sp.get('subject_id') or '')
                pid = str(sp.get('person_id') or '')
                if not pid:
                    continue
                if sid in table_ids:
                    pos, pos_key = translate_position(sp.get('position') or '')
                    staff[sid].append([pid, pos, pos_key])
                    needed.add(pid)
                if sid in all_animes_brief:
                    career.append((pid, sid, sp.get('position') or ''))
            return staff, needed, career

        def scan_person_characters():
            va = defaultdict(list)
            needed = set()
            career = []
            for pc in scan_jsonlines(pc_path, RE_B_SUBJECT_ID, table_ids_int):
                sid = str(pc.get('subject_id') or '')
                pid = str(pc.get('person_id') or '')
                cid = str(pc.get('character_id') or '')
                if sid in table_ids:
                    if pid and cid and pid not in va[(sid, cid)]:
                        va[(sid, cid)].append(pid)
                        needed.add(pid)
                if pid and sid in all_animes_brief:
                    career.append((pid, sid, cid))
            return va, needed, career

        with ThreadPoolExecutor(max_workers=3) as ex:
            fut_sc = ex.submit(scan_subject_characters)
            fut_sp = ex.submit(scan_subject_persons)
            fut_pc = ex.submit(scan_person_characters)
            subject_characters_raw, sc_needed, role_type_map = fut_sc.result()
            subject_persons_table, sp_needed, career_staff_raw = fut_sp.result()
            character_va, pc_needed, career_va_raw = fut_pc.result()

        needed_person_ids = sp_needed | pc_needed
        needed_character_ids = sc_needed

        subject_characters_table = {}
        for sid, char_list in subject_characters_raw.items():
            char_list.sort(key=lambda x: (x[0], x[1]))
            ordered = []
            seen = set()
            for _, _, cid in char_list:
                if cid not in seen:
                    seen.add(cid)
                    ordered.append(cid)
            subject_characters_table[sid] = ordered

        for staff_list in subject_persons_table.values():
            staff_list.sort(key=lambda x: x[2])

        # 履历按需过滤（此时 needed_person_ids 已完整）。条目改为紧凑数组 [sid,pos]/[sid,cid]，
        # 标题/日期收敛到 career_subjects 单份映射(仅收录被引用到的作品)，大幅缩减文件体积
        career_subjects = {}
        person_career_staff = defaultdict(list)
        for pid, sid, raw_pos in career_staff_raw:
            if pid in needed_person_ids:
                pos, _ = translate_position(raw_pos)
                person_career_staff[pid].append([sid, pos])
                if sid not in career_subjects:
                    b = all_animes_brief[sid]
                    career_subjects[sid] = [b["title"], b["date"]]

        person_career_va = defaultdict(list)
        for pid, sid, cid in career_va_raw:
            if pid in needed_person_ids:
                # 角色类型原值入库：1 主角 / 2 配角 / 3 客串 / 4+ 其他类型（旁白等）；
                # 搜索细分时 1/2/3 各自成类，其余（含缺失值 0）统一归入「其他」。
                role_type = role_type_map.get((str(sid), str(cid)), 0)
                person_career_va[pid].append([sid, cid, role_type])
                needed_character_ids.add(cid)
                if sid not in career_subjects:
                    b = all_animes_brief[sid]
                    career_subjects[sid] = [b["title"], b["date"]]

        state['progress'] = "处理履历数据 90%"
        write_state(state)

        # 阶段二：人物/角色名称文件并行扫描(依赖上一阶段合并出的 needed 集合)
        p_path = os.path.join(ARCHIVE_DIR, detail_filenames['person']) if detail_filenames['person'] else None
        c_path = os.path.join(ARCHIVE_DIR, detail_filenames['character']) if detail_filenames['character'] else None

        def scan_person_names():
            names = {}
            person_ints = {int(x) for x in needed_person_ids}
            for p in scan_jsonlines(p_path, RE_B_ID, person_ints):
                pid = str(p.get('id') or '')
                if pid in needed_person_ids:
                    names[pid] = _preferred_display_name(p)
            return names

        def scan_character_names():
            names = {}
            char_ints = {int(x) for x in needed_character_ids}
            for c in scan_jsonlines(c_path, RE_B_ID, char_ints):
                cid = str(c.get('id') or '')
                if cid in needed_character_ids:
                    names[cid] = _preferred_display_name(c)
            return names

        with ThreadPoolExecutor(max_workers=2) as ex:
            fut_pn = ex.submit(scan_person_names)
            fut_cn = ex.submit(scan_character_names)
            person_names = fut_pn.result()
            character_names = fut_cn.result()

        for sid, d in table_detail_anime.items():
            d['staff'] = subject_persons_table.get(sid, [])
            d['characters'] = [[cid, character_va.get((sid, cid), [])] for cid in subject_characters_table.get(sid, [])]

        # 详情数据拆成两个文件：
        # detail_main = 作品主体(标签/简介/staff/characters) + 人物/角色名；detail_extra = 人物/声优履历
        detail_main = {
            'anime': table_detail_anime,
            'persons': person_names,
            'characters': character_names,
        }
        detail_extra = {
            'career_staff': person_career_staff,
            'career_va': person_career_va,
            'career_subjects': career_subjects,
        }

        anime_brief = {}
        for sid, d in table_detail_anime.items():
            anime_brief[sid] = {
                "title": d.get('title'),
                "date": d.get('date'),
                "rank": d.get('rank'),
                "score": d.get('score'),
                "pop_count": d.get('pop_count'),
                "meta_tags": d.get('meta_tags', []),
                "tags": d.get('tags', [])
            }
        final_data['anime_brief'] = anime_brief

        state['progress'] = "保存数据 92%"
        write_state(state)
        # 顺序写：core → careers → 主文件；任一中断下次更新可整体重建
        save_detail_main(detail_main)
        state['progress'] = "保存数据 94%"
        write_state(state)
        save_detail_extra(detail_extra)
        state['progress'] = "保存数据 96%"
        write_state(state)
        save_local_data({k: v for k, v in final_data.items() if k != 'detail'})
        state['progress'] = "预计算人物基准 99%"
        write_state(state)
        try:
            rebuild_person_benchmark_file()
        except Exception as e:
            print(f"人物百分位基准预计算失败: {e}")

        state['archive_version'] = zip_filename
        date_key = history_date_from_name(zip_filename) or datetime.now().strftime("%Y-%m-%d")
        update_history_snapshot(date_key, history_snapshot_from_local(final_data, archive_abs))
        state['archive_date'] = date_key.replace('-', '')
        state['history_progress'] = history_progress()

        try:
            if os.path.exists(ARCHIVE_DIR):
                shutil.rmtree(ARCHIVE_DIR)
        except Exception as e:
            print(f"清理临时文件失败: {e}")

        state['progress'] = "完成 100%"
        write_state(state)
        return

    except Exception as e:
        error_msg = str(e)
        state['error'] = error_msg
        state['progress'] = "错误"
        write_state(state)
        raise

def _history_snapshot_from_archive(zip_path, catalog_ids, archive_abs):
    """Parse subject.jsonlines inside an archive dump and keep the current catalog
    works (sparse snapshot). Inclusion and score validity follow the rule relative
    to this archive's own week: past>=100, current>=10, future unrestricted."""
    catalog_ints = {int(s) for s in catalog_ids if str(s).isdigit()}
    snapshot = {}
    with zipfile.ZipFile(zip_path, "r") as archive:
        subject_name = next((n for n in archive.namelist()
                             if n.rsplit('/', 1)[-1] == "subject.jsonlines"), None)
        if not subject_name:
            raise Exception(f"{os.path.basename(zip_path)} 中未找到 subject 数据")
        with archive.open(subject_name, "r") as src:
            for line in src:
                task_pause_gate("history")
                if not RE_B_TYPE2.search(line):
                    continue
                if catalog_ints:
                    m = RE_B_ID.search(line)
                    if m:
                        try:
                            if int(m.group(1)) not in catalog_ints:
                                continue
                        except ValueError:
                            pass
                try:
                    item = json.loads(line)
                    sid = str(item.get("id") or "")
                    if not sid or sid not in catalog_ids:
                        continue
                    qinfo = subject_quarter_info(item.get("date"))
                    if not qinfo:
                        continue
                    _, _, item_abs = qinfo
                    if item_abs > archive_abs + 2:
                        continue
                    score = item.get("score") or 0
                    details = item.get("score_details") or {}
                    count = sum(v for v in details.values() if isinstance(v, (int, float)))
                    min_count = collect_min_score_count(item_abs, archive_abs)
                    if count < min_count:
                        continue
                    if count:
                        score = round(sum(float(k) * v for k, v in details.items()) / count, 2)
                    favorite = item.get("favorite")
                    if isinstance(favorite, dict):
                        favorite = sum(v for v in favorite.values() if isinstance(v, (int, float)))
                    valid_score = bool(score) and history_score_valid(item_abs, archive_abs, count)
                    snapshot[sid] = {
                        "score": round(float(score), 2) if valid_score else None,
                        "score_count": int(count),
                        "collect": int(favorite or 0)
                    }
                except Exception:
                    continue
    return snapshot

def build_history_data():
    """Rebuild history as sparse snapshots for the latest 13 weekly archives.

    * The 13 dates always come strictly from the newest 13 bangumi/Archive dumps.
    * Every snapshot only stores the current catalog works (same sparse universe
      as the snapshot written by a data update), never the full ~30k archive list.
    * Existing target-date snapshots (legacy full archive snapshots or local
      update snapshots of the same archive) are converted in place; only truly
      missing weeks are downloaded.
    """
    state = read_state()
    history = load_history_data()
    raw_snapshots = history.get("snapshots") or {}
    raw_meta = history.get("meta") or {}
    assets = fetch_archive_assets()

    assets.sort(key=lambda x: x[0], reverse=True)
    assets = assets[:HISTORY_KEEP]
    if not assets:
        raise Exception("未找到可用的历史归档")
    catalog_ids = history_catalog_ids()
    if not catalog_ids:
        raise Exception("当前本地榜单数据为空，无法构建历史快照")
    target_dates = [d for d, _, _ in assets]

    # Drop snapshots outside the newest 13 archive dates; only reuse snapshots
    # built with the current rule version (old sparse-v2 snapshots are stale).
    snapshots = {}
    meta = {}
    for date_key, filename, asset in assets:
        existing = raw_snapshots.get(date_key)
        existing_meta = raw_meta.get(date_key) or {}
        if (isinstance(existing, dict) and existing
                and existing_meta.get("format") == "sparse-v3"
                and existing_meta.get("rule_version") == HISTORY_RULE_VERSION):
            snapshots[date_key] = _sparse_history_snapshot(existing, catalog_ids)
            meta[date_key] = {"source": "archive", "format": "sparse-v3", "rule_version": HISTORY_RULE_VERSION, "archive": filename}
    history["snapshots"] = snapshots
    history["meta"] = meta
    history["archive_dates"] = target_dates
    history["version"] = 2
    save_history_data(history)

    state["archive_date"] = assets[0][0].replace("-", "")
    state["history_progress"] = history_progress_from_count(len(snapshots))
    write_state(state)

    for index, (date_key, filename, asset) in enumerate(assets):
        task_pause_gate("history")
        if date_key in snapshots:
            set_task_progress("history", f"历史数据 {history_progress_from_count(len(snapshots))}%")
            continue
        os.makedirs(ARCHIVE_DIR, exist_ok=True)
        zip_path = os.path.join(ARCHIVE_DIR, filename)
        try:
            state = read_state()
            state["history_progress"] = history_progress_from_count(len(snapshots))
            state["progress"] = f"构建历史 {history_progress_from_count(len(snapshots))}%"
            write_state(state)
            download_archive_zip(asset["browser_download_url"], zip_path, asset.get("size", 0))
            archive_abs = quarter_abs_from_datetime(archive_datetime_from_name(filename))
            snapshots[date_key] = _history_snapshot_from_archive(zip_path, catalog_ids, archive_abs)
            meta[date_key] = {"source": "archive", "format": "sparse-v3", "rule_version": HISTORY_RULE_VERSION, "archive": filename}
            history["snapshots"] = snapshots
            history["meta"] = meta
            history["archive_dates"] = target_dates
            history["version"] = 2
            save_history_data(history)
            state = read_state()
            state["history_progress"] = history_progress_from_count(len(snapshots))
            write_state(state)
        finally:
            for path in (zip_path, zip_path + ".part"):
                try:
                    if os.path.exists(path):
                        os.remove(path)
                except OSError:
                    pass
            try:
                if os.path.exists(ARCHIVE_DIR):
                    shutil.rmtree(ARCHIVE_DIR)
            except OSError:
                pass
        set_task_progress("history", f"历史数据 {history_progress_from_count(len(snapshots))}%")

    # Final strict pass: exactly the newest 13 archive dates, sparse only.
    final_snapshots = {d: _sparse_history_snapshot(snapshots.get(d), catalog_ids) for d in target_dates}
    final_meta = {d: meta.get(d, {"source": "archive", "format": "sparse-v3", "rule_version": HISTORY_RULE_VERSION}) for d in target_dates}
    history["snapshots"] = final_snapshots
    history["meta"] = final_meta
    history["archive_dates"] = target_dates
    history["version"] = 2
    save_history_data(history)
    snapshots = final_snapshots
    state = read_state()
    state["history_progress"] = history_progress_from_count(len(snapshots))
    state["progress"] = "历史构建完成 100%"
    write_state(state)
    return {"count": len(snapshots), "progress": history_progress_from_count(len(snapshots))}

def fetch_archive_assets():
    """Read release assets from the API, falling back to GitHub's HTML page on 403/rate limits."""
    proxy = active_proxies()
    session = requests.Session()
    session.trust_env = False
    try:
        resp = session.get(GITHUB_API_URL, timeout=(5, 20), headers={"User-Agent": USER_AGENT}, proxies=proxy)
        if resp.status_code == 200:
            assets = []
            for asset in resp.json().get("assets", []):
                name = asset.get("name", "")
                if name.startswith("dump-") and name.endswith(".zip"):
                    date_key = history_date_from_name(name)
                    if date_key:
                        assets.append((date_key, name, asset))
            if assets:
                return assets

        # The unauthenticated GitHub API is frequently rate-limited. The release
        # page exposes the same download links without consuming the API quota.
        page_url = "https://github.com/bangumi/Archive/releases/expanded_assets/archive"
        page = session.get(page_url, timeout=(5, 20), headers={"User-Agent": USER_AGENT}, proxies=proxy)
        if page.status_code != 200:
            raise Exception(f"获取历史归档列表失败 (API HTTP {resp.status_code}, 页面 HTTP {page.status_code})")
        links = re.findall(r'/bangumi/Archive/releases/download/archive/(dump-[^"<>]+?\.zip)', page.text)
        assets = []
        seen = set()
        for name in links:
            name = urllib.parse.unquote(name)
            if name in seen:
                continue
            seen.add(name)
            date_key = history_date_from_name(name)
            if date_key:
                assets.append((date_key, name, {
                    "name": name,
                    "browser_download_url": "https://github.com/bangumi/Archive/releases/download/archive/" + urllib.parse.quote(name),
                    "size": 0
                }))
        if not assets:
            raise Exception(f"获取历史归档列表失败 (HTTP {resp.status_code})，Release 页面未找到 ZIP 归档")
        return assets
    finally:
        session.close()

# ==================== 爬虫 ====================

# Yuc 排期表按天缓存：手动搜索时不再重复爬取
_YUC_CACHE = {"date": None, "data": None}

def fetch_yuc_times():
    today = datetime.now().strftime("%Y-%m-%d")
    if _YUC_CACHE.get("date") == today:
        return _YUC_CACHE["data"]
    yuc_dict = {}
    try:
        now = datetime.now()
        y = now.year
        m = (now.month - 1) // 3 * 3 + 1
        resp = None
        for _ in range(4):
            url = f"https://yuc.wiki/{y}{m:02d}/"
            try:
                resp = safe_request(url, timeout=(5, 10))
                break
            except Exception:
                resp = None
            m -= 3
            if m <= 0:
                m += 12
                y -= 1
        if resp is None:
            return {}

        soup = BeautifulSoup(resp.text, "html.parser")
        for title in soup.select(".date_title_, .title_zh, .title_en"):
            name = title.get_text(" ", strip=True)
            if not name:
                continue
            parent = title.find_parent(lambda tag: RE_TIME.search(tag.get_text(" ", strip=True)))
            if parent:
                match = RE_TIME.search(parent.get_text(" ", strip=True))
                if match:
                    yuc_dict[name] = match.group(1)
    except Exception as e:
        print("Yuc获取异常:", e)

    cleaned = {}
    for k, v in yuc_dict.items():
        clean_k = RE_CLEAN_TEXT.sub('', k).lower()
        if clean_k:
            cleaned[clean_k] = v
    # 抓取成功才写入缓存，失败时下次仍会重试
    _YUC_CACHE["date"] = today
    _YUC_CACHE["data"] = cleaned
    return cleaned

def match_yuc_time(name_cn, yuc_cleaned):
    matched_time = "23:59"
    display_time = "未知"
    if not yuc_cleaned:
        return matched_time, display_time
    clean_bgm = RE_CLEAN_TEXT.sub('', name_cn).lower()
    if clean_bgm in yuc_cleaned:
        matched_time = yuc_cleaned[clean_bgm]
        display_time = matched_time
    else:
        for y_name, y_time in yuc_cleaned.items():
            if y_name and clean_bgm and (y_name in clean_bgm or clean_bgm in y_name):
                matched_time = y_time
                display_time = matched_time
                break
        else:
            matches = difflib.get_close_matches(clean_bgm, yuc_cleaned.keys(), n=1, cutoff=0.6)
            if matches:
                matched_time = yuc_cleaned[matches[0]]
                display_time = matched_time
    return matched_time, display_time

def fetch_episode_progress(subject_id):
    try:
        today_str = datetime.now().strftime("%Y-%m-%d")
        ep_url = f"https://api.bgm.tv/v0/episodes?subject_id={subject_id}&type=0&limit={EPISODE_LIMIT}"
        ep_resp = safe_request(ep_url, timeout=(5, 10))
        eps_data = ep_resp.json().get('data', [])
        if not eps_data:
            return None, None
        total_eps = min(len(eps_data), EPISODE_LIMIT)
        aired_eps = sum(1 for ep in eps_data if ep.get('airdate') and ep.get('airdate') <= today_str)
        return total_eps, min(aired_eps, EPISODE_LIMIT)
    except Exception:
        return None, None

def fetch_broadcast_data():
    yuc_cleaned = fetch_yuc_times()

    cal_url = "https://api.bgm.tv/calendar"
    resp = safe_request(cal_url, timeout=(5, 10))
    cal_data = resp.json()
    bgm_calendar = []
    for day_data in cal_data:
        wd = day_data['weekday']['id']
        for item in day_data.get('items', []):
            item['weekday'] = wd
            bgm_calendar.append(item)

    def fetch_progress(anime):
        if SHUTDOWN_EVENT.is_set():
            return None
        subject_id = anime['id']
        name_cn = anime.get('name_cn') or anime.get('name')
        air_date = anime.get('air_date', '未知')
        if "配音" in name_cn or "中配" in name_cn:
            return None

        matched_time, display_time = match_yuc_time(name_cn, yuc_cleaned)

        total_eps, aired_eps = fetch_episode_progress(subject_id)
        if not total_eps:
            return None
        return {
            'title': name_cn,
            'id': subject_id,
            'total': total_eps,
            'aired': aired_eps,
            'air_date': air_date,
            'update_time': display_time,
            'sort_time': matched_time,
            'weekday': anime['weekday']
        }

    st = read_state()
    st['broadcast_progress'] = "正在更新 5%"
    write_state(st)

    executor = ThreadPoolExecutor(max_workers=4)
    futures = [executor.submit(fetch_progress, anime) for anime in bgm_calendar]
    total_futures = len(futures)
    done_count = 0
    last_report = 0.0
    results = []
    try:
        for future in as_completed(futures):
            if SHUTDOWN_EVENT.is_set():
                break
            done_count += 1
            try:
                result = future.result()
                if result and result['total'] > 0:
                    results.append(result)
            except Exception:
                continue
            # 进度上报节流(0.2s)，避免频繁写盘拖慢更新
            if total_futures > 0 and time.time() - last_report >= 0.2:
                last_report = time.time()
                pct = int(done_count / total_futures * 100)
                st = read_state()
                st['broadcast_progress'] = f"正在更新 {pct}%"
                write_state(st)
    finally:
        executor.shutdown(wait=False, cancel_futures=True)

    try:
        st = read_state()
        st.pop('broadcast_progress', None)
        write_state(st)
    except Exception:
        pass
    return results

def search_anime_and_build(keyword):
    search_url = f"https://api.bgm.tv/search/subject/{urllib.parse.quote(keyword)}?type=2&responseGroup=small"
    res = safe_request(search_url, timeout=(5, 10))
    data = res.json()
    items = data.get('list') or []
    if not items:
        raise Exception("未搜索到相关的番剧")

    # 优先添加最匹配的搜索结果：名称完全一致 > 包含关系 > 文本相似度，相同时取列表靠前的
    clean_kw = RE_CLEAN_TEXT.sub('', keyword).lower()
    best_item = None
    best_key = (-1.0, -1)
    for idx, item in enumerate(items):
        cand_name = item.get('name_cn') or item.get('name') or ''
        base = RE_CLEAN_TEXT.sub('', cand_name).lower()
        if not base:
            continue
        if not clean_kw:
            sim = 0.0
        elif base == clean_kw:
            sim = 2.0
        elif clean_kw in base or base in clean_kw:
            sim = 1.5
        else:
            sim = difflib.SequenceMatcher(None, clean_kw, base).ratio()
        key = (sim, -idx)
        if key > best_key:
            best_key = key
            best_item = item
    if best_item is None:
        best_item = items[0]

    first_item = best_item
    subject_id = first_item['id']
    name_cn = first_item.get('name_cn') or first_item.get('name')

    sub_url = f"https://api.bgm.tv/v0/subjects/{subject_id}"
    sub_res = safe_request(sub_url, timeout=(5, 10))
    bgm_weekday = None
    bgm_time = "未知"
    air_date = "未知"
    sub_data = sub_res.json()
    air_date = sub_data.get('date') or "未知"
    for info in sub_data.get('infobox', []):
        key = info.get('key', '')
        val_str = str(info.get('value', ''))
        if key == "放送星期":
            match = RE_WEEKDAY.search(val_str)
            if match:
                bgm_weekday = WEEKDAY_MAP.get(match.group(1))
        elif key in ["放送开始", "放送时间"]:
            time_match = RE_TIME.search(val_str)
            if time_match:
                bgm_time = time_match.group(1)

    if not bgm_weekday and air_date != '未知':
        try:
            dt = datetime.strptime(air_date, "%Y-%m-%d")
            bgm_weekday = dt.isoweekday()
        except Exception:
            pass
    if not bgm_weekday:
        bgm_weekday = datetime.now().isoweekday()

    yuc_cleaned = fetch_yuc_times()
    matched_time, display_time = match_yuc_time(name_cn, yuc_cleaned)
    sort_time = matched_time if matched_time != "23:59" else (bgm_time if ":" in bgm_time else "23:59")

    total_eps = 1
    aired_eps = 0
    fetched_total, fetched_aired = fetch_episode_progress(subject_id)
    if fetched_total:
        total_eps = fetched_total
        aired_eps = fetched_aired

    return {
        'title': name_cn,
        'id': f"manual_{subject_id}",
        'total': total_eps,
        'aired': aired_eps,
        'air_date': air_date,
        'update_time': display_time,
        'sort_time': sort_time,
        'weekday': bgm_weekday,
        'is_manual': True
    }

# ==================== Bangumi 账号登录与同步 ====================

_BGM_COLLECTION_LOCK = threading.Lock()


def load_bgm_auth():
    try:
        with open(BGM_AUTH_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_bgm_auth(auth):
    atomic_save(BGM_AUTH_FILE, auth)


def clear_bgm_auth():
    try:
        if os.path.exists(BGM_AUTH_FILE):
            os.remove(BGM_AUTH_FILE)
    except OSError:
        pass


def public_bgm_auth(auth=None):
    auth = auth if auth is not None else load_bgm_auth()
    token = str(auth.get("token") or "").strip()
    if not token:
        return {"logged_in": False}
    username = str(auth.get("username") or "").strip()
    return {
        "logged_in": True,
        "user": {
            "id": auth.get("user_id") or "",
            "username": username,
            "nickname": str(auth.get("nickname") or username),
            "avatar": str(auth.get("avatar") or ""),
        },
    }


def _bgm_headers(token=None):
    headers = {
        "User-Agent": BGM_USER_AGENT,
        "Accept": "application/json",
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    return headers


def _bgm_error_message(resp):
    try:
        data = resp.json()
        if isinstance(data, dict):
            for key in ("message", "description", "title", "error"):
                value = data.get(key)
                if value:
                    return str(value)
            return json.dumps(data, ensure_ascii=False)[:300]
    except Exception:
        pass
    return (resp.text or "").strip()[:300] or f"HTTP {resp.status_code}"


def _extract_bgm_avatar(me):
    if not isinstance(me, dict):
        return ""
    avatar = me.get("avatar")
    urls = []
    if isinstance(avatar, str):
        urls.append(avatar)
    elif isinstance(avatar, dict):
        for key in ("large", "medium", "small"):
            value = avatar.get(key)
            if isinstance(value, str):
                urls.append(value)
            elif isinstance(value, dict):
                urls.append(value.get("url") or "")
    for key in ("avatar_large", "avatar_medium", "avatar_small", "avatar"):
        value = me.get(key)
        if isinstance(value, str):
            urls.append(value)
    for url in urls:
        url = str(url or "").strip()
        if not url:
            continue
        if url.startswith("//"):
            return "https:" + url
        return url
    return ""


def _save_bangumi_plan(plan_list):
    try:
        data = load_local_data()
        data["plan"] = plan_list
        save_local_data(data)
    except Exception:
        pass


def sync_bangumi_account(token, username, task_name=None):
    token = str(token or "").strip()
    username = str(username or "").strip()
    if not token:
        raise Exception("请先登录 Bangumi 账号")
    if not username:
        raise Exception("Bangumi 账号信息不完整，请重新登录")
    encoded_name = urllib.parse.quote(username, safe="")
    watched_set = set()
    plan_map = {}
    offset = 0
    limit = 50
    session = get_session()
    headers = _bgm_headers(token)
    proxies = active_proxies()
    while True:
        if task_name:
            task_pause_gate(task_name)
        url = (
            f"{BGM_API_BASE}/v0/users/{encoded_name}/collections"
            f"?subject_type=2&limit={limit}&offset={offset}"
        )
        try:
            resp = session.get(url, headers=headers, timeout=(8, 20), proxies=proxies)
        except requests.RequestException as e:
            raise Exception(f"连接 Bangumi 失败：{str(e)}")
        if resp.status_code == 401:
            raise Exception("Bangumi 登录已失效，请重新登录")
        if resp.status_code == 404:
            raise Exception("Bangumi 用户不存在或无法访问该用户的收藏")
        if resp.status_code != 200:
            err_msg = _bgm_error_message(resp)
            if "offset should be less than or equal to" in err_msg:
                break
            raise Exception(f"Bangumi API 返回错误 (HTTP {resp.status_code})：{err_msg}")
        data = resp.json()
        items = data.get("data") or []
        if not items:
            break
        for item in items:
            try:
                collection_type = int(item.get("type") or 0)
            except (TypeError, ValueError):
                collection_type = 0
            subject_id = item.get("subject_id")
            if not subject_id and isinstance(item.get("subject"), dict):
                subject_id = item["subject"].get("id")
            if not subject_id:
                continue
            sid = str(subject_id)
            if collection_type == 2:
                watched_set.add(sid)
            elif collection_type == 3:
                plan_map[sid] = 0
            elif collection_type == 1:
                plan_map[sid] = 1
            elif collection_type == 4:
                plan_map[sid] = 2
        total = int(data.get("total") or 0)
        if total:
            pct = int(min(offset + limit, total) / total * 100)
            try:
                st = read_state()
                st["sync_progress"] = f"正在同步 {pct}%"
                write_state(st)
            except Exception:
                pass
        if len(items) < limit or (total and offset + limit >= total):
            break
        offset += limit
        time.sleep(0.2)
    watched_list = sorted(watched_set)
    plan_list = [
        {"sid": sid, "section": section}
        for sid, section in sorted(
            plan_map.items(),
            key=lambda kv: (kv[1], int(kv[0]) if kv[0].isdigit() else 999999999, kv[0]),
        )
    ]
    save_user_watched(watched_list)
    _save_bangumi_plan(plan_list)
    try:
        st = read_state()
        st.pop("sync_progress", None)
        write_state(st)
    except Exception:
        pass
    return {"watched": watched_list, "plan": plan_list}


def bangumi_login_token(token):
    token = str(token or "").strip()
    if not token:
        raise Exception("请输入 Bangumi Access Token")
    session = get_session()
    try:
        resp = session.get(
            BGM_API_BASE + "/v0/me",
            headers=_bgm_headers(token),
            timeout=(8, 20),
            proxies=active_proxies(),
        )
    except requests.RequestException as e:
        raise Exception(f"连接 Bangumi 失败：{str(e)}")
    if resp.status_code == 401:
        raise Exception("Access Token 无效或已过期")
    if resp.status_code != 200:
        raise Exception(f"Bangumi 登录失败 (HTTP {resp.status_code})：{_bgm_error_message(resp)}")
    try:
        me = resp.json()
    except Exception:
        raise Exception("Bangumi 返回的账号信息格式异常")
    username = str(me.get("username") or "").strip()
    if not username:
        raise Exception("未能从 Bangumi 获取账号用户名，请确认令牌权限")
    auth = {
        "token": token,
        "username": username,
        "nickname": str(me.get("nickname") or username),
        "user_id": me.get("id") or me.get("user_id") or "",
        "avatar": _extract_bgm_avatar(me),
        "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    account_data = sync_bangumi_account(token, username)
    save_bgm_auth(auth)
    return auth, account_data


def sync_bangumi_collection_status(subject_id, collection_type):
    auth = load_bgm_auth()
    token = str(auth.get("token") or "").strip()
    if not token:
        return {"success": True, "skipped": True, "reason": "not_logged_in"}
    sid = str(subject_id or "").replace("manual_", "").strip()
    if not sid.isdigit():
        return {"success": True, "skipped": True, "reason": "invalid_subject"}
    try:
        ctype = int(collection_type)
    except (TypeError, ValueError):
        return {"error": "无效的 Bangumi 收藏状态"}
    if ctype not in (1, 2, 3, 4, 5):
        return {"error": "无效的 Bangumi 收藏状态"}
    payload = {"type": ctype}
    session = get_session()
    with _BGM_COLLECTION_LOCK:
        try:
            resp = session.post(
                f"{BGM_API_BASE}/v0/users/-/collections/{sid}",
                json=payload,
                headers=_bgm_headers(token),
                timeout=(10, 40),
                proxies=active_proxies(),
            )
        except requests.RequestException as e:
            return {"error": f"连接 Bangumi 失败：{str(e)}"}
    if resp.status_code in (200, 202, 204):
        result = {"success": True, "type": ctype}
        try:
            st = read_state()
            st.pop("bgm_auth_error", None)
            write_state(st)
        except Exception:
            pass
        return result
    if resp.status_code == 401:
        return {"error": "Bangumi 登录已失效，请重新登录", "auth_expired": True}
    if resp.status_code == 404:
        return {"error": "Bangumi 中不存在该条目，或该条目不可收藏"}
    return {"error": f"Bangumi 同步失败 (HTTP {resp.status_code})：{_bgm_error_message(resp)}"}


def sync_bangumi_watched_status(subject_id, watched):
    return sync_bangumi_collection_status(subject_id, 2 if bool(watched) else 5)


def sync_task(username=None):
    auth = load_bgm_auth()
    token = str(auth.get("token") or "").strip()
    if not token:
        raise Exception("请先登录 Bangumi 账号")
    return sync_bangumi_account(token, auth.get("username") or username or "", "sync")

# ==================== 后端接口 ====================

class Api:
    def _window(self):
        try:
            return webview.windows[0] if getattr(webview, "windows", None) else None
        except Exception:
            return None

    def _window_hwnd(self):
        try:
            win = self._window()
            if win is None:
                return 0
            native = getattr(win, "native", None)
            if native is None:
                return 0
            handle = getattr(native, "Handle", None)
            if handle is None:
                return 0
            try:
                return int(handle.ToInt32())
            except Exception:
                return int(handle)
        except Exception:
            return 0

    def _window_rect(self, hwnd=None):
        hwnd = hwnd or self._window_hwnd()
        if not hwnd or os.name != "nt":
            return None
        try:
            rect = wintypes.RECT()
            if not ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return None
            return (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)
        except Exception:
            return None

    def _window_work_area(self, hwnd):
        try:
            monitor = ctypes.windll.user32.MonitorFromWindow(hwnd, 2)
            if not monitor:
                return self._window_rect(hwnd)
            mi = _MONITORINFO()
            mi.cbSize = ctypes.sizeof(_MONITORINFO)
            if not ctypes.windll.user32.GetMonitorInfoW(monitor, ctypes.byref(mi)):
                return self._window_rect(hwnd)
            r = mi.rcWork
            return (r.left, r.top, r.right - r.left, r.bottom - r.top)
        except Exception:
            return self._window_rect(hwnd)

    def _window_set_rect(self, hwnd, rect):
        if not hwnd or not rect or os.name != "nt":
            return False
        try:
            x, y, w, h = [int(v) for v in rect]
            ctypes.windll.user32.SetWindowPos(hwnd, 0, x, y, w, h, 0x0004 | 0x0010)
            return True
        except Exception:
            return False

    def _window_animate_rect(self, hwnd, target, duration_ms=140):
        """Smoothly interpolate the window rect with ease-out cubic (~60fps)."""
        if not hwnd or not target:
            return False
        start = self._window_rect(hwnd)
        if not start:
            return self._window_set_rect(hwnd, target)
        try:
            sx, sy, sw, sh = [float(v) for v in start]
            tx, ty, tw, th = [float(v) for v in target]
        except Exception:
            return self._window_set_rect(hwnd, target)
        if abs(sx - tx) + abs(sy - ty) + abs(sw - tw) + abs(sh - th) < 1:
            return self._window_set_rect(hwnd, target)
        try:
            duration_ms = int(duration_ms)
        except Exception:
            duration_ms = 200
        if duration_ms <= 0:
            return self._window_set_rect(hwnd, target)
        # 1ms timer resolution keeps the frame pacing smooth instead of ~15ms ticks.
        winmm = None
        try:
            winmm = ctypes.windll.winmm
            winmm.timeBeginPeriod(1)
        except Exception:
            winmm = None
        try:
            t0 = time.perf_counter()
            dur = duration_ms / 1000.0
            last = None
            while True:
                t = (time.perf_counter() - t0) / dur
                if t >= 1.0:
                    t = 1.0
                e = 1.0 - (1.0 - t) ** 3
                rect = (
                    int(round(sx + (tx - sx) * e)),
                    int(round(sy + (ty - sy) * e)),
                    int(round(sw + (tw - sw) * e)),
                    int(round(sh + (th - sh) * e)),
                )
                if rect != last:
                    self._window_set_rect(hwnd, rect)
                    last = rect
                if t >= 1.0:
                    break
                time.sleep(0.006)
            return True
        finally:
            if winmm is not None:
                try:
                    winmm.timeEndPeriod(1)
                except Exception:
                    pass

    def _window_state(self):
        if not hasattr(self, "_win_maximized"):
            self._win_maximized = False
        if not hasattr(self, "_win_normal_rect"):
            self._win_normal_rect = None
        if not hasattr(self, "_win_lock"):
            self._win_lock = threading.Lock()
        return self._win_maximized, self._win_normal_rect

    def window_get_state(self):
        self._window_state()
        return {"success": True, "maximized": bool(self._win_maximized)}

    def window_minimize(self):
        try:
            win = self._window()
            if win is not None:
                win.minimize()
            return {"success": True}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def window_toggle_maximize(self, animate=True):
        try:
            self._window_state()
            hwnd = self._window_hwnd()
            if not hwnd:
                return {"success": False, "maximized": False}
            try:
                do_anim = bool(animate) and str(animate).lower() not in ("false", "0", "no")
            except Exception:
                do_anim = bool(animate)
            with self._win_lock:
                if self._win_maximized:
                    target = self._win_normal_rect
                    self._win_maximized = False
                    if target:
                        if do_anim:
                            self._window_animate_rect(hwnd, target, 140)
                        else:
                            self._window_set_rect(hwnd, target)
                else:
                    current = self._window_rect(hwnd)
                    if current:
                        self._win_normal_rect = current
                    work_area = self._window_work_area(hwnd)
                    if work_area:
                        self._win_maximized = True
                        if do_anim:
                            self._window_animate_rect(hwnd, work_area, 140)
                        else:
                            self._window_set_rect(hwnd, work_area)
                maximized = bool(self._win_maximized)
            return {"success": True, "maximized": maximized}
        except Exception as e:
            return {"success": False, "error": str(e), "maximized": False}

    def window_start_drag(self, screen_x=None, screen_y=None):
        try:
            self._window_state()
            hwnd = self._window_hwnd()
            if not hwnd or os.name != "nt":
                return {"success": False}
            user32 = ctypes.windll.user32
            with self._win_lock:
                if self._win_maximized:
                    self._win_maximized = False
                    rect = self._win_normal_rect or self._window_rect(hwnd)
                    if rect:
                        if screen_x is not None and screen_y is not None:
                            try:
                                wa = self._window_work_area(hwnd)
                                if wa and wa[2] > 0 and wa[3] > 0:
                                    fx = max(0.0, min(1.0, (float(screen_x) - wa[0]) / wa[2]))
                                    x = int(float(screen_x) - rect[2] * fx)
                                    y = int(float(screen_y) - 28)
                                    rect = (x, y, rect[2], rect[3])
                            except Exception:
                                pass
                        self._window_set_rect(hwnd, rect)
            rect = self._window_rect(hwnd)
            if not rect:
                return {"success": False}
            x0, y0, w0, h0 = rect
            pt = wintypes.POINT()
            if screen_x is None or screen_y is None:
                user32.GetCursorPos(ctypes.byref(pt))
                start_x, start_y = pt.x, pt.y
            else:
                start_x, start_y = int(screen_x), int(screen_y)
            winmm = None
            try:
                winmm = ctypes.windll.winmm
                winmm.timeBeginPeriod(1)
            except Exception:
                winmm = None
            try:
                last = None
                while user32.GetAsyncKeyState(0x01) & 0x8000:
                    user32.GetCursorPos(ctypes.byref(pt))
                    dx = pt.x - start_x
                    dy = pt.y - start_y
                    new_rect = (x0 + dx, y0 + dy, w0, h0)
                    if new_rect != last:
                        self._window_set_rect(hwnd, new_rect)
                        last = new_rect
                    time.sleep(0.004)
            finally:
                if winmm is not None:
                    try:
                        winmm.timeEndPeriod(1)
                    except Exception:
                        pass
            return {"success": True}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def window_start_resize(self, edge, screen_x=None, screen_y=None):
        try:
            self._window_state()
            hwnd = self._window_hwnd()
            if not hwnd or os.name != "nt":
                return {"success": False}
            directions = set(str(edge or "").lower())
            if not directions:
                return {"success": False}
            rect = self._window_rect(hwnd)
            if not rect:
                return {"success": False}
            with self._win_lock:
                self._win_maximized = False
            user32 = ctypes.windll.user32
            x0, y0, w0, h0 = rect
            pt = wintypes.POINT()
            if screen_x is None or screen_y is None:
                user32.GetCursorPos(ctypes.byref(pt))
                start_x, start_y = pt.x, pt.y
            else:
                start_x, start_y = int(screen_x), int(screen_y)
            try:
                scale = float(user32.GetDpiForWindow(hwnd)) / 96.0
            except Exception:
                scale = 1.0
            min_w = max(200, int(1280 * scale))
            min_h = max(100, int(720 * scale))
            winmm = None
            try:
                winmm = ctypes.windll.winmm
                winmm.timeBeginPeriod(1)
            except Exception:
                winmm = None
            try:
                last = None
                while user32.GetAsyncKeyState(0x01) & 0x8000:
                    user32.GetCursorPos(ctypes.byref(pt))
                    dx = pt.x - start_x
                    dy = pt.y - start_y
                    x, y, w, h = x0, y0, w0, h0
                    if "e" in directions:
                        w = max(min_w, w0 + dx)
                    if "w" in directions:
                        w = max(min_w, w0 - dx)
                        x = x0 + (w0 - w)
                    if "s" in directions:
                        h = max(min_h, h0 + dy)
                    if "n" in directions:
                        h = max(min_h, h0 - dy)
                        y = y0 + (h0 - h)
                    new_rect = (int(x), int(y), int(w), int(h))
                    if new_rect != last:
                        self._window_set_rect(hwnd, new_rect)
                        last = new_rect
                    time.sleep(0.004)
            finally:
                if winmm is not None:
                    try:
                        winmm.timeEndPeriod(1)
                    except Exception:
                        pass
            return {"success": True}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def window_close(self):
        try:
            win = self._window()
            if win is not None:
                win.destroy()
            return {"success": True}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def get_local_data(self, compress=True):
        try:
            watched = load_user_watched()
            if compress:
                # 直接压缩本地数据文件的原始字节(再 base64)：
                # 省掉一次 json.loads + json.dumps，同时把经 js_api 桥传输的体积压到 ~1.9MB
                with open(DATA_FILE, 'rb') as f:
                    raw = f.read()
                w = json.dumps(watched, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
                payload = b'{"l":' + raw + b',"w":' + w + b'}'
                return {"deflate_base64": base64.b64encode(zlib.compress(payload, 6)).decode('ascii')}
            data = load_local_data_cached()
            # 核心修复：只下发轻量级的番剧目录(表格字段+标签)，详细 staff/summary 等按需从 detail 文件获取
            # 注意：缓存对象为只读共享，必须构造新 dict，不能修改 data 本身
            anime_map = data.get("anime_brief", {})
            resp_data = {k: v for k, v in data.items() if k != 'anime_brief'}
            return {"data": resp_data, "watched": watched, "anime_map": anime_map}
        except Exception as e:
            return {"error": str(e)}

    # 获取单个作品的详情主体(简介/标签/制作人员/角色声优)，来自 detail_main；履历另行按人拉取
    def get_anime_detail(self, subject_id):
        try:
            detail = load_detail_main_cached()
            anime_map = detail.get("anime", {})
            sid = str(subject_id)

            if sid not in anime_map:
                return {"error": "未找到该作品的详情，请先点击底部的“更新数据”"}

            target_anime = anime_map[sid]

            pids = set()
            cids = set()

            for p in target_anime.get("staff", []):
                pids.add(p[0])
            for c in target_anime.get("characters", []):
                cids.add(c[0])
                for va in c[1]:
                    pids.add(va)

            persons = {p: detail.get("persons", {}).get(p, "未知") for p in pids}
            characters = {c: detail.get("characters", {}).get(c, "未知角色") for c in cids}

            return {
                "success": True,
                "anime": target_anime,
                "persons": persons,
                "characters": characters
            }
        except Exception as e:
            return {"error": str(e)}

    # 人物详情页：概览统计/百分位/图表（不含共事关系，履历/关系均按需获取）
    def get_person_detail(self, person_id, mode=""):
        try:
            return get_person_detail_data(person_id, mode)
        except Exception as e:
            return {"error": str(e)}

    def get_person_collaborators(self, person_id):
        try:
            return get_person_collaborators_data(person_id)
        except Exception as e:
            return {"error": str(e)}

    def preload_person_data(self):
        try:
            load_local_data_cached()
            _build_person_benchmark()
            load_detail_main_cached()
            load_detail_extra_cached()
            return {"success": True}
        except Exception as e:
            return {"success": False, "error": str(e)}

    # 按需拉取单个制作人员/声优的履历(staff+va 一起返回)，来自 detail_extra
    def get_person_careers(self, person_id):
        try:
            detail = load_detail_extra_cached()
            pid = str(person_id)
            career_subjects = detail.get("career_subjects") or {}

            def meta_of(ref_sid):
                m = career_subjects.get(str(ref_sid))
                return (m[0], m[1]) if m else ("", "")

            staff = []
            for sid_ref, pos in detail.get("career_staff", {}).get(pid, []):
                title, date = meta_of(sid_ref)
                staff.append({"sid": str(sid_ref), "title": title, "date": date, "pos": pos})

            # 声优角色涉及的作品可能不在当前详情视图内，角色名随响应一并带回
            # 注意：career_va 的条目为 [subject_id, character_id, role_type]（部分旧数据为两元组），
            # 不能直接用两个变量解包，否则会抛出 ValueError 导致声优/角色履历整体加载失败。
            characters = {}
            va = []
            for entry in detail.get("career_va", {}).get(pid, []):
                if not isinstance(entry, (list, tuple)) or len(entry) < 2:
                    continue
                sid_ref, cid = entry[0], entry[1]
                role_type = entry[2] if len(entry) > 2 else None
                title, date = meta_of(sid_ref)
                va.append({"sid": str(sid_ref), "cid": cid, "title": title, "date": date, "role_type": role_type})
                if cid and str(cid) not in characters:
                    characters[str(cid)] = "未知角色"

            if characters:
                chars_map = load_detail_main_cached()
                name_map = chars_map.get("characters", {})
                for cid in characters:
                    name = name_map.get(cid)
                    if name:
                        characters[cid] = name

            return {"success": True, "staff": staff, "va": va, "characters": characters}
        except Exception as e:
            return {"error": str(e)}

    def get_update_progress(self):
        try:
            state = read_state()
            progress = state.get('progress', '')
            error = state.get('error', '')
            if progress == "完成 100%" or progress == "已是最新版本 100%":
                if 'error' in state:
                    del state['error']
                    write_state(state)
            return {"progress": progress, "error": error}
        except Exception as e:
            return {"progress": "", "error": str(e)}

    def get_task_status(self, name):
        return task_state(str(name))

    def start_update_task(self):
        if start_task("update", update_local_data):
            return {"success": True, "status": "running"}
        return {"success": False, "status": task_state("update").get("status", "running")}

    def start_history_task(self):
        if start_task("history", build_history_data):
            return {"success": True, "status": "running"}
        return {"success": False, "status": task_state("history").get("status", "running")}

    def start_sync_task(self, username=None):
        if start_task("sync", sync_task):
            return {"success": True, "status": "running"}
        return {"success": False, "status": task_state("sync").get("status", "running")}

    def toggle_task(self, name):
        return {"success": True, "status": toggle_task(str(name))}

    def get_history_data(self):
        try:
            return load_history_data()
        except Exception as e:
            return {"version": 1, "snapshots": {}, "error": str(e)}

    def get_history_dates(self):
        try:
            history = load_history_data()
            dates = history.get("archive_dates")
            if not isinstance(dates, list) or not dates:
                dates = list((history.get("snapshots") or {}).keys())
            return {"dates": sorted(str(d) for d in dates)}
        except Exception as e:
            return {"dates": [], "error": str(e)}

    def get_history_subject(self, subject_id):
        try:
            history = load_history_data()
            sid = str(subject_id)
            points = {}
            meta = history.get("meta") or {}
            for date, snapshots in history.get("snapshots", {}).items():
                item = snapshots.get(sid)
                if not item:
                    continue
                # 旧规则历史文件兼容：新规则快照已在生成时按归档日期判定收录与评分有效性
                if (meta.get(date) or {}).get("rule_version") != HISTORY_RULE_VERSION:
                    if int(item.get("score_count") or 0) < 100:
                        item = dict(item)
                        item["score"] = None
                points[date] = item
            return {"subject_id": sid, "points": points}
        except Exception as e:
            return {"subject_id": str(subject_id), "points": {}, "error": str(e)}

    def get_app_status(self):
        state = read_state()
        archive_date = state.get("archive_date", "")
        if not archive_date:
            parsed = history_date_from_name(state.get("archive_version", ""))
            archive_date = parsed.replace("-", "") if parsed else ""
        if not archive_date:
            dates = sorted(load_history_data().get("snapshots", {}))
            if dates:
                archive_date = dates[-1].replace("-", "")
        archive_age_days = None
        archive_fresh = False
        try:
            if len(str(archive_date)) == 8 and str(archive_date).isdigit():
                archive_dt = datetime.strptime(str(archive_date), "%Y%m%d").date()
                archive_age_days = max(0, (datetime.now().date() - archive_dt).days)
                archive_fresh = archive_age_days <= 7
        except Exception:
            pass
        history = load_history_data()
        dates = history.get("archive_dates")
        if not isinstance(dates, list) or not dates:
            dates = list((history.get("snapshots") or {}).keys())
        history_count = len({str(d) for d in dates})
        history_total = HISTORY_KEEP
        history_complete = history_count >= HISTORY_KEEP
        return {
            "archive_date": archive_date,
            "archive_age_days": archive_age_days,
            "archive_fresh": archive_fresh,
            "history_count": history_count,
            "history_total": history_total,
            "history_complete": history_complete,
            "history_progress": history_progress_from_count(history_count),
        }

    def get_sync_progress(self):
        try:
            state = read_state()
            return {"progress": state.get('sync_progress', '')}
        except Exception as e:
            return {"progress": "", "error": str(e)}

    def get_broadcast_progress(self):
        try:
            state = read_state()
            return {"progress": state.get('broadcast_progress', '')}
        except Exception as e:
            return {"progress": "", "error": str(e)}

    def open_url(self, url):
        try:
            webbrowser.open(url)
        except Exception as e:
            print(f"打开链接失败: {e}")

    def update_local_data(self):
        try:
            update_local_data()
            return {"success": True}
        except Exception as e:
            traceback.print_exc()
            state = read_state()
            error_detail = state.get('error', str(e))
            return {"error": error_detail}

    def bangumi_get_auth(self):
        try:
            return public_bgm_auth()
        except Exception as e:
            return {"logged_in": False, "error": str(e)}

    def bangumi_login(self, token):
        try:
            auth, account_data = bangumi_login_token(token)
            result = public_bgm_auth(auth)
            result.update({
                "success": True,
                "watched": account_data.get("watched", []),
                "plan": account_data.get("plan", []),
            })
            return result
        except Exception as e:
            return {"error": str(e)}

    def bangumi_logout(self):
        try:
            clear_bgm_auth()
            return {"success": True}
        except Exception as e:
            return {"error": str(e)}

    def bangumi_sync_watched(self):
        try:
            account_data = sync_task()
            return {
                "success": True,
                "watched": account_data.get("watched", []),
                "plan": account_data.get("plan", []),
            }
        except Exception as e:
            return {"error": str(e)}

    def bangumi_set_watched(self, subject_id, watched):
        try:
            return sync_bangumi_watched_status(subject_id, watched)
        except Exception as e:
            return {"error": str(e)}

    def bangumi_set_status(self, subject_id, collection_type):
        try:
            return sync_bangumi_collection_status(subject_id, collection_type)
        except Exception as e:
            return {"error": str(e)}

    def sync_user_data(self, username=None):
        try:
            account_data = sync_task(username)
            return {"success": True, "watched": account_data.get("watched", []), "plan": account_data.get("plan", [])}
        except Exception as e:
            return {"error": str(e)}

    def save_watched(self, watched_list):
        try:
            save_user_watched(list(watched_list))
            return {"success": True}
        except Exception as e:
            return {"error": str(e)}

    def update_broadcast_data(self):
        try:
            new_broadcast = fetch_broadcast_data()
            # 防覆盖：获取结果过少说明网络异常，保留原有数据，避免排期列表被清空
            if len(new_broadcast) < 5:
                return {"error": f"排期数据获取不完整(仅获取到 {len(new_broadcast)} 条)，已保留原有数据，请稍后重试"}
            old_data = load_local_data()
            old_broadcast = old_data.get("broadcast", [])
            time_map = {}
            manual_animes = []
            for a in old_broadcast:
                raw_id = str(a.get('id'))
                if raw_id.startswith('manual_'):
                    raw_id = raw_id[len('manual_'):]
                time_map[raw_id] = {
                    'update_time': a.get('update_time', '未知'),
                    'sort_time': a.get('sort_time', '23:59')
                }
                if a.get('is_manual'):
                    manual_animes.append((raw_id, a))

            new_ids = set(str(a['id']) for a in new_broadcast)
            for a in new_broadcast:
                old = time_map.get(str(a['id']))
                if old:
                    if a.get('update_time') == '未知' and old.get('update_time') != '未知':
                        a['update_time'] = old['update_time']
                    if a.get('sort_time') == '23:59' and old.get('sort_time') != '23:59':
                        a['sort_time'] = old['sort_time']

            for raw_id, ma in manual_animes:
                if raw_id in new_ids:
                    continue
                if raw_id.isdigit():
                    total_eps, aired_eps = fetch_episode_progress(int(raw_id))
                    if total_eps:
                        ma['total'] = total_eps
                        ma['aired'] = aired_eps
                new_broadcast.append(ma)

            old_data["broadcast"] = new_broadcast
            save_local_data(old_data)

            state = read_state()
            state['broadcast_last_update'] = datetime.now().strftime("%Y-%m-%d")
            write_state(state)

            return {"success": True, "broadcast": new_broadcast}
        except Exception as e:
            traceback.print_exc()
            # 异常时清理进度残留，避免按钮进度条卡住
            try:
                st = read_state()
                st.pop('broadcast_progress', None)
                write_state(st)
            except Exception:
                pass
            return {"error": str(e)}

    def auto_update_broadcast_if_needed(self):
        today = datetime.now().strftime("%Y-%m-%d")
        state = read_state()
        if state.get('broadcast_last_update') == today:
            return {"updated": False}
        result = self.update_broadcast_data()
        if "error" in result:
            return {"updated": False, "error": result["error"]}
        else:
            data = load_local_data()
            return {"updated": True, "broadcast": data.get("broadcast", [])}

    def save_broadcast_data(self, broadcast_data):
        try:
            data = load_local_data()
            data["broadcast"] = broadcast_data
            save_local_data(data)
            return {"success": True}
        except Exception as e:
            return {"error": str(e)}

    def save_plan_data(self, plan_data):
        try:
            data = load_local_data()
            data["plan"] = plan_data
            save_local_data(data)
            return {"success": True}
        except Exception as e:
            return {"error": str(e)}

    def search_and_add_anime(self, keyword):
        try:
            anime = search_anime_and_build(keyword)
            return {"success": True, "anime": anime}
        except Exception as e:
            return {"error": str(e)}

    def shutdown(self, *args):
        SHUTDOWN_EVENT.set()

    def get_theme(self):
        state = read_state()
        return state.get('theme', 'dark')

    def set_theme(self, theme):
        state = read_state()
        state['theme'] = theme
        write_state(state)
        return {"success": True}

    def get_tip_mode(self):
        state = read_state()
        return state.get('tip_mode', 'data')

    def set_tip_mode(self, mode):
        state = read_state()
        state['tip_mode'] = mode
        write_state(state)
        return {"success": True}

    def get_ui_settings(self):
        state = read_state()
        ui = state.get('ui_settings')
        return ui if isinstance(ui, dict) else {}

    def save_ui_settings(self, settings):
        state = read_state()
        ui = state.get('ui_settings')
        if not isinstance(ui, dict):
            ui = {}
        if isinstance(settings, dict):
            for k in ('timeAxis', 'sortDescending', 'tipTrigger', 'tipMode',
                      'ratingCuts', 'heatPct', 'heatPct2', 'heatCuts', 'heatCutsV2', 'yearMode', 'pctMode', 'scheduleHideUnwatched'):
                if k in settings:
                    ui[k] = settings[k]
        state['ui_settings'] = ui
        write_state(state)
        return {"success": True}

    def get_saved_username(self):
        state = read_state()
        return state.get('last_username', '')

    def save_username(self, username):
        state = read_state()
        state['last_username'] = username or ''
        write_state(state)
        return {"success": True}

    # 预热详情主体(detail_main)：首次进入作品详情页时读取解析
    def preload_detail_data(self):
        load_detail_main_cached()
        return {"success": True}

    # 预热制作人员 / 声优搜索索引（后台执行，首次搜索无需等待构建）
    def preload_staff_va_index(self):
        try:
            _load_staff_va_index()
            try:
                _load_cast_role_index()
            except Exception:
                pass
            return {"success": True}
        except Exception as e:
            return {"success": False, "error": str(e)}

    # 标题栏搜索：按制作人员(staff) / 声优(cast)名称匹配作品，并附带职位 / 出演角色与细分 facets
    def search_staff_va(self, query, mode="both", limit=10, pid=None, facet=None):
        try:
            return search_staff_va_entries(query, mode, limit, pid, facet)
        except Exception as e:
            return {"success": False, "error": str(e)}

    # 空闲预读履历文件(detail_extra)：进入详情页后后台执行，供履历/声优点击秒开
    def preload_detail_extra(self):
        load_detail_extra_cached()
        return {"success": True}

# ==================== 入口 ====================

def cleanup_temp_files():
    try:
        if os.path.exists(ARCHIVE_DIR):
            for name in os.listdir(ARCHIVE_DIR):
                try:
                    os.remove(os.path.join(ARCHIVE_DIR, name))
                except OSError:
                    pass
            shutil.rmtree(ARCHIVE_DIR, ignore_errors=True)
    except OSError:
        pass
    for path in (DATA_FILE, DETAIL_MAIN_FILE, DETAIL_EXTRA_FILE, USER_FILE, STATE_FILE, HISTORY_FILE):
        tmp = path + ".tmp"
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass

# ==================== 主窗口 ====================
# 窗口在双击后立即显示；前端在数据渲染完成时对整体内容做 0.1s 渐入。
if __name__ == '__main__':
    html_path = os.path.join(RESOURCE_DIR, 'index.html')

    print(f"加载资源路径: {html_path}")

    if not os.path.exists(html_path):
        raise FileNotFoundError(f"找不到 index.html，请检查路径: {html_path}")

    # 把上次保存的表格基础设置随 URL 传给页面：
    # 页面首帧就能选对骨架(纵/横轴)，避免启动时的视觉切换
    _ui = read_state().get('ui_settings')
    if not isinstance(_ui, dict):
        _ui = {}

    def _ui_pick(key, allowed, dflt):
        v = _ui.get(key)
        return v if v in allowed else dflt

    _ui_query = 'ui=1&axis=%s&order=%s&trigger=%s&panel=%s' % (
        _ui_pick('timeAxis', ('v', 'h'), 'v'),
        '1' if _ui.get('sortDescending') is not False else '0',
        _ui_pick('tipTrigger', ('select', 'hover'), 'select'),
        _ui_pick('tipMode', ('data', 'panel'), 'panel'),
    )
    # 把主题随 URL 传入页面：首帧（启动遮罩）直接使用正确主题，浅色模式不会先闪深色
    _theme = read_state().get('theme', 'dark')
    _theme = 'light' if _theme == 'light' else 'dark'
    page_url = html_path + '?' + _ui_query + '&theme=' + _theme

    api = Api()
    # 窗口底色、页面底色与启动遮罩三者使用同一个纯色，窗口出现后只发生一次揭幕淡入
    _bg_color = '#070a15' if _theme == 'dark' else '#e9eefb'
    window = webview.create_window(
        title='AnimeList_v4.8',
        url=page_url,
        js_api=api,
        width=1920,
        height=1080,
        min_size=(1280, 720),
        background_color=_bg_color,
        frameless=True,
        easy_drag=False,
        shadow=False
    )

    window.events.shown += lambda: _apply_window_chrome(window)
    window.events.closing += api.shutdown

    webview.start(debug=False)

    # 窗口已关闭：短暂等待让进行中的原子保存/下载收尾，清理残留临时文件，
    # 然后强制退出，避免 pywebview 残留的非守护线程(网络请求等)拖住进程导致黑窗口不关闭
    time.sleep(1.0)
    cleanup_temp_files()
    os._exit(0)
