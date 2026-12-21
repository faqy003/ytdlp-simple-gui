# ytdlp-simple-gui

基于 **PySide6** 的极简 **yt-dlp** gui外壳。
功能仅够满足基本需求。

![界面预览](docs/screenshot.png)

> 不含 yt-dlp 和 FFmpeg，需自行下载。

## 功能

* 支持单个视频链接或播放列表，一键下载。
* 可选清晰度或自动选择最佳格式。
* 实时显示下载百分比、速度、文件大小和剩余时间。
* 可选代理支持。
* 可选字幕下载：优先下载原生字幕，有中文字幕下载中文否则下载英文字幕，若没有原生字幕则使用自动生成字幕。
* 可自行指定追加 yt-dlp 命令行参数。
* 下载失败时按错误类型弹出排查建议，并可展开「详细信息」查看 yt-dlp 原始输出。
* 关闭时自动保存设置与填写内容。

## 安装

使用独立exe版本可跳过步骤1、2，否则请先确保安装了python 3.9或以上版本。

1. 页面点击 **Code → Download ZIP**，下载后解压到任意目录。
2. 安装 Python 依赖项（PySide6）
```code
python -m pip install -r requirements.txt
```

3. 下载 yt-dlp并放到同一目录或加入环境变量： [yt-dlp官方仓库](https://github.com/yt-dlp/yt-dlp)

```text
<安装位置>/
├─ youtube-dl.pyw
└─ yt-dlp.exe
```

4. 下载 FFmpeg（可选，提供音视频合并等功能）放到同一目录下ffmpeg文件夹：[FFmpeg下载页](https://ffmpeg.org/download.html)
```text
<安装位置>/
├─ youtube-dl.pyw
├─ yt-dlp.exe
└─ ffmpeg/
    └─ ffmpeg.exe
```

ffmpeg 在别的位置时，可以在程序界面的「cmd」框里追加参数覆盖默认位置：

```code
--ffmpeg-location "<目标位置>\ffmpeg.exe"
```

## 使用说明

* 在最上方的输入框粘贴单个视频链接或播放列表连接， 点击「▶」开始下载，下载中断默认断点续传（直接点击▶），下载完成后视频默认保存到当前目录。
* 代理需要填写 yt-dlp 支持的格式。
* 下载部分链接需要提供cookies，默认自动读取firefox浏览器保存的cookies，其它浏览器请在「cmd」框里填写 `--cookies-from-browser chrome`（或 `edge`）会覆盖原参数。
* 更多使用说明请参考 yt-dlp 官方文档：https://github.com/yt-dlp/yt-dlp

