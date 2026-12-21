import base64
import json
import locale
import os
import re
import shlex
import sys

from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtCore import (QEvent, QMetaObject, QProcess, QRect, QSize,
                            QTimer, Qt)
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QHBoxLayout,
                               QLabel, QLayout, QMainWindow, QMessageBox,
                               QPlainTextEdit, QProgressBar, QPushButton,
                               QSizePolicy, QStatusBar, QVBoxLayout, QWidget)
from pickle import dump, load


# 输出解析。进度行形如 "[download] 12.3% of 100MiB at 1MiB/s ETA 00:10"
PROGRESS_RE = re.compile(r"^\[download\]\s+(?P<pct>\d+(?:\.\d+)?)%(?P<rest>.*)$")
SIZE_RE = re.compile(r"\bof\s+(?P<size>.+?)\s+(?:at|in|ETA)\b")
SPEED_RE = re.compile(r"\bat\s+(?P<speed>\S+)")
ETA_RE = re.compile(r"\bETA\s+(?P<eta>\S+)", re.IGNORECASE)

DEST_RE = re.compile(r"^\[download\]\s+Destination\s*:\s*(?P<path>.+)$")
MERGE_RE = re.compile(r"^\[Merger\]\s+Merging formats into\s+(?P<path>.+)$")

# 字幕：勾选后先用 -J 探测，只挑一条语言下载（原生中文 -> 原生英文 -> 自动生成，中文优先），
# 避免把视频的所有语言字幕全下一遍。
SUBTITLE_WRITE_ARGS = ('--write-subs', '--write-auto-subs', '--sub-format', 'srt/best')
SUBTITLE_ZH_PREF = ('zh-hans', 'zh-cn', 'zh-sg', 'zh', 'zh-hant', 'zh-tw', 'zh-hk')
SUBTITLE_EN_PREF = ('en', 'en-us', 'en-gb', 'en-orig')
# 探测失败时的兜底语言表
SUBTITLE_LANGS_FALLBACK = 'zh-Hans,zh-CN,zh-Hant,zh-TW,zh,en,en-US,en-GB'
SUBTITLE_PROBE_TIMEOUT = 60000  # 毫秒

# 找不到 yt-dlp 可执行文件时统一用这段提示
START_ERROR_TEXT = ('找不到或无法运行 yt-dlp。\n'
                    '常见原因：\n'
                    '1. 没有安装 yt-dlp，或者它不在 PATH 环境变量里；\n'
                    '2. yt-dlp.exe 被删除、被杀毒软件拦截或没有执行权限；\n'
                    '3. 通过 pip 安装但对应的 Python 环境不在 PATH 里。\n'
                    '建议：先在命令行里执行 yt-dlp -U 确认它能启动，'
                    '或用 pip install -U yt-dlp 重新安装。')

# yt-dlp 常见错误 -> 粗略分类。
# 每项：(类型名称, 处理建议, 正则列表)。顺序有意义：越具体的放越前面。

