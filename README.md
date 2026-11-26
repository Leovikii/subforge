# 字幕工坊 · SubForge

本仓库当前发布开发文档。下文的部署与验收步骤适用于既有的本地 Debian 测试版。

字幕工坊是独立的批量字幕程序。一个工程可导入多集 ASS／SRT，再按各集素材自动选择翻译或校对流程，整批处理。视频、源语字幕、中文初译和辅助译本均为可选素材。字幕可以手动上传，也可以从 OpenSubtitles 查找后添加。处理进度和审阅进度分别展示，用户可逐条批注、手改，确认后批量导出符合条件的成品。

另设本地批量工具页，可按视频文件名重命名字幕，也可用 `ffsubsync` 批量对轴。工程模式支持逐集指定时间参照，自动模式优先采用目标视频的完整内封对白字幕。

首版面向 Debian／OMV，采用 Python、NiceGUI 和 SQLite，通过独立接入层连接 OpenAI 兼容模型与字幕检索服务。

视频可从浏览器上传，也可直接在网页中浏览已挂载的 NAS 媒体目录。程序与 NAS 同机时直接读取只读挂载；远端共享可先在 Debian 挂载，再使用同一入口。

## 运行

在 OMV 的 Compose 环境中，将 `.env.example` 复制为 `.env`，把 `SUBFORGE_MEDIA_ROOT` 改为媒体共享路径。默认端口只绑定本机。需要从其他设备访问时，配置局域网绑定地址，并通过 HTTPS 反向代理与 `SUBFORGE_WEB_PASSWORD` 保护工作台。浏览器认证的用户名是 `subforge`。启动后访问 `http://127.0.0.1:8080`，或使用配置的代理地址。

```sh
docker compose up --build -d
```

OMV 同机部署可填写媒体共享的本地绝对路径，例如 `/srv/…/Video`。容器只读访问该目录，运行用户 UID 1000 需要具备目录遍历和媒体读取权限。远端 SMB／NFS 或 WebDAV 共享需在 Debian 上先挂载并能正常读取，再将挂载点配置为媒体路径。只使用浏览器上传时可沿用默认媒体路径。

在 Debian 或 Debian WSL 的虚拟环境中，也可以直接运行。工作区位于 Windows 共享路径时，可将虚拟环境和数据放在 Linux 用户目录。

```sh
sudo apt-get install ffmpeg fonts-noto-cjk python3-venv
python3 -m venv "$HOME/.local/share/subforge-dev/venv"
. "$HOME/.local/share/subforge-dev/venv/bin/activate"
pip install -e .
export SUBFORGE_DATA_DIR="$HOME/.local/share/subforge-dev/data"
export SUBFORGE_MEDIA_DIR=/path/to/your/media
subforge
```

翻译和校对需要 `SUBFORGE_API_URL`、`SUBFORGE_MODEL`、`SUBFORGE_API_KEY`。OpenSubtitles 检索使用独立的 `SUBFORGE_OPENSUBTITLES_KEY`，可选配置 `SUBFORGE_OPENSUBTITLES_TOKEN`。`SUBFORGE_JSON_MODE=0` 可用于要求省略 JSON 模式参数的兼容接口。批量重命名、对轴、人工审阅和保存的任务导出可独立于模型运行。

## Debian 测试版使用顺序

1. 新建工程，批量上传 ASS／SRT 或从 NAS 选取素材。按集检查原语、初译和辅助译本的选择。未标记语言的素材可以手动分配角色。
2. 有目标视频时，先生成并确认对轴候选。自动优先使用完整内封对白轨，也可锁定外部字幕、音轨或保留原时间。再将可用片集批量入队。
3. 在「审阅」中按组核对原文，接受、手改或保留现译。需要拆合时调整语义组或确认双语切分。按所需格式预览并导出。
4. 「批量工具」可直接按视频名重命名或对轴。工程首页可从备份恢复，工程页可下载 SQLite 和原始字幕的快照。已导出的成品与视频由用户另外保留。

## 测试

```sh
python -B -m unittest discover -s tests -v
```

媒体用例使用临时合成素材。模型与在线字幕用例模拟接口响应。实地验收还需使用目标 NAS、实际模型服务及字幕站账户。

在 OMV 上可直接用服务镜像运行同一套测试。先启动服务并查看健康状态，再把测试目录只读挂载到临时容器。

```sh
docker compose ps
docker compose run --rm --no-deps -v "$PWD/tests:/opt/subforge/tests:ro" subforge \
  python -B -m unittest discover -s tests -v
```

配置真实服务凭据后，可以显式运行在线验收。`--model` 发送四批合成对白，检查四种处理路线，并记录各批实际耗时和用量。`--subtitles` 按名称检索。加上 `--video` 会读取媒体目录内的相对路径，并额外验证 OpenSubtitles 的指纹精确匹配。请用已知收录的同版视频。`--download` 使用一次下载额度。`--video` 也可单独用于检查挂载和视频轨读取。

```sh
python -B tests/live_acceptance.py --model
python -B tests/live_acceptance.py --subtitles 'The Matrix' --language en --year 1999
```

在目标 OMV 上，可使用 Compose 的服务凭据和只读媒体挂载执行同一检查。将片名和相对路径换成目标共享中的实际样片。

```sh
docker compose run --rm --no-deps -v "$PWD/tests:/opt/subforge/tests:ro" subforge \
  python -B tests/live_acceptance.py --model --subtitles 'The Matrix' --language en --year 1999 \
  --video 'Movies/The Matrix.mkv'
```

## 开发文档

工程列表、项目内导航和交付方案已确认，待开发。当前 Debian 测试版按上文的操作顺序运行。既有验收和后续开发顺序记录在实现方案中。

[查看项目开发规范](docs/design.md)

[查看逐阶段实现方案与组件选型](docs/implementation-plan.md)

[查看翻译及双语组装流程](docs/bilingual-workflow.md)

[查看时间轴选择与批量工具](docs/timing-and-tools.md)

[查看工程文件、备份与恢复设计](docs/project-storage.md)

[查看 Subtitle Hub 样式与署名参考](docs/subtitle-hub-review.md)
