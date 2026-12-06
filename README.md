# jp-lyrics-idol

日本偶像（地下偶像、地上偶像）及 J-pop 歌词日译中 Agent Skill（`v0.9.8`），遵循 [Agent Skills](https://agentskills.io/) 开放规范：**元数据管触发、正文管流程、细节与脚本外置按需加载**。

## 核心能力

- **精准触发与边界控制**：覆盖整曲/片段翻译、双语（日文在上中文在下）、纯中文、`.lrc` 时间戳原样保留，以及已有译文审校润色；不用于非日语歌词、散文翻译、音频听写或加注罗马音/假名。
- **四段式交付结构**：
  1. `【全曲定调与难句拆解】`（视角人称、核心意象、体言止/省略谓语/汉字异读/括号吐槽预拆解）
  2. `【关键句多版本甄别】`（5–7 句关键句 A/B 对比择优）
  3. 单个 `text` 纯净代码块（一行对一行，无分析混入，可直接复制）
  4. `【回核确认】`（原文回核与质检结果说明）
- **渐进式披露与单文件降级兼容**：
  - `SKILL.md`：核心翻译原则、节奏与格式规范、内置微例
  - `references/examples.md` & `references/pitfalls.md`：扩展范例与易错点清单（按需加载）
  - `scripts/check_lyrics.py`：零第三方依赖的确定性质检脚本
  - 仅支持单文件 `SKILL.md` 或无代码执行环境的平台也可直接降级运行。

## 目录结构

```text
jp-lyrics-idol/
├── README.md
└── jp-lyrics-idol/
    ├── SKILL.md                  # 必需：YAML Frontmatter 元数据与核心翻译规范
    ├── references/               # 按需加载：范例与易错点清单
    │   ├── examples.md
    │   └── pitfalls.md
    └── scripts/                  # 确定性质检脚本（Python 3，零第三方依赖）
        └── check_lyrics.py
```

## 安装

### 方式一：使用 `skills` CLI（推荐）

```bash
npx skills add sweetcpt/jp-lyrics-idol
```

### 方式二：手动安装

克隆本仓库或下载 Release，将 `jp-lyrics-idol/` 目录复制到对应 Agent 的 skills 目录中，例如：

- 通用 / Antigravity / Codex：`.agents/skills/jp-lyrics-idol/`
- GitHub Copilot：`.github/skills/jp-lyrics-idol/`
- Claude Code：`.claude/skills/jp-lyrics-idol/`

## 质检脚本用法

`scripts/check_lyrics.py` 可对翻译结果执行机械质检与符号对齐（双语 1:1 行对齐、`.lrc` 时间戳一致性、非预期假名残留、括号吐槽漏译、装饰符号/标点样式对齐及散文化膨胀检查）：

```bash
python jp-lyrics-idol/scripts/check_lyrics.py output.txt --mode bilingual
python jp-lyrics-idol/scripts/check_lyrics.py output.txt --mode bilingual --fix-symbols --in-place
python jp-lyrics-idol/scripts/check_lyrics.py output.lrc --source source.lrc --mode lrc --strict
```