ERROR_RULES = (
    (
        "命令行参数错误",
        "yt-dlp 没有接受这次的命令，通常是「cmd」框里的参数拼错。\n"
        "建议：先清空「cmd」框试一次，再把自定义参数一个个加回去，找出出错的那一个。",
        (r"usage: yt-dlp",
         r"yt-dlp: error:",
         r"no such option",
         r"unrecognized arguments"),
    ),
    (
        "需要登录 / 人机验证",
        "视频要求登录账号或人机验证。\n"
        "建议：在「cmd」里加 --cookies-from-browser firefox（或 edge、chrome），"
        "或用 --cookies \"cookies.txt\" 指定导出的 cookies 文件。",
        (r"sign in to confirm",
         r"confirm you.{0,4}re not a bot",
         r"please sign in",
         r"login required",
         r"requires? authentication",
         r"age-restricted",
         r"cookies? (?:are|is) no longer valid",
         r"failed to decrypt",
         r"unable to (?:open|read|load).{0,20}cookie",
         r"could not (?:copy|load|read).{0,20}cookie"),
    ),
    (
        "视频不可用 / 已删除 / 私有",
        "视频已删除、设为私有或账号被封禁。\n"
        "建议：用浏览器打开链接确认还能不能播放；批量下载时可加 --ignore-errors。",
        (r"video unavailable",
         r"this video is (?:private|unavailable)",
         r"has been removed",
         r"no longer available",
         r"account associated with this video has been terminated",
         r"removed by the (?:uploader|user)",
         r"this video has been removed",
         r"this live event has ended"),
    ),
    (
        "地区限制 / 版权 / DRM",
        "内容在当前网络所在地区受限，或受 DRM 保护。\n"
        "建议：换用有访问权限的网络或代理；DRM 视频（Netflix 等）yt-dlp 不支持。",
        (r"not available in your country",
         r"not available from your location",
         r"geo.?restrict",
         r"blocked (?:it|this video) in your country",
         r"in your country",
         r"protected by drm",
         r"drm protected",
         r"this video is drm"),
    ),
    (
        "请求过于频繁（HTTP 429）",
        "站点在限流：短时间内请求次数太多。\n"
        "建议：等几分钟再试；批量下载时加 --sleep-requests 1 或 --limit-rate 2M。",
        (r"http error 429",
         r"too many requests"),
    ),
    (
        "访问被拒绝（HTTP 403 / 401）",
        "站点拒绝了请求：链接过期、需要 cookies/Referer，或 yt-dlp 版本太旧。\n"
        "建议：先运行 yt-dlp -U 更新；仍不行就在「cmd」里加 --cookies-from-browser firefox。",
        (r"http error 40[13]",
         r"403 forbidden",
         r"401 unauthorized",
         r"forbidden",
         r"unauthorized"),
    ),
    (
        "页面不存在（HTTP 404）",
        "页面已不存在：地址写错、视频被删除或站点改版。\n"
        "建议：重新复制完整链接（带 https://）再试。",
        (r"http error 404",
         r"404 not found"),
    ),
    (
        "服务器错误（HTTP 5xx）",
        "对方服务器暂时出错，与本机设置无关。\n"
        "建议：稍后重试；频繁出现时加 --retries 10 --fragment-retries 10。",
        (r"http error 5\d\d",
         r"internal server error",
         r"bad gateway",
         r"service (?:temporarily )?unavailable",
         r"gateway time-?out"),
    ),
    (
        "代理设置错误",
        "yt-dlp 连不上所填的代理。\n"
        "建议：确认「Proxy」框里的地址、端口和协议正确且代理软件正在运行；"
        "不用代理时取消勾选。",
        (r"proxy ?(?:error|refused|timeout|timed out|failure)",
         r"unable to (?:connect|reach)(?: to)? (?:the )?proxy",
         r"cannot connect to proxy",
         r"failed to (?:connect|resolve).{0,20}proxy",
         r"tunnel connection failed",
         r"proxy authentication required",
         r"unsupported proxy"),
    ),
    (
        "网络连接 / DNS / 超时",
        "本机到站点的网络不通：DNS 解析失败、连接被重置或超时。\n"
        "建议：检查网络；需要代理时勾选 Proxy 并填写正确地址；不稳定时加 --retries 10。",
        (r"unable to download webpage",
         r"connection (?:reset|refused|aborted|closed)",
         r"timed out",
         r"timeout",
         r"temporary failure in name resolution",
         r"getaddrinfo failed",
         r"name or service not known",
         r"failed to resolve",
         r"no address associated",
         r"network is unreachable",
         r"remote end closed connection",
         r"incomplete read",
         r"connection ?error",
         r"sslerror",
         r"certificate"),
    ),
    (
        "ffmpeg 缺失 / 合并转码失败",
        "视频音频可能已下载，但合并或转码失败：最常见是找不到 ffmpeg。\n"
        "建议：把 ffmpeg.exe 放到本程序目录或加入 PATH，"
        "或在「cmd」里用 --ffmpeg-location 指向 ffmpeg 完整路径。",
        (r"ffmpeg (?:is )?not (?:found|installed)",
         r"ffprobe (?:is )?not found",
         r"you have requested merging",
         r"post-?process",
         r"postprocessing",
         r"conversion failed",
         r"error while merging",
         r"unable to (?:merge|convert)",
         r"ffmpeg exited with code"),
    ),
    (
        "磁盘空间 / 文件权限",
        "写文件失败：磁盘满了、目录不存在或没有写入权限。\n"
        "建议：检查保存目录的剩余空间和权限，必要时以管理员身份运行本程序。",
        (r"no space left",
         r"permission denied",
         r"access is denied",
         r"unable to create directory",
         r"read-only file system",
         r"oserror",
         r"winerror",
         r"could not create",
         r"cannot create",
         r"no such file or directory"),
    ),
    (
        "所选清晰度 / 格式不可用",
        "站点没有所选清晰度，或该格式无法与音频组合。\n"
        "建议：把清晰度下拉框改成「---」（自动选择），或换低一档再试。",
        (r"requested format is not available",
         r"requested format not available",
         r"no video formats found",
         r"format not available",
         r"no such format",
         r"default format is not available"),
    ),
    (
        "提取器失效 / 需要更新 yt-dlp",
        "yt-dlp 没能从网页解析出视频地址：网站改版或版本太旧。\n"
        "建议：先运行 yt-dlp -U（或 pip install -U yt-dlp）更新再重试。",
        (r"unsupported url",
         r"no suitable extractor",
         r"unable to extract",
         r"nsig extraction failed",
         r"signature extraction failed",
         r"failed to parse json",
         r"please report this issue",
         r"player response",
         r"no video found",
         r"unable to (?:find|get) (?:video|data)",
         r"extractor"),
    ),
    (
        "下载被中断",
        "yt-dlp 被中途结束（手动停止、系统休眠或程序被关闭）。\n"
        "建议：重新点「▶」即可，已下载部分会通过 -c 断点续传接着下。",
        (r"interrupted by user",
         r"keyboardinterrupt",
         r"download (?:cancelled|canceled)",
         r"stopped by"),
    ),
)


def decode_bytes(data, encoding):
    """把 QByteArray / bytes 解码成 str，遇到坏字节用替换字符，绝不抛异常。"""
    raw = data.data() if hasattr(data, "data") else data
    if isinstance(raw, str):
        return raw
    try:
        return raw.decode(encoding or "utf-8", "replace")
    except (LookupError, UnicodeDecodeError):
        return raw.decode("utf-8", "replace")


