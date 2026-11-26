# Subtitle Hub 样式与署名参考

字幕工坊是独立程序。从 Subtitle Hub Skill `1.5.0-beta.3` 中提取字幕文字格式、ASS 版式、来源署名和成品命名作为设计参考。以下是首版采用的范围。[本机版本的 Skill 总则](https://github.com/Leovikii/Subtitle-Hub/blob/5537ab76a2ef5334a65150f7ef268723dea582b4/.agents/skills/subtitle-hub/SKILL.md)

## 字幕文字与 ASS 版式

| 场景 | 建议采用的规则 |
| --- | --- |
| 保留版式的校对副本 | 沿用原时间轴、ASS 样式、定位和特效。只应用已确认的文字改动，保留现有署名和其他事件。 |
| 标准化的普通对白 | 中文使用大陆简体。按对白规范处理标点、空格和断行。比如普通对白省略句末句号，用全角问号，按语义停顿分段。计量、型号、人名和专名保持完整。 |
| 标准化的双语 ASS | 中文居上、原语居下，普通对白各占一行。采用 Noto Sans CJK，按语种选择 SC 或 JP，并按 PlayRes 缩放。可用旧 Skill 的 1080p 中文 62／原语 46、下边距 130／68 作首版预设，后续以播放器实测校准。 |
| 招牌、画面文字、歌词和特效 | 按事件类型独立保留时间、位置、字号、颜色、卡拉 OK 和动效。首版只规范化普通对白的样式与字体。特殊事件需要变化时先列出差异供确认。 |

中文每行约 16 个全角字符的宽度、成人对白约 9 字每秒可作为标准版式的预警参考。以可见文字和实际显示宽度作检查。发现超宽或过快时，按语义断点、画面或说话时机提出分段建议，保留否定、数字与单位、术语、语气和信息揭示顺序。[中文标点与断行](https://github.com/Leovikii/Subtitle-Hub/blob/5537ab76a2ef5334a65150f7ef268723dea582b4/.agents/skills/subtitle-hub/references/proofreading-and-approval.md#sh-zh-002--chinese-punctuation) · [ASS 版式与时间轴规范](https://github.com/Leovikii/Subtitle-Hub/blob/5537ab76a2ef5334a65150f7ef268723dea582b4/.agents/skills/subtitle-hub/references/timing-style-and-qc.md)

## 字幕组署名与非对白信息

1. **先提取明确署名。** 从导入文件的头部和事件中识别已经存在的明确字幕组名、人员与角色对应关系，保存原写法、来源轨和所在位置。仅合并完全重复的署名。文件名、网站名和发行组标签只作为检索信息。
2. **按交付方式处理。** 保留版式的副本沿用原署名。标准化 ASS 成品可把确认过的来源署名汇总到非显示的头部元数据。若拟移除屏幕上重复出现的署名、推广文字或网址，在预览中列出原位置、拟保留的署名和移除项，确认后应用。
3. **保留容易误判的事件。** 职员表、剧情有关的画面文字、不同贡献者的署名及归属不明的内容保持可追溯。任何可见事件的删除都单列。原始文件完整留存，成品使用独立副本。

署名整理和样式转换在字幕工坊本地完成，结果记入本工程的审阅与导出记录。[署名与 ASS 清理规范](https://github.com/Leovikii/Subtitle-Hub/blob/5537ab76a2ef5334a65150f7ef268723dea582b4/.agents/skills/subtitle-hub/references/release-and-workspace.md#sh-rel-003--conservative-source-credit-contract)

## 成品命名

沿用旧 Skill 的成品命名规则 `<目标视频文件名主体>.zh-Hans.ass`。字幕工坊默认成品包含大陆简体中文和原文，`.zh-Hans` 作为中文播出轨的语言标记。无视频名时沿用相同语言后缀，主体由已确认的作品名称和片集标识组成。[旧 Skill 成品命名](https://github.com/Leovikii/Subtitle-Hub/blob/5537ab76a2ef5334a65150f7ef268723dea582b4/.agents/skills/subtitle-hub/references/release-and-workspace.md#sh-rel-002--release-layout-and-versioning)
