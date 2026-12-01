# 字幕工坊 · SubForge

字幕工坊面向 Debian／OMV，支持多集 ASS／SRT 的翻译、校对、对轴和双语字幕交付。工程记录保存在 SQLite，可用一个 ZIP 备份和恢复。独立的「批量重命名」用于按视频名重命名字幕和可选对轴。

**当前处于 0.1.0 内部测试阶段。** 测试构建使用 `0.1.0.devN`。首个 Alpha 的发布条件、现有测试结果及待完成工作见[开发进度与 Alpha 验收](docs/implementation-plan.md)。运行以下命令需要包含程序源码的工作区。

## 在 Debian 测试

```sh
sudo apt-get install ffmpeg fonts-noto-cjk python3-venv
python3 -m venv "$HOME/.local/share/subforge-dev/venv"
. "$HOME/.local/share/subforge-dev/venv/bin/activate"
pip install -e .
export SUBFORGE_DATA_DIR="$HOME/.local/share/subforge-dev/data"
subforge
```

打开 <http://127.0.0.1:8080/>。翻译或校对可在「设置」填写 OpenAI 兼容接口地址、模型和密钥，也可用 `SUBFORGE_API_URL`、`SUBFORGE_MODEL`、`SUBFORGE_API_KEY` 提供初始值。OpenSubtitles 使用独立的 `SUBFORGE_OPENSUBTITLES_KEY`，登录令牌可选。挂载的媒体目录通过 `SUBFORGE_MEDIA_DIR` 指定。

- **新建校对**。从工程列表进入，上传字幕或导入挂载目录中的素材。首次成功导入保存草稿。核对逐集角色和时间参照后开始处理。
- **审阅**。点行对照原文和现译，选择采用建议、保留现译或手动修改，再点「确认本集」。已通过质检的片集才可导出。缺原文时可显式选择仅导出中文。
- **交付与恢复**。默认双语 ASS，可下载单集或多集 ZIP。绑定且获准写入的源视频目录可直接保存。工程页下载备份，首页恢复为工程副本。

## Compose 部署配置

将 `.env.example` 复制为 `.env`，填写 `SUBFORGE_MEDIA_ROOT`，再运行 `docker compose up --build -d`。默认只绑定本机，媒体挂载只读。允许视频旁交付时，显式提供可写挂载，并设置 `SUBFORGE_DELIVERY_DIR`。局域网访问可通过 HTTPS 反向代理和 `SUBFORGE_WEB_PASSWORD` 保护，认证用户名是 `subforge`。当前镜像构建与目标 OMV 实机验收见[待完成工作](docs/implementation-plan.md#alpha-前待完成)。

## 开发文档

- [产品与工作流规范](docs/design.md)
- [开发进度、待完成工作与 Alpha 验收](docs/implementation-plan.md)
- [双语组装](docs/bilingual-workflow.md) · [时间轴与批量工具](docs/timing-and-tools.md) · [工程存储与备份](docs/project-storage.md) · [ASS 样式与署名参考](docs/subtitle-hub-review.md)

运行 `python -B -m unittest discover -s tests -v` 复测。静态前端演示用 `python -B preview/serve.py` 启动，打开 <http://127.0.0.1:8090/>，工程状态保存在浏览器。实际服务的端到端验收使用 Debian 测试版。