def split_extra_args(text):
    """拆分「cmd」框里的额外参数，尽量保留 Windows 路径中的反斜杠。"""
    try:
        tokens = shlex.split(text, posix=False)
    except ValueError:
        return text.split()
    result = []
    for token in tokens:
        if len(token) >= 2 and token[0] == token[-1] and token[0] in ('"', "'"):
            token = token[1:-1]
        if token:
            result.append(token)
    return result


def find_matching_line(text, pattern):
    """返回第一条命中的原始行（用于在提示里显示）。"""
    for line in text.splitlines():
        if re.search(pattern, line, re.IGNORECASE):
            line = line.strip()
            return line if len(line) <= 300 else line[:300] + "…"
    return ""


def classify_error(text):
    """粗略判断错误类型，返回 (类型, 建议, 命中的行)；认不出来时返回 None。"""
    for category, advice, patterns in ERROR_RULES:
        for pattern in patterns:
            if re.search(pattern, text, re.IGNORECASE):
                return category, advice, find_matching_line(text, pattern)
    return None


def load_probe_json(text):
    """从 yt-dlp -J 输出里取出视频信息字典（兼容播放列表 entries 和 [info] 噪音行），失败返回 None。"""
    if not text:
        return None
    candidates = []
    start = text.find('{')
    if start >= 0:
        candidates.append(text[start:])
    for line in text.splitlines():
        line = line.strip()
        if line.startswith('{'):
            candidates.append(line)
    for chunk in candidates:
        try:
            data = json.loads(chunk)
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        if 'subtitles' in data or 'automatic_captions' in data:
            return data
        entries = data.get('entries')
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, dict) and (
                        'subtitles' in entry or 'automatic_captions' in entry):
                    return entry
    return None


def _pick_from(pool, preferred):
    """在 pool 里按 preferred 的顺序挑第一个可用的语言代码。"""
    if not pool:
        return None
    lowered = {}
    for lang in pool:
        lowered.setdefault(lang.lower(), lang)
    for wanted in preferred:
        if wanted in lowered:
            return lowered[wanted]
    return None


def pick_subtitle_lang(info):
    """挑一条字幕语言：原生中文 -> 原生英文 -> 自动生成（中文优先）-> 原生其他语言；没有则 None。"""
    if not isinstance(info, dict):
        return None

    manual = info.get('subtitles') or {}
    auto = info.get('automatic_captions') or {}
    if not isinstance(manual, dict):
        manual = {}
    if not isinstance(auto, dict):
        auto = {}

    # 先只在原生字幕里按「中文 -> 英文」找；原生没有中英文才退到自动生成（同样中文优先）。
    for preferred in (SUBTITLE_ZH_PREF, SUBTITLE_EN_PREF):
        lang = _pick_from(manual, preferred)
        if lang:
            return lang
    for preferred in (SUBTITLE_EN_PREF, SUBTITLE_ZH_PREF):
        lang = _pick_from(auto, preferred)
        if lang:
            return lang
    # 原生字幕里随便挑一条非 -orig 的（比如原语言是日语的视频）
    for lang in manual:
        if not lang.lower().endswith('-orig'):
            return lang
    return None


_SUBTITLE_EXTS = ('.srt', '.vtt', '.ass', '.ssa', '.ttml')


def find_existing_subtitle(info):
    """检查当前目录是否已有这个视频的字幕文件（任意语言版本），有则返回文件名。

    yt-dlp 默认输出名为「标题 [id].语言.扩展名」（旧版为「标题-id.语言.扩展名」），
    两种命名都识别；字幕扩展名按 srt/vtt/ass/ssa/ttml 匹配。
    """
    if not isinstance(info, dict):
        return None
    try:
        names = os.listdir('.')
    except OSError:
        return None

    markers = []
    vid = str(info.get('id') or '').strip()
    if vid:
        low_vid = vid.lower()
        markers.append('[' + low_vid + '].')
        markers.append('-' + low_vid + '.')

    fn = info.get('_filename') or info.get('filename')
    base = ''
    if isinstance(fn, str) and fn:
        base = os.path.splitext(os.path.basename(fn))[0].lower()

    for name in names:
        low = name.lower()
        if not low.endswith(_SUBTITLE_EXTS):
            continue
        if base and low.startswith(base + '.'):
            return name
        for marker in markers:
            if marker in low:
                return name
    return None


class MainWindow(QMainWindow):
    def __init__(self):
        super(MainWindow, self).__init__()
        if not self.objectName():
            self.setObjectName(u"MainWindow")
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint,False)
        self.setWindowTitle(' ')
        self.setFixedSize(410, 226)
        self.centralwidget = QWidget(self)
        self.centralwidget.setObjectName(u"centralwidget")
        verticalLayoutWidget = QWidget(self.centralwidget)
        verticalLayoutWidget.setObjectName(u"verticalLayoutWidget")
        verticalLayoutWidget.setGeometry(QRect(0, 0, 408, 211))
        verticalLayout = QVBoxLayout(verticalLayoutWidget)
        verticalLayout.setObjectName(u"verticalLayout")
        verticalLayout.setSizeConstraint(QLayout.SizeConstraint.SetDefaultConstraint)
        verticalLayout.setContentsMargins(4, 4, 4, 4)
        self.m_textCtrl1 = QPlainTextEdit(verticalLayoutWidget)
        self.m_textCtrl1.setObjectName(u"m_textCtrl1")
        self.m_textCtrl1.setPlaceholderText('视频链接')
        self.m_textCtrl1.setToolTip('输入视频链接（只支持单链接）。')

        verticalLayout.addWidget(self.m_textCtrl1)

        self.m_gauge1 = QProgressBar(verticalLayoutWidget)
        self.m_gauge1.setFixedHeight(20)
        self.m_gauge1.setObjectName(u"m_gauge1")
        self.m_gauge1.setTextVisible(False)
        self.m_gauge1.setToolTip('下载进度')
        self.m_gauge1.setStyleSheet("""
            QProgressBar {
                border-radius: 4px;
                text-align: center;
            }
            QProgressBar::chunk {
                border-radius: 4px;
                background-color: #05B8CC;
            }
        """)

        verticalLayout.addWidget(self.m_gauge1)

        horizontalLayout = QHBoxLayout()
        horizontalLayout.setObjectName(u"horizontalLayout")
        self.m_button1 = QPushButton(verticalLayoutWidget)
        self.m_button1.setObjectName(u"m_button1")
        self.m_button1.setSizePolicy(QSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed))
        self.m_button1.setFixedSize(64,24)
        self.m_button1.setText('▶')
        self.m_button1.setToolTip('开始下载')

        horizontalLayout.addWidget(self.m_button1)

        label = QLabel(verticalLayoutWidget)
        label.setObjectName(u"label")
        label.setText('◱:')
        horizontalLayout.addWidget(label)

        self.m_choice1 = QComboBox(verticalLayoutWidget)
        self.m_choice1.setObjectName(u"m_choice1")
        self.m_choice1.setToolTip('选择视频最大清晰度。\n'
                                  '--- 为不限制（自动挑最佳格式）。')

        horizontalLayout.addWidget(self.m_choice1)

        self.m_checkBox2 = QCheckBox(verticalLayoutWidget)
        self.m_checkBox2.setObjectName(u"m_checkBox2")
        self.m_checkBox2.setText('代理:')
        horizontalLayout.addWidget(self.m_checkBox2)

        self.m_textCtrl2 = QPlainTextEdit(verticalLayoutWidget)
        self.m_textCtrl2.setObjectName(u"m_textCtrl2")
        self.m_textCtrl2.setPlaceholderText('socks5://127.0.0.1:7070')
        self.m_textCtrl2.setToolTip('代理服务器地址（勾选后生效）。\n'
                                    '支持 http://、socks5:// 等格式。')
        self.m_textCtrl2.setSizePolicy(QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed))
        self.m_textCtrl2.setMinimumSize(QSize(160, 24))
        self.m_textCtrl2.setMaximumSize(QSize(16777215, 24))
        self.m_textCtrl2.setBaseSize(QSize(0, 0))
        self.m_textCtrl2.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.m_textCtrl2.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.m_textCtrl2.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        horizontalLayout.addWidget(self.m_textCtrl2)

        verticalLayout.addLayout(horizontalLayout)

        horizontalLayout_2 = QHBoxLayout()
        horizontalLayout_2.setObjectName(u"horizontalLayout_2")
        label_2 = QLabel(verticalLayoutWidget)
        label_2.setObjectName(u"label_2")
        label_2.setText('cmd:')
        horizontalLayout_2.addWidget(label_2)

        self.m_textCtrl3 = QPlainTextEdit(verticalLayoutWidget)
        self.m_textCtrl3.setObjectName(u"m_textCtrl3")
        self.m_textCtrl3.setPlaceholderText('附加参数')
        self.m_textCtrl3.setToolTip('传给 yt-dlp 的附加命令行参数（原样追加）。\n'
                                    '如：--write-thumbnail --embed-thumbnail\n'
                                    '出错时先清空这里再试。')
        self.m_textCtrl3.setMaximumSize(QSize(16777215, 24))
        self.m_textCtrl3.setBaseSize(QSize(0, 0))
        self.m_textCtrl3.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.m_textCtrl3.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.m_textCtrl3.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        horizontalLayout_2.addWidget(self.m_textCtrl3)

        self.m_checkBox3 = QCheckBox(verticalLayoutWidget)
        self.m_checkBox3.setObjectName(u"m_checkBox3")
        self.m_checkBox3.setText('字幕')
        self.m_checkBox3.setToolTip('下载视频的同时保存字幕（srt）：\n'
                                    '原生中文优先，英文备选；\n'
                                    '没有原生字幕时用自动生成字幕。')
        horizontalLayout_2.addWidget(self.m_checkBox3)

        verticalLayout.addLayout(horizontalLayout_2)

        self.setCentralWidget(self.centralwidget)
        self.m_statusBar1 = QStatusBar(self)
        self.m_statusBar1.setObjectName(u"m_statusBar1")
        self.m_sb_1 = QLabel()
        self.m_sb_2 = QLabel()
        self.m_sb_3 = QLabel()
        self.m_sb_2.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.m_sb_3.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.m_statusBar1.addPermanentWidget(self.m_sb_1,3)
        self.m_statusBar1.addPermanentWidget(self.m_sb_2,4)
        self.m_statusBar1.addPermanentWidget(self.m_sb_3,4)
        self.m_statusBar1.setSizeGripEnabled(False)
        self.setStatusBar(self.m_statusBar1)

        QMetaObject.connectSlotsByName(self)

        #事件
        self.m_button1.clicked.connect(self.m_button1OnButtonClick)
        # URL 框限制为单行：按 Enter 不换行，粘贴多行时折叠成一行
        self.m_textCtrl1.installEventFilter(self)

        self.thread = None
        self.encoding = locale.getpreferredencoding() or 'utf-8'

        # 运行期状态
        self._stdout_partial = ''      # 还没凑成完整一行的 stdout
        self._stderr_partial = ''
        self._stderr_lines = []        # stderr 的完整行，用于错误分类
        self._recent_stdout = []       # 最近的 stdout 行，作为错误分类的兜底
        self._download_title = ''
        self._error_shown = False
        self._closing = False

        # 字幕探测（-J）用的进程与缓冲，和正式的下载进程分开
        self._probe = None
        self._probe_url = ''
        self._probe_out = []
        self._probe_err = []
        self._probe_timer = QTimer(self)
        self._probe_timer.setSingleShot(True)
        self._probe_timer.timeout.connect(self._on_probe_timeout)

        self.m_choice1.addItem('---', None)
        self.m_choice1.addItem('320p', '320')
        self.m_choice1.addItem('480p', '480')
        self.m_choice1.addItem('720p', '720')
        self.m_choice1.addItem('1080p', '1080')
        self.m_choice1.addItem('2k', '1440')
        self.m_choice1.addItem('4k', '2160')
        self.m_choice1.setCurrentIndex(0)

        try:
            with open('config.bin', 'rb') as fh:
                config = load(fh)
            if isinstance(config, dict):
                self.m_textCtrl1.setPlainText((config.get('url') or '').replace('\n', ' ').replace('\r', ' '))
                res = config.get('res')
                if isinstance(res, int) and 0 <= res < self.m_choice1.count():
                    self.m_choice1.setCurrentIndex(res)
                self.m_textCtrl2.setPlainText(config.get('proxy') or '')
                self.m_checkBox2.setChecked(bool(config.get('proxy_on')))
                self.m_textCtrl3.setPlainText(config.get('cmd') or '')
                self.m_checkBox3.setChecked(bool(config.get('subs_on')))
        except Exception:
            pass

    # 界面状态
    def eventFilter(self, obj, event):
        # URL 框单行化：按 Enter 不换行；Ctrl+V 粘贴时把换行压成空格。
        if obj is self.m_textCtrl1 and event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter,
                               Qt.Key.Key_Tab):
                return True
            if (event.key() == Qt.Key.Key_V
                    and event.modifiers() & Qt.KeyboardModifier.ControlModifier):
                self._paste_single_line()
                return True
        return super().eventFilter(obj, event)

    def _paste_single_line(self):
        clip = QApplication.clipboard()
        text = clip.text()
        if not text:
            return
        # 只保留第一行非空内容
        first = next((ln.strip() for ln in text.splitlines() if ln.strip()), '')
        if first:
            self.m_textCtrl1.textCursor().insertText(first)

    def _set_running(self, running):
        for widget in (self.m_textCtrl1, self.m_choice1, self.m_textCtrl2,
                       self.m_checkBox2, self.m_textCtrl3, self.m_checkBox3):
            widget.setDisabled(running)
        self.m_button1.setDisabled(running)

    def _reset_buffers(self):
        self._stdout_partial = ''
        self._stderr_partial = ''
        self._stderr_lines = []
        self._recent_stdout = []

    def _cleanup_process(self):
        proc = self.thread
        self.thread = None
        if proc is not None:
            proc.deleteLater()
        self._set_running(False)
        self.m_gauge1.setValue(0)
        self.m_sb_2.setText('')

    def closeEvent(self, event):
        config = {'url': self.m_textCtrl1.toPlainText(),
                  'res': self.m_choice1.currentIndex(),
                  'proxy': self.m_textCtrl2.toPlainText(),
                  'proxy_on': self.m_checkBox2.isChecked(),
                  'cmd': self.m_textCtrl3.toPlainText(),
                  'subs_on': self.m_checkBox3.isChecked()}
        try:
            with open('config.bin', 'wb') as fh:
                dump(config, fh)
        except OSError:
            pass

        self._closing = True
        if self._probe_timer.isActive():
            self._probe_timer.stop()
        probe = self._drop_probe()
        if probe is not None:
            try:
                if probe.state() != QProcess.ProcessState.NotRunning:
                    probe.terminate()
                    if not probe.waitForFinished(1000):
                        probe.kill()
                        probe.waitForFinished(1000)
            except RuntimeError:
                pass
        proc = self.thread
        self.thread = None
        if proc is not None:
            # 避免关闭窗口时把 yt-dlp 留在后台，也避免再弹错误框
            try:
                proc.finished.disconnect(self.OnEnd)
            except (RuntimeError, TypeError):
                pass
            try:
                if proc.state() != QProcess.ProcessState.NotRunning:
                    proc.terminate()
                    if not proc.waitForFinished(1500):
                        proc.kill()
                        proc.waitForFinished(1000)
            except RuntimeError:
                pass
            proc.deleteLater()
        super(MainWindow, self).closeEvent(event)

    # 下载
    def _common_args(self, url):
        """探测和下载共用的参数（代理、referer、cookie），不含字幕相关的。"""
        proxy = self.m_textCtrl2.toPlainText().strip()
        args = ['--no-warnings', '--newline', '--ffmpeg-location', 'ffmpeg']
        if self.m_checkBox2.isChecked() and proxy:
            args += ['--proxy', proxy]
        args += ['--referer', url, url]
        if 'youtube.com' in url.lower():
            args += ['--cookies-from-browser', 'firefox']
        return args

    def _prepare_run(self):
        self._reset_buffers()
        self._download_title = ''
        self._error_shown = False
        self._set_running(True)
        self.setWindowTitle('下载中…')
        self.m_gauge1.setValue(0)
        self.m_sb_1.setText('')
        self.m_sb_2.setText('')
        self.m_sb_3.setText('')
        self.m_statusBar1.clearMessage()

    def m_button1OnButtonClick(self):
        if self.thread is not None or self._probe is not None:
            return

        url = ' '.join(self.m_textCtrl1.toPlainText().split())
        if len(url) < 3:
            self.m_statusBar1.showMessage('请先输入视频链接', 3000)
            return

        self._prepare_run()
        if self.m_checkBox3.isChecked():
            # 先探一次字幕列表，才知道该挑哪一条语言
            self.m_statusBar1.showMessage('正在检查可用字幕…', 0)
            self._start_probe(url)
        else:
            self._start_download(url, None)

    # 字幕探测（-J）
    def _start_probe(self, url):
        self._probe_url = url
        self._probe_out = []
        self._probe_err = []

        args = ['--skip-download', '-J'] + self._common_args(url) + [url]

        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        proc.readyReadStandardOutput.connect(self._read_probe_stdout)
        proc.readyReadStandardError.connect(self._read_probe_stderr)
        proc.finished.connect(self._on_probe_finished)
        proc.errorOccurred.connect(self._on_probe_error)

        self._probe = proc
        self._probe_timer.start(SUBTITLE_PROBE_TIMEOUT)
        proc.start('yt-dlp', args)

    def _read_probe_stdout(self):
        proc = self._probe
        if proc is None:
            return
        data = proc.readAllStandardOutput()
        if data:
            self._probe_out.append(decode_bytes(data, self.encoding))

    def _read_probe_stderr(self):
        proc = self._probe
        if proc is None:
            return
        data = proc.readAllStandardError()
        if data:
            self._probe_err.append(decode_bytes(data, self.encoding))

    def _drop_probe(self):
        proc = self._probe
        self._probe = None
        if self._probe_timer.isActive():
            self._probe_timer.stop()
        if proc is not None:
            try:
                proc.finished.disconnect(self._on_probe_finished)
            except (RuntimeError, TypeError):
                pass
            proc.deleteLater()
        return proc

    def _on_probe_finished(self, exit_code=0, exit_status=None):
        proc = self._probe
        if proc is None:
            return
        # 收尾前把剩余输出读干净
        self._read_probe_stdout()
        self._read_probe_stderr()
        self._drop_probe()
        if self._closing:
            return
        self._finish_probe(''.join(self._probe_out), exit_code)

    def _on_probe_error(self, error):
        if self._closing:
            return
        if error == QProcess.ProcessError.FailedToStart:
            # yt-dlp 根本启动不了，交给统一的「无法启动」流程
            QTimer.singleShot(0, self._on_probe_failed_to_start)

    def _on_probe_failed_to_start(self):
        if self._closing or self._error_shown or self._probe is None:
            return
        self._drop_probe()
        self._cleanup_process()
        self.setWindowTitle('✖ 无法启动 yt-dlp')
        self.m_statusBar1.showMessage('无法启动 yt-dlp', 0)
        self._show_failure_dialog(None, None, start_error=START_ERROR_TEXT)

    def _on_probe_timeout(self):
        if self._probe is None:
            return
        proc = self._drop_probe()
        if proc is not None:
            try:
                proc.terminate()
                if not proc.waitForFinished(1000):
                    proc.kill()
                    proc.waitForFinished(1000)
            except RuntimeError:
                pass
        if self._closing:
            return
        self.m_statusBar1.showMessage('字幕检查超时，仍按中英文顺序尝试', 4000)
        self._start_download(self._probe_url or ' '.join(self.m_textCtrl1.toPlainText().split()),
                             SUBTITLE_LANGS_FALLBACK)

    def _finish_probe(self, text, exit_code=0):
        url = self._probe_url or ' '.join(self.m_textCtrl1.toPlainText().split())
        info = load_probe_json(text) if text else None
        if info is None:
            if exit_code != 0 and (self._probe_err or text):
                # 探测阶段就已经确定失败（视频不存在、需要登录等），
                # 直接复用错误分类，不必再启动一次下载
                self._stderr_lines = [ln for ln in ''.join(self._probe_err).splitlines()
                                      if ln.strip()]
                self._recent_stdout = [ln.strip() for ln in text.splitlines()
                                       if ln.strip()][-40:]
                self._cleanup_process()
                self.setWindowTitle('✖ 下载失败')
                self.m_statusBar1.showMessage('下载失败', 0)
                self._show_failure_dialog(exit_code, None)
                return
            self.m_statusBar1.showMessage('无法获取字幕列表，仍按中英文顺序尝试', 4000)
            self._start_download(url, SUBTITLE_LANGS_FALLBACK)
            return

        existing = find_existing_subtitle(info)
        if existing:
            self._cleanup_process()
            self.setWindowTitle('✔ ' + existing)
            self.m_statusBar1.showMessage('字幕文件已存在（' + existing + '），跳过字幕下载，仅下载视频', 6000)
            self._start_download(url, None)
            return

        lang = pick_subtitle_lang(info)
        if lang:
            self.m_statusBar1.showMessage('字幕语言：' + lang, 4000)
            self._start_download(url, lang)
        else:
            self.m_statusBar1.showMessage('该视频没有可用字幕，只下载视频', 5000)
            self._start_download(url, None)

    # 真正开始下载
    def _start_download(self, url, sub_lang):
        args = ['-c', '-N', '16'] + self._common_args(url)

        height = self.m_choice1.currentData()
        if height is not None:
            args += ['-f', ('bestvideo[height={0}][ext=mp4]+bestaudio[ext=m4a]/'
                            'bestvideo[height={0}][ext=webm]+bestaudio[ext=webm]/'
                            'best[height={0}]/best[height<=?{0}]').format(height)]

        if sub_lang:
            args += list(SUBTITLE_WRITE_ARGS) + ['--sub-langs', sub_lang]

        extra = self.m_textCtrl3.toPlainText().strip()
        if extra:
            args += split_extra_args(extra)

        args += [url]

        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        proc.readyReadStandardOutput.connect(self.OnRead)
        proc.readyReadStandardError.connect(self.OnReadError)
        proc.finished.connect(self.OnEnd)
        proc.errorOccurred.connect(self.OnProcessError)

        self.thread = proc
        self._set_running(True)
        proc.start('yt-dlp', args)

    # 进度输出
    def ProcessLine(self, line):
        line = line.strip()
        if not line:
            return

        self._recent_stdout.append(line)
        if len(self._recent_stdout) > 200:
            del self._recent_stdout[:len(self._recent_stdout) - 200]

        m = PROGRESS_RE.match(line)
        if m:
            try:
                percent = float(m.group('pct'))
            except ValueError:
                percent = 0.0
            self.m_gauge1.setValue(int(round(percent)))

            rest = m.group('rest') or ''
            sm = SIZE_RE.search(rest)
            if sm:
                self.m_sb_2.setText('Size: ' + re.sub(r'\s+', ' ', sm.group('size')).strip())
            pm = SPEED_RE.search(rest)
            if pm:
                self.m_sb_1.setText(pm.group('speed'))
            em = ETA_RE.search(rest)
            if em:
                self.m_sb_3.setText('ETA: ' + em.group('eta'))
            return

        m = DEST_RE.match(line)
        if m:
            path = m.group('path').strip().strip('"')
            self._download_title = path
            self.setWindowTitle(path)
            return

        m = MERGE_RE.match(line)
        if m:
            path = m.group('path').strip().strip('"')
            self._download_title = path
            return

        if 'has already been downloaded' in line.lower():
            self.m_statusBar1.showMessage('该文件已存在，跳过下载', 5000)

    def _consume_stdout(self, text):
        # yt-dlp 用 \r 刷新进度，这里统一成 \n 再按行处理，避免半行丢失
        self._stdout_partial = (self._stdout_partial + text).replace('\r\n', '\n').replace('\r', '\n')
        while '\n' in self._stdout_partial:
            line, self._stdout_partial = self._stdout_partial.split('\n', 1)
            self.ProcessLine(line)
        # 长时间没有换行（极长的单行）时也要处理，防止缓冲无限增长
        if len(self._stdout_partial) > 8192:
            self.ProcessLine(self._stdout_partial)
            self._stdout_partial = ''

    def _consume_stderr(self, text):
        self._stderr_partial = (self._stderr_partial + text).replace('\r\n', '\n').replace('\r', '\n')
        while '\n' in self._stderr_partial:
            line, self._stderr_partial = self._stderr_partial.split('\n', 1)
            line = line.strip()
            if line:
                self._stderr_lines.append(line)
        if len(self._stderr_lines) > 400:
            del self._stderr_lines[:len(self._stderr_lines) - 400]

    def OnRead(self):
        proc = self.thread
        if proc is None:
            return
        data = proc.readAllStandardOutput()
        if data:
            self._consume_stdout(decode_bytes(data, self.encoding))

    def OnReadError(self):
        proc = self.thread
        if proc is None:
            return
        data = proc.readAllStandardError()
        if data:
            self._consume_stderr(decode_bytes(data, self.encoding))

    # 结束与错误
    def OnEnd(self, exit_code=0, exit_status=None):
        proc = self.thread
        if proc is None:
            return

        # 退出前把剩余输出读完，别丢掉最后一行错误
        self.OnRead()
        self.OnReadError()
        if self._stdout_partial.strip():
            self.ProcessLine(self._stdout_partial)
        if self._stderr_partial.strip():
            self._stderr_lines.append(self._stderr_partial.strip())
        self._stdout_partial = ''
        self._stderr_partial = ''

        crash = (exit_status == QProcess.ExitStatus.CrashExit)
        self._cleanup_process()

        if exit_code == 0 and not crash:
            self.setWindowTitle('✔ ' + (self._download_title or '完成'))
            self.m_statusBar1.showMessage('下载完成', 5000)
        else:
            self.setWindowTitle('✖ 下载失败')
            self.m_statusBar1.showMessage('下载失败', 0)
            self._show_failure_dialog(exit_code, exit_status, crash=crash)

    def OnProcessError(self, error):
        if self._closing:
            return
        if error == QProcess.ProcessError.FailedToStart:
            # 启动失败时 QProcess 不会发 finished，必须自己收尾
            QTimer.singleShot(0, self._on_failed_to_start)

    def _on_failed_to_start(self):
        if self._closing or self._error_shown or self.thread is None:
            return
        self._cleanup_process()
        self.setWindowTitle('✖ 无法启动 yt-dlp')
        self.m_statusBar1.showMessage('无法启动 yt-dlp', 0)
        self._show_failure_dialog(None, None, start_error=START_ERROR_TEXT)

    def _collect_error_lines(self):
        """挑出要显示在错误框里的原始输出行（最多 6 条）。"""
        candidates = [ln for ln in self._stderr_lines
                      if re.match(r'\s*error\s*:', ln, re.IGNORECASE)]
        if not candidates:
            candidates = [ln for ln in self._stderr_lines
                          if re.search(r'error|failed|unable|denied|refused|timed? out',
                                       ln, re.IGNORECASE)]
        if not candidates and self._recent_stdout:
            candidates = [ln for ln in self._recent_stdout
                          if re.search(r'error|failed|unable', ln, re.IGNORECASE)]
        if not candidates:
            candidates = list(self._stderr_lines[-5:]) or list(self._recent_stdout[-5:])

        lines = []
        seen = set()
        for line in reversed(candidates):
            line = line.strip()
            if len(line) > 300:
                line = line[:300] + '…'
            if line and line not in seen:
                seen.add(line)
                lines.append(line)
            if len(lines) >= 6:
                break
        lines.reverse()
        return lines

    def _show_failure_dialog(self, exit_code, exit_status, crash=False, start_error=None):
        if self._error_shown:
            return
        self._error_shown = True

        raw_lines = self._collect_error_lines()
        haystack = '\n'.join(self._stderr_lines)
        if self._recent_stdout:
            haystack += '\n' + '\n'.join(self._recent_stdout[-40:])

        found = None
        category = None
        if start_error:
            title = '无法启动 yt-dlp'
            advice = start_error
        elif crash:
            title = 'yt-dlp 异常退出（进程崩溃）'
            advice = ('yt-dlp 没有正常结束，可能是程序本身崩溃或被系统强制结束。\n'
                      '建议：重试一次；仍然崩溃就运行 yt-dlp -U 更新版本，'
                      '并检查磁盘空间和内存占用。')
        else:
            # 先只看 yt-dlp 明确标成 ERROR: 的行，避免把 WARNING 里的字样
            # 误当成失败原因；认不出来再退回全部输出。
            error_only = '\n'.join(
                ln for ln in self._stderr_lines
                if re.match(r'\s*error\s*:', ln, re.IGNORECASE))
            found = classify_error(error_only) if error_only else None
            if found is None:
                found = classify_error(haystack)
            if found is None:
                title = 'yt-dlp 返回错误（类型未识别）'
                advice = ('没有匹配到已知的错误特征。请展开下面的「详细信息」查看原始输出；\n'
                          '如果提示需要更新，请先运行 yt-dlp -U。')
            else:
                category, advice, matched = found
                title = 'yt-dlp 返回错误：' + category
                if matched:
                    advice = '匹配到的输出：' + matched + '\n\n' + advice

        if (found is not None and self.m_checkBox2.isChecked()
                and category in ('网络连接 / DNS / 超时', '代理设置错误')):
            advice += ('\n\n提示：当前勾选了 Proxy，代理本身不通也会报这类错误，'
                       '可以先取消勾选再试一次。')

        if crash:
            advice += '\n\n进程状态：异常退出'
        if exit_code is not None:
            advice += '\n退出码：{}'.format(exit_code)

        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Critical)
        box.setWindowTitle('下载失败')
        box.setText(title)
        box.setInformativeText(advice)
        if raw_lines:
            box.setDetailedText('\n'.join(raw_lines))
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        box.exec()


_ICON_PNG_B64 = (
    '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'
)


def app_icon():
    """从内嵌的 base64 PNG 构造应用图标，不依赖外部文件。"""
    try:
        pixmap = QPixmap()
        if pixmap.loadFromData(base64.b64decode(_ICON_PNG_B64), 'PNG'):
            return QIcon(pixmap)
    except Exception:
        pass
    return QIcon()


def main():
    try:
        if getattr(sys, 'frozen', False):
            # PyInstaller 单文件版把脚本解包到临时目录，这里要用 exe 所在目录。
            base_dir = os.path.dirname(os.path.abspath(sys.executable))
        else:
            base_dir = os.path.dirname(os.path.abspath(__file__))
        if base_dir and os.path.isdir(base_dir):
            os.chdir(base_dir)
    except NameError:
        pass

    app = QApplication(sys.argv)
    app.setWindowIcon(app_icon())
    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == '__main__':
    main()
